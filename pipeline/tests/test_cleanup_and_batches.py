"""Audio safety and queue throughput under realistic worker transitions."""

import os
import shutil

import pytest

from .conftest import make_job
from scribe_pipeline import jobs, retention, worker
from scribe_pipeline.util import sha256_file


def archived(cfg):
    job = make_job(cfg, "2024-01-02T093012Z-a1b2c3",
                   {"started_at": "2024-01-02T09:30:12Z"}, in_dir="done")
    dest = cfg.archive / job.id[:4] / job.id
    dest.mkdir(parents=True)
    (dest / "meta.json").write_bytes(job.meta_path.read_bytes())
    (dest / "mix.opus").write_bytes(b"synthetic audio")
    (dest / "transcript.json").write_bytes(b"{}")
    job.mark_stage("archive", dest=str(dest), sha256={p.name: sha256_file(p) for p in dest.iterdir()})
    os.utime(job.path, (0, 0))
    return job, dest


@pytest.mark.parametrize("problem", ["offline", "mix.opus", "meta.json", "transcript.json",
                                    "missing", "bad checkpoint"])
def test_verify_again_before_pruning(cfg, monkeypatch, problem):
    job, dest = archived(cfg)
    messages = []
    monkeypatch.setattr(jobs, "notify", lambda *args: messages.append(args))
    if problem == "offline":
        offline = cfg.archive.with_name("offline")
        cfg.archive.rename(offline)
    else:
        path = (job.progress_path if problem == "bad checkpoint"
                else dest / ("mix.opus" if problem == "missing" else problem))
        saved = path.read_bytes()
        if problem == "missing":
            path.unlink()
        else:
            path.write_bytes(b"[]")
    marker = cfg.state_dir / "archive-check-pending"
    assert jobs.prune_done(cfg) == jobs.prune_done(cfg) == 0
    assert (job.path / "mic.wav").exists()
    assert marker.exists() and len(messages) == 1
    if problem == "offline":
        offline.rename(cfg.archive)
    else:
        path.write_bytes(saved)
    assert jobs.prune_done(cfg) == 1
    assert not job.path.exists() and not marker.exists()


def test_explicit_audio_expiry_does_not_keep_local_audio_forever(cfg):
    job, dest = archived(cfg)
    assert retention.run_retention(cfg) == 0
    assert not (dest / ".audio-expired.json").exists()
    assert retention.run_retention(cfg, apply=True) == 1
    assert jobs.prune_done(cfg) == 1
    assert not job.path.exists()
    assert not (dest / "mix.opus").exists()


def test_scan_once_for_a_batch_then_pick_up_new_work(cfg, monkeypatch):
    for i in reversed(range(100)):
        make_job(cfg, f"2026-08-14T093012Z-{i:06}", in_dir="inbox")
    scanned = []
    scan = jobs.scan_inbox
    processed = []

    def inventory(cfg):
        pending = scan(cfg)
        scanned.append(len(pending))
        return pending

    def process(cfg, job):
        processed.append(job.id)
        if len(processed) == 1:
            make_job(cfg, "2026-08-14T093012Z-zzzzzz", in_dir="inbox")

    monkeypatch.setattr(jobs, "scan_inbox", inventory)
    monkeypatch.setattr(worker, "process_job", process)
    assert worker.drain(cfg) == 101
    assert processed == sorted(processed)
    assert scanned == [100, 1, 0]


def test_batch_rechecks_discard_withdrawal_and_recording(cfg, monkeypatch):
    queue = [make_job(cfg, f"2026-08-14T093012Z-{i:06}", in_dir="inbox") for i in range(5)]
    processed = []

    def process(cfg, job):
        processed.append(job.id)
        if len(processed) == 1:
            (queue[1].path / ".scribe-capture-discarded").touch()
            queue[2].path.rename(cfg.tmp / queue[2].id)

    monkeypatch.setattr(worker, "recording_active", lambda _: len(processed) == 2)
    monkeypatch.setattr(worker, "process_job", process)
    assert worker.drain(cfg) == 2
    assert processed == [queue[0].id, queue[3].id]
    assert queue[1].path.exists() and queue[4].path.exists()

@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="requires FFmpeg")
def test_real_archive_offline_then_reconnected(cfg, monkeypatch):
    from .test_review_fixes import write_silence_wav
    from scribe_pipeline import stages

    monkeypatch.setattr(jobs, "notify", lambda *args: None)
    job = make_job(cfg, in_dir="done")
    job.work.mkdir()
    (job.work / "transcript.json").write_text("{}")
    write_silence_wav(job.path / "mic.wav", 5)
    write_silence_wav(job.path / "sys.wav", 65)
    job.mark_stage("archive", **stages.archive(cfg, job))
    os.utime(job.path, (0, 0))
    offline = cfg.archive.with_name("offline")
    cfg.archive.rename(offline)
    assert jobs.prune_done(cfg) == 0
    assert (job.path / "sys.wav").is_file()
    offline.rename(cfg.archive)
    assert jobs.prune_done(cfg) == 1
