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
    """A shelled-out tool failed."""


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
    """Run a tool, raising ToolError with its stderr on failure."""
    log.debug("run: %s", " ".join(cmd))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except FileNotFoundError:
        raise ToolError(f"tool not found: {cmd[0]}") from None
    except subprocess.TimeoutExpired:
        raise ToolError(f"tool timed out after {timeout_s}s: {' '.join(cmd)}") from None
    if proc.returncode != 0:
        stderr = proc.stderr.strip()
        raise ToolError(f"{cmd[0]} exited {proc.returncode}: {stderr[-2000:]}")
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
        raise ToolError(f"ffprobe returned no duration for {audio}") from None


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
        log.warning("notification failed: %s — %s", title, message)


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')
