"""Transcript sanity checks that run regardless of engine.

Whisper's characteristic failure is not a wrong word, it is a *loop*: one line
emitted over and over, reading as fluent prose. On the D-21 corpus, default
large-v3 emitted a single sentence 45 times covering 1231 s — 38% of a
54-minute meeting — with VAD enabled. That is unpublishable, and unlike a
misheard word it is trivially detectable, which is the whole argument for
preferring an engine that fabricates over one that silently omits (D-21).

Three rules, because one shape of loop does not cover the failure:

* **flood** — any identical line repeated absurdly often. Catches the canonical
  French Whisper hallucination "Sous-titrage Société Radio-Canada" and bare
  "Merci." repeats, which are too short for a word-count rule to see.
* **count** — a substantial line (≥5 words) repeated ≥8 times. Catches a loop
  that does not dominate the timeline.
* **coverage** — repeated lines occupying more than a fifth of the meeting,
  whatever their length.

Thresholds come from measured runs, not taste:

* clean turbo run: one 6-word line ×3, 1 s of timeline (0.03%) — must pass
* clean SpeechAnalyzer run: no identical repeats at all — must pass
* genuine backchannel: "oui oui oui tout à fait" ×3 in a 120 s job (7.5%) — must pass
* looping large-v3 run: ×45, 1231 s (38%) — must fail
"""

from __future__ import annotations

from collections import Counter

# A line must be this long before a mere handful of repeats is suspicious.
# Short lines genuinely recur in speech: "d'accord", "oui oui", "voilà".
MIN_WORDS = 5
# A substantial line repeating this often is a loop at any duration.
MAX_REPEATS = 8
# Any line at all repeating this often is fabrication — real speech does not
# produce 25 byte-identical transcript lines.
FLOOD_REPEATS = 25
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

    if worst_count >= FLOOD_REPEATS:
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
