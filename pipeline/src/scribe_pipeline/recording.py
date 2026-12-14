"""Give live capture priority over background audio work."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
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
        raise JobDeferred("recording started during audio work")


@contextmanager
def _tool(cmd: list[str], cfg: Config, *, pipe: bool):
    require_idle(cfg)
    try:
        child = subprocess.Popen(cmd, stdout=subprocess.PIPE if pipe else subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
    except OSError:
        raise ToolError("cannot run the configured audio tool") from None
    with child:
        try:
            yield child
        finally:
            # Stop the writer before closing a pipe with a pending read.
            if child.poll() is None:
                child.kill()
    require_idle(cfg)
    if child.returncode:
        raise ToolError(f"audio tool exited with code {child.returncode}")


def _timeout(cfg: Config, deadline: float) -> float:
    require_idle(cfg)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ToolError("audio tool timed out", code="timeout")
    return min(0.25, remaining)


def _wait(child: subprocess.Popen, cfg: Config, deadline: float) -> None:
    while child.poll() is None:
        try:
            child.wait(timeout=_timeout(cfg, deadline))
        except subprocess.TimeoutExpired:
            continue


def run(cmd: list[str], *, cfg: Config, timeout_s: float) -> None:
    """Run a tool that writes its result to a file."""
    with _tool(cmd, cfg, pipe=False) as child:
        _wait(child, cfg, time.monotonic() + timeout_s)


def audio_blocks(cmd: list[str], *, cfg: Config, block_bytes: int, timeout_s: float) -> Iterator[bytes]:
    """Read one bounded PCM block at a time, including a final short block.

    A blocking pipe read runs on its own thread so that even a stalled decoder
    can yield to capture on Windows and macOS. Exclude consumer time from the
    decoder timeout, since speaker inference runs between reads.
    """
    if block_bytes <= 0:
        raise ValueError("Expected a positive block size.")
    with ThreadPoolExecutor(max_workers=1) as reader, _tool(cmd, cfg, pipe=True) as child:
        deadline = time.monotonic() + timeout_s
        while True:
            pending = reader.submit(child.stdout.read, block_bytes)
            while True:
                try:
                    block = pending.result(timeout=_timeout(cfg, deadline))
                    break
                except TimeoutError:
                    continue
            if not block:
                break
            require_idle(cfg)
            paused = time.monotonic()
            yield block
            deadline += time.monotonic() - paused
        _wait(child, cfg, deadline)
