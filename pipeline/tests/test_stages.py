"""Validate, archive fail-closed behavior, enrich ambiguity, worker state machine."""

import json
from pathlib import Path

import pytest
from tests.conftest import make_job

from scribe_pipeline import jobs as jobs_mod
from scribe_pipeline.stages import (
    ArchiveVerifyError,
    StageError,
    _copy_verified,
    _lookup_calendar,
    validate,
)
from scribe_pipeline.util import parse_iso, sha256_file


class TestValidate:
    def test_valid_job_passes(self, cfg):
        job = make_job(cfg)
        assert validate(cfg, job) == {"tracks": ["mic", "sys"]}

    def test_missing_track_fails(self, cfg):
        job = make_job(cfg)
        (job.path / "sys.wav").unlink()
        with pytest.raises(StageError, match="missing"):
            validate(cfg, job)

    def test_empty_track_fails(self, cfg):
        job = make_job(cfg)
        (job.path / "mic.wav").write_bytes(b"")
        with pytest.raises(StageError, match="empty"):
            validate(cfg, job)

    def test_schema_violation_fails(self, cfg):
        job = make_job(cfg, meta_overrides={"source": "carrier-pigeon"})
        with pytest.raises(StageError, match="schema"):
            validate(cfg, job)

    def test_job_id_mismatch_fails(self, cfg):
        job = make_job(cfg, meta_overrides={"job_id": "2026-01-01T000000Z-zzzzzz"})
        with pytest.raises(StageError, match="does not match folder"):
            validate(cfg, job)

    def test_checksum_mismatch_fails(self, cfg):
        job = make_job(cfg)
        meta = job.meta()
        meta["tracks"][0]["sha256"] = "0" * 64
        (job.path / "meta.json").write_text(json.dumps(meta))
        with pytest.raises(StageError, match="checksum mismatch"):
            validate(cfg, job)

    def test_unmapped_language_fails(self, cfg):
        job = make_job(cfg, meta_overrides={"language": "de"})
        with pytest.raises(StageError, match="locale mapping"):
            validate(cfg, job)


class TestCopyVerified:
    def test_copies_and_returns_checksum(self, tmp_path: Path):
        source = tmp_path / "a.bin"
        source.write_bytes(b"payload" * 1000)
        dest = tmp_path / "out" / "a.bin"
        dest.parent.mkdir()
        digest = _copy_verified(source, dest)
        assert dest.read_bytes() == source.read_bytes()
        assert digest == sha256_file(source)

    def test_fails_closed_on_corruption(self, tmp_path: Path, monkeypatch):
        """Invariant #1: a corrupted destination copy must raise and leave the
        source untouched, with no partial file at the destination."""
        source = tmp_path / "a.bin"
        source.write_bytes(b"payload" * 1000)
        dest = tmp_path / "out" / "a.bin"
        dest.parent.mkdir()

        import scribe_pipeline.stages as stages

        real_sha = stages.sha256_file
        hashes = iter(["good-hash", "TRUNCATED-hash"])
        monkeypatch.setattr(stages, "sha256_file", lambda p: next(hashes))

        with pytest.raises(ArchiveVerifyError, match="source retained"):
            _copy_verified(source, dest)

        assert source.exists()
        assert not dest.exists()
        assert list(dest.parent.iterdir()) == []  # no temp residue
        assert real_sha(source)  # source still readable


class TestEnrichAmbiguity:
    def _fake_cal(self, monkeypatch, events):
        import scribe_pipeline.stages as stages

        class Proc:
            stdout = json.dumps({"authorized": True, "events": events})

        monkeypatch.setattr(stages, "run", lambda *a, **k: Proc())

    def test_single_overlap_is_matched(self, cfg, monkeypatch):
        from datetime import datetime, timezone
        self._fake_cal(monkeypatch, [
            {"event_id": "1", "title": "Weekly", "organiser": "X", "attendees": [],
             "start": "2026-08-14T09:00:00Z", "end": "2026-08-14T10:00:00Z"},
        ])
        result = _lookup_calendar(
            cfg,
            datetime(2026, 8, 14, 9, 30, tzinfo=timezone.utc),
            datetime(2026, 8, 14, 10, 17, tzinfo=timezone.utc),
        )
        assert result["event_id"] == "1"

    def test_near_equal_overlaps_attach_candidates(self, cfg, monkeypatch):
        from datetime import datetime, timezone
        self._fake_cal(monkeypatch, [
            {"event_id": "1", "title": "A", "organiser": None, "attendees": [],
             "start": "2026-08-14T09:00:00Z", "end": "2026-08-14T10:00:00Z"},
            {"event_id": "2", "title": "B", "organiser": None, "attendees": [],
             "start": "2026-08-14T09:05:00Z", "end": "2026-08-14T10:05:00Z"},
        ])
        result = _lookup_calendar(
            cfg,
            datetime(2026, 8, 14, 9, 10, tzinfo=timezone.utc),
            datetime(2026, 8, 14, 9, 55, tzinfo=timezone.utc),
        )
        assert "event_id" not in result
        assert {c["event_id"] for c in result["candidates"]} == {"1", "2"}


    # The scribe-cal shape, with the real timings of job 2026-11-03T142928Z-qpneio.
    # Titles and names are neutral: real ones stay out of git.
    FIRST = {"event_id": "A", "title": "First slot", "organiser": "Me",
             "attendees": ["Me", "Colleague A"],
             "start": "2026-11-03T14:00:00Z", "end": "2026-11-03T14:30:00Z",
             "calendar": "Work"}
    NEXT = {"event_id": "B", "title": "Next slot", "organiser": "Colleague B",
            "attendees": ["Colleague B", "Me"],
            "start": "2026-11-03T15:00:00Z", "end": "2026-11-03T15:30:00Z",
            "calendar": "Work"}

    def test_recording_across_two_slots_attaches_candidates(self, cfg, monkeypatch):
        # 32 s of the first event and 147 s of the next, in a 33-minute recording.
        self._fake_cal(monkeypatch, [self.FIRST, self.NEXT])
        result = _lookup_calendar(cfg, parse_iso("2026-11-03T14:29:28Z"),
                                  parse_iso("2026-11-03T15:02:27Z"))
        assert "event_id" not in result
        assert [c["title"] for c in result["candidates"]] == ["Next slot", "First slot"]

    def test_recording_of_the_next_slot_still_matches(self, cfg, monkeypatch):
        # Job 2026-11-03T150401Z-w92uco: 26 minutes of the 30-minute event.
        self._fake_cal(monkeypatch, [self.NEXT])
        result = _lookup_calendar(cfg, parse_iso("2026-11-03T15:04:01Z"),
                                  parse_iso("2026-11-03T15:37:19Z"))
        assert result["title"] == "Next slot"

    def test_meeting_far_longer_than_its_event_still_matches(self, cfg, monkeypatch):
        # Job 2026-10-06T065436Z-lxhr22: a 15-minute slot, a 68-minute meeting,
        # coverage 0.36. The transcript confirms this match.
        self._fake_cal(monkeypatch, [
            {"event_id": "1", "title": "Short slot", "organiser": None,
             "attendees": [], "start": "2026-10-06T06:45:00Z", "end": "2026-10-06T07:00:00Z"},
        ])
        result = _lookup_calendar(cfg, parse_iso("2026-10-06T06:54:36Z"),
                                  parse_iso("2026-10-06T08:02:30Z"))
        assert result["event_id"] == "1"

    def test_low_coverage_lists_an_event_that_ended_inside_the_slack(self, cfg, monkeypatch):
        # The recording starts just after the true event ends: it never overlaps.
        self._fake_cal(monkeypatch, [self.FIRST, self.NEXT])
        result = _lookup_calendar(cfg, parse_iso("2026-11-03T14:31:00Z"),
                                  parse_iso("2026-11-03T15:02:27Z"))
        assert {c["title"] for c in result["candidates"]} == {"First slot", "Next slot"}

    def test_event_in_the_slack_alone_is_no_match(self, cfg, monkeypatch):
        self._fake_cal(monkeypatch, [self.FIRST])
        assert _lookup_calendar(cfg, parse_iso("2026-11-03T14:32:00Z"),
                                parse_iso("2026-11-03T15:02:27Z")) is None

    def test_short_recording_inside_a_long_event_matches(self, cfg, monkeypatch):
        # Job 2026-10-21T132933Z-wz11mh shape: the event alone has coverage 0.17.
        self._fake_cal(monkeypatch, [
            {"event_id": "1", "title": "Long slot", "organiser": None, "attendees": [],
             "start": "2026-10-12T09:00:00Z", "end": "2026-10-12T10:00:00Z"},
        ])
        result = _lookup_calendar(cfg, parse_iso("2026-10-12T09:20:00Z"),
                                  parse_iso("2026-10-12T09:30:00Z"))
        assert result["event_id"] == "1"

    @pytest.mark.parametrize("overlap_min, matched", [(5.4, True), (3.6, False)])
    def test_coverage_floor_sits_between_the_measured_cases(
            self, cfg, monkeypatch, overlap_min, matched):
        # 5.4 of 16 minutes is the 0.34 of job 2026-11-02T144920Z-dje1q1 (D-27).
        # 3.6 of 16 minutes is 0.225, below the floor.
        from datetime import timedelta
        start = parse_iso("2026-11-02T14:49:20Z")
        self._fake_cal(monkeypatch, [
            {"event_id": "1", "title": "Tail", "organiser": None, "attendees": [],
             "start": (start + timedelta(minutes=16 - overlap_min)).isoformat(),
             "end": (start + timedelta(minutes=46 - overlap_min)).isoformat()},
        ])
        result = _lookup_calendar(cfg, start, start + timedelta(minutes=16))
        assert ("event_id" in result) is matched

    def test_near_equal_candidates_exclude_an_event_with_no_overlap(self, cfg, monkeypatch):
        self._fake_cal(monkeypatch, [
            {"event_id": "1", "title": "A", "organiser": None, "attendees": [],
             "start": "2026-08-14T09:00:00Z", "end": "2026-08-14T10:00:00Z"},
            {"event_id": "2", "title": "B", "organiser": None, "attendees": [],
             "start": "2026-08-14T09:05:00Z", "end": "2026-08-14T10:05:00Z"},
            {"event_id": "3", "title": "C", "organiser": None, "attendees": [],
             "start": "2026-08-14T08:30:00Z", "end": "2026-08-14T09:08:00Z"},
        ])
        result = _lookup_calendar(cfg, parse_iso("2026-08-14T09:10:00Z"),
                                  parse_iso("2026-08-14T09:55:00Z"))
        assert {c["event_id"] for c in result["candidates"]} == {"1", "2"}


class TestStateMachine:
    def test_incomplete_folder_invisible_to_scan(self, cfg):
        half = cfg.inbox / "2026-08-14T093012Z-half00"
        half.mkdir()
        (half / "mic.wav").write_bytes(b"data")  # no meta.json yet
        assert jobs_mod.scan_inbox(cfg) == []

    def test_scan_orders_chronologically(self, cfg):
        for job_id in ["2026-08-15T090000Z-bbbbbb", "2026-08-14T090000Z-aaaaaa"]:
            make_job(cfg, job_id=job_id, in_dir="inbox")
        assert [p.name for p in jobs_mod.scan_inbox(cfg)] == [
            "2026-08-14T090000Z-aaaaaa", "2026-08-15T090000Z-bbbbbb",
        ]

    def test_recover_stale_preserves_progress(self, cfg):
        job = make_job(cfg)  # in processing/
        job.mark_stage("validate")
        job.mark_stage("probe")

        assert jobs_mod.recover_stale(cfg) == 1
        recovered = jobs_mod.Job(cfg.inbox / job.id)
        assert recovered.stage_done("validate") and recovered.stage_done("probe")
        assert not recovered.stage_done("transcribe")

    def test_failed_job_gets_readable_reason(self, cfg, monkeypatch):
        import scribe_pipeline.jobs as jobs
        notifications = []
        monkeypatch.setattr(jobs, "notify", lambda t, m: notifications.append((t, m)))

        job = make_job(cfg)
        jobs_mod.to_failed(cfg, job, stage="transcribe", error=RuntimeError("boom"))

        failed_dir = cfg.failed / job.id
        failure = json.loads((failed_dir / "failure.json").read_text())
        assert failure["stage"] == "transcribe"
        assert failure["code"] == "failed"
        assert failure["error"] and "boom" not in failure["error"]
        assert notifications and job.id in notifications[0][1]


class TestRecordingGate:
    def _write_state(self, cfg, recording: bool, updated_at: str):
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        cfg.recording_state.write_text(json.dumps(
            {"recording": recording, "updated_at": updated_at}))

    def test_fresh_recording_blocks(self, cfg):
        from scribe_pipeline.util import iso_utc, utc_now
        from scribe_pipeline.worker import recording_active
        self._write_state(cfg, True, iso_utc(utc_now()))
        assert recording_active(cfg) is True

    def test_stale_recording_does_not_wedge(self, cfg):
        from scribe_pipeline.worker import recording_active
        self._write_state(cfg, True, "2026-01-01T00:00:00Z")
        assert recording_active(cfg) is False

    def test_absent_or_false_means_go(self, cfg):
        from scribe_pipeline.util import iso_utc, utc_now
        from scribe_pipeline.worker import recording_active
        assert recording_active(cfg) is False
        self._write_state(cfg, False, iso_utc(utc_now()))
        assert recording_active(cfg) is False


class TestMidJobDeferral:
    def test_recording_mid_job_defers_instead_of_processing(self, cfg, monkeypatch):
        """Invariant #3 at stage granularity (review finding M4)."""
        import scribe_pipeline.worker as worker_mod
        from scribe_pipeline.worker import JobDeferred, process_job

        job = make_job(cfg)
        monkeypatch.setattr(worker_mod, "recording_active", lambda c: True)
        with pytest.raises(JobDeferred):
            process_job(cfg, job)
        # nothing ran, nothing was marked
        assert job.progress()["stages"] == {}
