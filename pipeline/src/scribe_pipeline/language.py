"""Language detection with a confidence floor (D-20).

D-10 stands: transcription always runs with a pinned language. What this module
does is *choose* that pin measurably when the human didn't: transcribe a short
sample in every configured locale and compare the engine's own word-confidence.
Accept only a clear winner above a floor, clear by margin or by word count (D-28);
otherwise refuse loudly and ask for an explicit --language. Never a silent guess.
"""

from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path

from .config import Config
from .recording import run
from .util import ToolError

log = logging.getLogger("scribe")

# Three windows spread across the file, pooled into one sample: a single window
# is luck-dependent (one mumbled stretch sinks the score). Fractions skip the
# opening ("can you hear me") and the wrap-up.
SAMPLE_WINDOWS = (0.15, 0.45, 0.75)
WINDOW_SECONDS = 40
MIN_WORDS = 25                 # fewer than this pooled = not enough signal
CONFIDENCE_FLOOR = 0.62        # winner must clear this…
MIN_MARGIN = 0.06              # …and beat the runner-up by this…
WORD_LEAD = 1.25               # …or lead on confidence AND words by this factor,
WORD_LEAD_MIN_WORDS = 100      # with at least this many words.
# Floors calibrated on the first two real meetings, pooled-window scores
# (fr thick accent: 0.89 vs 0.00; en Italian accent: 0.83 vs 0.69).
#
# WORD_LEAD (D-28): French speech scores near 0.1 in the en locale, but English
# speech keeps 0.64-0.76 in the fr locale, so an English meeting can miss
# MIN_MARGIN. The word count separates them: over 108 logged probes, the en/fr
# word ratio is at most 0.77 on a French meeting and at least 1.36 on an English
# one. The smallest winner this path decides has 101 words: below that, a word
# lead is a few words of noise, and a wrong pin carries no language_uncertain mark.
# tests/fixtures/language-scores.json replays every probe.


class LanguageDetectionError(Exception):
    """Detection was not confident enough. The caller must pin explicitly."""


def detect_language(cfg: Config, audio: Path) -> tuple[str, dict]:
    """Returns (language code, scores dict). Raises LanguageDetectionError when
    no candidate is a clear winner (see choose_language)."""
    from .util import ffprobe_duration_s

    duration = ffprobe_duration_s(cfg.tool_ffprobe, audio)
    if duration < 1.0:
        raise LanguageDetectionError(f"audio is {duration:.1f}s — nothing to detect from")

    # Short files get one whole-file window; fractional windows would overlap
    # and double-count the tail.
    if duration <= WINDOW_SECONDS * len(SAMPLE_WINDOWS) / 0.9:
        window_plan = [(0.0, duration)]
    else:
        window_plan = [(duration * f, WINDOW_SECONDS) for f in SAMPLE_WINDOWS]

    scores: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as tmp:
        windows = []
        for index, (offset, length) in enumerate(window_plan):
            window = Path(tmp) / f"win-{index}.wav"
            run([
                cfg.tool_ffmpeg, "-y", "-loglevel", "error",
                "-ss", f"{offset:.1f}", "-t", f"{length:.1f}",
                "-i", str(audio), "-ar", "16000", "-ac", "1", str(window),
            ], cfg=cfg, timeout_s=120)
            windows.append(window)

        concat_list = Path(tmp) / "windows.txt"
        concat_list.write_text("".join(f"file '{w}'\n" for w in windows))
        sample = Path(tmp) / "sample.wav"
        run([
            cfg.tool_ffmpeg, "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-c", "copy", str(sample),
        ], cfg=cfg, timeout_s=120)

        for language, locale in cfg.locales.items():
            out = Path(tmp) / f"probe-{language}.json"
            try:
                # Always SpeechAnalyzer, whatever [transcribe].engine says
                # (D-21): the scoring below is calibrated against its word
                # confidences, and whisper exposes no comparable per-locale
                # probe. bootstrap.sh provisions these models for both engines.
                # Same download allowance the transcribe stage gets: a cold
                # locale model may need fetching on first use.
                run([
                    cfg.tool_transcribe,
                    "--audio", str(sample),
                    "--locale", locale,
                    "--output", str(out),
                ], cfg=cfg, timeout_s=900)
            except ToolError as e:
                # Fail CLOSED: a dead probe must disqualify the detection, not
                # compete as a 0.0 score — else the surviving language "wins"
                # by walkover and a whole meeting gets pinned wrong.
                raise LanguageDetectionError(
                    f"probe for {locale} failed ({e}); pass --language explicitly"
                ) from e
            result = json.loads(out.read_text())
            words = [
                w for s in result["segments"] for w in s.get("words", [])
                if w.get("confidence") is not None
            ]
            mean = sum(w["confidence"] for w in words) / len(words) if words else 0.0
            scores[language] = {"mean_confidence": round(mean, 3), "words": len(words)}

    best_lang = choose_language(scores)
    log.info("language detected: %s (scores: %s)", best_lang, scores)
    return best_lang, scores


def choose_language(scores: dict[str, dict]) -> str:
    """Return the winning language, or raise LanguageDetectionError.

    `scores` maps a language to its {"mean_confidence", "words"} from the probes.
    """
    ranked = sorted(scores.items(), key=lambda kv: kv[1]["mean_confidence"], reverse=True)
    best_lang, best = ranked[0]
    runner_up = ranked[1][1]["mean_confidence"] if len(ranked) > 1 else 0.0
    margin = best["mean_confidence"] - runner_up
    most_other_words = max((s["words"] for _, s in ranked[1:]), default=0)
    word_lead = (margin > 0 and best["words"] >= WORD_LEAD_MIN_WORDS
                 and best["words"] >= WORD_LEAD * most_other_words)

    if best["words"] < MIN_WORDS:
        raise LanguageDetectionError(
            f"sample produced only {best['words']} words — not enough signal to detect a "
            f"language; pass --language explicitly (scores: {scores})"
        )
    if best["mean_confidence"] < CONFIDENCE_FLOOR or (margin < MIN_MARGIN and not word_lead):
        raise LanguageDetectionError(
            f"no clear winner (scores: {scores}); pass --language explicitly"
        )
    return best_lang
