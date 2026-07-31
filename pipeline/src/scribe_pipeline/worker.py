"""The worker loop: claim jobs from inbox/, run the stages, move to done/ or failed/.

Invariants enforced here:
- Exclusive lock — one worker, one job at a time (16 GB machine).
- Never runs while the capture daemon is recording (state-file contract below).
- Interrupted jobs resume: stale processing/ folders go back to inbox/ on startup,
  and progress.json prevents repeating completed stages.
"""

from __future__ import annotations

import fcntl
import json
import logging
import sys
from datetime import timedelta

from . import jobs
from .config import Config
from .jobs import Job
from .stages import PIPELINE, StageError
from .util import ToolError, parse_iso, read_json, utc_now

log = logging.getLogger("scribe")


class WorkerBusy(Exception):
    pass


class JobDeferred(Exception):
    """A recording started mid-job: back to inbox, resume after the meeting."""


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


def recording_active(cfg: Config) -> bool:
    """The capture daemon's state file contract:

        ~/.local/state/scribe/recording.json
        { "recording": true|false, "job_id": "...", "updated_at": "<ISO8601 UTC>" }

    The daemon refreshes updated_at while recording. A stale timestamp (older
    than recording_state_ttl_s) is treated as NOT recording — a crashed daemon
    must not wedge the pipeline forever. Checked via this file, not process
    inspection (Spec 02).
    """
    path = cfg.recording_state
    if not path.exists():
        return False
    try:
        state = read_json(path)
    except (json.JSONDecodeError, OSError):
        log.warning("recording.json unreadable; assuming not recording")
        return False
    if not state.get("recording"):
        return False
    try:
        updated = parse_iso(state["updated_at"])
    except (KeyError, ValueError):
        log.warning("recording.json missing updated_at; assuming not recording")
        return False
    if utc_now() - updated > timedelta(seconds=cfg.recording_state_ttl_s):
        log.warning("recording.json is stale (last update %s); assuming not recording",
                    state["updated_at"])
        return False
    return True


def process_job(cfg: Config, job: Job) -> None:
    for stage_name, stage_fn in PIPELINE:
        if job.stage_done(stage_name):
            log.info("%s: %s already complete, skipping", job.id, stage_name)
            continue
        # Invariant #3 (never transcribe during a recording) holds at stage
        # granularity, not just between jobs: at Interactive QoS a long stage
        # would otherwise compete with a live meeting for the P-cores.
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
            job = jobs.claim(cfg, pending[0])
            try:
                process_job(cfg, job)
            except JobDeferred as e:
                log.info("%s: deferred (%s); back to inbox, will resume on next tick", job.id, e)
                job.path.rename(cfg.inbox / job.id)
                break
            except (StageError, ToolError) as e:
                jobs.to_failed(cfg, job, stage=_current_stage(job), error=str(e))
                continue
            except Exception as e:  # noqa: BLE001 — unexpected bugs also go to failed/
                log.exception("%s: unexpected error", job.id)
                jobs.to_failed(cfg, job, stage=_current_stage(job), error=f"unexpected: {e!r}")
                continue
            jobs.to_done(cfg, job)
            completed += 1
    finally:
        lock.close()
    return completed


def _sweep_tmp(cfg: Config) -> None:
    """Remove staging folders abandoned by a crashed enqueue (>1 day old).
    Anything younger may still be mid-assembly — leave it alone."""
    import shutil
    import time

    if not cfg.tmp.exists():
        return
    cutoff = time.time() - 86400
    for p in cfg.tmp.iterdir():
        if p.is_dir() and p.stat().st_mtime < cutoff:
            log.info("sweeping abandoned staging folder %s", p.name)
            shutil.rmtree(p)


def _current_stage(job: Job) -> str:
    done = job.progress()["stages"]
    for stage_name, _ in PIPELINE:
        if stage_name not in done:
            return stage_name
    return "cleanup"


def setup_logging(cfg: Config | None, verbose: bool = False) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if cfg is not None:
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(cfg.worker_log))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
        force=True,
    )
