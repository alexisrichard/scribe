"""Retention: audio expires, text is forever (D-14).

Dry-run is the DEFAULT. A retention pass that deletes the wrong glob is
unrecoverable; deletion requires an explicit --apply.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from .config import Config
from .util import utc_now

log = logging.getLogger("scribe")

AUDIO_NAME = "mix.opus"
KEEP_FOREVER = {"transcript.json", "meta.json"}


def expired_audio(cfg: Config) -> list[tuple[str, float]]:
    """(relative path, size MB) of archive audio older than the retention window.

    Age comes from the job folder name (its ISO8601 UTC start), not file mtime —
    mtime changes when the archive is moved to a new disk.
    """
    cutoff = utc_now() - timedelta(days=cfg.retention_audio_days)
    cutoff_prefix = cutoff.strftime("%Y-%m-%dT%H%M%SZ")

    expired = []
    if not cfg.archive.exists():
        return expired
    for year_dir in sorted(cfg.archive.iterdir()):
        if not year_dir.is_dir():
            continue
        for job_dir in sorted(year_dir.iterdir()):
            if not job_dir.is_dir():
                continue
            audio = job_dir / AUDIO_NAME
            if not audio.exists():
                continue
            # Job folder names sort chronologically by construction.
            if job_dir.name < cutoff_prefix:
                expired.append(
                    (str(audio.relative_to(cfg.archive)), audio.stat().st_size / 1e6)
                )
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
    for rel_path, _ in candidates:
        target = cfg.archive / rel_path
        if target.name != AUDIO_NAME or target.name in KEEP_FOREVER:
            # Belt and braces: this pass may only ever touch audio.
            log.error("retention refused to delete non-audio path: %s", target)
            continue
        target.unlink()
        deleted += 1
        log.info("retention deleted %s", rel_path)
    print(f"deleted {deleted} file(s), {total_mb:.1f} MB freed")
    return deleted
