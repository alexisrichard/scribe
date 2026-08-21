"""Transcript sanity checks that run regardless of engine.

Whisper's characteristic failure is not a wrong word, it is a *loop*: one line
emitted over and over, reading as fluent prose. On the D-21 corpus, default
large-v3 emitted a single sentence 45 times covering 1231 s — 38% of a
54-minute meeting — with VAD enabled. That is unpublishable, and unlike a
misheard word it is trivially detectable, which is the whole argument for
preferring an engine that fabricates over one that silently omits (D-21).

Three rules, because one shape of loop does not cover the failure:

* **flood** — an identical line repeated absurdly often *and* occupying real
  time. Catches the canonical French Whisper hallucination "Sous-titrage
  Société Radio-Canada" and bare "Merci." repeats, which are too short for a
  word-count rule to see. The span condition is not optional: whisper's French
  segmentation is fine enough that discourse markers become standalone
  identical segments — the calibration meeting has "Donc," 24 times — so count
  alone puts a clean meeting one occurrence away from failed/.
* **count** — a substantial line (≥5 words) repeated ≥8 times. Catches a loop
  that does not dominate the timeline.
* **coverage** — repeated lines occupying more than a fifth of the meeting,
  whatever their length.

Thresholds come from measured runs, not taste:

Real speech, measured on the archive — all must pass:

* turbo on the 54-min French call: "Donc," ×24 / 5.1 s, "voilà," ×18 / 5.5 s,
  "voilà" ×15 / 12.3 s — the busiest real line occupies **12 s**
* SpeechAnalyzer on the same call: "D'accord." ×3; on the 58-min English call,
  sentence-granularity "Okay." ×26 / ~13 s — real speech does cross 25 repeats
* genuine backchannel: "oui oui oui tout à fait" ×3 in a 120 s job (7.5%)

Loops, all must fail:

* large-v3 on the same French call: ×45, **1231 s** (38%)
* "Sous-titrage Société Radio-Canada" ×200, 1600 s
* "Merci." ×400, 120 s

Span is what separates the classes — two orders of magnitude, with ≥10× margin
on both sides of the 60 s line. Count alone does not separate them.
"""

from __future__ import annotations

from collections import Counter

# A line must be this long before a mere handful of repeats is suspicious.
# Short lines genuinely recur in speech: "d'accord", "oui oui", "voilà".
MIN_WORDS = 5
# A substantial line repeating this often is a loop at any duration.
MAX_REPEATS = 8
# A flood is many repeats AND real time occupied. Real speech reaches 26
# identical lines in an hour (measured); it does not spend a minute on them.
FLOOD_REPEATS = 25
FLOOD_SPAN_S = 60.0
# Or: this share of the meeting's timeline occupied by repeated lines. Set well
# above the measured false-positive case (7.5%) and well below the real one (38%).
MAX_SPAN_FRACTION = 0.20
# Below this, a line has to be punctuation or noise, not a claim about speech.
MIN_CHARS = 3


def find_repetition(segments: list[dict], audio_duration_s: float) -> dict | None:
    """Return a finding if the transcript looks looped, else None."""
    counts = Counter(
        text for segment in segments
        if len(text := segment.get("text", "").strip()) >= MIN_CHARS
    )
    repeated = {text: n for text, n in counts.items() if n >= 3}
    if not repeated:
        return None

    span = sum(
        segment["end"] - segment["start"]
        for segment in segments
        if segment.get("text", "").strip() in repeated
    )
    fraction = span / audio_duration_s if audio_duration_s > 0 else 0.0
    worst_text, worst_count = max(repeated.items(), key=lambda item: item[1])
    substantial = max(
        ((text, n) for text, n in repeated.items() if len(text.split()) >= MIN_WORDS),
        key=lambda item: item[1], default=(None, 0),
    )

    worst_span = sum(
        segment["end"] - segment["start"]
        for segment in segments
        if segment.get("text", "").strip() == worst_text
    )
    if worst_count >= FLOOD_REPEATS and worst_span >= FLOOD_SPAN_S:
        rule = "flood"
    elif substantial[1] >= MAX_REPEATS:
        rule = "count"
        worst_text, worst_count = substantial
    elif fraction > MAX_SPAN_FRACTION:
        rule = "coverage"
    else:
        return None

    return {
        "rule": rule,
        "repeats": worst_count,
        "worst_line_span_s": round(worst_span, 1),
        "text": worst_text[:200],
        "span_s": round(span, 1),
        "span_fraction": round(fraction, 4),
        "distinct_repeated_lines": len(repeated),
    }


def describe(finding: dict) -> str:
    return (
        f"transcript looks looped ({finding['rule']}): {finding['repeats']}x "
        f"{finding['text']!r} — repeated lines cover {finding['span_s']}s "
        f"({finding['span_fraction']:.0%} of the audio)"
    )
