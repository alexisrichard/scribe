"""Manual enqueue: build a valid job folder from audio files.

Used by `scribe process`. Assembles in .tmp/ (same filesystem), writes meta.json
last, then rename()s into inbox/ atomically — the same contract every capture
source follows.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .jobs import SCHEMA_VERSION, new_job_id
from .util import atomic_write_json, ffprobe_duration_s, iso_utc, sha256_file


def enqueue(
    cfg: Config,
    single: Path | None = None,
    mic: Path | None = None,
    sys_track: Path | None = None,
    language: str | None = None,
    started_at: datetime | None = None,
    num_speakers: int | None = None,
) -> str:
    """Returns the new job id. Either `single`, or both `mic` and `sys_track`."""
    if single and (mic or sys_track):
        raise ValueError("give either one audio file or --mic/--sys, not both")
    if (mic is None) != (sys_track is None):
        raise ValueError("--mic and --sys must be given together")
    if not single and not mic:
        raise ValueError("no audio given")
    if num_speakers is not None and num_speakers < 1:
        raise ValueError(f"--speakers must be >= 1, got {num_speakers}")

    sources = (
        [(single, "audio.wav", "single")] if single
        else [(mic, "mic.wav", "mic"), (sys_track, "sys.wav", "sys")]
    )
    for path, _, _ in sources:
        if not path.exists():
            raise FileNotFoundError(path)

    language_source = "user"
    if language is None:
        # Detection probes the first track only. For dual-track that is the mic
        # (the user's own voice) — pass --language explicitly if you sat silent.
        # Measured detection with a confidence floor (D-20). Raises rather than
        # guessing; transcription downstream still runs fully pinned (D-10).
        from .language import detect_language
        language, _scores = detect_language(cfg, sources[0][0])
        language_source = "detected"
    if language not in cfg.locales:
        raise ValueError(f"language '{language}' has no locale mapping in config")

    longest = max(ffprobe_duration_s(cfg.tool_ffprobe, p) for p, _, _ in sources)

    if started_at is None:
        # Best guess for a hand-dropped file: it was recorded ending at its
        # mtime. Phone exports carry export-time, not recording-time — declare
        # the provenance so treatment knows the date is suspect.
        mtime = min(p.stat().st_mtime for p, _, _ in sources)
        started_at = datetime.fromtimestamp(mtime, tz=timezone.utc) - timedelta(seconds=longest)
        time_source = "derived-from-mtime"
    else:
        time_source = "user"
    ended_at = started_at + timedelta(seconds=longest)

    job_id = new_job_id(started_at)
    for directory in cfg.job_dirs():
        directory.mkdir(parents=True, exist_ok=True)
    staging = cfg.tmp / job_id
    staging.mkdir()
    marker = staging / ".scribe-import-copy"
    marker.touch()

    tracks = []
    for path, name, role in sources:
        target = staging / name
        shutil.copyfile(path, target)
        tracks.append({"file": name, "role": role, "sha256": sha256_file(target)})

    # meta.json last: its presence is the completion signal.
    atomic_write_json(staging / "meta.json", {
        "schema_version": SCHEMA_VERSION,
        "job_id": job_id,
        "source": "manual",
        "started_at": iso_utc(started_at),
        "ended_at": iso_utc(ended_at),
        "time_source": time_source,
        "tracks": tracks,
        "language": language,
        "language_source": language_source,
        **({"num_speakers": num_speakers} if num_speakers else {}),
    })

    marker.unlink()
    staging.rename(cfg.inbox / job_id)
    return job_id
