"""Transcript sanity checks that run regardless of engine.

Whisper's characteristic failure is not a wrong word, it is a *loop*: one
sentence emitted over and over, reading as fluent prose. On the D-21 corpus,
default large-v3 emitted a single sentence 45 times covering 1231 s — 38% of a
54-minute meeting — with VAD enabled. That is unpublishable, and unlike a
misheard word it is trivially detectable, which is the whole argument for
preferring an engine that fabricates over one that silently omits (D-21).

Thresholds are set from measured runs, not taste:

* clean turbo run: one 6-word line repeated 3x, 1 s of timeline (0.03%)
* clean SpeechAnalyzer run: no identical repeats at all
* looping large-v3 run: 45x, 1231 s (38%)

so "3 repeats of a short line" must pass and the loop must fail.
"""

from __future__ import annotations

from collections import Counter

# A line must be this long before repetition is suspicious. Short lines
# genuinely recur in speech: "d'accord", "oui oui", "il n'y a pas de souci".
MIN_WORDS = 5
# One line repeating this many times is a loop at any duration.
MAX_REPEATS = 8
# Or: this share of the meeting's timeline occupied by repeated lines.
MAX_SPAN_FRACTION = 0.05


def find_repetition(segments: list[dict], audio_duration_s: float) -> dict | None:
    """Return a finding if the transcript looks looped, else None."""
    counts = Counter(
        text for segment in segments
        if len((text := segment.get("text", "").strip()).split()) >= MIN_WORDS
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

    if worst_count < MAX_REPEATS and fraction <= MAX_SPAN_FRACTION:
        return None

    return {
        "repeats": worst_count,
        "text": worst_text[:200],
        "span_s": round(span, 1),
        "span_fraction": round(fraction, 4),
        "distinct_repeated_lines": len(repeated),
    }


def describe(finding: dict) -> str:
    return (
        f"transcript looks looped: {finding['repeats']}x "
        f"{finding['text']!r} — repeated lines cover {finding['span_s']}s "
        f"({finding['span_fraction']:.0%} of the audio)"
    )
