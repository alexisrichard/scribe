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
* **count** — a substantial line (≥5 words) repeated ≥8 times *and* occupying
  at least a minute. Catches a loop that does not dominate the timeline.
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

A short local loop is not a failed job. Job `2026-10-01T135407Z-iyff0y` (2 h 56
min, Teams) had one hiccup: "Il t'a plu pour le chicha du charbon." ×5 and then
"Il t'a plu pour le charbon." ×8, back to back, 14 s in all. The count rule
without a span condition sent the whole meeting to failed/ for 0.1% of its
audio. Such a run is now *marked* instead: `find_loop_runs` names every copy
after the first in a run of ≥3 identical ≥5-word lines back to back, and merge
tags those copies `loop: true` so render omits them. Nothing is deleted from
transcript.json (the D-25 rule for heuristics).
"""

from __future__ import annotations

from collections import Counter

# A line must be this long before a mere handful of repeats is suspicious.
# Short lines genuinely recur in speech: "d'accord", "oui oui", "voilà".
MIN_WORDS = 5
# A substantial line repeating this often is a loop — when it also occupies
# LOOP_SPAN_S. A shorter run is marked by `find_loop_runs`, not failed.
MAX_REPEATS = 8
# A flood is many repeats AND real time occupied. Real speech reaches 26
# identical lines in an hour (measured); it does not spend a minute on them.
FLOOD_REPEATS = 25
# The time one line must occupy before it fails a job, for both rules above.
LOOP_SPAN_S = 60.0
# This many identical substantial lines back to back is a local loop: real
# speech does not say the same five-word sentence three times in a row.
RUN_LENGTH = 3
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

    line_spans = Counter()
    for segment in segments:
        text = segment.get("text", "").strip()
        if text in repeated:
            line_spans[text] += segment["end"] - segment["start"]
    span = sum(line_spans.values())
    fraction = span / audio_duration_s if audio_duration_s > 0 else 0.0

    # Every line is judged, not only the most repeated one: a frequent short
    # line must not hide a less frequent one that holds a minute of the audio.
    def worst(min_repeats: int, min_words: int) -> tuple[str, int, float] | None:
        hits = [(text, n, line_spans[text]) for text, n in repeated.items()
                if n >= min_repeats and len(text.split()) >= min_words
                and line_spans[text] >= LOOP_SPAN_S]
        return max(hits, key=lambda hit: (hit[1], hit[2]), default=None)

    if hit := worst(FLOOD_REPEATS, 0):
        rule = "flood"
    elif hit := worst(MAX_REPEATS, MIN_WORDS):
        rule = "count"
    elif fraction > MAX_SPAN_FRACTION:
        rule = "coverage"
        top = max(repeated, key=repeated.get)
        hit = (top, repeated[top], line_spans[top])
    else:
        return None
    worst_text, worst_count, worst_span = hit

    return {
        "rule": rule,
        "repeats": worst_count,
        "worst_line_span_s": round(worst_span, 1),
        "text": worst_text[:200],
        "span_s": round(span, 1),
        "span_fraction": round(fraction, 4),
        "distinct_repeated_lines": len(repeated),
    }


def find_loop_runs(segments: list[dict]) -> list[int]:
    """Indices of the segments that repeat a local loop's first line.

    A run is `RUN_LENGTH` or more consecutive segments with identical text of
    at least `MIN_WORDS` words. The first segment of a run is real content or
    the best guess at it, so it is not returned; every later copy is.
    """
    flagged: list[int] = []
    run_start = 0
    for index in range(1, len(segments) + 1):
        if (index < len(segments)
                and segments[index].get("text", "").strip()
                == segments[run_start].get("text", "").strip()):
            continue
        text = segments[run_start].get("text", "").strip()
        if index - run_start >= RUN_LENGTH and len(text.split()) >= MIN_WORDS:
            flagged.extend(range(run_start + 1, index))
        run_start = index
    return flagged


def describe(finding: dict) -> str:
    return (
        f"transcript looks looped ({finding['rule']}): {finding['repeats']}x "
        f"{finding['text']!r} — repeated lines cover {finding['span_s']}s "
        f"({finding['span_fraction']:.0%} of the audio)"
    )
