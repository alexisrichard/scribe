"""whisper.cpp adapter and the repetition tripwire (D-21)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scribe_pipeline import engines, quality, stages
from scribe_pipeline.config import Config, ConfigError, load
from scribe_pipeline.util import ToolError

from .conftest import make_job


def whisper_segment(text: str, start_ms: int, tokens: list[tuple[str, int, int, float]]) -> dict:
    return {
        "offsets": {"from": start_ms, "to": start_ms + 1000},
        "text": text,
        "tokens": [
            {"text": t, "offsets": {"from": a, "to": b}, "p": p, "id": 1, "t_dtw": -1}
            for t, a, b, p in tokens
        ],
    }


# --- token -> word assembly ---------------------------------------------------

def test_subword_tokens_join_into_one_word():
    """'Cyber' + 'défense' is one word; a leading space opens the next."""
    raw = {"transcription": [whisper_segment(
        " Orange Cyberdéfense", 1000,
        [(" Orange", 1000, 1400, 0.99), (" Cyber", 1400, 1700, 0.90), ("défense", 1700, 2000, 0.80)],
    )]}
    result = engines._from_whisper_json(raw, engine="e", locale="fr-FR",
                                        audio_duration_s=10, elapsed_s=1)
    words = result["segments"][0]["words"]
    assert [w["text"] for w in words] == ["Orange", "Cyberdéfense"]
    assert words[1]["start"] == 1.4 and words[1]["end"] == 2.0
    assert words[1]["confidence"] == pytest.approx(0.85)


def test_special_tokens_are_dropped():
    """whisper emits [_TT_455] and friends in the token stream; they are markup."""
    raw = {"transcription": [whisper_segment(
        " bonjour", 0,
        [(" bonjour", 0, 500, 0.99), ("[_TT_455]", 500, 500, 0.2), ("<|endoftext|>", 500, 500, 0.1)],
    )]}
    result = engines._from_whisper_json(raw, engine="e", locale="fr-FR",
                                        audio_duration_s=10, elapsed_s=1)
    assert [w["text"] for w in result["segments"][0]["words"]] == ["bonjour"]


def test_noise_only_segments_are_dropped():
    """'[BLANK_AUDIO]' must never reach a meeting note."""
    raw = {"transcription": [
        whisper_segment("[BLANK_AUDIO]", 0, []),
        whisper_segment(" du vrai texte ici", 1000, [(" du", 1000, 1200, 0.9)]),
    ]}
    result = engines._from_whisper_json(raw, engine="e", locale="fr-FR",
                                        audio_duration_s=10, elapsed_s=1)
    assert len(result["segments"]) == 1
    assert result["segments"][0]["text"] == "du vrai texte ici"


def test_word_timestamps_are_monotonic():
    """merge() reads words[0].start and words[-1].end; a backwards pair would
    produce a segment that ends before it begins."""
    raw = {"transcription": [whisper_segment(
        " un deux", 5000,
        [(" un", 5000, 5200, 0.9), (" deux", 4800, 4700, 0.9)],   # whisper does this
    )]}
    result = engines._from_whisper_json(raw, engine="e", locale="fr-FR",
                                        audio_duration_s=10, elapsed_s=1)
    words = result["segments"][0]["words"]
    assert words[1]["start"] >= words[0]["start"]
    assert words[1]["end"] >= words[1]["start"]


def test_segment_bounds_widen_to_cover_words():
    """Token stamps can fall outside the segment's own offsets (observed in the
    D-21 corpus: token at 7.88 s inside a segment starting at 8.76 s)."""
    raw = {"transcription": [whisper_segment(
        " notamment sur", 8760, [(" notamment", 7880, 8250, 0.99), (" sur", 8300, 8520, 0.99)],
    )]}
    segment = engines._from_whisper_json(raw, engine="e", locale="fr-FR",
                                         audio_duration_s=10, elapsed_s=1)["segments"][0]
    assert segment["start"] == pytest.approx(7.88)
    assert segment["start"] <= segment["words"][0]["start"]
    assert segment["end"] >= segment["words"][-1]["end"]


def test_output_matches_the_engine_independent_schema():
    """Both engines feed the same merge()/render(); the shape is the contract."""
    raw = {"transcription": [whisper_segment(" bonjour", 0, [(" bonjour", 0, 500, 0.9)])]}
    result = engines._from_whisper_json(raw, engine="whisper.cpp/ggml-large-v3-turbo",
                                        locale="fr-FR", audio_duration_s=42.0, elapsed_s=3.5)
    assert set(result) == {"engine", "locale", "audio_duration_s", "elapsed_s", "segments"}
    assert set(result["segments"][0]) == {"start", "end", "text", "words"}
    assert set(result["segments"][0]["words"][0]) == {"text", "start", "end", "confidence"}


def test_sentence_split_consumes_whisper_words():
    """The real coupling: merge() joins word texts with spaces, so a leading
    space left on a token would double-space the rendered line."""
    raw = {"transcription": [whisper_segment(
        " Bonjour Marie. Ça va", 0,
        [(" Bonjour", 0, 400, 0.9), (" Marie.", 400, 800, 0.9),
         (" Ça", 900, 1100, 0.9), (" va", 1100, 1300, 0.9)],
    )]}
    segment = engines._from_whisper_json(raw, engine="e", locale="fr-FR",
                                         audio_duration_s=10, elapsed_s=1)["segments"][0]
    sentences = stages._split_sentences(segment)
    assert [s["text"] for s in sentences] == ["Bonjour Marie.", "Ça va"]


# --- repetition tripwire ------------------------------------------------------

def loop_segments(text: str, times: int, seconds: float) -> list[dict]:
    return [{"start": i * seconds, "end": (i + 1) * seconds, "text": text, "words": []}
            for i in range(times)]


def test_repetition_detects_the_measured_large_v3_loop():
    """45x one sentence over 1231 s of a 3237 s meeting — the real failure."""
    segments = loop_segments("Et donc là pendant cinq ans j'ai fait de la R&D de zéro", 45, 27.4)
    finding = quality.find_repetition(segments, audio_duration_s=3237)
    assert finding is not None
    assert finding["repeats"] == 45
    assert stages.StageError  # sanity: the caller raises this
    assert "looped" in quality.describe(finding)


def test_repetition_passes_the_measured_clean_turbo_run():
    """A short line repeated 3x covering 1 s is normal speech, not a loop."""
    segments = loop_segments("il n'y a pas de souci,", 3, 0.33)
    segments += [{"start": 10 + i, "end": 11 + i, "text": f"phrase unique {i}", "words": []}
                 for i in range(200)]
    assert quality.find_repetition(segments, audio_duration_s=3237) is None


def test_repetition_catches_a_short_meeting_loop_by_count():
    """A loop in a short job may not cross the span threshold; count catches it."""
    segments = loop_segments("la même phrase encore et encore", 9, 0.5)
    assert quality.find_repetition(segments, audio_duration_s=3237) is not None


def test_repetition_survives_missing_duration():
    assert quality.find_repetition(loop_segments("une ligne assez longue ici", 3, 1.0),
                                   audio_duration_s=0) is None


# --- engine selection ---------------------------------------------------------

def test_unknown_engine_in_config_is_rejected_at_load(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[paths]\njobs_root="~/j"\narchive="~/a"\nvault="~/v"\nglossary="~/g.txt"\n'
        '[transcribe]\nengine="parakeet"\n'
    )
    with pytest.raises(ConfigError, match="parakeet"):
        load(path)


def test_engine_name_reports_what_actually_ran(cfg: Config):
    assert cfg.engine_name == "apple-speechanalyzer"
    whisper = Config(**{**cfg.__dict__, "transcribe_engine": "whisper",
                        "whisper_model": Path("/m/ggml-large-v3-turbo.bin")})
    assert whisper.engine_name == "whisper.cpp/ggml-large-v3-turbo"


def test_missing_whisper_model_names_the_path(cfg: Config, tmp_path: Path):
    whisper = Config(**{**cfg.__dict__, "transcribe_engine": "whisper",
                        "whisper_model": tmp_path / "absent.bin"})
    with pytest.raises(ToolError, match="absent.bin"):
        engines.transcribe_track(whisper, tmp_path / "a.wav", language="fr", locale="fr-FR",
                                 out=tmp_path / "o.json", work_prefix=tmp_path / "w",
                                 duration_s=60)


def test_transcribe_stage_fails_a_looped_transcript(cfg: Config, monkeypatch):
    """End of the chain: a looping engine must land the job in failed/, not the vault."""
    job = make_job(cfg)
    job.work.mkdir(parents=True, exist_ok=True)

    def fake(cfg, audio, *, language, locale, out, work_prefix, duration_s):
        result = {"engine": "whisper.cpp/x", "locale": locale, "audio_duration_s": 3237.0,
                  "elapsed_s": 1.0,
                  "segments": loop_segments("une phrase répétée sans fin ici", 45, 27.4)}
        out.write_text(json.dumps(result))
        return result

    monkeypatch.setattr(engines, "transcribe_track", fake)
    with pytest.raises(stages.StageError, match="looped"):
        stages.transcribe(cfg, job)


def test_whisper_command_pins_the_two_non_negotiables(cfg: Config, tmp_path: Path, monkeypatch):
    """-mc 0 and VAD are the difference between a transcript and 20 minutes of
    fiction (D-21). Neither may be dropped by a later refactor without a test
    going red."""
    model = tmp_path / "ggml-large-v3-turbo.bin"
    vad = tmp_path / "ggml-silero.bin"
    model.write_bytes(b"x")
    vad.write_bytes(b"x")
    glossary = tmp_path / "glossary.txt"
    glossary.write_text("Kraken\n")
    whisper = Config(**{**cfg.__dict__, "transcribe_engine": "whisper",
                        "whisper_model": model, "whisper_vad_model": vad,
                        "glossary": glossary})

    calls = []

    def fake_run(cmd, timeout_s=None):
        calls.append(cmd)
        if cmd[0] == "whisper-cli":
            prefix = Path(cmd[cmd.index("-of") + 1])
            prefix.with_suffix(".json").write_text(json.dumps(
                {"transcription": [whisper_segment(" bonjour", 0, [(" bonjour", 0, 400, 0.9)])]}))
        else:  # ffmpeg writes the .part file the adapter renames
            Path(cmd[-1]).write_bytes(b"RIFF")
        return None

    monkeypatch.setattr(engines, "run", fake_run)
    out = tmp_path / "transcript-single.json"
    engines.transcribe_track(whisper, tmp_path / "audio.wav", language="fr", locale="fr-FR",
                             out=out, work_prefix=tmp_path / "whisper-single", duration_s=60)

    # The downsample writes .part, so ffmpeg cannot infer the muxer from the
    # extension — a stubbed run() hides this, a real one exits 234.
    ffmpeg_cmd = next(c for c in calls if c[0] == "ffmpeg")
    assert ffmpeg_cmd[-1].endswith(".part")
    assert ffmpeg_cmd[ffmpeg_cmd.index("-f") + 1] == "wav"

    whisper_cmd = next(c for c in calls if c[0] == "whisper-cli")
    assert whisper_cmd[whisper_cmd.index("-mc") + 1] == "0"
    assert "--vad" in whisper_cmd and str(vad) in whisper_cmd
    assert whisper_cmd[whisper_cmd.index("-l") + 1] == "fr"   # pinned, never auto (D-10)
    # The glossary must NOT reach whisper: -mc 0 makes the prompt inert, and a
    # silently-inert option is worse than an absent one.
    assert "--prompt" not in whisper_cmd
    assert json.loads(out.read_text())["engine"] == "whisper.cpp/ggml-large-v3-turbo"


def test_whisper_downsample_survives_interruption(cfg: Config, tmp_path: Path, monkeypatch):
    """A truncated 16 kHz copy left by an interrupted job must not be trusted on
    resume — it would transcribe half a meeting and report success."""
    model = tmp_path / "m.bin"; model.write_bytes(b"x")
    vad = tmp_path / "v.bin"; vad.write_bytes(b"x")
    whisper = Config(**{**cfg.__dict__, "transcribe_engine": "whisper",
                        "whisper_model": model, "whisper_vad_model": vad})
    work_prefix = tmp_path / "whisper-single"

    def die(cmd, timeout_s=None):
        Path(cmd[-1]).write_bytes(b"RIFF truncated")
        raise ToolError("interrupted")

    monkeypatch.setattr(engines, "run", die)
    with pytest.raises(ToolError):
        engines.transcribe_track(whisper, tmp_path / "a.wav", language="fr", locale="fr-FR",
                                 out=tmp_path / "o.json", work_prefix=work_prefix, duration_s=60)
    assert not work_prefix.with_name("whisper-single-16k.wav").exists()
    assert work_prefix.with_name("whisper-single-16k.wav.part").exists()  # forensics, not trusted
