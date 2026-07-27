"""Merge: sentence splitting and cross-track interleaving.

The one subtle invariant: every timestamp that comes out of merge must be a
timestamp that went in — original-audio time, never recomputed.
"""

import json

from scribe_pipeline.stages import _split_sentences, merge


def words(spec: list[tuple[str, float, float]]) -> list[dict]:
    return [{"text": t, "start": s, "end": e, "confidence": 1.0} for t, s, e in spec]


class TestSplitSentences:
    def test_splits_on_terminal_punctuation(self):
        segment = {
            "start": 0.0, "end": 6.0,
            "text": "Bonjour à tous. On commence ?",
            "words": words([("Bonjour", 0.0, 0.5), ("à", 0.5, 0.6), ("tous.", 0.6, 1.0),
                            ("On", 2.0, 2.2), ("commence ?", 2.2, 3.0)]),
        }
        result = _split_sentences(segment)
        assert [s["text"] for s in result] == ["Bonjour à tous.", "On commence ?"]
        assert result[0]["start"] == 0.0 and result[0]["end"] == 1.0
        assert result[1]["start"] == 2.0 and result[1]["end"] == 3.0

    def test_trailing_words_without_terminator_kept(self):
        segment = {
            "start": 0.0, "end": 2.0,
            "text": "et donc voilà",
            "words": words([("et", 0.0, 0.2), ("donc", 0.2, 0.4), ("voilà", 0.4, 0.6)]),
        }
        result = _split_sentences(segment)
        assert len(result) == 1
        assert result[0]["text"] == "et donc voilà"

    def test_closing_quote_after_period(self):
        segment = {
            "start": 0.0, "end": 2.0,
            "text": 'Il a dit « non. » Ensuite on a continué.',
            "words": words([("Il", 0.0, 0.1), ("a", 0.1, 0.2), ("dit", 0.2, 0.3),
                            ("« non. »", 0.3, 0.8),
                            ("Ensuite", 1.0, 1.2), ("on", 1.2, 1.3),
                            ("a", 1.3, 1.4), ("continué.", 1.4, 1.8)]),
        }
        assert len(_split_sentences(segment)) == 2

    def test_segment_without_words_passes_through(self):
        segment = {"start": 1.0, "end": 2.0, "text": "quelque chose"}
        assert _split_sentences(segment) == [segment]

    def test_empty_segment_dropped(self):
        assert _split_sentences({"start": 0.0, "end": 1.0, "text": "  ", "words": []}) == []


class TestMergeStage:
    def _write_transcripts(self, job, mic_segments, sys_segments):
        job.work.mkdir(exist_ok=True)
        for role, segments in (("mic", mic_segments), ("sys", sys_segments)):
            (job.work / f"transcript-{role}.json").write_text(json.dumps({
                "engine": "apple-speechanalyzer", "locale": "fr_FR",
                "audio_duration_s": 60.0, "elapsed_s": 1.0, "segments": segments,
            }))

    def test_interleaves_by_start_time_with_labels(self, cfg):
        from tests.conftest import make_job
        job = make_job(cfg)
        mic = [{"start": 5.0, "end": 6.0, "text": "Réponse.",
                "words": words([("Réponse.", 5.0, 6.0)])}]
        sys_ = [{"start": 1.0, "end": 2.0, "text": "Question ?",
                 "words": words([("Question ?", 1.0, 2.0)])}]
        self._write_transcripts(job, mic, sys_)

        merge(cfg, job)
        merged = json.loads((job.work / "merged.json").read_text())["segments"]
        assert [(s["label"], s["text"]) for s in merged] == [
            ("Them", "Question ?"), ("Me", "Réponse."),
        ]

    def test_single_track_has_no_label(self, cfg):
        from tests.conftest import make_job
        job = make_job(cfg, meta_overrides={
            "source": "usb",
            "tracks": [{"file": "mic.wav", "role": "single"}],
        })
        job.work.mkdir(exist_ok=True)
        (job.work / "transcript-single.json").write_text(json.dumps({
            "engine": "apple-speechanalyzer", "locale": "fr_FR",
            "audio_duration_s": 60.0, "elapsed_s": 1.0,
            "segments": [{"start": 0.0, "end": 1.0, "text": "Seul.",
                          "words": words([("Seul.", 0.0, 1.0)])}],
        }))
        merge(cfg, job)
        merged = json.loads((job.work / "merged.json").read_text())["segments"]
        assert merged[0]["label"] is None

    def test_timestamps_survive_merge_untouched(self, cfg):
        from tests.conftest import make_job
        job = make_job(cfg)
        mic = [{"start": 12.34, "end": 15.67, "text": "Exact.",
                "words": words([("Exact.", 12.34, 15.67)])}]
        self._write_transcripts(job, mic, [])
        merge(cfg, job)
        merged = json.loads((job.work / "merged.json").read_text())["segments"]
        assert merged[0]["start"] == 12.34 and merged[0]["end"] == 15.67
