"""Diarization: label assignment mechanics and the never-block contract."""

import json

from tests.conftest import make_job

from scribe_pipeline.diarize import label_segments
from scribe_pipeline.stages import diarize, merge


def seg(start, end, text="x"):
    return {"start": start, "end": end, "text": text,
            "words": [{"text": text, "start": start, "end": end, "confidence": 1.0}]}


class TestLabelSegments:
    TURNS = [
        {"start": 0.0, "end": 10.0, "speaker": "S1"},
        {"start": 10.5, "end": 20.0, "speaker": "S2"},
    ]

    def test_majority_overlap_wins(self):
        segments = [seg(1.0, 4.0), seg(9.0, 14.0), seg(11.0, 19.0)]
        labelled = label_segments(segments, self.TURNS)
        assert labelled == 3
        # 9-14 overlaps S1 by 1s and S2 by 3.5s -> S2
        assert [s["label"] for s in segments] == ["S1", "S2", "S2"]

    def test_no_overlap_stays_unlabelled(self):
        segments = [seg(25.0, 30.0)]
        segments[0]["label"] = None
        assert label_segments(segments, self.TURNS) == 0
        assert segments[0]["label"] is None

    def test_empty_turns(self):
        segments = [seg(1.0, 2.0)]
        assert label_segments(segments, []) == 0


class TestDiarizeStage:
    def test_dual_track_skips(self, cfg):
        job = make_job(cfg)  # mic + sys
        result = diarize(cfg, job)
        assert "ground truth" in result["skipped"]

    def test_disabled_skips(self, cfg):
        job = make_job(cfg, meta_overrides={
            "tracks": [{"file": "mic.wav", "role": "single"}]})
        object.__setattr__(cfg, "diarize_enabled", False)
        result = diarize(cfg, job)
        assert result["skipped"] == "disabled in config"

    def test_failure_never_blocks(self, cfg, monkeypatch):
        """Missing models / engine crash must degrade to unlabelled, not fail."""
        job = make_job(cfg, meta_overrides={
            "tracks": [{"file": "mic.wav", "role": "single"}]})
        object.__setattr__(cfg, "diarize_models_dir", cfg.state_dir / "nope")
        result = diarize(cfg, job)  # models missing -> DiarizationError inside
        assert result["skipped"].startswith("failed:")

    def test_merge_applies_labels_when_present(self, cfg):
        job = make_job(cfg, meta_overrides={
            "source": "usb",
            "tracks": [{"file": "mic.wav", "role": "single"}]})
        job.work.mkdir(exist_ok=True)
        (job.work / "transcript-single.json").write_text(json.dumps({
            "engine": "apple-speechanalyzer", "locale": "fr_FR",
            "audio_duration_s": 30.0, "elapsed_s": 1.0,
            "segments": [seg(1.0, 4.0, "Bonjour."), seg(12.0, 15.0, "Merci.")],
        }))
        (job.work / "diarization.json").write_text(json.dumps({
            "engine": "test", "num_speakers": 2,
            "turns": [{"start": 0.0, "end": 10.0, "speaker": "S1"},
                      {"start": 10.5, "end": 20.0, "speaker": "S2"}],
        }))
        result = merge(cfg, job)
        assert result["diarize_labelled"] == 2
        merged = json.loads((job.work / "merged.json").read_text())["segments"]
        assert [s["label"] for s in merged] == ["S1", "S2"]
