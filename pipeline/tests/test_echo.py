"""Acoustic crosstalk suppression (D-25).

The tests build real audio rather than mocking the envelope, because the whole
point of the audio signal is that it disagrees with the text when the text is
wrong. A test that mocks it away would only re-assert the text rule.
"""

import json
import math
import shutil
import struct
import wave

import pytest
from tests.conftest import make_job

from scribe_pipeline.echo import detect
from scribe_pipeline.stages import merge, suppress_echo

HAVE_FFMPEG = shutil.which("ffmpeg") is not None
RATE = 16_000


def write_wav(path, spans, seconds):
    """A tone burst during each (start, end) span, silence elsewhere."""
    frames = bytearray()
    for i in range(int(seconds * RATE)):
        t = i / RATE
        loud = any(a <= t < b for a, b in spans)
        value = int(0.3 * 32767 * math.sin(2 * math.pi * 220 * t)) if loud else 0
        frames += struct.pack("<h", value)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(bytes(frames))


def transcripts(job, mic_text, sys_text, span):
    job.work.mkdir(exist_ok=True)
    for role, text in (("mic", mic_text), ("sys", sys_text)):
        (job.work / f"transcript-{role}.json").write_text(json.dumps({
            "segments": [{"start": span[0], "end": span[1], "text": text,
                          "words": [{"text": text, "start": span[0],
                                     "end": span[1], "confidence": 0.9}]}]}))


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
class TestDetect:
    LINE = "je vais me presenter aussi de mon cote si tu veux bien"

    def test_echo_is_suppressed(self, cfg):
        """The tap speaks 1-3 s; the mic carries the same words and NOTHING
        while the tap is quiet. That is the room echo."""
        job = make_job(cfg)
        write_wav(job.path / "sys.wav", [(1.0, 3.0)], 6.0)
        write_wav(job.path / "mic.wav", [(1.0, 3.0)], 6.0)
        transcripts(job, self.LINE, self.LINE, (1.0, 3.0))

        result = detect(cfg, job, job.meta())
        assert len(result["suppressed"]) == 1, result
        assert result["vetoed"] == 0

    def test_independent_speech_is_kept_despite_matching_text(self, cfg):
        """The same words, but the mic also carries energy at 4-5 s while the
        tap is silent. Somebody was talking into the microphone, so this is a
        repeat rather than an echo — the case text alone cannot see."""
        job = make_job(cfg)
        write_wav(job.path / "sys.wav", [(1.0, 3.0)], 6.0)
        write_wav(job.path / "mic.wav", [(1.0, 3.0), (4.0, 5.0)], 6.0)
        transcripts(job, self.LINE, self.LINE, (1.0, 5.0))

        result = detect(cfg, job, job.meta())
        assert result["suppressed"] == [], "the audio veto should have kept this line"
        assert result["vetoed"] == 1

    def test_different_words_are_never_touched(self, cfg):
        job = make_job(cfg)
        write_wav(job.path / "sys.wav", [(1.0, 3.0)], 6.0)
        write_wav(job.path / "mic.wav", [(1.0, 3.0)], 6.0)
        transcripts(job, "nous devrons revoir le calendrier de migration",
                    self.LINE, (1.0, 3.0))

        result = detect(cfg, job, job.meta())
        assert result["suppressed"] == []
        assert result["duplicates"] == 0

    def test_short_interjections_are_never_suppressed(self, cfg):
        """"oui" matching "oui" is not evidence of anything."""
        job = make_job(cfg)
        write_wav(job.path / "sys.wav", [(1.0, 3.0)], 6.0)
        write_wav(job.path / "mic.wav", [(1.0, 3.0)], 6.0)
        transcripts(job, "oui", "oui", (1.0, 3.0))

        assert detect(cfg, job, job.meta())["suppressed"] == []

    def test_single_track_job_is_skipped(self, cfg):
        job = make_job(cfg, meta_overrides={
            "tracks": [{"file": "audio.wav", "role": "single"}]})
        assert "skipped" in detect(cfg, job, job.meta())


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
class TestStage:
    def test_failure_never_blocks_the_job(self, cfg, monkeypatch):
        """Same contract as diarize: an enhancer that cannot run leaves the
        transcript alone rather than failing the meeting."""
        job = make_job(cfg)
        job.work.mkdir(exist_ok=True)
        monkeypatch.setattr("scribe_pipeline.echo.detect",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        result = suppress_echo(cfg, job)
        assert result["skipped"].startswith("failed:")

    def test_stale_spans_are_cleared_before_a_rerun(self, cfg, monkeypatch):
        job = make_job(cfg)
        job.work.mkdir(exist_ok=True)
        (job.work / "echo.json").write_text(json.dumps({"suppressed": [[0, 99]]}))
        monkeypatch.setattr("scribe_pipeline.echo.detect",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        suppress_echo(cfg, job)
        assert not (job.work / "echo.json").exists(), \
            "a failed re-run must not leave old spans for merge to apply"

    def test_merge_tags_but_does_not_drop(self, cfg):
        """Nothing is deleted: the sentence survives in merged.json flagged."""
        job = make_job(cfg)
        job.work.mkdir(exist_ok=True)
        for role in ("mic", "sys"):
            (job.work / f"transcript-{role}.json").write_text(json.dumps({
                "segments": [{"start": 1.0, "end": 3.0, "text": "bonjour tout le monde.",
                              "words": [{"text": "bonjour tout le monde.", "start": 1.0,
                                         "end": 3.0, "confidence": 0.9}]}]}))
        (job.work / "echo.json").write_text(json.dumps({"suppressed": [[1.0, 3.0]]}))

        merge(cfg, job)
        segments = json.loads((job.work / "merged.json").read_text())["segments"]
        mic = [s for s in segments if s["role"] == "mic"]
        sys_ = [s for s in segments if s["role"] == "sys"]
        assert len(mic) == 1 and mic[0].get("echo") is True, "mic copy should be flagged"
        assert len(sys_) == 1 and "echo" not in sys_[0], "the clean tap copy must be untouched"


def test_render_omits_flagged_lines_only(cfg):
    from scribe_pipeline.render import render_note

    class FakeJob:
        id = "2026-09-22T075933Z-0ujsip"
        work = None
    segments = [
        {"start": 1.0, "end": 2.0, "text": "clean tap line", "label": "Them"},
        {"start": 1.1, "end": 2.1, "text": "clean tap line", "label": "Me", "echo": True},
        {"start": 3.0, "end": 4.0, "text": "my own words", "label": "Me"},
    ]
    meta = {"source": "mac", "language": "fr", "started_at": "2026-09-22T07:59:33Z",
            "ended_at": "2026-09-22T08:34:05Z", "time_source": "exact",
            "job_id": FakeJob.id}
    _, text = render_note(cfg, FakeJob, meta, segments, None)
    assert "my own words" in text
    assert text.count("clean tap line") == 1, "the echoed duplicate should not be printed"
