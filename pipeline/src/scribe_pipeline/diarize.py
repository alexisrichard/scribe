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

from collections.abc import Iterator
from contextlib import closing
import logging
from pathlib import Path

from .config import Config
from .recording import audio_blocks, require_idle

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


def _windows(blocks: Iterator[bytes], spans: list[tuple[float, float]]):
    """Read overlapping sentence windows in audio order, retaining the original index."""
    import numpy as np

    pcm = bytearray()
    offset = 0  # Absolute byte position of pcm[0] in the decoded track.
    for index in sorted(range(len(spans)), key=lambda i: spans[i][0]):
        start, end = spans[index]
        # An empty span has no speech. Widening it can capture the next speaker.
        if end <= start:
            continue
        first = max(0, int(start * SAMPLE_RATE)) * 4
        stop = int(max(end, start + MIN_WINDOW_S) * SAMPLE_RATE) * 4
        # The next window cannot start earlier. Drop gaps as we read them.
        drop = min(len(pcm), first - offset)
        del pcm[:drop]
        offset += drop
        while offset + len(pcm) < stop:
            block = next(blocks, None)
            if block is None:
                break
            skip = min(len(block), first - offset)
            pcm.extend(block[skip:])
            offset += skip
        if pcm and offset == first:
            # Give the extractor a separate slice so the next read can resize pcm.
            yield index, np.frombuffer(pcm[:stop - first], dtype="<f4")
    # Read through EOF to check the decoder exit status.
    for _ in blocks:
        pass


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

    require_idle(cfg)
    if not spans:
        return []
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(embedding_model), num_threads=4))
    cmd = [cfg.tool_ffmpeg, "-loglevel", "error", "-i", str(audio),
           "-ar", str(SAMPLE_RATE), "-ac", "1", "-f", "f32le", "-"]
    rows = {}
    with closing(audio_blocks(cmd, cfg=cfg, block_bytes=SAMPLE_RATE * 4, timeout_s=600)) as blocks:
        for index, window in _windows(blocks, spans):
            require_idle(cfg)
            stream = extractor.create_stream()
            stream.accept_waveform(SAMPLE_RATE, window)
            stream.input_finished()
            if not extractor.is_ready(stream):
                continue
            embedding = np.asarray(extractor.compute(stream), dtype=np.float32)
            if np.all(np.isfinite(embedding)):
                rows[index] = embedding
    # Keep clustering and speaker numbering in the original transcript order.
    order = sorted(rows)
    kept = [spans[index] for index in order]
    embeddings = [rows[index] for index in order]
    if len(kept) < len(spans):
        # The only signal that this fired. A whisper.cpp upgrade moving the
        # token time-base again shows up here as quietly fewer labels, never
        # as a failure — diarization is fail-open by design (D-20).
        log.info("diarization embedded %d of %d spans; the rest were empty, past "
                 "the audio, or gave no usable embedding", len(kept), len(spans))
    if not kept:
        return []

    fit = np.array([end - start >= MIN_WINDOW_S for start, end in kept])
    require_idle(cfg)
    speakers = assign_speakers(np.stack(embeddings), num_speakers, fit=fit, cfg=cfg)
    # The original span, not the widened window: merge matches sentences on it.
    return [{"start": start, "end": end, "speaker": speaker}
            for (start, end), speaker in zip(kept, speakers)]


def assign_speakers(embeddings, num_speakers: int, fit=None, max_iter: int = 100,
                    *, cfg: Config | None = None) -> list[str]:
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
        if cfg is not None:
            require_idle(cfg)
        nearest = np.max(points @ points[seeds].T, axis=1)
        seeds.append(int(np.argmin(nearest)))
    centroids = points[seeds]

    assignment = np.argmax(points @ centroids.T, axis=1)
    for _ in range(max_iter):
        if cfg is not None:
            require_idle(cfg)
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
    exact = {}
    for turn in turns:
        # Keep the first match, including zero-length turns from old jobs.
        exact.setdefault((turn["start"], turn["end"]), turn["speaker"])
    labelled = 0
    for segment in segments:
        key = (segment["start"], segment["end"])
        if key in exact:
            segment["label"] = exact[key]
            labelled += 1
            continue
        best_label, best_score = None, 0.0
        for turn in turns:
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
