"""Small shared helpers: atomic writes, checksums, subprocess, ffprobe."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("scribe")


class ToolError(Exception):
    """Only the diagnostic code and an optional index can enter a failure report."""

    def __init__(self, message: str, *, code: str = "tool", segment: int | None = None):
        super().__init__(message)
        self.code = code
        self.segment = segment


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write via temp file + fsync + rename on the same filesystem.

    Anything watching `path`'s directory (the worker on inbox/, LiveSync on the
    vault) must never see a partial file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.rename(tmp, path)


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, obj: object) -> None:
    atomic_write_bytes(path, json.dumps(obj, indent=2, ensure_ascii=False).encode("utf-8") + b"\n")


def read_json(path: Path) -> dict:
    with open(path, "rb") as f:
        return json.load(f)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list[str], timeout_s: float | None = None) -> subprocess.CompletedProcess:
    """Run a tool, discarding diagnostic output that can contain speech."""
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=timeout_s)
    except FileNotFoundError:
        raise ToolError("tool not found, check the configured executable") from None
    except OSError:
        raise ToolError("cannot run the configured tool") from None
    except subprocess.TimeoutExpired:
        raise ToolError(f"tool timed out after {timeout_s}s", code="timeout") from None
    if proc.returncode != 0:
        raise ToolError(f"tool exited with code {proc.returncode}")
    return proc


def ffprobe_duration_s(ffprobe: str, audio: Path) -> float:
    proc = run([
        ffprobe, "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(audio),
    ])
    try:
        return float(proc.stdout.strip())
    except ValueError:
        raise ToolError("ffprobe returned no duration") from None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def hms(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{(total % 3600) // 60:02d}:{total % 60:02d}"


def notify(title: str, message: str) -> None:
    """User notification via osascript. Best-effort: never raises."""
    try:
        subprocess.run(
            ["osascript", "-e",
             f'display notification "{_esc(message)}" with title "{_esc(title)}"'],
            capture_output=True, timeout=10,
        )
    except Exception:
        log.warning("notification failed")


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')
