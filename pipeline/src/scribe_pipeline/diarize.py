"""Speaker diarization for single-track jobs (D-20).

sherpa-onnx (ONNX runtime, no PyTorch): pyannote segmentation 3.0 + NeMo titanet
speaker embeddings. Output is neutral turn labels — S1, S2, … in order of first
appearance — which the raw transcript carries and the treatment layer maps to
real people. Dual-track jobs never come here: mic/sys roles are ground truth.

Validated on the first two real meetings (phone room-audio): titanet separates
the speakers cleanly where the eres2net embedding collapsed to one cluster —
model choice matters and is config-pinned, not hardcoded.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from .config import Config
from .util import ToolError

log = logging.getLogger("scribe")

SAMPLE_RATE = 16_000


class DiarizationError(Exception):
    pass


def run_diarization(cfg: Config, audio: Path, num_speakers: int,
                    duration_s: float) -> list[dict]:
    """Returns turns: [{"start": s, "end": s, "speaker": "S1"}, ...] sorted by
    start, speakers numbered by first appearance."""
    import numpy as np
    import sherpa_onnx

    segmentation_model = cfg.diarize_models_dir / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
    embedding_model = cfg.diarize_models_dir / cfg.diarize_embedding_model
    for model in (segmentation_model, embedding_model):
        if not model.exists():
            raise DiarizationError(f"model missing: {model} — run bootstrap.sh")

    try:
        proc = subprocess.run(
            [cfg.tool_ffmpeg, "-loglevel", "error", "-i", str(audio),
             "-ar", str(SAMPLE_RATE), "-ac", "1", "-f", "f32le", "-"],
            capture_output=True, check=True, timeout=600,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        raise DiarizationError(f"audio decode failed: {e}") from e
    samples = np.frombuffer(proc.stdout, dtype=np.float32)

    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(segmentation_model)),
            num_threads=4,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(embedding_model), num_threads=4),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_speakers),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    engine = sherpa_onnx.OfflineSpeakerDiarization(config)
    if engine.sample_rate != SAMPLE_RATE:
        raise DiarizationError(f"engine expects {engine.sample_rate} Hz")

    result = engine.process(samples).sort_by_start_time()

    # Neutral labels in order of first appearance: the first voice heard is S1.
    label_of: dict[int, str] = {}
    turns = []
    for segment in result:
        if segment.speaker not in label_of:
            label_of[segment.speaker] = f"S{len(label_of) + 1}"
        turns.append({
            "start": round(segment.start, 2),
            "end": round(segment.end, 2),
            "speaker": label_of[segment.speaker],
        })
    return turns


def label_segments(segments: list[dict], turns: list[dict]) -> int:
    """Assign each transcript segment the speaker with the greatest time
    overlap; segments with no overlapping turn stay unlabelled. Mutates
    segments (sets 'label'); returns how many got a label."""
    labelled = 0
    for segment in segments:
        best_label, best_overlap = None, 0.0
        for turn in turns:
            overlap = min(segment["end"], turn["end"]) - max(segment["start"], turn["start"])
            if overlap > best_overlap:
                best_label, best_overlap = turn["speaker"], overlap
        if best_label is not None:
            segment["label"] = best_label
            labelled += 1
    return labelled
