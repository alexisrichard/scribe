"""The scribe CLI: status, process, resume, worker, retention."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import config as config_mod
from .config import ConfigError
from .util import ToolError, parse_iso


def main(argv: list[str] | None = None) -> int:
    # Apply only to the CLI process. Do not change permissions of existing data.
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="scribe", description="scribe pipeline")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="daemon state, queue depth, last job")

    detail = status.add_mutually_exclusive_group()
    detail.add_argument("--storage", action="store_true",
                        help="show local folders and disk use of failed jobs")
    detail.add_argument("--report", action="store_true",
                        help="print a JSON summary without paths, logs or meeting content")

    p_process = sub.add_parser("process", help="manually enqueue audio as a job")
    p_process.add_argument("audio", nargs="?", type=Path, help="single-track audio file")
    p_process.add_argument("--mic", type=Path, help="mic track (with --sys)")
    p_process.add_argument("--sys", dest="sys_track", type=Path, help="system/tap track (with --mic)")
    p_process.add_argument("--language", help="pinned language code; omitted = measured detection with a confidence floor (D-20)")
    p_process.add_argument("--started-at", help="ISO8601 start; default derived from file mtime")
    p_process.add_argument("--speakers", type=int, help="number of distinct voices for diarization — an exact cluster count, never set it above the real number (single-track; default from config)")
    p_process.add_argument("--run", action="store_true", help="run the worker, return 0 for done, 1 for failed, 3 for deferred")

    resume = sub.add_parser("resume", help="requeue a failed or interrupted job")
    resume.add_argument("job_id", help="job ID from scribe status")
    resume.add_argument("--language", help="correct the language for every track")
    resume.add_argument("--run", action="store_true", help="run the worker after requeuing")

    sub.add_parser("worker", help="drain the inbox (used by launchd)")

    p_retention = sub.add_parser("retention", help="expire old archive audio (DRY RUN by default)")
    p_retention.add_argument("--apply", action="store_true",
                             help="actually delete; without this flag nothing is touched")

    args = parser.parse_args(argv)

    try:
        cfg = config_mod.load()
    except ConfigError as e:
        print(f"scribe: {e}", file=sys.stderr)
        return 1

    from .worker import setup_logging
    setup_logging(cfg, verbose=args.verbose)

    if args.command == "status":
        return cmd_status(cfg, storage=args.storage, report=args.report)
    if args.command == "process":
        return cmd_process(cfg, args)
    if args.command == "resume":
        from .worker import WorkerBusy, requeue
        try:
            job_id = requeue(cfg, args.job_id, args.language)
        except (WorkerBusy, ConfigError, ValueError, OSError, TypeError, KeyError) as error:
            print(f"scribe resume: {error}", file=sys.stderr)
            return 1
        return _queued(cfg, job_id, args.run)
    if args.command == "worker":
        from .worker import drain
        completed = drain(cfg)
        print(f"completed {completed} job(s)")
        return 0
    if args.command == "retention":
        from .retention import run_retention
        run_retention(cfg, apply=args.apply)
        return 0
    return 2


def cmd_status(cfg, *, storage: bool = False, report: bool = False) -> int:
    from . import diagnostics
    from .worker import PIPELINE, recording_active

    def count(path: Path) -> int:
        return sum(1 for p in path.iterdir() if p.is_dir()) if path.exists() else 0

    counts = {key: count(getattr(cfg, key)) for key in ("inbox", "processing", "failed", "done")}
    stages = {"progress", "cleanup", *(name for name, _ in PIPELINE)}
    failures = [diagnostics.read_failure(job, stages) for job in sorted(cfg.failed.iterdir())
                if job.is_dir() and not job.is_symlink()] if cfg.failed.exists() else []
    if report:
        print(json.dumps({"counts": counts, "failures": failures}))
        return 0

    print(f"recording:   {'YES' if recording_active(cfg) else 'no'}")
    print(f"worker:      {'running' if _lock_held(cfg) else 'idle'}")
    if (cfg.state_dir / "archive-check-pending").exists():
        print("archive check pending. Local recordings remain in done/.")
    for key, depth in counts.items():
        warning = "  <-- needs attention" if key == "failed" and depth else ""
        print(f"{key + ':':13}{depth}{warning}")

    if storage:
        print(f"jobs:        {cfg.jobs_root}")
        print(f"archive:     {cfg.archive}")
        print(f"state:       {cfg.state_dir}")
        print(f"vault:       {cfg.vault}")
        print(f"notes:       {cfg.transcript_directory()}")
        print("Sync services and assistants with vault access can read the notes.")
        try:
            size = sum(p.stat().st_size for p in cfg.failed.rglob("*")
                       if not p.is_symlink() and p.is_file())
            print(f"failed size: {size / 1_048_576:.2f} MiB")
        except OSError:
            print("failed size: unavailable")

    last = _last_done(cfg)
    if last:
        print(f"last done:   {diagnostics.display_id(last)}")
    for failure in failures:
        message = diagnostics.describe(failure["code"], failure.get("segment"))
        print(f"  failed {failure['job_id']}: [{failure['stage']}] {message}")
    return 0


def _lock_held(cfg) -> bool:
    import fcntl
    if not cfg.worker_lock.exists():
        return False
    with open(cfg.worker_lock, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def _last_done(cfg) -> str | None:
    if not cfg.done.exists():
        return None
    entries = sorted(p.name for p in cfg.done.iterdir() if p.is_dir())
    return entries[-1] if entries else None


def cmd_process(cfg, args) -> int:
    from datetime import datetime

    from .enqueue import enqueue
    from .recording import JobDeferred
    from .language import LanguageDetectionError

    started_at = None
    if args.started_at:
        started_at = datetime.fromisoformat(args.started_at.replace("Z", "+00:00"))
        if started_at.tzinfo is None:
            # A human typing a bare time means local time, not UTC.
            started_at = started_at.astimezone()
    try:
        job_id = enqueue(
            cfg,
            single=args.audio,
            mic=args.mic,
            sys_track=args.sys_track,
            language=args.language,
            started_at=started_at,
            num_speakers=args.speakers,
        )
    except (ValueError, FileNotFoundError, ToolError) as e:
        print(f"scribe process: {e}", file=sys.stderr)
        return 1
    except JobDeferred:
        print("scribe process: retry language detection after recording stops", file=sys.stderr)
        return 1
    except LanguageDetectionError as e:
        print(f"scribe process: {e}", file=sys.stderr)
        return 1
    return _queued(cfg, job_id, args.run)


def _queued(cfg, job_id: str, run: bool) -> int:
    print(f"enqueued {job_id}")

    if not run:
        return 0

    from .worker import drain
    drain(cfg)
    # A worker can process other jobs, or another worker may already own this one.
    if (cfg.inbox / job_id).is_dir() or (cfg.processing / job_id).is_dir():
        print(f"deferred {job_id}")
        return 3
    if (cfg.done / job_id).is_dir():
        print(f"completed {job_id}")
        return 0
    if (cfg.failed / job_id).is_dir() or any(cfg.failed.glob(f"{job_id}-attempt*")):
        print(f"failed {job_id}", file=sys.stderr)
    else:
        print(f"cannot confirm completion of {job_id}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
