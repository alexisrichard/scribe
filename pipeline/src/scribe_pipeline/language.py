"""Language detection with a confidence floor (D-20).

D-10 stands: transcription always runs with a pinned language. What this module
does is *choose* that pin measurably when the human didn't: transcribe a short
sample in every configured locale and compare the engine's own word-confidence.
Accept only a clear winner above a floor; otherwise refuse loudly and ask for an
explicit --language. Never a silent guess.
"""

from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path

from .config import Config
from .util import ToolError, run

log = logging.getLogger("scribe")

# Three windows spread across the file, pooled into one sample: a single window
# is luck-dependent (one mumbled stretch sinks the score). Fractions skip the
# opening ("can you hear me") and the wrap-up.
SAMPLE_WINDOWS = (0.15, 0.45, 0.75)
WINDOW_SECONDS = 40
MIN_WORDS = 25                 # fewer than this pooled = not enough signal
CONFIDENCE_FLOOR = 0.62        # winner must clear this…
MIN_MARGIN = 0.06              # …and beat the runner-up by this.
# Floors calibrated on the first two real meetings (fr thick accent: 0.89 vs
# 0.04; en Italian accent: ~0.67 vs ~0.60) — n=2, revisit as data accumulates.


class LanguageDetectionError(Exception):
    """Detection was not confident enough. The caller must pin explicitly."""


def detect_language(cfg: Config, audio: Path) -> tuple[str, dict]:
    """Returns (language code, scores dict). Raises LanguageDetectionError when
    no candidate clears the floor with a clear margin."""
    from .util import ffprobe_duration_s

    duration = ffprobe_duration_s(cfg.tool_ffprobe, audio)

    scores: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as tmp:
        windows = []
        for index, fraction in enumerate(SAMPLE_WINDOWS):
            offset = duration * fraction
            if offset >= duration:
                continue
            length = min(WINDOW_SECONDS, duration - offset)
            window = Path(tmp) / f"win-{index}.wav"
            run([
                cfg.tool_ffmpeg, "-y", "-loglevel", "error",
                "-ss", f"{offset:.1f}", "-t", f"{length:.1f}",
                "-i", str(audio), "-ar", "16000", "-ac", "1", str(window),
            ], timeout_s=120)
            windows.append(window)

        concat_list = Path(tmp) / "windows.txt"
        concat_list.write_text("".join(f"file '{w}'\n" for w in windows))
        sample = Path(tmp) / "sample.wav"
        run([
            cfg.tool_ffmpeg, "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-c", "copy", str(sample),
        ], timeout_s=120)

        for language, locale in cfg.locales.items():
            out = Path(tmp) / f"probe-{language}.json"
            try:
                run([
                    cfg.tool_transcribe,
                    "--audio", str(sample),
                    "--locale", locale,
                    "--output", str(out),
                ], timeout_s=300)
            except ToolError as e:
                log.warning("language probe %s failed: %s", locale, e)
                scores[language] = {"mean_confidence": 0.0, "words": 0, "error": str(e)}
                continue
            result = json.loads(out.read_text())
            words = [
                w for s in result["segments"] for w in s.get("words", [])
                if w.get("confidence") is not None
            ]
            mean = sum(w["confidence"] for w in words) / len(words) if words else 0.0
            scores[language] = {"mean_confidence": round(mean, 3), "words": len(words)}

    ranked = sorted(scores.items(), key=lambda kv: kv[1]["mean_confidence"], reverse=True)
    best_lang, best = ranked[0]
    runner_up = ranked[1][1]["mean_confidence"] if len(ranked) > 1 else 0.0

    if best["words"] < MIN_WORDS:
        raise LanguageDetectionError(
            f"sample produced only {best['words']} words — not enough signal to detect a "
            f"language; pass --language explicitly (scores: {scores})"
        )
    if best["mean_confidence"] < CONFIDENCE_FLOOR or best["mean_confidence"] - runner_up < MIN_MARGIN:
        raise LanguageDetectionError(
            f"no clear winner (scores: {scores}); pass --language explicitly"
        )

    log.info("language detected: %s (scores: %s)", best_lang, scores)
    return best_lang, scores
