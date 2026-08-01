"""Language detection: the fail-closed contract (review finding B1) and
time-provenance plumbing."""

import json
from pathlib import Path

import pytest
from tests.conftest import make_job

import scribe_pipeline.language as language_mod
from scribe_pipeline.language import LanguageDetectionError, detect_language
from scribe_pipeline.util import ToolError


def fake_run_factory(per_locale: dict, duration: float = 600.0):
    """Simulates ffmpeg (touch output) and scribe-transcribe (canned scores)."""
    def fake_run(cmd, timeout_s=None):
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"RIFF")
            return None
        # scribe-transcribe --audio X --locale L --output OUT
        locale = cmd[cmd.index("--locale") + 1]
        out = Path(cmd[cmd.index("--output") + 1])
        spec = per_locale[locale]
        if isinstance(spec, Exception):
            raise spec
        confidence, word_count = spec
        out.write_text(json.dumps({"segments": [{
            "start": 0, "end": 1, "text": "x",
            "words": [{"text": "w", "start": 0, "end": 1, "confidence": confidence}] * word_count,
        }]}))
        return None
    return fake_run


@pytest.fixture
def patched(cfg, monkeypatch, tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")
    monkeypatch.setattr(language_mod, "ffprobe_duration_s", lambda *a: 600.0, raising=False)
    import scribe_pipeline.util as util_mod
    monkeypatch.setattr(util_mod, "ffprobe_duration_s", lambda *a: 600.0)

    def install(per_locale):
        monkeypatch.setattr(language_mod, "run", fake_run_factory(per_locale))
    return cfg, audio, install


class TestDetectLanguage:
    def test_clear_winner_accepted(self, patched):
        cfg, audio, install = patched
        install({"fr-FR": (0.88, 300), "en-US": (0.10, 40)})
        lang, scores = detect_language(cfg, audio)
        assert lang == "fr"
        assert scores["fr"]["mean_confidence"] == 0.88

    def test_below_floor_refused(self, patched):
        cfg, audio, install = patched
        install({"fr-FR": (0.55, 300), "en-US": (0.30, 100)})
        with pytest.raises(LanguageDetectionError, match="no clear winner"):
            detect_language(cfg, audio)

    def test_thin_margin_refused(self, patched):
        cfg, audio, install = patched
        install({"fr-FR": (0.70, 300), "en-US": (0.68, 280)})
        with pytest.raises(LanguageDetectionError, match="no clear winner"):
            detect_language(cfg, audio)

    def test_too_few_words_refused(self, patched):
        cfg, audio, install = patched
        install({"fr-FR": (0.95, 5), "en-US": (0.10, 3)})
        with pytest.raises(LanguageDetectionError, match="not enough signal"):
            detect_language(cfg, audio)

    def test_probe_failure_fails_closed(self, patched):
        """B1: a dead probe must abort detection, never compete as a 0.0 score."""
        cfg, audio, install = patched
        install({"fr-FR": (0.88, 300), "en-US": ToolError("model download timed out")})
        with pytest.raises(LanguageDetectionError, match="probe for en-US failed"):
            detect_language(cfg, audio)

    def test_zero_duration_refused(self, cfg, monkeypatch, tmp_path):
        audio = tmp_path / "empty.wav"
        audio.write_bytes(b"RIFF")
        monkeypatch.setattr(language_mod, "ffprobe_duration_s",
                            lambda *a: 0.0, raising=False)
        import scribe_pipeline.util as util_mod
        monkeypatch.setattr(util_mod, "ffprobe_duration_s", lambda *a: 0.0)
        with pytest.raises(LanguageDetectionError, match="nothing to detect"):
            detect_language(cfg, audio)


class TestTimeSource:
    def test_render_surfaces_non_exact_time_source(self, cfg):
        from scribe_pipeline.render import render_note
        job = make_job(cfg, meta_overrides={"time_source": "derived-from-mtime"})
        _, text = render_note(cfg, job, job.meta(), [], None)
        assert "time_source: derived-from-mtime" in text

    def test_render_omits_exact_time_source(self, cfg):
        from scribe_pipeline.render import render_note
        job = make_job(cfg, meta_overrides={"time_source": "exact"})
        _, text = render_note(cfg, job, job.meta(), [], None)
        assert "time_source" not in text


class TestTranscribeLanguageResolution:
    """The `language_source == "default"` path: idempotent, fail-open, durable."""

    def _job(self, cfg, **meta_overrides):
        from tests.conftest import make_job
        job = make_job(cfg, meta_overrides={"language_source": "default", **meta_overrides})
        job.mark_stage("probe", durations_s={"mic": 100.0, "sys": 3000.0})
        return job

    def test_detects_and_repins_meta_durably(self, cfg, monkeypatch):
        import scribe_pipeline.stages as stages
        monkeypatch.setattr(stages, "_load_schema", lambda: {})
        monkeypatch.setattr(language_mod, "detect_language",
                            lambda c, path: ("en", {"en": {"mean_confidence": 0.9}}))
        job = self._job(cfg)
        job.work.mkdir(exist_ok=True)
        language, detected = stages._resolve_language(cfg, job, job.meta())
        assert language == "en"
        # the durable record must agree with what was actually transcribed
        assert job.meta()["language"] == "en"
        assert job.meta()["language_source"] == "detected"
        assert detected["track"] == "sys"   # the far end, not the user's mic

    def test_is_idempotent_across_resume(self, cfg, monkeypatch):
        """A resumed job must not re-detect and transcribe its two tracks in
        different languages."""
        import scribe_pipeline.stages as stages
        calls = []

        def once(c, path):
            calls.append(path)
            return ("en", {})
        monkeypatch.setattr(language_mod, "detect_language", once)
        job = self._job(cfg)
        job.work.mkdir(exist_ok=True)
        stages._resolve_language(cfg, job, job.meta())
        stages._resolve_language(cfg, job, job.meta())   # resume
        assert len(calls) == 1

    def test_tool_failure_keeps_default_instead_of_failing_the_job(self, cfg, monkeypatch):
        import scribe_pipeline.stages as stages
        from scribe_pipeline.util import ToolError

        def boom(c, path):
            raise ToolError("ffmpeg exploded")
        monkeypatch.setattr(language_mod, "detect_language", boom)
        job = self._job(cfg)
        job.work.mkdir(exist_ok=True)
        language, detected = stages._resolve_language(cfg, job, job.meta())
        assert language == "fr" and detected is None      # configured default stands
        assert job.meta()["language_source"] == "default"  # meta untouched

    def test_falls_back_to_other_track_when_first_is_inconclusive(self, cfg, monkeypatch):
        import scribe_pipeline.stages as stages
        seen = []

        def only_mic_works(c, path):
            seen.append(path.name)
            if path.name == "sys.wav":
                raise LanguageDetectionError("not enough signal")
            return ("en", {})
        monkeypatch.setattr(language_mod, "detect_language", only_mic_works)
        job = self._job(cfg)
        job.work.mkdir(exist_ok=True)
        language, detected = stages._resolve_language(cfg, job, job.meta())
        assert seen == ["sys.wav", "mic.wav"]
        assert language == "en" and detected["track"] == "mic"

    def test_user_pinned_language_is_never_second_guessed(self, cfg, monkeypatch):
        import scribe_pipeline.stages as stages
        monkeypatch.setattr(language_mod, "detect_language",
                            lambda c, p: pytest.fail("must not detect a user-pinned job"))
        job = self._job(cfg, language_source="user")
        job.work.mkdir(exist_ok=True)
        language, _ = stages._resolve_language(cfg, job, job.meta())
        assert language == "fr"
