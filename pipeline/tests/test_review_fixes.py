"""Regression tests for the adversarial-review findings.

The blocker (finding 1) gets real-ffmpeg coverage: unequal track lengths must
never truncate the archived mix.
"""

import json
import shutil
import subprocess
import wave
from datetime import datetime, timezone
from pathlib import Path

import pytest
from tests.conftest import make_job

from scribe_pipeline.jobs import new_job_id, to_failed
from scribe_pipeline.stages import (
    ArchiveVerifyError,
    StageError,
    _encode_mix,
    _split_sentences,
    _verify_mix_duration,
    publish,
    validate,
)
from scribe_pipeline.util import ffprobe_duration_s

HAVE_FFMPEG = shutil.which("ffmpeg") is not None


def write_silence_wav(path: Path, seconds: float, rate: int = 48_000) -> None:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(b"\x00" * (int(seconds * rate) * 2))


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
class TestUnequalTracks:
    def test_mix_covers_longest_track(self, cfg):
        """Finding 1 (BLOCKER): ffmpeg join ends at the SHORTEST input; the
        encode must pad so the archive covers the whole meeting."""
        job = make_job(cfg)
        write_silence_wav(job.path / "mic.wav", 2.0)
        write_silence_wav(job.path / "sys.wav", 5.0)
        job.work.mkdir(exist_ok=True)

        mix = job.work / "mix.opus"
        _encode_mix(cfg, job, job.meta(), mix, duration_s=5.0)

        duration = ffprobe_duration_s(cfg.tool_ffprobe, mix)
        assert duration >= 4.8, f"mix truncated to {duration}s"

    def test_single_track_job_mixes_to_mono(self, cfg):
        """An "In person meeting" produces one `single`-role track. `_encode_mix`
        branches on role NAMES (`"mic" in tracks and "sys" in tracks`), so this
        falls to the else path — which must still produce a playable mix.opus of
        the right length, because render.py and retention.py both hardcode that
        filename."""
        job = make_job(cfg, meta_overrides={
            "tracks": [{"file": "audio.wav", "role": "single"}]})
        write_silence_wav(job.path / "audio.wav", 4.0)
        job.work.mkdir(exist_ok=True)

        mix = job.work / "mix.opus"
        _encode_mix(cfg, job, job.meta(), mix, duration_s=4.0)

        assert mix.exists(), "single-track job produced no mix.opus"
        duration = ffprobe_duration_s(cfg.tool_ffprobe, mix)
        assert duration >= 3.8, f"mono mix truncated to {duration}s"
        # Assert what the test's name claims. Without this, dropping `-ac 1`
        # from the else branch would not fail anything.
        channels = subprocess.run(
            [cfg.tool_ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=channels", "-of", "csv=p=0", str(mix)],
            capture_output=True, text=True, check=True).stdout.strip()
        assert channels == "1", f"single-track mix should be mono, got {channels} channels"

    def test_duration_verification_fails_closed(self, cfg, tmp_path):
        job = make_job(cfg)
        write_silence_wav(job.path / "mic.wav", 2.0)
        write_silence_wav(job.path / "sys.wav", 2.0)
        job.work.mkdir(exist_ok=True)
        short_mix = job.work / "mix.opus"
        _encode_mix(cfg, job, job.meta(), short_mix, duration_s=2.0)
        dest = tmp_path / "mix.opus"
        shutil.copyfile(short_mix, dest)

        with pytest.raises(ArchiveVerifyError, match="truncated"):
            _verify_mix_duration(cfg, dest, source_duration=60.0)
        assert not dest.exists(), "failed mix must not remain in the archive"


class TestPublishIdempotency:
    def _prepare(self, cfg, job):
        job.work.mkdir(exist_ok=True)
        (job.work / "note.md").write_text(
            f"---\njob_id: {job.id}\n---\n\n# t\n", encoding="utf-8")
        job.mark_stage("render", note_name="2026-08-14-t.md")

    def test_rerun_adopts_existing_note(self, cfg):
        """Finding 3: crash between note write and progress write must not
        produce a duplicate on resume."""
        job = make_job(cfg)
        self._prepare(cfg, job)
        first = publish(cfg, job)
        second = publish(cfg, job)  # simulated resume
        assert first == second
        year_dir = cfg.vault / cfg.vault_transcripts_subdir / job.id[:4]
        assert len(list(year_dir.iterdir())) == 1

    def test_different_job_same_name_still_suffixname(self, cfg):
        job_a = make_job(cfg, job_id="2026-08-14T090000Z-aaaaaa")
        job_b = make_job(cfg, job_id="2026-08-14T100000Z-bbbbbb")
        for job in (job_a, job_b):
            self._prepare(cfg, job)
        publish(cfg, job_a)
        result = publish(cfg, job_b)
        assert result["vault_path"].endswith("-2.md")


class TestYearConsistency:
    def test_new_year_eve_paths_agree(self, cfg):
        """Finding 2: local midnight vs UTC year must not diverge between the
        note's audio link, the vault folder, and the archive folder."""
        from scribe_pipeline.render import render_note

        job = make_job(
            cfg,
            job_id="2026-12-31T233000Z-nyeeve",
            meta_overrides={
                "job_id": "2026-12-31T233000Z-nyeeve",
                "started_at": "2026-12-31T23:30:00Z",
                "ended_at": "2026-12-31T23:59:00Z",
            },
        )
        _, text = render_note(cfg, job, job.meta(), [], None)
        assert "audio: archive/2026/" in text  # job-id year, not local year

        self_prepare = job.work
        self_prepare.mkdir(exist_ok=True)
        (job.work / "note.md").write_text("x", encoding="utf-8")
        job.mark_stage("render", note_name="2027-01-01-0030-untitled.md")
        result = publish(cfg, job)
        assert result["vault_path"].startswith("_scribe/transcripts/2026/")


class TestSmallFixes:
    def test_job_id_normalizes_to_utc(self):
        paris = datetime(2026, 7, 27, 10, 0, 0,
                         tzinfo=__import__("zoneinfo").ZoneInfo("Europe/Paris"))
        assert new_job_id(paris).startswith("2026-07-27T080000Z-")

    def test_validate_rejects_path_traversal(self, cfg):
        job = make_job(cfg)
        meta = job.meta()
        meta["tracks"][0]["file"] = "../../../etc/passwd"
        (job.path / "meta.json").write_text(json.dumps(meta))
        with pytest.raises(StageError, match="bare filename"):
            validate(cfg, job)

    def test_to_failed_collision_gets_suffix(self, cfg, monkeypatch):
        import scribe_pipeline.jobs as jobs_mod
        monkeypatch.setattr(jobs_mod, "notify", lambda *a: None)
        job_id = "2026-08-14T093012Z-a1b2c3"
        first = make_job(cfg, job_id=job_id)
        to_failed(cfg, first, "probe", "x")
        second = make_job(cfg, job_id=job_id)
        to_failed(cfg, second, "probe", "y")  # must not raise
        assert (cfg.failed / job_id).exists()
        assert (cfg.failed / f"{job_id}-attempt2").exists()

    def test_abbreviations_do_not_split(self):
        words = [
            {"text": "Voyons", "start": 0.0, "end": 0.3},
            {"text": "M.", "start": 0.3, "end": 0.5},
            {"text": "Dupont", "start": 0.5, "end": 0.9},
            {"text": "demain.", "start": 0.9, "end": 1.3},
        ]
        result = _split_sentences(
            {"start": 0.0, "end": 1.3, "text": "Voyons M. Dupont demain.", "words": words})
        assert len(result) == 1


@pytest.mark.skipif(not HAVE_FFMPEG, reason="requires ffmpeg")
@pytest.mark.parametrize("cache", ["truncated", "unreadable"])
def test_archive_rebuilds_an_invalid_mix_once(cfg, monkeypatch, cache):
    from scribe_pipeline import stages
    job = make_job(cfg)
    job.work.mkdir()
    for name in ("mic.wav", "sys.wav"):
        write_silence_wav(job.path / name, 6.0)
    (job.work / "transcript.json").write_text("{}")
    mix = job.work / "mix.opus"
    if cache == "truncated":
        _encode_mix(cfg, job, job.meta(), mix, duration_s=1.0)
    else:
        mix.write_bytes(b"unfinished")
    stages.archive(cfg, job)
    destination = cfg.archive / job.id[:4] / job.id / "mix.opus"
    assert ffprobe_duration_s(cfg.tool_ffprobe, destination) >= 5.9
    assert mix.read_bytes() == destination.read_bytes()
    monkeypatch.setattr(stages, "_encode_mix", lambda *args: pytest.fail("valid mix re-encoded"))
    stages.archive(cfg, job)
    assert all((job.path / name).exists() for name in ("mic.wav", "sys.wav"))


@pytest.mark.skipif(not HAVE_FFMPEG, reason="requires ffmpeg")
def test_invalid_reencode_preserves_previous_archive_and_sources(cfg, monkeypatch):
    from scribe_pipeline import stages
    job = make_job(cfg)
    job.work.mkdir()
    for name in ("mic.wav", "sys.wav"):
        write_silence_wav(job.path / name, 6.0)
    dest = cfg.archive / job.id[:4] / job.id / "mix.opus"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"previous")
    monkeypatch.setattr(stages, "run_audio", lambda cmd, **kw: Path(cmd[-1]).write_bytes(b"invalid"))
    with pytest.raises(stages.ToolError):
        stages.archive(cfg, job)
    assert dest.read_bytes() == b"previous"
    assert not (job.work / ".mix.opus.tmp").exists()
    assert all((job.path / name).exists() for name in ("mic.wav", "sys.wav"))
