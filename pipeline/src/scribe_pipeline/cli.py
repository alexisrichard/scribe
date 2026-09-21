"""The scribe CLI: status, process, worker, retention."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config as config_mod
from .config import ConfigError
from .util import ToolError, parse_iso


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scribe", description="scribe pipeline")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="daemon state, queue depth, last job")

    p_process = sub.add_parser("process", help="manually enqueue audio as a job")
    p_process.add_argument("audio", nargs="?", type=Path, help="single-track audio file")
    p_process.add_argument("--mic", type=Path, help="mic track (with --sys)")
    p_process.add_argument("--sys", dest="sys_track", type=Path, help="system/tap track (with --mic)")
    p_process.add_argument("--language", help="pinned language code; omitted = measured detection with a confidence floor (D-20)")
    p_process.add_argument("--started-at", help="ISO8601 start; default derived from file mtime")
    p_process.add_argument("--speakers", type=int, help="number of distinct voices for diarization — an exact cluster count, never set it above the real number (single-track; default from config)")
    p_process.add_argument("--run", action="store_true", help="run the worker immediately after")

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
        return cmd_status(cfg)
    if args.command == "process":
        return cmd_process(cfg, args)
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


def cmd_status(cfg) -> int:
    from .worker import recording_active

    def count(path: Path) -> int:
        return sum(1 for p in path.iterdir() if p.is_dir()) if path.exists() else 0

    print(f"recording:   {'YES' if recording_active(cfg) else 'no'}")
    lock_held = _lock_held(cfg)
    print(f"worker:      {'running' if lock_held else 'idle'}")
    print(f"inbox:       {count(cfg.inbox)}")
    print(f"processing:  {count(cfg.processing)}")
    print(f"failed:      {count(cfg.failed)}  {'<-- needs attention' if count(cfg.failed) else ''}")
    print(f"done:        {count(cfg.done)}")

    last = _last_done(cfg)
    if last:
        print(f"last done:   {last}")
    for failed_job in sorted(cfg.failed.iterdir()) if cfg.failed.exists() else []:
        failure_path = failed_job / "failure.json"
        if failure_path.exists():
            failure = json.loads(failure_path.read_text())
            print(f"  failed {failed_job.name}: [{failure['stage']}] {failure['error'][:120]}")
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
    except LanguageDetectionError as e:
        print(f"scribe process: {e}", file=sys.stderr)
        return 1
    print(f"enqueued {job_id}")

    if args.run:
        from .worker import drain
        completed = drain(cfg)
        print(f"completed {completed} job(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
