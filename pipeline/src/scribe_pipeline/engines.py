"""Transcription engines behind one function (D-17's escape hatch, D-21).

Stage 4 does not know which engine ran. Both engines produce the identical
shape, which is what `merge` and `render` consume:

    {engine, locale, audio_duration_s, elapsed_s,
     segments: [{start, end, text, words: [{text, start, end, confidence}]}]}

Plus optional, engine-specific forensics that nothing downstream reads —
currently `artifacts_dropped` on the whisper path. Required keys are the
contract; optional ones must never carry meaning a consumer depends on.

Timestamps must leave here in **original-audio time**. Nothing downstream
compensates, and an engine that gets this wrong produces a transcript that
reads perfectly and whose timestamps silently drift.

SpeechAnalyzer gives original-audio time natively. whisper.cpp under `--vad`
does *not*: it remaps **segment** offsets back to file time but leaves the
**token** offsets inside them in VAD-filtered time. `_shift_into_segment` is
what closes that gap — see its docstring for the measurement.

Engine choice and its evidence: `Experiments/2026-08-20-engine-ab-french.md`.
"""

from __future__ import annotations

import json
import logging
import time
import unicodedata
from pathlib import Path

from .config import Config
from .recording import run
from .util import ToolError, atomic_write_json, read_json

log = logging.getLogger("scribe")

# whisper.cpp emits these in the token stream; they are markup, not speech.
_SPECIAL_PREFIXES = ("[_", "<|")
# Whole-segment noise markers whisper.cpp emits for non-speech it declined to
# transcribe. Keeping them would put "[BLANK_AUDIO]" in a meeting note.
_NOISE_SEGMENTS = {"[blank_audio]", "[silence]", "(silence)",
                   "[music]", "[musique]", "(musique)", "[sous-titres]"}

# Subtitle boilerplate Whisper learned from its training data — it was scraped
# with subtitles, and these lines sat at the end of thousands of clips right
# where the audio goes quiet. Given silence the model reproduces them with full
# confidence: 40 s of *digitally silent* audio yields "Sous-titrage Société
# Radio-Canada" twice (reproduced on this machine, 2026-08-21).
#
# VAD (D-11) normally stops the model ever seeing that silence, so this is a
# backstop for the case where VAD passes low-level noise through. It is a
# deliberate exception to D-05's verbatim rule: these lines are provably not
# speech, so dropping them makes the record more faithful, not less. The log
# contains only the count.
# Written in the normalized form `_is_artifact_line` produces: accents folded,
# lowercase, every non-alphanumeric run collapsed to one space. That is what
# makes "Sous-titrage : Société Radio-Canada." and "Sous-titrage Société
# Radio-Canada" the same string. Adding a phrase later is a one-line change.
_ARTIFACT_LINES = (
    "sous titrage societe radio canada",
    "sous titres realises par la communaute d amara org",
    "amara org",
    "merci d avoir regarde cette video",
)


def transcribe_track(cfg: Config, audio: Path, *, language: str, locale: str,
                     out: Path, work_prefix: Path, duration_s: float) -> dict:
    """Transcribe one track to `out` in the engine-independent schema."""
    if cfg.transcribe_engine == "apple":
        return _apple(cfg, audio, locale=locale, out=out, duration_s=duration_s)
    if cfg.transcribe_engine == "whisper":
        return _whisper(cfg, audio, language=language, locale=locale, out=out,
                        work_prefix=work_prefix, duration_s=duration_s)
    raise ToolError(f"unknown transcribe engine {cfg.transcribe_engine!r}")


# --- Apple SpeechAnalyzer (D-17) ---------------------------------------------

def _apple(cfg: Config, audio: Path, *, locale: str, out: Path, duration_s: float) -> dict:
    cmd = [
        cfg.tool_transcribe,
        "--audio", str(audio),
        "--locale", locale,
        "--output", str(out),
    ]
    if cfg.glossary.exists():
        cmd += ["--glossary", str(cfg.glossary)]
    # ~133x realtime measured on a 54-minute meeting; the slack is for a
    # first-run model download, which can take minutes on a slow link.
    run(cmd, cfg=cfg, timeout_s=duration_s * 2 + 600)
    return read_json(out)


# --- whisper.cpp (D-21) -------------------------------------------------------

def _whisper(cfg: Config, audio: Path, *, language: str, locale: str, out: Path,
             work_prefix: Path, duration_s: float) -> dict:
    """whisper.cpp, VAD mandatory (D-11), `--max-context 0` pinned (D-21).

    The engine owns its own input requirements: whisper.cpp reads 16 kHz mono
    16-bit WAV only, so the downsample lives here rather than as a pipeline
    stage. Originals are never touched — D-14 archives them at full rate.
    """
    for label, path in (("model", cfg.whisper_model), ("vad_model", cfg.whisper_vad_model)):
        if not path.exists():
            raise ToolError(
                f"whisper {label} not found at {path} — run bootstrap.sh, or fix "
                "[transcribe.whisper] in the config", code="model"
            )

    prepared = work_prefix.with_name(work_prefix.name + "-16k.wav")
    if not prepared.exists():
        # Convert to a temp name and rename: a job interrupted mid-downsample
        # must not leave a truncated wav that the existence guard then trusts
        # forever, silently transcribing half a meeting on resume.
        partial = prepared.with_suffix(".wav.part")
        # -f wav is required, not decoration: ffmpeg picks the muxer from the
        # extension and ".part" means nothing to it.
        run([cfg.tool_ffmpeg, "-y", "-loglevel", "error", "-i", str(audio),
             "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", "-f", "wav", str(partial)],
            cfg=cfg, timeout_s=duration_s + 600)
        partial.rename(prepared)

    raw_prefix = work_prefix.with_name(work_prefix.name + "-raw")
    raw_json = raw_prefix.with_suffix(".json")
    cmd = [
        cfg.whisper_binary,
        "-m", str(cfg.whisper_model),
        "-f", str(prepared),
        "-l", language,                       # pinned, never auto (D-10)
        "-t", str(cfg.whisper_threads),
        # D-21: the default carries text context across windows, which is how
        # large-v3 emitted one sentence 45 times over 38% of a real meeting.
        "-mc", str(cfg.whisper_max_context),
        "--vad", "-vm", str(cfg.whisper_vad_model),   # D-11, mandatory here
        "-oj", "-ojf", "-of", str(raw_prefix),
    ]
    started = time.monotonic()
    # Slowest measured configuration was 5.4x realtime; 1x duration is ~5x the
    # observed need, and the floor covers model load on short tracks.
    run(cmd, cfg=cfg, timeout_s=duration_s + 900)
    elapsed = time.monotonic() - started

    result = _from_whisper_json(
        read_json(raw_json),
        engine=f"whisper.cpp/{cfg.whisper_model.stem}",
        locale=locale,
        audio_duration_s=duration_s,
        elapsed_s=elapsed,
    )
    result["language"] = language
    atomic_write_json(out, result)
    # The 16 kHz copy is derivable and large (~100 MB/hour/track). The raw
    # whisper JSON is small and stays for forensics.
    prepared.unlink(missing_ok=True)
    return result


def _from_whisper_json(raw: dict, *, engine: str, locale: str,
                       audio_duration_s: float, elapsed_s: float) -> dict:
    if "transcription" not in raw:
        # Not defensive noise: a whisper.cpp upgrade renaming this key would
        # otherwise yield zero segments, publish an empty note, archive it, and
        # lose a meeting with no error anywhere — the exact silent-omission
        # failure D-21 rejected SpeechAnalyzer for.
        raise ToolError("malformed whisper JSON: no 'transcription' key")

    segments: list[dict] = []
    dropped = 0
    for index, item in enumerate(raw["transcription"]):
        if not isinstance(item, dict) or not isinstance(item.get("text", ""), str):
            raise ToolError(f"malformed whisper JSON in segment {index}",
                            code="segment", segment=index)
        text = item.get("text", "").strip()
        if not text or text.lower() in _NOISE_SEGMENTS:
            continue
        if _is_artifact_line(text):
            dropped += 1
            continue
        try:
            start = item["offsets"]["from"] / 1000.0
            end = item["offsets"]["to"] / 1000.0
            words = _shift_into_segment(
                _words_from_tokens(item.get("tokens", [])), start, end)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ToolError(f"malformed whisper JSON in segment {index}",
                            code="segment", segment=index) from None
        segments.append({"start": start, "end": end, "text": text, "words": words})

    if dropped:
        log.info("dropped %d Whisper subtitle lines", dropped)

    return {
        "engine": engine,
        "locale": locale,
        "audio_duration_s": audio_duration_s,
        "elapsed_s": elapsed_s,
        "artifacts_dropped": dropped,
        "segments": segments,
    }


def _is_artifact_line(text: str) -> bool:
    """True when a segment is nothing but known Whisper subtitle boilerplate.

    Matching is whole-segment and repeat-tolerant: the model emits the phrase
    back to back ("... Radio-Canada ... Radio-Canada"), so each known phrase is
    removed and the segment is dropped only if nothing but punctuation is left.
    A real sentence that merely *mentions* one of these is never touched — this
    never edits a line, it only discards one entirely.
    """
    decomposed = unicodedata.normalize("NFD", text.casefold())
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    normalized = " ".join("".join(c if c.isalnum() else " " for c in stripped).split())
    if not normalized:
        return False
    for phrase in _ARTIFACT_LINES:
        normalized = normalized.replace(phrase, " ")
    return not normalized.strip()


def _words_from_tokens(tokens: list[dict]) -> list[dict]:
    """Assemble whisper's sub-word tokens into words.

    A token carrying a leading space opens a new word; anything else continues
    the current one ("Cyber" + "défense"). Confidence is the mean of the
    contributing tokens' probabilities.

    Stamps come out in whatever clock whisper used; `_shift_into_segment` is
    what puts them on the file's clock. This function makes no ordering promise
    beyond each word's own end >= its start.
    """
    words: list[dict] = []
    parts: list[str] = []
    probs: list[float] = []
    start = end = 0.0

    def flush() -> None:
        nonlocal parts, probs
        text = "".join(parts).strip()
        if text:
            words.append({
                "text": text,
                "start": start,
                "end": max(end, start),
                "confidence": round(sum(probs) / len(probs), 4) if probs else None,
            })
        parts, probs = [], []

    for token in tokens:
        text = token.get("text", "")
        if not text or text.startswith(_SPECIAL_PREFIXES):
            continue
        token_start = token["offsets"]["from"] / 1000.0
        token_end = token["offsets"]["to"] / 1000.0
        if text.startswith(" ") and parts:
            flush()
        if not parts:
            start = token_start
        end = token_end
        parts.append(text)
        if (p := token.get("p")) is not None:
            probs.append(float(p))
    flush()

    return words


def _shift_into_segment(words: list[dict], seg_start: float, seg_end: float) -> list[dict]:
    """Move token stamps onto the segment's clock, then clamp them into it.

    **whisper.cpp (verified on 1.9.2) remaps SEGMENT offsets out of VAD-filtered
    time but leaves TOKEN offsets in it.** On a file of 40 s silence followed by
    speech, the first segment reports `from: 40030` while its own first token
    reports `from: 60`. Believing the tokens puts every word — and therefore
    every `[HH:MM:SS]` in the note, every D-15 word stamp, and the cross-track
    sort order in merge() — early by the accumulated removed silence, growing
    through the meeting. It reads perfectly and is entirely wrong.

    The shift is exact at the segment boundary. A VAD gap falling *inside* a
    segment would leave residual drift, which the clamp bounds to that one
    segment rather than letting it accumulate.

    Re-verify on every whisper.cpp upgrade: if upstream starts remapping tokens
    too, `shift` goes to ~0 and this becomes a no-op rather than a corruption.
    """
    if not words:
        return words
    shift = seg_start - words[0]["start"]
    # Starts are forced non-decreasing so merge()'s sort is stable; ends are
    # deliberately NOT pushed past the next start — whisper's stamps do overlap
    # slightly and squeezing them would misreport word durations.
    previous_start = seg_start
    for word in words:
        word["start"] = min(max(word["start"] + shift, previous_start), seg_end)
        word["end"] = min(max(word["end"] + shift, word["start"]), seg_end)
        previous_start = word["start"]
    return words
