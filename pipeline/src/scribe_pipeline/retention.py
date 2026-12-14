"""Retention: audio expires, text is forever (D-14).

Dry-run is the DEFAULT. A retention pass that deletes the wrong glob is
unrecoverable; deletion requires an explicit --apply.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .util import atomic_write_json, sha256_file, utc_now

log = logging.getLogger("scribe")

AUDIO_NAME = "mix.opus"
KEEP_FOREVER = {"transcript.json", "meta.json"}


def _eligible(cfg: Config, audio: Path, cutoff: datetime) -> bool:
    """Only a matching v1 folder and metadata can authorize audio expiry."""
    job = audio.parent
    year = job.parent
    metadata = job / "meta.json"
    try:
        if (year.parent != cfg.archive or audio.name != AUDIO_NAME
                or any(p.is_symlink() or p.is_junction() for p in (year, job, audio, metadata))
                or not audio.is_file() or not metadata.is_file()
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z-[a-z0-9]{6}", job.name)
                or year.name != job.name[:4]):
            raise ValueError
        stamp = datetime.strptime(job.name[:-7], "%Y-%m-%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        meta = json.loads(metadata.read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or meta.get("schema_version") != 1 or meta.get("job_id") != job.name:
            raise ValueError
        start = datetime.fromisoformat(meta["started_at"])
        if start.tzinfo is None:
            raise ValueError
        start = start.astimezone(timezone.utc)
        # Older Mac daemons named the folder before opening Core Audio and
        # stamped live metadata afterwards, both at whole-second precision.
        if start.replace(microsecond=0) != stamp and not (
            meta.get("source") == "mac" and meta.get("time_source") == "exact"
            and start - stamp == timedelta(seconds=1)
        ):
            raise ValueError
        # Use the later, observed start even when startup crossed midnight.
        return start < cutoff
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        log.warning("retention skipped an archive with an unverified date or identity")
        return False


def expired_audio(cfg: Config) -> list[tuple[str, float]]:
    """Return only verified recordings strictly older than the UTC cutoff."""
    cutoff = utc_now() - timedelta(days=cfg.retention_audio_days)
    expired = []
    if not cfg.archive.exists():
        return expired
    for year in sorted(cfg.archive.iterdir()):
        if not year.is_dir() or year.is_symlink() or year.is_junction():
            continue
        for job in sorted(year.iterdir()):
            audio = job / AUDIO_NAME
            if audio.exists() and _eligible(cfg, audio, cutoff):
                expired.append((audio.relative_to(cfg.archive).as_posix(), audio.stat().st_size / 1e6))
    return expired


def run_retention(cfg: Config, apply: bool = False) -> int:
    candidates = expired_audio(cfg)
    total_mb = sum(size for _, size in candidates)

    if not candidates:
        print(f"retention: nothing older than {cfg.retention_audio_days} days")
        return 0

    for rel_path, size_mb in candidates:
        marker = "DELETE" if apply else "would delete"
        print(f"{marker}  {rel_path}  ({size_mb:.1f} MB)")

    if not apply:
        print(f"\ndry run: {len(candidates)} file(s), {total_mb:.1f} MB. "
              f"Re-run with --apply to delete.")
        return 0

    deleted = 0
    freed = 0.0
    for rel_path, size_mb in candidates:
        target = cfg.archive / rel_path
        if target.name != AUDIO_NAME or target.name in KEEP_FOREVER:
            # Belt and braces: this pass may only ever touch audio.
            log.error("retention refused to delete non-audio path: %s", target)
            continue
        # Recheck the archive immediately before applying the selection.
        if not _eligible(cfg, target, utc_now() - timedelta(days=cfg.retention_audio_days)):
            continue
        # Bind explicit expiry to this mix. The worker keeps any local copy
        # when audio disappears without a matching retention request.
        if (cfg.done / target.parent.name).is_dir():
            atomic_write_json(target.parent / ".audio-expired.json",
                              {"job_id": target.parent.name, "sha256": sha256_file(target)})
        target.unlink()
        freed += size_mb
        deleted += 1
        log.info("retention deleted %s", rel_path)
    print(f"deleted {deleted} file(s), {freed:.1f} MB freed")
    return deleted
