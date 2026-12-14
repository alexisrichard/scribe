"""Live capture takes priority over background transcription."""

import os
import sys
import time

import pytest

from scribe_pipeline import recording, stages, util, worker
from tests.conftest import make_job


def start_capture(cfg):
    util.atomic_write_json(cfg.recording_state, {
        "recording": True, "updated_at": util.iso_utc(util.utc_now()),
    })


def test_recording_interrupts_a_running_tool(cfg, tmp_path):
    # The child starts the simulated meeting after the parent launches it.
    cfg.state_dir.mkdir(exist_ok=True)
    done = tmp_path / "completed"
    script = """
import json, sys, time
from datetime import datetime, timezone
from pathlib import Path
state = {"recording": True, "updated_at": datetime.now(timezone.utc).isoformat()}
Path(sys.argv[1]).write_text(json.dumps(state))
time.sleep(3)
Path(sys.argv[2]).touch()
"""
    with pytest.raises(recording.JobDeferred):
        recording.run([sys.executable, "-c", script, str(cfg.recording_state), str(done)],
                      cfg=cfg, timeout_s=10)
    assert not done.exists()


def test_no_tool_starts_during_a_recording(cfg, tmp_path):
    start_capture(cfg)
    with pytest.raises(recording.JobDeferred):
        recording.run(["must-not-start"], cfg=cfg, timeout_s=1)


@pytest.mark.parametrize("data", ["{", "null", '{"recording": true, "updated_at": null}'])
def test_unreadable_heartbeat_expires(cfg, data):
    cfg.state_dir.mkdir(exist_ok=True)
    cfg.recording_state.write_text(data)
    assert worker.recording_active(cfg)
    os.utime(cfg.recording_state, (0, 0))
    assert not worker.recording_active(cfg)


def test_second_track_waits_then_resumes_without_repeating_the_first(cfg, monkeypatch):
    job = make_job(cfg, in_dir="inbox")
    starts = []

    def fake_transcription(conf, audio, **kwargs):
        starts.append((audio.name, worker.recording_active(conf)))
        result = {"segments": [], "elapsed_s": 0.1, "engine": "mock"}
        util.atomic_write_json(kwargs["out"], result)
        if len(starts) == 1:
            start_capture(conf)
        return result

    monkeypatch.setattr(stages.engines, "transcribe_track", fake_transcription)
    monkeypatch.setattr(worker, "PIPELINE", [("transcribe", stages.transcribe)])
    assert worker.drain(cfg) == 0
    assert starts == [("mic.wav", False)]
    assert job.path.is_dir()
    assert not job.stage_done("transcribe")
    cfg.recording_state.unlink()
    assert worker.drain(cfg) == 1
    assert starts == [("mic.wav", False), ("sys.wav", False)]
    assert (cfg.done / job.id).is_dir()


def test_language_probe_defers_without_caching_a_default(cfg, monkeypatch):
    from scribe_pipeline import language

    job = make_job(cfg, meta_overrides={"language_source": "default"})

    def defer(*args):
        raise recording.JobDeferred("meeting started")

    monkeypatch.setattr(language, "detect_language", defer)
    with pytest.raises(recording.JobDeferred):
        stages.transcribe(cfg, job)
    assert not (job.work / "language.json").exists()


def test_sweep_only_removes_abandoned_imports(cfg):
    for name in ("capture", "unknown", "import", "fresh"):
        folder = cfg.tmp / name
        folder.mkdir()
        (folder / "mic.wav").write_bytes(b"RIFF fixture")
        if name == "capture":
            (folder / ".scribe-capture-owner").touch()
        if name in {"import", "fresh"}:
            (folder / ".scribe-import-copy").touch()
        if name != "fresh":
            old = time.time() - 25 * 3600
            os.utime(folder, (old, old))
    worker.drain(cfg)
    assert {p.name for p in cfg.tmp.iterdir()} == {"capture", "unknown", "fresh"}


@pytest.mark.parametrize("after_claim", [True, False])
def test_worker_leaves_marked_jobs_for_the_capture_app(cfg, monkeypatch, after_claim):
    job = make_job(cfg, in_dir="inbox")
    marker = cfg.tmp / f".discard-{job.id}"
    if after_claim:
        claim = worker.jobs.claim

        def mark_during_claim(cfg, path):
            marker.touch()
            return claim(cfg, path)

        monkeypatch.setattr(worker.jobs, "claim", mark_during_claim)
    else:
        marker.touch()
    monkeypatch.setattr(worker, "PIPELINE", [("validate", stages.validate)])
    assert worker.drain(cfg) == 0
    assert (job.path / "mic.wav").exists()
    assert not job.progress_path.exists()
    assert worker.jobs.scan_inbox(cfg) == []
