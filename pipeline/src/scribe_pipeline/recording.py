"""Give live capture priority over transcription and language detection."""

from __future__ import annotations

import logging
import subprocess
import time

from .config import Config
from .util import ToolError, parse_iso, read_json, utc_now

log = logging.getLogger("scribe")


class JobDeferred(Exception):
    """Retry the unfinished stage when recording ends."""


def recording_active(cfg: Config) -> bool:
    """A recent unreadable heartbeat is busy. A crashed recorder expires."""
    path = cfg.recording_state
    try:
        state = read_json(path)
        if state["recording"] is False:
            return False
        if state["recording"] is not True:
            raise ValueError("invalid recording flag")
        age = (utc_now() - parse_iso(state["updated_at"])).total_seconds()
    except FileNotFoundError:
        return False
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            return True
        log.warning("unreadable recording state, using file age (%.1fs)", age)
    return age <= cfg.recording_state_ttl_s


def require_idle(cfg: Config) -> None:
    if recording_active(cfg):
        raise JobDeferred("recording started during transcription")


def run(cmd: list[str], *, cfg: Config, timeout_s: float) -> None:
    """The tools write files. Redirect their streams so a full pipe cannot block a poll."""
    require_idle(cfg)
    try:
        with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
            deadline = time.monotonic() + timeout_s
            try:
                while child.poll() is None:
                    require_idle(cfg)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ToolError(f"tool timed out after {timeout_s}s", code="timeout")
                    try:
                        child.wait(timeout=min(0.25, remaining))
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.kill()
            if child.returncode:
                raise ToolError(f"audio tool exited with code {child.returncode}")
    except OSError:
        raise ToolError("cannot run the configured audio tool") from None
