"""Interruptible processing and equivalence with the full-buffer algorithm."""

import sys

import numpy as np
import pytest

from scribe_pipeline import diarize, echo, recording, stages, util, worker
from tests.conftest import make_job
from tests.test_echo import transcripts
from tests.test_recording import start_capture


def test_stream_interrupts_even_when_the_decoder_stops_writing(cfg):
    cfg.state_dir.mkdir(exist_ok=True)
    script = """
import json, sys, time
from datetime import datetime, timezone
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({
    "recording": True, "updated_at": datetime.now(timezone.utc).isoformat()}))
time.sleep(5)
"""
    with pytest.raises(recording.JobDeferred):
        list(recording.audio_blocks([sys.executable, "-c", script, str(cfg.recording_state)],
                                    cfg=cfg, block_bytes=1024, timeout_s=3))


def test_decoder_emits_fixed_blocks_and_reports_errors(cfg):
    def decode(script):
        return list(recording.audio_blocks([sys.executable, "-c", script],
                                           cfg=cfg, block_bytes=4, timeout_s=5))

    assert decode("import sys; sys.stdout.buffer.write(b'123456789')") == [b"1234", b"5678", b"9"]
    with pytest.raises(util.ToolError):
        decode("import sys; sys.stdout.buffer.write(b'1234'); sys.exit(1)")


@pytest.mark.parametrize("size", [0, 3, 320, 320 * 417 + 19])
def test_envelope_matches_full_decode_with_partial_frames(cfg, monkeypatch, size):
    samples = np.random.default_rng(42).integers(-32768, 32768, size=size, dtype="<i2")
    raw = samples.tobytes()

    def blocks(cmd, *, block_bytes, **kw):
        assert block_bytes % (2 * echo.FRAME) == 0
        for offset in range(0, len(raw), block_bytes):
            yield raw[offset:offset + block_bytes]
    monkeypatch.setattr(echo, "audio_blocks", blocks)
    actual = echo._envelope(cfg, "synthetic.wav")
    frames = samples[:size // 320 * 320].astype(np.float32).reshape(-1, 320) / 32768.0
    expected = np.sqrt((frames * frames).mean(axis=1) + 1e-12)
    np.testing.assert_array_equal(actual, expected)


def test_echo_defers_between_tracks_and_then_retries(cfg, monkeypatch):
    job = make_job(cfg, in_dir="inbox")
    transcripts(job, "sample text", "sample text", (0, 2))
    calls = []

    def envelope(config, path):
        calls.append(path.name)
        if len(calls) == 1:
            start_capture(config)
        return np.ones(100, dtype=np.float32)

    monkeypatch.setattr(echo, "_envelope", envelope)
    monkeypatch.setattr(worker, "PIPELINE", [("echo", stages.suppress_echo)])
    assert worker.drain(cfg) == 0
    assert calls == ["mic.wav"]
    assert job.path.is_dir() and not job.stage_done("echo")
    assert not (job.work / "echo.json").exists()
    cfg.recording_state.unlink()
    assert worker.drain(cfg) == 1
    assert calls == ["mic.wav", "mic.wav", "sys.wav"]


def test_diarization_deferral_is_not_an_optional_failure(cfg, monkeypatch):
    job = make_job(cfg, meta_overrides={"tracks": [{"role": "single", "file": "mic.wav"}]})
    job.work.mkdir()
    util.atomic_write_json(job.work / "transcript-single.json", {"segments": []})

    def defer(*args):
        raise recording.JobDeferred("recording")
    monkeypatch.setattr(diarize, "run_diarization", defer)
    with pytest.raises(recording.JobDeferred):
        stages.diarize(cfg, job)
    assert not (job.work / "diarization.json").exists()


def test_interrupted_opus_preserves_previous_mix_and_cleans_partial(cfg, monkeypatch):
    job = make_job(cfg)
    job.work.mkdir()
    out = job.work / "mix.opus"
    out.write_bytes(b"previous")
    partial = job.work / ".mix.opus.tmp"

    def interrupt(cmd, *, cfg, timeout_s):
        partial.write_bytes(b"incomplete")
        raise recording.JobDeferred("recording")

    monkeypatch.setattr(stages, "run_audio", interrupt)
    with pytest.raises(recording.JobDeferred):
        stages._encode_mix(cfg, job, job.meta(), out, 10.0)
    assert out.read_bytes() == b"previous"
    assert not partial.exists()
    assert (job.path / "mic.wav").exists() and (job.path / "sys.wav").exists()


def test_speaker_windows_handle_reordering_overlap_gaps_and_eof():
    audio = np.arange(10 * diarize.SAMPLE_RATE, dtype="<f4")
    blocks = (chunk.tobytes() for chunk in np.array_split(audio, 100))
    spans = [(8, 8.15), (0, 2), (1, 1.1), (12, 14), (9.5, 11), (0, 0), (1, 1.1)]
    windows = dict(diarize._windows(blocks, spans))
    assert set(windows) == {0, 1, 2, 4, 6}
    for i, samples in windows.items():
        start, end = spans[i]
        end = max(end, start + diarize.MIN_WINDOW_S)
        np.testing.assert_array_equal(samples, audio[int(start * 16000):int(end * 16000)])


def test_exact_labels_keep_first_match_and_overlap_fallback():
    turns = [{"start": 2, "end": 4, "speaker": "first"},
             {"start": 2, "end": 4, "speaker": "next"},
             {"start": 0, "end": 9, "speaker": "long"},
             {"start": 10, "end": 10, "speaker": "instant"}]
    segments = [{"start": a, "end": b} for a, b in [(2, 4), (2, 3), (0, 8), (10, 10), (12, 14)]]
    assert diarize.label_segments(segments, turns) == 4
    assert [s.get("label") for s in segments] == ["first", "first", "long", "instant", None]


def test_clustering_yields_to_capture(cfg):
    start_capture(cfg)
    with pytest.raises(recording.JobDeferred):
        diarize.assign_speakers(np.eye(3), 2, cfg=cfg)


def test_archive_defers_on_recording_without_starting_ffmpeg(cfg, monkeypatch):
    job = make_job(cfg)
    job.work.mkdir()
    start_capture(cfg)
    monkeypatch.setattr(recording.subprocess, "Popen", lambda *a, **k: pytest.fail("started ffmpeg"))
    with pytest.raises(recording.JobDeferred):
        stages._encode_mix(cfg, job, job.meta(), job.work / "mix.opus", 10)
    assert not (job.work / "mix.opus").exists()
