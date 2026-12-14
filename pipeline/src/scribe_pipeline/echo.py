"""Acoustic crosstalk suppression for dual-track jobs (D-25).

When the meeting plays through speakers rather than headphones, the far end
reaches BOTH tracks: cleanly through the process tap (`sys`), and again through
the air into the microphone (`mic`). Both are transcribed, so every remote
utterance appears twice — once as "Them", once as a garbled "Me" — and the role
labels D-13 treats as ground truth stop being true.

Measured on a real 35-minute Teams call (2026-09-22, job …-0ujsip): 75% of
substantial `sys` segments had a near-duplicate in `mic`, and 22% of the `mic`
track was echo.

## Why two signals rather than one

**Text alone is not enough.** It cannot tell "the speaker bled into my mic"
from "I repeated back what he just said", which is an ordinary thing to do in a
meeting. On that recording a text-only rule would have deleted
"pour ETUS pour moi c'est un truc à part" — Alexis's own words, 0.97 similar to
a line Gizzi had just spoken.

**Timing alone is not enough either.** The acoustic delay is ~20 ms (confirmed
twice: the global envelope correlation peaks at +0.02 s, and the median text
delta is +0.02 s). But whisper's *segment boundaries* are not utterance
boundaries, so the apparent offset ranges over ±7 s and the echo copy often
appears to start BEFORE its own source. "An echo cannot precede its source" is
true of the audio and useless on the segments.

So we require agreement between two independent signals:

1. **Text** — the mic segment closely matches a nearby sys segment. High recall.
2. **Audio** — the mic carries no real energy while the tap is *silent*. This is
   the physical test text cannot do: your voice exists when the far end is quiet,
   an echo cannot. It is the veto.

Suppress only when text says duplicate AND audio finds no independent voice.

Nothing is deleted: suppressed sentences stay in `transcript.json` with
`echo: true` and are omitted from the rendered note.
"""

from __future__ import annotations

import difflib
import logging
import re

from .config import Config
from .jobs import Job
from .recording import audio_blocks, require_idle

log = logging.getLogger("scribe")

# 20 ms envelope frames. Fine enough to see a syllable, coarse enough that a
# 35-minute meeting is ~100k floats.
FRAME = 320
RATE = 16_000
FPS = RATE // FRAME

# A sys segment is "active" when it is 12 dB above its own noise floor. The
# floor is measured per job rather than assumed: it is -73 dBFS on a clean tap
# and much higher on a noisy one.
FLOOR_PERCENTILE = 20
ACTIVE_MARGIN_DB = 12.0

_PUNCT = re.compile(r"[^a-z0-9 ]")


def _normalise(text: str) -> str:
    return _PUNCT.sub("", text.lower()).strip()


def _envelope(cfg: Config, path):
    """Keep 20 ms RMS values and only four seconds of decoded PCM at a time."""
    import numpy as np

    cmd = [cfg.tool_ffmpeg, "-v", "error", "-i", str(path),
           "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    values = []
    for raw in audio_blocks(cmd, cfg=cfg, block_bytes=200 * FRAME * 2, timeout_s=600):
        # Buffered reads fill each block except at EOF. Drop only the final
        # partial frame, as in the full-track calculation.
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        frames = x[:len(x) // FRAME * FRAME].reshape(-1, FRAME)
        if frames.size:
            values.append(np.sqrt((frames * frames).mean(axis=1) + 1e-12))
    return np.concatenate(values) if values else np.empty(0, dtype=np.float32)


def detect(cfg: Config, job: Job, meta: dict) -> dict:
    """Returns {"suppressed": [[start, end], …], "checked": n, "vetoed": n}.

    Spans are mic-segment time ranges whose sentences merge should mark.
    """
    import numpy as np

    roles = {t["role"]: t["file"] for t in meta["tracks"]}
    if "mic" not in roles or "sys" not in roles:
        return {"skipped": "not a dual-track job"}

    from .util import read_json
    mic_segments = read_json(job.work / "transcript-mic.json")["segments"]
    sys_segments = read_json(job.work / "transcript-sys.json")["segments"]
    if not mic_segments or not sys_segments:
        return {"skipped": "a track produced no segments"}

    require_idle(cfg)
    mic_env = _envelope(cfg, job.path / roles["mic"])
    require_idle(cfg)
    sys_env = _envelope(cfg, job.path / roles["sys"])
    n = min(len(mic_env), len(sys_env))
    if n == 0:
        return {"skipped": "no audio to measure"}
    mic_env, sys_env = mic_env[:n], sys_env[:n]

    floor = float(np.percentile(sys_env, FLOOR_PERCENTILE))
    active = sys_env > (floor * 10 ** (ACTIVE_MARGIN_DB / 20))
    if not active.any():
        return {"skipped": "tap is silent throughout — nothing to echo"}

    suppressed: list[list[float]] = []
    checked = vetoed = 0
    for segment in mic_segments:
        require_idle(cfg)
        text = _normalise(segment.get("text", ""))
        if len(text) < cfg.echo_min_chars:
            continue
        best = 0.0
        for other in sys_segments:
            if abs(other["start"] - segment["start"]) > cfg.echo_window_s:
                continue
            candidate = _normalise(other.get("text", ""))
            if len(candidate) < cfg.echo_min_chars:
                continue
            ratio = difflib.SequenceMatcher(None, text, candidate).ratio()
            if ratio > best:
                best = ratio
        if best < cfg.echo_similarity:
            continue
        checked += 1

        # The veto: did the microphone carry real energy while the tap was quiet?
        a = max(0, int(segment["start"] * FPS))
        b = min(n, int(segment["end"] * FPS))
        if b - a < FPS // 2:          # under 0.5 s — too short to judge, keep it
            vetoed += 1
            continue
        quiet = ~active[a:b]
        if quiet.sum() < 5:
            # The tap never went quiet inside this span, so there is no window in
            # which an independent voice could have shown itself. No evidence
            # against echo, and the text already says duplicate.
            suppressed.append([segment["start"], segment["end"]])
            continue
        solo = float(mic_env[a:b][quiet].mean() / (mic_env[a:b].mean() + 1e-12))
        if solo >= cfg.echo_solo_ratio:
            vetoed += 1                # you spoke here; it only reads like a duplicate
        else:
            suppressed.append([segment["start"], segment["end"]])

    return {"suppressed": suppressed, "duplicates": checked, "vetoed": vetoed}
