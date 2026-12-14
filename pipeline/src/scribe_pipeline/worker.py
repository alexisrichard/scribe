"""The worker loop: claim jobs from inbox/, run the stages, move to done/ or failed/.

Invariants enforced here:
- Exclusive lock — one worker, one job at a time (16 GB machine).
- Never runs while the capture daemon is recording (see recording.py).
- Interrupted jobs resume: stale processing/ folders go back to inbox/ on startup,
  and progress.json prevents repeating completed stages.
"""

from __future__ import annotations

import fcntl
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import time

from . import jobs
from .config import Config
from .jobs import Job
from .recording import JobDeferred, recording_active
from .stages import PIPELINE, validate_track_roles

log = logging.getLogger("scribe")


class WorkerBusy(Exception):
    pass


def acquire_lock(cfg: Config):
    """Exclusive, non-blocking. Returns the open file handle (keep it alive)."""
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    handle = open(cfg.worker_lock, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise WorkerBusy("another worker holds the lock") from None
    return handle


def process_job(cfg: Config, job: Job) -> None:
    for stage_name, stage_fn in PIPELINE:
        if jobs.discard_requested(cfg, job.path):
            raise JobDeferred("the capture app requested deletion")
        if job.stage_done(stage_name):
            if stage_name == "validate":
                # Jobs validated by an older worker can still contain a lone mic.
                validate_track_roles(job.meta())
            log.info("%s: %s already complete, skipping", job.id, stage_name)
            continue
        # The engine also checks between tracks and while a tool runs.
        if recording_active(cfg):
            raise JobDeferred(f"recording started before stage {stage_name}")
        log.info("%s: %s…", job.id, stage_name)
        result = stage_fn(cfg, job)
        job.mark_stage(stage_name, **(result or {}))


def drain(cfg: Config) -> int:
    """Process everything in inbox/. Returns the number of jobs completed."""
    for directory in cfg.job_dirs():
        directory.mkdir(parents=True, exist_ok=True)

    try:
        lock = acquire_lock(cfg)
    except WorkerBusy:
        log.info("worker already running; exiting")
        return 0

    completed = 0
    try:
        jobs.recover_stale(cfg)
        jobs.prune_done(cfg)
        _sweep_tmp(cfg)

        while True:
            if recording_active(cfg):
                log.info("capture daemon is recording — deferring (will retry on next tick)")
                break
            pending = jobs.scan_inbox(cfg)
            if not pending:
                break
            try:
                job = jobs.claim(cfg, pending[0])
            except FileNotFoundError:
                # The capture app can withdraw a job between the scan and the rename.
                if pending[0].exists():
                    raise
                continue
            try:
                process_job(cfg, job)
            except JobDeferred as e:
                log.info("%s: deferred (%s), returning to inbox", job.id, e)
                job.path.rename(cfg.inbox / job.id)
                break
            except Exception as error:
                # Tool output and exception text can include meeting content.
                jobs.to_failed(cfg, job, stage=_current_stage(job), error=error)
                continue
            jobs.to_done(cfg, job)
            completed += 1
    finally:
        lock.close()
    return completed


def _sweep_tmp(cfg: Config) -> None:
    """Only remove old copies that the manual importer marked as disposable."""
    import shutil
    import time

    cutoff = time.time() - 86400
    for p in cfg.tmp.iterdir():
        try:
            if (p / ".scribe-import-copy").is_file() and p.stat().st_mtime < cutoff:
                if not (p / ".scribe-capture-owner").exists():
                    shutil.rmtree(p)
        except OSError:
            log.warning("cannot remove abandoned import %s", p.name)


def _current_stage(job: Job) -> str:
    progress = job.progress()
    if not isinstance(progress, dict) or not isinstance(progress.get("stages"), dict):
        return "progress"
    done = progress["stages"]
    for stage_name, _ in PIPELINE:
        if stage_name not in done:
            return stage_name
    return "cleanup"


class WorkerLog(RotatingFileHandler):
    """Rotate weekly or at 1 MiB. Enforce expiry on the next write."""

    week = 7 * 86400

    def __init__(self, path: Path):
        super().__init__(path, maxBytes=1_048_576, backupCount=1, encoding="utf-8", delay=True)
        self.previous = Path(self.baseFilename + ".1")

    @staticmethod
    def age(path: Path) -> float:
        try:
            info = path.stat()
        except FileNotFoundError:
            return 0
        # macOS and Windows expose the creation time. Also handle copied older logs.
        return time.time() - min(getattr(info, "st_birthtime", info.st_mtime), info.st_mtime)

    def shouldRollover(self, record):
        if self.age(self.previous) >= 2 * self.week:
            self.previous.unlink(missing_ok=True)
        return self.age(Path(self.baseFilename)) >= self.week or super().shouldRollover(record)

    def doRollover(self):
        super().doRollover()
        if self.age(self.previous) >= 2 * self.week:
            self.previous.unlink(missing_ok=True)


def setup_logging(cfg: Config | None, verbose: bool = False) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if cfg is not None:
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(WorkerLog(cfg.worker_log))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
        force=True,
    )
