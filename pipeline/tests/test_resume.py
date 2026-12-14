"""Synthetic jobs only. Cover publication, partial work and explicit retries."""

from dataclasses import replace

import pytest

from scribe_pipeline import cli, stages, worker
from scribe_pipeline.jobs import Job
from scribe_pipeline.recording import JobDeferred
from scribe_pipeline.util import atomic_write_json, read_json
from tests.conftest import make_job


@pytest.mark.parametrize("existing", [
    "Related\njob_id: ID\n",
    "---\njob_id: another\n---\n\njob_id: ID\n",
    "---\njob_id: ID-extra\n---\n",
    "---\nreference:\n  job_id: ID\n---\n",
    "---\njob_id: ID\njob_id: other\n---\n",
    "---\njob_id: ID\n",
])
def test_publish_only_adopts_an_unambiguous_frontmatter_id(cfg, existing):
    job = make_job(cfg)
    job.work.mkdir()
    note = f"---\njob_id: {job.id}\n---\n\nNew transcript"
    (job.work / "note.md").write_text(note, encoding="utf-8")
    job.mark_stage("render", note_name="session.md")
    folder = cfg.transcript_directory(job.id[:4])
    folder.mkdir(parents=True)
    old = folder / "session.md"
    old.write_text(existing.replace("ID", job.id), encoding="utf-8")
    original = old.read_bytes()
    path = cfg.vault / stages.publish(cfg, job)["vault_path"]
    assert path.name == "session-2.md"
    assert path.read_text(encoding="utf-8") == note
    assert old.read_bytes() == original
    annotated = f'\ufeff---\r\njob_id: "{job.id}"\r\n---\r\nUser annotation'
    path.write_bytes(annotated.encode())
    assert cfg.vault / stages.publish(cfg, job)["vault_path"] == path
    assert path.read_bytes() == annotated.encode()
    assert len(list(folder.iterdir())) == 2


def test_disabled_echo_ignores_stale_work_even_after_a_checkpoint(cfg, monkeypatch):
    cfg = replace(cfg, echo_enabled=False)
    job = make_job(cfg)
    job.work.mkdir()
    for role in ("mic", "sys"):
        atomic_write_json(job.work / f"transcript-{role}.json", {
            "segments": [{"start": 1, "end": 3, "text": f"{role} sentence"}]})
    cache = job.work / "echo.json"
    atomic_write_json(cache, {"suppressed": [[1, 3]]})
    job.mark_stage("echo", suppressed=1)
    job.mark_stage("merge", echo_suppressed=1)
    job.mark_stage("render", note_name="old.md")
    atomic_write_json(job.work / "calendar.json", {"calendar": None})
    stages.merge(cfg, job)
    assert not any(s.get("echo") for s in read_json(job.work / "merged.json")["segments"])
    monkeypatch.setattr(worker, "PIPELINE", [
        ("echo", stages.suppress_echo), ("merge", stages.merge), ("render", stages.render)])
    worker.process_job(cfg, job)
    assert not cache.exists()
    assert job.stage_result("echo")["skipped"] == "disabled in config"
    text = (job.work / "note.md").read_text(encoding="utf-8")
    assert "mic sentence" in text and "sys sentence" in text


def fake_engine(monkeypatch, calls):
    def transcribe(cfg, audio, **opts):
        calls.append((audio.name, opts["language"]))
        result = {"engine": "stub", "locale": opts["locale"], "elapsed_s": 1,
                  "segments": [{"start": 1, "end": 2, "text": opts["language"]}]}
        atomic_write_json(opts["out"], result)
        return result
    monkeypatch.setattr(stages.engines, "transcribe_track", transcribe)


def test_user_language_change_during_partial_transcription(cfg, monkeypatch):
    job = make_job(cfg)
    calls = []
    fake_engine(monkeypatch, calls)
    original = stages.engines.transcribe_track

    def stop_after_mic(cfg, audio, **opts):
        if audio.name == "sys.wav":
            raise JobDeferred("meeting")
        return original(cfg, audio, **opts)

    monkeypatch.setattr(stages.engines, "transcribe_track", stop_after_mic)
    with pytest.raises(JobDeferred):
        stages.transcribe(cfg, job)
    atomic_write_json(job.meta_path, {**job.meta(), "language": "en", "language_source": "user"})
    monkeypatch.setattr(stages.engines, "transcribe_track", original)
    result = stages.transcribe(cfg, job)
    assert result["language"] == "en"
    assert calls == [("mic.wav", "fr"), ("mic.wav", "en"), ("sys.wav", "en")]
    assert all(read_json(job.work / f"transcript-{role}.json")["locale"] == "en-US"
               for role in ("mic", "sys"))


@pytest.mark.parametrize("origin", ["failed", "inbox", "processing"])
def test_resume_repins_language_and_rebuilds_dependent_stages(cfg, monkeypatch, origin):
    job = make_job(cfg, in_dir=origin)
    calls = []
    fake_engine(monkeypatch, calls)
    job.mark_stage("probe", durations_s={"mic": 10, "sys": 10})
    job.mark_stage("transcribe", **stages.transcribe(cfg, job))
    for stage in ("check", "diarize", "echo", "merge", "render"):
        job.mark_stage(stage, obsolete=True)
    atomic_write_json(job.work / "calendar.json", {"calendar": None})
    monkeypatch.setattr(cli.config_mod, "load", lambda: replace(cfg, echo_enabled=False))
    monkeypatch.setattr(worker, "setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(worker, "PIPELINE", [(k, fn) for k, fn in worker.PIPELINE
                                             if k not in {"probe", "enrich", "archive"}])
    assert cli.main(["resume", job.id, "--language", "en", "--run"]) == 0
    done = Job(cfg.done / job.id)
    assert done.meta()["language_source"] == "user"
    assert done.meta()["language"] == done.stage_result("transcribe")["language"] == "en"
    assert done.stage_result("probe")["durations_s"]["mic"] == 10
    assert calls == [("mic.wav", "fr"), ("sys.wav", "fr"), ("mic.wav", "en"), ("sys.wav", "en")]
    assert read_json(done.work / "transcript.json")["language"] == "en"
    published = cfg.vault / done.stage_result("publish")["vault_path"]
    assert "language: en" in published.read_text(encoding="utf-8")


def test_resume_rejects_busy_or_ambiguous_jobs_without_modification(cfg):
    job = make_job(cfg, in_dir="failed")
    before = job.meta_path.read_bytes()
    lock = worker.acquire_lock(cfg)
    try:
        with pytest.raises(worker.WorkerBusy):
            worker.requeue(cfg, job.id, "en")
    finally:
        lock.close()
    with pytest.raises(ValueError):
        worker.requeue(cfg, "../" + job.id, "en")
    make_job(cfg, in_dir="inbox")
    with pytest.raises(ValueError):
        worker.requeue(cfg, job.id, "en")
    assert job.meta_path.read_bytes() == before
    assert (job.path / "mic.wav").exists()


def test_resume_same_language_keeps_compatible_tracks(cfg, monkeypatch):
    job = make_job(cfg, in_dir="failed", meta_overrides={"language_source": "user"})
    calls = []
    fake_engine(monkeypatch, calls)
    job.mark_stage("transcribe", **stages.transcribe(cfg, job))
    worker.requeue(cfg, job.id, "fr")
    moved = Job(cfg.inbox / job.id)
    monkeypatch.setattr(worker, "PIPELINE", [("transcribe", stages.transcribe)])
    worker.process_job(cfg, moved)
    assert calls == [("mic.wav", "fr"), ("sys.wav", "fr")]
    assert moved.stage_result("transcribe")["tracks"]["mic"] != "cached"


def test_requeue_specific_failed_attempt_and_preserve_sources(cfg):
    job = make_job(cfg, in_dir="failed")
    name = job.id + "-attempt2"
    source = (job.path / "mic.wav").read_bytes()
    job.path.rename(cfg.failed / name)
    assert worker.requeue(cfg, name) == job.id
    assert (cfg.inbox / job.id / "mic.wav").read_bytes() == source


def test_corrected_publication_keeps_the_annotated_original(cfg):
    job = make_job(cfg, meta_overrides={"language": "en", "language_source": "user"})
    job.work.mkdir()
    job.mark_stage("render", note_name="session.md")
    folder = cfg.transcript_directory(job.id[:4])
    folder.mkdir(parents=True)
    old = folder / "session.md"
    old.write_text(f"---\njob_id: {job.id}\nlanguage: fr\n---\nAnnotation", encoding="utf-8")
    note = f"---\njob_id: {job.id}\nlanguage: en\n---\nCorrected"
    (job.work / "note.md").write_text(note, encoding="utf-8")
    first = stages.publish(cfg, job)
    assert stages.publish(cfg, job) == first
    assert (folder / "session-2.md").read_text(encoding="utf-8") == note
    assert "Annotation" in old.read_text(encoding="utf-8")
    assert len(list(folder.iterdir())) == 2


def test_reenable_echo_recomputes_cached_merge(cfg, monkeypatch):
    job = make_job(cfg)
    job.work.mkdir()
    job.mark_stage("echo", skipped="disabled in config")
    job.mark_stage("merge", segments=5)
    job.mark_stage("render", note_name="before.md")
    for role in ("mic", "sys"):
        atomic_write_json(job.work / f"transcript-{role}.json", {
            "segments": [{"start": 1, "end": 3, "text": "test"}]})
    monkeypatch.setattr("scribe_pipeline.echo.detect", lambda *_: {
        "suppressed": [[1.0, 3.0]], "duplicates": 1, "vetoed": 0})
    monkeypatch.setattr(worker, "PIPELINE", [
        ("echo", stages.suppress_echo), ("merge", stages.merge)])
    worker.process_job(cfg, job)
    assert job.stage_result("merge")["echo_suppressed"] == 1
    assert not job.stage_done("render")
