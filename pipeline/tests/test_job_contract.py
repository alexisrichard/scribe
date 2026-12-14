"""Both producers use the v1 envelope. The job that was enqueued owns the CLI result."""

import json
import shutil
from types import SimpleNamespace
import wave

import pytest
from tests.conftest import make_job

from scribe_pipeline import cli, enqueue, jobs, stages, worker


@pytest.mark.parametrize("source,extra", [
    ("mac", {"bundle_id": "org.example.meeting"}),
    ("windows", {"process_name": "example.exe"}),
    ("usb", {"device_id": "demo", "source_filename": "meeting.wav"}),
    ("manual", {}),
])
def test_v1_producers(cfg, source, extra):
    job = make_job(cfg)
    meta = job.meta()
    for name in ("process_name", "bundle_id", "trigger_app"):
        meta.pop(name, None)
    meta.update(source=source, **extra)
    if source in ("usb", "manual"):
        meta["tracks"] = [{"role": "single", "file": "mic.wav"}]
    job.meta_path.write_text(json.dumps(meta))
    assert stages.validate(cfg, job)["tracks"] == [t["role"] for t in meta["tracks"]]


@pytest.mark.parametrize("roles", [["mic"], ["sys"], ["single", "mic"], ["sys", "single"]])
def test_invalid_roles_cannot_pass_even_after_a_resume(cfg, monkeypatch, roles):
    tracks = [{"file": name, "role": role} for role, name in zip(roles, ("mic.wav", "sys.wav"))]
    job = make_job(cfg, meta_overrides={"tracks": tracks})
    with pytest.raises(stages.StageError, match="track roles"):
        stages.validate(cfg, job)
    job.mark_stage("validate", tracks=roles)
    monkeypatch.setattr(worker, "PIPELINE", [("validate", stages.validate)])
    with pytest.raises(stages.StageError, match="track roles"):
        worker.process_job(cfg, job)
    assert (job.path / "mic.wav").exists()


@pytest.mark.parametrize("result,code", [("failed", 1), ("completed", 0), ("deferred", 3), ("enqueued", 0)])
def test_process_result_belongs_to_the_requested_job(cfg, monkeypatch, capsys, result, code):
    previous = make_job(cfg, in_dir="inbox")
    job = make_job(cfg, "2026-08-14T093013Z-newjob", in_dir="inbox")
    monkeypatch.setattr(enqueue, "enqueue", lambda *a, **kw: job.id)
    monkeypatch.setattr(jobs, "notify", lambda *_: None)

    def stage(config, current):
        if current.id == job.id:
            if result == "failed":
                raise stages.StageError("synthetic")
            if result == "deferred":
                raise worker.JobDeferred("recording")
        elif result == "completed":
            raise stages.StageError("unrelated failure")

    monkeypatch.setattr(worker, "PIPELINE", [("probe", stage)])
    args = SimpleNamespace(audio=None, mic=None, sys_track=None, started_at=None,
                           language="fr", speakers=None, run=result != "enqueued")
    assert cli.cmd_process(cfg, args) == code
    output = capsys.readouterr()
    assert f"{result} {job.id}" in output.out + output.err
    if result == "enqueued":
        assert previous.path.exists() and job.path.exists()
    elif result in ("failed", "deferred"):
        assert (cfg.done / previous.id).exists()


def test_bad_progress_does_not_block_the_next_job(cfg, monkeypatch):
    first = make_job(cfg, in_dir="inbox")
    first.progress_path.write_text('{"stages":null}')
    second = make_job(cfg, "2026-08-14T093013Z-newjob", in_dir="inbox")
    monkeypatch.setattr(jobs, "notify", lambda *_: None)
    monkeypatch.setattr(worker, "PIPELINE", [("validate", stages.validate)])
    assert worker.drain(cfg) == 1
    assert (cfg.failed / first.id / "mic.wav").exists()
    assert (cfg.done / second.id / "meta.json").exists()
    assert worker.drain(cfg) == 0

@pytest.mark.skipif(not shutil.which("ffprobe"), reason="requires ffprobe")
def test_short_input_reports_failure_for_the_real_enqueued_job(cfg, tmp_path, monkeypatch, capsys):
    audio = tmp_path / "short.wav"
    with wave.open(str(audio), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16_000)
        stream.writeframes(bytes(32_000))
    monkeypatch.setattr(jobs, "notify", lambda *_: None)
    args = SimpleNamespace(audio=audio, mic=None, sys_track=None, started_at=None,
                           language="fr", speakers=None, run=True)
    assert cli.cmd_process(cfg, args) == 1
    failed, = cfg.failed.iterdir()
    assert f"failed {failed.name}" in capsys.readouterr().err
    assert (failed / "audio.wav").read_bytes() == audio.read_bytes()
    assert json.loads((failed / "failure.json").read_text())["stage"] == "probe"
