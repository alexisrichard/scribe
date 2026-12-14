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
    started = datetime.strptime(job_id[:-7], "%Y-%m-%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    (job_dir / "meta.json").write_text(json.dumps({
        "schema_version": 1, "job_id": job_id, "started_at": started.isoformat(),
    }))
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

def test_expiry_requires_a_known_utc_date_and_matching_identity(cfg, caplog):
    bad = ["01-reunion", "2026-02-31T120000Z-abcdef", "2026-01-05T100000Z-no"]
    for name in bad:
        directory = cfg.archive / "2026" / name
        directory.mkdir(parents=True)
        (directory / "mix.opus").write_bytes(b"synthetic")
        (directory / "meta.json").write_text("{}")
    directory = seed_archive(cfg, OLD)
    for data in ("{", "[]", "{}", json.dumps({"job_id": OLD, "schema_version": 1,
                                             "started_at": "2026-01-06T10:00:00Z"})):
        (directory / "meta.json").write_text(data)
        assert not expired_audio(cfg)
    assert "retention skipped" in caplog.text
    assert run_retention(cfg, apply=True) == 0
    assert len(list(cfg.archive.rglob("mix.opus"))) == 4


def test_cutoff_is_strict_and_uses_utc(cfg, monkeypatch):
    from scribe_pipeline import retention
    directory = seed_archive(cfg, OLD)
    exact = datetime(2026, 1, 5, 10, tzinfo=timezone.utc) + timedelta(days=cfg.retention_audio_days)
    monkeypatch.setattr(retention, "utc_now", lambda: exact)
    assert not expired_audio(cfg)
    monkeypatch.setattr(retention, "utc_now", lambda: exact + timedelta(seconds=1))
    assert len(expired_audio(cfg)) == 1
    other_year = cfg.archive / "2025"
    other_year.mkdir()
    directory.rename(other_year / OLD)
    assert not expired_audio(cfg)


def test_apply_rechecks_metadata(cfg, monkeypatch):
    from scribe_pipeline import retention
    directory = seed_archive(cfg, OLD)
    selection = expired_audio(cfg)
    assert selection
    (directory / "meta.json").unlink()
    monkeypatch.setattr(retention, "expired_audio", lambda _: selection)
    assert run_retention(cfg, apply=True) == 0
    assert (directory / "mix.opus").exists()


def test_previous_mac_startup_delay_uses_later_cutoff(cfg, monkeypatch):
    from scribe_pipeline import retention
    directory = seed_archive(cfg, "2025-12-31T235959Z-legacy")
    path = directory / "meta.json"
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    path.write_text(json.dumps({**json.loads(path.read_text()), "source": "mac",
                                "time_source": "exact", "started_at": start.isoformat()}))
    exact = start + timedelta(days=cfg.retention_audio_days)
    monkeypatch.setattr(retention, "utc_now", lambda: exact)
    assert run_retention(cfg, apply=True) == 0
    assert (directory / "mix.opus").is_file()
    monkeypatch.setattr(retention, "utc_now", lambda: exact + timedelta(seconds=1))
    assert run_retention(cfg) == 0
    assert run_retention(cfg, apply=True) == 1
    assert not (directory / "mix.opus").exists()
    assert path.is_file() and (directory / "transcript.json").is_file()


def test_startup_delay_exception_is_limited_to_live_mac_jobs(cfg):
    directory = seed_archive(cfg, OLD)
    path = directory / "meta.json"
    meta = json.loads(path.read_text())
    stamp = datetime.fromisoformat(meta["started_at"])
    for source, time_source, delay in [
        ("mac", "exact", -1), ("mac", "exact", 2), ("mac", "exact", 1.5),
        ("mac", "derived-from-mtime", 1), ("mac", None, 1),
        ("windows", "exact", 1), (None, "exact", 1),
    ]:
        data = {**meta, "source": source, "started_at": (stamp + timedelta(seconds=delay)).isoformat()}
        if time_source:
            data["time_source"] = time_source
        path.write_text(json.dumps(data))
        assert run_retention(cfg, apply=True) == 0
        assert (directory / "mix.opus").exists()
