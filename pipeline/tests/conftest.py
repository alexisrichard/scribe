import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scribe_pipeline.config import Config


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    config = Config(
        jobs_root=tmp_path / "jobs",
        archive=tmp_path / "archive",
        vault=tmp_path / "vault",
        glossary=tmp_path / "glossary.txt",
        state_dir=tmp_path / "state",
        tool_transcribe="scribe-transcribe",
        tool_cal="scribe-cal",
        tool_ffmpeg="ffmpeg",
        tool_ffprobe="ffprobe",
        default_language="fr",
        locales={"fr": "fr-FR", "en": "en-US"},
    )
    for directory in config.job_dirs():
        directory.mkdir(parents=True, exist_ok=True)
    return config


def make_job(cfg: Config, job_id: str = "2026-08-14T093012Z-a1b2c3",
             meta_overrides: dict | None = None, in_dir: str = "processing"):
    """A minimal valid dual-track job folder with tiny (fake) wav files."""
    from scribe_pipeline.jobs import Job

    started = datetime(2026, 8, 14, 9, 30, 12, tzinfo=timezone.utc)
    job_dir = getattr(cfg, in_dir) / job_id
    job_dir.mkdir(parents=True)
    (job_dir / "mic.wav").write_bytes(b"RIFF fake audio")
    (job_dir / "sys.wav").write_bytes(b"RIFF fake audio")
    meta = {
        "schema_version": 1,
        "job_id": job_id,
        "source": "mac",
        "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ended_at": (started + timedelta(minutes=47)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tracks": [
            {"file": "mic.wav", "role": "mic"},
            {"file": "sys.wav", "role": "sys"},
        ],
        "language": "fr",
        "trigger_app": "zoom.us",
    }
    meta.update(meta_overrides or {})
    (job_dir / "meta.json").write_text(json.dumps(meta))
    return Job(job_dir)
