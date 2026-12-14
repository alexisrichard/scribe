"""Persist only known diagnostic codes, numbers and short explanations."""

import json
from pathlib import Path
import re

from .util import ToolError

MESSAGES = {
    "invalid_job": "Check the job metadata and the audio tracks.",
    "duration": "Check the recording length and the minimum duration.",
    "quality": "The transcript failed the repetition check. Review the audio.",
    "archive": "Archive verification failed. Keep the original audio.",
    "model": "Check the configured model and VAD files.",
    "tool": "Check the tool installation and the input format.",
    "timeout": "The audio tool exceeded its time limit.",
    "segment": "The speech engine returned an invalid segment.",
    "storage": "Check available space and folder permissions.",
    "failed": "The stage did not finish. Check the job locally.",
}


def describe(code: str, segment: int | None = None) -> str:
    # Old failure reports contain free text. Never print it in status.
    message = MESSAGES.get(code, MESSAGES["failed"]) if isinstance(code, str) else MESSAGES["failed"]
    if code == "segment" and type(segment) is int:
        message += f" Segment index {segment}."
    return message


def report(stage: str, error: Exception) -> dict:
    if isinstance(error, ToolError):
        code = error.code if error.code in MESSAGES else "tool"
    elif isinstance(error, OSError):
        code = "storage"
    else:
        code = {"validate": "invalid_job", "probe": "duration", "check": "quality",
                "archive": "archive"}.get(stage, "failed")
    result = {"code": code, "error": describe(code)}
    if code == "segment" and isinstance(error, ToolError) and type(error.segment) is int:
        result.update(segment=error.segment, error=describe(code, error.segment))
    return result


def display_id(name: str) -> str:
    """An old job folder may have been renamed by hand."""
    return name if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z-[a-z0-9]{6}(-attempt[0-9]+)?", name) else "unknown"


def read_failure(directory: Path, stages: set[str]) -> dict:
    """Select fields for display and export. Never pass through a legacy error or trace."""
    try:
        failure = json.loads((directory / "failure.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        failure = {}
    if not isinstance(failure, dict):
        failure = {}
    stage = failure.get("stage")
    code = failure.get("code")
    result = {
        "job_id": display_id(directory.name),
        "stage": stage if isinstance(stage, str) and stage in stages else "unknown",
        "code": code if isinstance(code, str) and code in MESSAGES else "failed",
    }
    segment = failure.get("segment")
    if result["code"] == "segment" and type(segment) is int and segment >= 0:
        result["segment"] = segment
    return result
