"""Retention: dry-run by default, audio only, text is forever."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scribe_pipeline.retention import expired_audio, run_retention


def seed_archive(cfg, job_id: str, with_audio: bool = True) -> Path:
    job_dir = cfg.archive / job_id[:4] / job_id
    job_dir.mkdir(parents=True)
    if with_audio:
        (job_dir / "mix.opus").write_bytes(b"opus" * 100)
    (job_dir / "transcript.json").write_text(json.dumps({"segments": []}))
    (job_dir / "meta.json").write_text(json.dumps({"job_id": job_id}))
    return job_dir


OLD = "2026-01-05T100000Z-oldold"    # beyond 90 days from any date this test runs
# Relative to now: a fixed date expires and fails this test 90 days later.
RECENT = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H%M%SZ") + "-recent"


class TestRetention:
    def test_only_expired_audio_is_selected(self, cfg):
        seed_archive(cfg, OLD)
        seed_archive(cfg, RECENT)
        selected = [path for path, _ in expired_audio(cfg)]
        assert selected == [f"2026/{OLD}/mix.opus"]

    def test_dry_run_is_default_and_deletes_nothing(self, cfg, capsys):
        old_dir = seed_archive(cfg, OLD)
        run_retention(cfg)  # no apply flag
        assert (old_dir / "mix.opus").exists()
        out = capsys.readouterr().out
        assert "would delete" in out and "dry run" in out

    def test_apply_deletes_audio_keeps_text(self, cfg):
        old_dir = seed_archive(cfg, OLD)
        deleted = run_retention(cfg, apply=True)
        assert deleted == 1
        assert not (old_dir / "mix.opus").exists()
        # text is forever
        assert (old_dir / "transcript.json").exists()
        assert (old_dir / "meta.json").exists()

    def test_missing_audio_already_expired_is_fine(self, cfg):
        seed_archive(cfg, OLD, with_audio=False)
        assert expired_audio(cfg) == []
