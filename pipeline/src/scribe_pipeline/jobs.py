"""Job folders and the directory state machine.

Job state IS directory state: inbox/ -> processing/ -> done/ | failed/.
All moves are atomic renames on the same filesystem. Debuggable with ls.
"""

from __future__ import annotations

import json
import logging
import secrets
import string
from datetime import datetime
from pathlib import Path

from . import diagnostics
from .config import Config
from .util import atomic_write_json, iso_utc, notify, read_json, utc_now

log = logging.getLogger("scribe")

SCHEMA_VERSION = 1
_ALPHABET = string.ascii_lowercase + string.digits

# Stages in execution order. progress.json records completions so a resumed job
# re-enters at the first incomplete stage instead of re-transcribing an hour of audio.
def new_job_id(started_at: datetime) -> str:
    from datetime import timezone

    suffix = "".join(secrets.choice(_ALPHABET) for _ in range(6))
    # The id claims Z; make it true regardless of the caller's timezone.
    utc = started_at.astimezone(timezone.utc)
    return f"{utc.strftime('%Y-%m-%dT%H%M%SZ')}-{suffix}"


class Job:
    def __init__(self, path: Path):
        self.path = path
        self.id = path.name

    @property
    def meta_path(self) -> Path:
        return self.path / "meta.json"

    @property
    def progress_path(self) -> Path:
        return self.path / "progress.json"

    @property
    def work(self) -> Path:
        return self.path / "work"

    def meta(self) -> dict:
        return read_json(self.meta_path)

    def progress(self) -> dict:
        if not self.progress_path.exists():
            return {"stages": {}}
        try:
            return read_json(self.progress_path)
        except (json.JSONDecodeError, OSError):
            log.warning("%s: unreadable progress.json, restarting from scratch", self.id)
            return {"stages": {}}

    def stage_done(self, stage: str) -> bool:
        return stage in self.progress()["stages"]

    def mark_stage(self, stage: str, **extra) -> None:
        progress = self.progress()
        progress["stages"][stage] = {"completed_at": iso_utc(utc_now()), **extra}
        atomic_write_json(self.progress_path, progress)

    def stage_result(self, stage: str) -> dict | None:
        return self.progress()["stages"].get(stage)


def discard_requested(cfg: Config, path: Path) -> bool:
    """The capture app owns deletion. An uncertain request must not publish a note."""
    for marker in (cfg.tmp / f".discard-{path.name}", path / ".scribe-capture-discarded"):
        try:
            marker.stat()
        except FileNotFoundError:
            continue
        except OSError:
            log.warning("cannot check discard request for %s", path.name)
        return True
    return False


def scan_inbox(cfg: Config) -> list[Path]:
    """Complete jobs waiting in inbox, oldest first.

    meta.json is written last by every producer; its presence is the completion
    signal. A folder without it is still being assembled — never touch it.
    """
    if not cfg.inbox.exists():
        return []
    ready = [
        p for p in cfg.inbox.iterdir()
        if p.is_dir() and (p / "meta.json").exists() and not discard_requested(cfg, p)
    ]
    return sorted(ready, key=lambda p: p.name)


def recover_stale(cfg: Config) -> int:
    """Move anything left in processing/ back to inbox/.

    A job interrupted by a crash or reboot must resume, not vanish. progress.json
    travels with the folder, so completed stages are not repeated.
    """
    if not cfg.processing.exists():
        return 0
    moved = 0
    for p in sorted(cfg.processing.iterdir()):
        if not p.is_dir():
            continue
        target = cfg.inbox / p.name
        log.info("recovering stale job %s from processing/", p.name)
        p.rename(target)
        moved += 1
    return moved


def claim(cfg: Config, inbox_path: Path) -> Job:
    target = cfg.processing / inbox_path.name
    inbox_path.rename(target)
    return Job(target)


def to_failed(cfg: Config, job: Job, stage: str, error: Exception) -> None:
    """Move to failed/ with a readable reason, and tell the human.

    failed/ is a place that gets looked at — anything landing there notifies.
    """
    summary = diagnostics.report(stage, error)
    atomic_write_json(job.path / "failure.json", {
        "stage": stage,
        **summary,
        "failed_at": iso_utc(utc_now()),
    })
    target = cfg.failed / job.path.name
    counter = 2
    while target.exists():  # e.g. an old failed copy of a retried job
        target = cfg.failed / f"{job.path.name}-attempt{counter}"
        counter += 1
    job.path.rename(target)
    log.error("%s failed at %s: %s", job.id, stage, summary["error"])
    notify("scribe: job failed", f"{job.id} failed at {stage} — see failed/")


def to_done(cfg: Config, job: Job) -> None:
    target = cfg.done / job.path.name
    job.path.rename(target)
    log.info("%s done", job.id)


def prune_done(cfg: Config) -> int:
    """Drop done/ entries older than the retention window (the job folder only —
    the archive copy is verified before a job ever reaches done/)."""
    if not cfg.done.exists():
        return 0
    import shutil
    import time
    cutoff = time.time() - cfg.done_keep_days * 86400
    pruned = 0
    for p in cfg.done.iterdir():
        if p.is_dir() and p.stat().st_mtime < cutoff:
            shutil.rmtree(p)
            log.info("pruned %s from done/", p.name)
            pruned += 1
    return pruned
