"""Use synthetic speech only, including in the tool's output and the note name."""

import json
import logging
import os
import time
import sys
from dataclasses import replace

import pytest
from tests.conftest import make_job

from scribe_pipeline import cli, engines, jobs, recording, stages, util, worker
from scribe_pipeline.config import ConfigError

PHRASE = "synthetic blue grapefruit"


@pytest.mark.parametrize("kind", ["segment", "unexpected"])
def test_worker_failure_is_safe(cfg, monkeypatch, caplog, capsys, kind):
    job = make_job(cfg, in_dir="inbox")
    monkeypatch.setattr(jobs, "notify", lambda *args: None)

    def fail(config, current):
        if kind == "unexpected":
            raise RuntimeError(PHRASE)
        engines._from_whisper_json(
            {"transcription": [{"text": PHRASE, "offsets": {}}]},
            engine="mock", locale="fr-FR", audio_duration_s=3, elapsed_s=1,
        )

    monkeypatch.setattr(worker, "PIPELINE", [("transcribe", fail)])
    caplog.set_level(logging.DEBUG)
    assert worker.drain(cfg) == 0
    report = (cfg.failed / job.id / "failure.json").read_text(encoding="utf-8")
    fields = json.loads(report)
    assert fields["stage"] == "transcribe"
    assert fields["code"] == ("segment" if kind == "segment" else "failed")
    if kind == "segment":
        assert fields["segment"] == 0
    assert cli.cmd_status(cfg) == 0
    output = capsys.readouterr().out
    assert "transcribe" in output and fields["error"] in output
    assert PHRASE not in report + output + caplog.text
    assert "Traceback" not in report + caplog.text
    assert job.id in caplog.text and "transcribe" in caplog.text
    cli.cmd_status(cfg, report=True)
    data = capsys.readouterr().out
    assert PHRASE not in data and str(cfg.jobs_root) not in data
    assert json.loads(data)["failures"][0]["code"] == fields["code"]
    assert (cfg.failed / job.id / "mic.wav").is_file()


def test_status_hides_old_failure_details_and_paths_by_default(cfg, capsys):
    job = make_job(cfg, in_dir="failed")
    (job.path / "failure.json").write_text(json.dumps({"stage": "validate", "error": PHRASE}))
    cli.cmd_status(cfg)
    output = capsys.readouterr().out
    assert PHRASE not in output and str(cfg.jobs_root) not in output
    assert "validate" in output
    cli.cmd_status(cfg, storage=True)
    output = capsys.readouterr().out
    assert str(cfg.archive) in output and str(cfg.transcript_directory()) in output
    assert "failed size:" in output and PHRASE not in output


@pytest.mark.parametrize("interruptible", [True, False])
def test_tool_failure_omits_args_and_stderr(cfg, interruptible, caplog):
    cmd = [sys.executable, "-c", "import sys; sys.exit(sys.argv[1])", PHRASE]
    with pytest.raises(util.ToolError) as failure:
        if interruptible:
            recording.run(cmd, cfg=cfg, timeout_s=10)
        else:
            util.run(cmd, timeout_s=10)
    assert PHRASE not in str(failure.value) + caplog.text


def test_publish_preserves_text_but_omits_title_from_logs(cfg, caplog):
    job = make_job(cfg)
    job.work.mkdir(exist_ok=True)
    job.mark_stage("render", note_name=PHRASE + ".md")
    (job.work / "note.md").write_text(PHRASE, encoding="utf-8")
    caplog.set_level(logging.INFO)
    published = stages.publish(cfg, job)
    assert (cfg.vault / published["vault_path"]).read_text(encoding="utf-8") == PHRASE
    assert "note published" in caplog.text and PHRASE not in caplog.text


def test_vault_keeps_audio_and_state_out(cfg):
    for changes in (dict(archive=cfg.vault / "audio"), dict(state_dir=cfg.vault),
                    dict(vault=cfg.failed / "notes"),
                    dict(vault=cfg.jobs_root / "FAILED"), dict(jobs_root=cfg.vault / "jobs"),
                    dict(vault_transcripts_subdir="../outside"),
                    dict(vault_transcripts_subdir=str(cfg.archive))):
        with pytest.raises(ConfigError):
            replace(cfg, **changes)
    assert replace(cfg, vault=cfg.jobs_root / "notes").transcript_directory().is_relative_to(cfg.jobs_root)


def test_publish_rechecks_resolved_directory(cfg):
    base = cfg.transcript_directory()
    base.mkdir(parents=True)
    try:
        (base / "2026").symlink_to(cfg.failed, target_is_directory=True)
    except OSError:
        pytest.skip("Directory links unavailable for this account")
    with pytest.raises(ConfigError):
        cfg.transcript_directory("2026")

def test_log_rotation_and_expiry(tmp_path):
    path = tmp_path / "worker.log"
    backup = tmp_path / "worker.log.1"
    path.write_bytes(b"x" * 1_048_576)

    def write(message):
        handler = worker.WorkerLog(path)
        try:
            handler.emit(logging.makeLogRecord({"msg": message}))
        finally:
            handler.close()

    write("first")
    assert backup.stat().st_size == 1_048_576
    week_ago = time.time() - 8 * 86400
    os.utime(path, (week_ago, week_ago))
    write("second")
    assert backup.read_text().strip() == "first"
    old = time.time() - 15 * 86400
    for log in (path, backup):
        os.utime(log, (old, old))
    write("fresh")
    assert not backup.exists()
    assert path.read_text().strip() == "fresh"


def test_legacy_or_incomplete_failure_has_safe_fallback(cfg, capsys):
    job = make_job(cfg, in_dir="failed")
    report = job.path / "failure.json"
    for content in ("{", "[]", json.dumps({"stage": PHRASE, "code": PHRASE})):
        report.write_text(content)
        assert cli.cmd_status(cfg) == 0
        output = capsys.readouterr().out
        assert PHRASE not in output and "unknown" in output

def test_export_whitelists_fields_in_older_reports(cfg, capsys):
    job = make_job(cfg, job_id=PHRASE, in_dir="failed")
    (job.path / "failure.json").write_text(json.dumps({
        "stage": "transcribe", "error": PHRASE, "trace": PHRASE, "code": "segment", "segment": 2,
    }))
    (job.path / "transcript.json").write_text(PHRASE)
    cli.cmd_status(cfg, report=True)
    output = capsys.readouterr().out
    assert PHRASE not in output and str(cfg.vault) not in output
    assert json.loads(output) == {
        "counts": {"inbox": 0, "processing": 0, "failed": 1, "done": 0},
        "failures": [{"job_id": "unknown", "stage": "transcribe", "code": "segment", "segment": 2}],
    }


def test_publish_accepts_only_a_markdown_filename(cfg):
    job = make_job(cfg)
    job.work.mkdir(exist_ok=True)
    (job.work / "note.md").write_text(PHRASE)
    for invalid in ("note.wav", "../outside.md", str(cfg.archive / "note.md")):
        job.mark_stage("render", note_name=invalid)
        with pytest.raises(stages.StageError):
            stages.publish(cfg, job)
    assert not cfg.vault.exists()
