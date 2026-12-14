"""Diarization: label assignment mechanics and the never-block contract."""

import json
import sys
import types

import numpy as np

from tests.conftest import make_job

from scribe_pipeline import stages
from scribe_pipeline.diarize import assign_speakers, label_segments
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

    def test_long_turn_does_not_swallow_overlapping_short_turns(self):
        """Regression, 2026-09-17 interview: pyannote emitted S1 2.39-72.32
        around short S2 turns. Max-absolute-overlap gave every line to S1
        (91/9 split on a 50/50 conversation)."""
        turns = [
            {"start": 2.39, "end": 72.32, "speaker": "S1"},
            {"start": 13.01, "end": 13.68, "speaker": "S2"},
            {"start": 14.93, "end": 15.52, "speaker": "S2"},
            {"start": 31.94, "end": 33.46, "speaker": "S2"},
        ]
        segments = [
            seg(3.78, 12.5),    # only S1 there
            seg(12.9, 13.7),    # the S2 question
            seg(14.9, 15.6),    # S2 again
            seg(16.0, 31.0),    # S1 answers
            seg(31.9, 33.5),    # S2
        ]
        assert label_segments(segments, turns) == 5
        assert [s["label"] for s in segments] == ["S1", "S2", "S2", "S1", "S2"]

    def test_sentence_aligned_turns_map_exactly(self):
        """The D-21 engine emits one turn per sentence; each sentence must get
        its own turn's label even where neighbours abut."""
        turns = [{"start": 0.0, "end": 1.5, "speaker": "S1"},
                 {"start": 1.5, "end": 1.9, "speaker": "S2"},
                 {"start": 1.9, "end": 6.0, "speaker": "S1"}]
        segments = [seg(0.0, 1.5), seg(1.5, 1.9), seg(1.9, 6.0)]
        label_segments(segments, turns)
        assert [s["label"] for s in segments] == ["S1", "S2", "S1"]

    def test_short_segment_inside_long_one_prefers_its_own_turn(self):
        """Max-overlap ties here and keeps whichever turn came first."""
        turns = [{"start": 0.0, "end": 10.0, "speaker": "S1"},
                 {"start": 4.0, "end": 5.0, "speaker": "S2"}]
        segments = [seg(4.0, 5.0)]
        label_segments(segments, turns)
        assert segments[0]["label"] == "S2"

    def test_zero_length_segment_takes_its_exact_turn(self):
        turns = [{"start": 3.0, "end": 3.0, "speaker": "S2"},
                 {"start": 0.0, "end": 9.0, "speaker": "S1"}]
        segments = [seg(3.0, 3.0)]
        assert label_segments(segments, turns) == 1
        assert segments[0]["label"] == "S2"


def two_voice_embeddings(pattern, dim=16, noise=0.25, seed=0):
    """Rows near one of two orthogonal-ish voice prints, in `pattern` order."""
    rng = np.random.default_rng(seed)
    voices = rng.normal(size=(2, dim))
    return np.stack([voices[v] + noise * rng.normal(size=dim) for v in pattern])


class TestAssignSpeakers:
    def test_alternating_voices_separate(self):
        pattern = [1, 0, 0, 1, 0, 1, 1, 1, 0, 0, 1, 0] * 5
        labels = assign_speakers(two_voice_embeddings(pattern), 2)
        # first voice heard is S1, whichever cluster index it got
        expected = ["S1" if v == pattern[0] else "S2" for v in pattern]
        assert labels == expected

    def test_noisy_rows_excluded_from_fit_cannot_flip_the_partition(self):
        """D-21: a few outlier rows (sub-second sentences) captured a centroid
        and scrambled a whole interview. Rows outside `fit` are only assigned."""
        pattern = [0, 1] * 20
        clean = two_voice_embeddings(pattern)
        rng = np.random.default_rng(1)
        third_voice = rng.normal(size=clean.shape[1])
        outliers = third_voice + 0.1 * rng.normal(size=(5, clean.shape[1]))
        emb = np.vstack([clean, outliers])
        fit = np.array([True] * len(clean) + [False] * 5)
        expected = ["S1" if v == pattern[0] else "S2" for v in pattern]
        assert assign_speakers(emb, 2, fit=fit)[:len(clean)] == expected
        # without the mask the outliers take a whole cluster
        assert assign_speakers(emb, 2)[:len(clean)] != expected

    def test_fit_mask_too_small_falls_back_to_all_rows(self):
        emb = two_voice_embeddings([0, 1, 0, 1])
        fit = np.array([True, False, False, False])
        assert assign_speakers(emb, 2, fit=fit) == ["S1", "S2", "S1", "S2"]

    def test_unbalanced_talk_time_still_splits(self):
        pattern = [0] * 40 + [1] * 4
        labels = assign_speakers(two_voice_embeddings(pattern), 2)
        assert labels == ["S1"] * 40 + ["S2"] * 4

    def test_k_capped_and_edge_cases(self):
        emb = two_voice_embeddings([0])
        assert assign_speakers(emb, 3) == ["S1"]
        assert assign_speakers(two_voice_embeddings([0, 1]), 1) == ["S1", "S1"]
        assert assign_speakers(np.zeros((0, 16)), 2) == []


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
        job.work.mkdir(exist_ok=True)
        (job.work / "transcript-single.json").write_text(json.dumps({
            "segments": [seg(1.0, 4.0, "Bonjour.")]}))
        object.__setattr__(cfg, "diarize_models_dir", cfg.state_dir / "nope")
        result = diarize(cfg, job)  # models missing -> DiarizationError inside
        assert result["skipped"].startswith("failed:")
        assert "model missing" in result["skipped"]

    def test_rerun_removes_stale_turns(self, cfg):
        """A failed or disabled re-run must not leave old labels for merge."""
        job = make_job(cfg, meta_overrides={
            "tracks": [{"file": "mic.wav", "role": "single"}]})
        job.work.mkdir(exist_ok=True)
        (job.work / "diarization.json").write_text('{"turns": []}')
        object.__setattr__(cfg, "diarize_enabled", False)
        diarize(cfg, job)
        assert not (job.work / "diarization.json").exists()

    def test_embeds_the_sentences_merge_will_emit(self, cfg, monkeypatch):
        """diarize must hand the engine merge's sentence spans, and the turns it
        writes must label each merged sentence independently."""
        job = make_job(cfg, meta_overrides={
            "source": "usb", "num_speakers": 2,
            "tracks": [{"file": "mic.wav", "role": "single"}]})
        job.work.mkdir(exist_ok=True)
        two_sentences = {"start": 1.0, "end": 5.0, "text": "Tu viens ? Oui.", "words": [
            {"text": "Tu", "start": 1.0, "end": 1.4, "confidence": 1.0},
            {"text": "viens ?", "start": 1.4, "end": 2.0, "confidence": 1.0},
            {"text": "Oui.", "start": 4.2, "end": 5.0, "confidence": 1.0}]}
        (job.work / "transcript-single.json").write_text(json.dumps({
            "engine": "apple-speechanalyzer", "locale": "fr_FR",
            "audio_duration_s": 30.0, "elapsed_s": 1.0,
            "segments": [two_sentences, seg(6.0, 9.0, "Merci.")],
        }))
        seen = {}

        def fake_engine(cfg, audio, spans, num_speakers):
            seen.update(audio=audio, spans=spans, num_speakers=num_speakers)
            return [{"start": a, "end": b, "speaker": sp}
                    for (a, b), sp in zip(spans, ["S1", "S2", "S1"])]

        monkeypatch.setattr("scribe_pipeline.diarize.run_diarization", fake_engine)
        result = stages.diarize(cfg, job)
        assert result == {"turns": 3, "num_speakers": 2}
        assert seen["spans"] == [(1.0, 2.0), (4.2, 5.0), (6.0, 9.0)]
        assert seen["audio"] == job.path / "mic.wav"

        merge(cfg, job)
        merged = json.loads((job.work / "merged.json").read_text())["segments"]
        assert [(s["text"], s["label"]) for s in merged] == [
            ("Tu viens ?", "S1"), ("Oui.", "S2"), ("Merci.", "S1")]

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


class TestRunDiarization:
    """The real engine wrapper, with ffmpeg and sherpa-onnx faked: which spans
    get embedded, which window they get, and what comes back."""

    def fake_engine(self, cfg, monkeypatch, seconds, embed):
        from scribe_pipeline import diarize as mod

        model_dir = cfg.state_dir / "models"
        model_dir.mkdir(parents=True)
        (model_dir / cfg.diarize_embedding_model).write_bytes(b"onnx")
        object.__setattr__(cfg, "diarize_models_dir", model_dir)

        audio = np.arange(int(seconds * mod.SAMPLE_RATE), dtype=np.float32)
        def fake_blocks(cmd, *, block_bytes, **kwargs):
            raw = audio.tobytes()
            for offset in range(0, len(raw), block_bytes):
                yield raw[offset:offset + block_bytes]

        monkeypatch.setattr(mod, "audio_blocks", fake_blocks)

        windows = []

        class Stream:
            def accept_waveform(self, rate, samples):
                self.samples = samples

            def input_finished(self):
                pass

        class Extractor:
            def __init__(self, config):
                pass

            def create_stream(self):
                return Stream()

            def is_ready(self, stream):
                return len(stream.samples) > 0

            def compute(self, stream):
                first, last = stream.samples[0], stream.samples[-1]
                windows.append((first / mod.SAMPLE_RATE, (last + 1) / mod.SAMPLE_RATE))
                return embed(first / mod.SAMPLE_RATE)

        fake = types.SimpleNamespace(SpeakerEmbeddingExtractor=Extractor,
                                     SpeakerEmbeddingExtractorConfig=lambda **kw: kw)
        monkeypatch.setitem(sys.modules, "sherpa_onnx", fake)
        return mod.run_diarization, windows

    def test_spans_come_back_unwidened_and_out_of_audio_spans_drop(self, cfg, monkeypatch):
        voices = {True: [1.0, 0.0, 0.0], False: [0.0, 1.0, 0.0]}
        run, windows = self.fake_engine(
            cfg, monkeypatch, seconds=10.0,
            embed=lambda t: voices[t < 3.0 or 6.0 <= t < 7.0])
        spans = [(0.0, 2.0), (3.0, 3.2), (4.0, 5.5), (6.0, 7.0), (12.0, 13.0)]
        turns = run(cfg, cfg.state_dir / "a.wav", spans, 2)
        assert [(t["start"], t["end"]) for t in turns] == spans[:4]  # 12-13 s is past the audio
        assert [t["speaker"] for t in turns] == ["S1", "S2", "S2", "S1"]
        assert windows[1] == (3.0, 3.6)  # the 0.2 s sentence was embedded over 0.6 s

    def test_empty_span_is_never_embedded(self, cfg, monkeypatch):
        """An empty span is widened into the NEXT speaker's audio, so it must
        not be embedded at all. whisper produces one two ways — a zero-duration
        token that is a whole sentence, and words the clamp collapsed onto
        `seg_end`; see the guard's comment and
        `test_engines.test_a_zero_duration_token_makes_an_empty_sentence_span`
        for the live producer. Unmeasured on real meetings (0 of 1218 segments),
        because the forward widening was justified on SpeechAnalyzer spans
        (D-21), where a short span is a real short utterance."""
        run, windows = self.fake_engine(
            cfg, monkeypatch, seconds=10.0, embed=lambda t: [1.0, t, 0.0])
        turns = run(cfg, cfg.state_dir / "a.wav", [(0.0, 1.0), (4.0, 4.0), (5.0, 6.0)], 2)
        assert windows == [(0.0, 1.0), (5.0, 6.0)]  # not (4.0, 4.6)
        assert [(t["start"], t["end"]) for t in turns] == [(0.0, 1.0), (5.0, 6.0)]
        # Dropping a row renumbers the survivors (labels are first-appearance
        # order, D-21), so the skip is not inert on a job that has one.
        assert [t["speaker"] for t in turns] == ["S1", "S2"]

    def test_non_finite_embedding_is_dropped(self, cfg, monkeypatch):
        run, _ = self.fake_engine(
            cfg, monkeypatch, seconds=10.0,
            embed=lambda t: [float("nan")] * 3 if t == 2.0 else [1.0, t, 0.0])
        turns = run(cfg, cfg.state_dir / "a.wav", [(0.0, 1.0), (2.0, 3.0), (4.0, 5.0)], 2)
        assert [(t["start"], t["end"]) for t in turns] == [(0.0, 1.0), (4.0, 5.0)]
