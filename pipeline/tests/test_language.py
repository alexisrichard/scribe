"""Language detection: the fail-closed contract (review finding B1) and
time-provenance plumbing."""

import json
from pathlib import Path

import pytest
from tests.conftest import make_job

import scribe_pipeline.language as language_mod
from scribe_pipeline.language import LanguageDetectionError, choose_language, detect_language
from scribe_pipeline.util import ToolError


def fake_run_factory(per_locale: dict, duration: float = 600.0):
    """Simulates ffmpeg (touch output) and scribe-transcribe (canned scores)."""
    def fake_run(cmd, timeout_s=None, **kwargs):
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


class TestRealProbeScores:
    """Every probe in worker.log to 2026-11-05, as detect_language scored it."""

    PROBES = json.loads((Path(__file__).parent / "fixtures/language-scores.json").read_text())

    @staticmethod
    def _verdict(scores):
        try:
            return choose_language(scores)
        except LanguageDetectionError:
            return None

    def test_every_probe_replays_to_its_recorded_verdict(self):
        changed = [p["job"] for p in self.PROBES if self._verdict(p["scores"]) != p["verdict"]]
        assert changed == []

    def test_accepted_verdicts_agree_with_the_meeting(self):
        # `meeting` is the old rule's verdict, plus the 2026-11-05 job (D-28). So this
        # is consistency across 108 probes, not accuracy against a human label.
        accepted = [p for p in self.PROBES if p["verdict"]]
        assert len(accepted) == 99
        assert [p["job"] for p in accepted if p["verdict"] != p["meeting"]] == []

    def test_english_job_of_2026_11_05_is_decided_on_both_tracks(self):
        probes = [p for p in self.PROBES if p["job"] == "2026-11-05T082712Z-9ybzc5"]
        assert [(p["track"], self._verdict(p["scores"])) for p in probes] == [
            ("sys", "en"), ("mic", "en")]

    def test_word_lead_needs_the_confidence_lead_too(self):
        # More words on a lower confidence is not agreement.
        scores = {"fr": {"mean_confidence": 0.78, "words": 200},
                  "en": {"mean_confidence": 0.77, "words": 300}}
        with pytest.raises(LanguageDetectionError, match="no clear winner"):
            choose_language(scores)

    def test_word_lead_needs_a_strict_confidence_lead(self):
        scores = {"fr": {"mean_confidence": 0.77, "words": 500},
                  "en": {"mean_confidence": 0.77, "words": 100}}
        with pytest.raises(LanguageDetectionError, match="no clear winner"):
            choose_language(scores)

    def test_word_lead_needs_enough_words(self):
        scores = {"fr": {"mean_confidence": 0.72, "words": 25},
                  "en": {"mean_confidence": 0.71, "words": 20}}
        with pytest.raises(LanguageDetectionError, match="no clear winner"):
            choose_language(scores)

    def test_word_lead_is_measured_against_every_other_language(self):
        scores = {"fr": {"mean_confidence": 0.75, "words": 130},
                  "en": {"mean_confidence": 0.74, "words": 100},
                  "es": {"mean_confidence": 0.70, "words": 400}}
        with pytest.raises(LanguageDetectionError, match="no clear winner"):
            choose_language(scores)

    def test_thin_probes_stay_inconclusive(self):
        assert self._verdict({"fr": {"mean_confidence": 0.911, "words": 23},
                              "en": {"mean_confidence": 0.193, "words": 14}}) is None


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

    def _rendered_note(self, cfg, job, monkeypatch):
        """Runs the real transcribe and render stages, with the engine stubbed."""
        import scribe_pipeline.stages as stages

        def fake_engine(cfg, audio, *, out, **kwargs):
            result = {"engine": "stub", "segments": [], "elapsed_s": 0.0}
            out.write_text(json.dumps(result))
            return result

        monkeypatch.setattr(stages.engines, "transcribe_track", fake_engine)
        job.mark_stage("transcribe", **stages.transcribe(cfg, job))
        (job.work / "merged.json").write_text(json.dumps({"segments": []}))
        (job.work / "calendar.json").write_text(json.dumps({"calendar": None}))
        stages.render(cfg, job)
        return (job.work / "note.md").read_text()

    def test_inconclusive_default_is_marked_on_the_note(self, cfg, monkeypatch):
        def refuse(c, path):
            raise LanguageDetectionError("no clear winner")
        monkeypatch.setattr(language_mod, "detect_language", refuse)
        job = self._job(cfg)
        job.work.mkdir(exist_ok=True)
        assert "language_uncertain: true" in self._rendered_note(cfg, job, monkeypatch)

    def test_confirmed_default_is_not_marked(self, cfg, monkeypatch):
        # fr confirmed on an fr default: meta keeps language_source "default".
        monkeypatch.setattr(language_mod, "detect_language", lambda c, path: ("fr", {}))
        job = self._job(cfg)
        job.work.mkdir(exist_ok=True)
        assert "language_uncertain" not in self._rendered_note(cfg, job, monkeypatch)

    def test_user_pin_is_not_marked(self, cfg, monkeypatch):
        job = self._job(cfg, language_source="user")
        job.work.mkdir(exist_ok=True)
        assert "language_uncertain" not in self._rendered_note(cfg, job, monkeypatch)

    def test_crash_between_the_two_writes_keeps_meta_and_pin_equal(self, cfg, monkeypatch):
        import scribe_pipeline.stages as stages

        real_write = stages.atomic_write_json

        def crash_on_cache(path, data):
            if path.name == "language.json":
                raise OSError("disk full")
            real_write(path, data)

        monkeypatch.setattr(language_mod, "detect_language", lambda c, path: ("en", {}))
        monkeypatch.setattr(stages, "atomic_write_json", crash_on_cache)
        job = self._job(cfg)
        job.work.mkdir(exist_ok=True)
        with pytest.raises(OSError):
            stages._resolve_language(cfg, job, job.meta())
        assert job.meta()["language"] == "en"

        monkeypatch.setattr(stages, "atomic_write_json", real_write)
        assert stages._resolve_language(cfg, job, job.meta())[0] == "en"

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
