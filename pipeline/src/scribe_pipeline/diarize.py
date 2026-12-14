"""Speaker diarization for single-track jobs (D-20, D-21).

One speaker embedding per transcript sentence (sherpa-onnx extractor, ONNX
runtime, no PyTorch), then cosine k-means over those embeddings. Output is
neutral turn labels — S1, S2, … in order of first appearance — which the raw
transcript carries and the treatment layer maps to real people. Dual-track jobs
never come here: mic/sys roles are ground truth.

Why not pyannote turns (the D-20 design): its segmentation emits long turns of
one speaker that overlap short turns of the other (S1 2.4–72.3 s around a dozen
S2 turns), and no rule for mapping sentences onto overlapping turns recovers
from that — measured on a 14 min two-speaker interview, D-21. Embedding the
sentences directly skips the turn layer entirely. The embedding model is
config-pinned; titanet beat eres2net wherever both were measured.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from .config import Config

log = logging.getLogger("scribe")

SAMPLE_RATE = 16_000
# Sub-second sentences ("Oui.") give noisy embeddings. Their window is widened
# forward to this minimum, and they are assigned to clusters but never used to
# fit them: a few noisy rows flipped a whole partition in testing (D-21).
MIN_WINDOW_S = 0.6


class DiarizationError(Exception):
    pass


class MissingModel(DiarizationError):
    """The speaker model is unavailable."""


def run_diarization(cfg: Config, audio: Path, spans: list[tuple[float, float]],
                    num_speakers: int) -> list[dict]:
    """Label each (start, end) span. Returns turns aligned 1:1 with the spans
    that could be embedded: [{"start", "end", "speaker": "S1"}, ...]. Spans
    with no audio behind them — past the end of the file, or empty — are
    omitted and stay unlabelled downstream."""
    import numpy as np
    import sherpa_onnx

    embedding_model = cfg.diarize_models_dir / cfg.diarize_embedding_model
    if not embedding_model.exists():
        raise MissingModel("model missing")

    try:
        proc = subprocess.run(
            [cfg.tool_ffmpeg, "-loglevel", "error", "-i", str(audio),
             "-ar", str(SAMPLE_RATE), "-ac", "1", "-f", "f32le", "-"],
            capture_output=True, check=True, timeout=600,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        raise DiarizationError(f"audio decode failed: {e}") from e
    samples = np.frombuffer(proc.stdout, dtype=np.float32)

    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(embedding_model), num_threads=4))

    kept: list[tuple[float, float]] = []
    embeddings = []
    for start, end in spans:
        if end <= start:
            # A sentence whose words all carry one stamp. Two producers, both
            # whisper-only: a zero-duration token, which whisper emits at a
            # segment's start (D-21) and which is a whole sentence whenever
            # that sentence is one word ("Oui."); and trailing words that
            # `engines._shift_into_segment` clamped to (seg_end, seg_end).
            # Widening forward would embed the 0.6 s AFTER the sentence —
            # plausibly the next speaker. The widening below was justified on
            # SpeechAnalyzer spans, where a short span is a real short
            # utterance; an empty span is no utterance at all.
            continue
        window_end = max(end, start + MIN_WINDOW_S)
        window = samples[int(start * SAMPLE_RATE):int(window_end * SAMPLE_RATE)]
        stream = extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, window)
        stream.input_finished()
        if not extractor.is_ready(stream):  # span past the end of the audio
            continue
        embedding = np.asarray(extractor.compute(stream), dtype=np.float32)
        if not np.all(np.isfinite(embedding)):  # one NaN row would poison every centroid
            continue
        kept.append((start, end))
        embeddings.append(embedding)
    if len(kept) < len(spans):
        # The only signal that this fired. A whisper.cpp upgrade moving the
        # token time-base again shows up here as quietly fewer labels, never
        # as a failure — diarization is fail-open by design (D-20).
        log.info("diarization embedded %d of %d spans; the rest were empty, past "
                 "the audio, or gave no usable embedding", len(kept), len(spans))
    if not kept:
        return []

    fit = np.array([end - start >= MIN_WINDOW_S for start, end in kept])
    speakers = assign_speakers(np.stack(embeddings), num_speakers, fit=fit)
    # The original span, not the widened window: merge matches sentences on it.
    return [{"start": start, "end": end, "speaker": speaker}
            for (start, end), speaker in zip(kept, speakers)]


def assign_speakers(embeddings, num_speakers: int, fit=None, max_iter: int = 100) -> list[str]:
    """Cosine k-means with deterministic farthest-first seeding (same input,
    same labels — a resumed job must not reshuffle speakers). Centroids are
    fitted on the rows selected by the boolean mask `fit` (all rows if it
    selects fewer than k), then every row goes to its nearest centroid. Labels
    are S1, S2, … in order of first appearance. k is capped at the row count."""
    import numpy as np

    if len(embeddings) == 0:
        return []
    everything = embeddings / np.maximum(np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-12)
    k = max(1, min(num_speakers, len(everything)))
    points = everything
    if fit is not None and np.count_nonzero(fit) >= k:
        points = everything[np.asarray(fit, dtype=bool)]

    # Seed 1: the point least like the overall mean. Each further seed: the
    # point least like every seed so far.
    mean = points.mean(axis=0)
    seeds = [int(np.argmin(points @ mean))]
    while len(seeds) < k:
        nearest = np.max(points @ points[seeds].T, axis=1)
        seeds.append(int(np.argmin(nearest)))
    centroids = points[seeds]

    assignment = np.argmax(points @ centroids.T, axis=1)
    for _ in range(max_iter):
        centroids = np.stack([
            points[assignment == c].mean(axis=0) if np.any(assignment == c) else centroids[c]
            for c in range(k)
        ])
        centroids /= np.maximum(np.linalg.norm(centroids, axis=1, keepdims=True), 1e-12)
        updated = np.argmax(points @ centroids.T, axis=1)
        if np.array_equal(updated, assignment):
            break
        assignment = updated

    assignment = np.argmax(everything @ centroids.T, axis=1)
    label_of: dict[int, str] = {}
    for cluster in assignment:
        label_of.setdefault(int(cluster), f"S{len(label_of) + 1}")
    return [label_of[int(cluster)] for cluster in assignment]


def label_segments(segments: list[dict], turns: list[dict]) -> int:
    """Assign each transcript segment the speaker of the turn with the highest
    intersection-over-union; segments with no overlapping turn stay
    unlabelled. IoU rather than raw overlap so a very long turn cannot swallow
    the short turns it overlaps (turns from the pre-D-21 pyannote engine do
    overlap). Mutates segments (sets 'label'); returns how many got a label."""
    labelled = 0
    for segment in segments:
        best_label, best_score = None, 0.0
        for turn in turns:
            if (segment["start"], segment["end"]) == (turn["start"], turn["end"]):
                # The normal case (one turn per sentence), and the only way a
                # zero-length turn from a pre-guard run can still match.
                best_label = turn["speaker"]
                break
            overlap = min(segment["end"], turn["end"]) - max(segment["start"], turn["start"])
            if overlap <= 0:
                continue
            union = max(segment["end"], turn["end"]) - min(segment["start"], turn["start"])
            if overlap / union > best_score:
                best_label, best_score = turn["speaker"], overlap / union
        if best_label is not None:
            segment["label"] = best_label
            labelled += 1
    return labelled
