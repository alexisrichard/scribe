"""Render: frontmatter per Specs/schemas/note-frontmatter.md, body format, slugs."""

from tests.conftest import make_job

from scribe_pipeline.render import render_note, slugify

SEGMENTS = [
    {"role": "sys", "label": "Them", "start": 192.0, "end": 195.0, "text": "Bonjour.", "words": []},
    {"role": "mic", "label": "Me", "start": 200.0, "end": 202.0, "text": "Salut.", "words": []},
]

CALENDAR = {
    "event_id": "ABC-123",
    "title": "Weekly sync",
    "organiser": "Claire Dubois",
    "attendees": ["Claire Dubois", "Marc Lefèvre"],
}


class TestSlugify:
    def test_accents_and_spaces(self):
        assert slugify("Réunion budget — équipe") == "reunion-budget-equipe"

    def test_empty_falls_back(self):
        assert slugify("???") == "untitled"


class TestRenderNote:
    def test_with_calendar_match(self, cfg):
        job = make_job(cfg)
        name, text = render_note(cfg, job, job.meta(), SEGMENTS, CALENDAR)

        assert name.endswith("-weekly-sync.md")
        assert 'title: "Weekly sync"' in text
        assert "  - \"Marc Lefèvre\"" in text
        assert 'organiser: "Claire Dubois"' in text
        assert 'calendar_event: "ABC-123"' in text
        assert "language: fr" in text
        assert 'trigger_app: "zoom.us"' in text
        assert f"audio: archive/2026/{job.id}/mix.opus" in text
        # 90-day expiry from the meeting date (2026-08-14)
        assert "audio_expires: 2026-11-12" in text
        # body: interleaved, labelled, HH:MM:SS offsets
        assert "[00:03:12] **Them:** Bonjour." in text
        assert "[00:03:20] **Me:** Salut." in text

    def test_without_calendar_is_untitled_not_invented(self, cfg):
        job = make_job(cfg)
        name, text = render_note(cfg, job, job.meta(), SEGMENTS, None)

        assert "untitled" in name
        assert "\ntitle:" not in text
        assert "attendees:" not in text
        assert "calendar_event:" not in text

    def test_ambiguous_calendar_attaches_candidates(self, cfg):
        job = make_job(cfg)
        calendar = {"candidates": [
            {"event_id": "1", "title": "Point projet"},
            {"event_id": "2", "title": "Entretien"},
        ]}
        name, text = render_note(cfg, job, job.meta(), SEGMENTS, calendar)

        assert "untitled" in name  # no silent guessing
        assert "calendar_candidates:" in text
        assert '"Point projet"' in text and '"Entretien"' in text

    def test_single_track_has_no_speaker_prefix(self, cfg):
        job = make_job(cfg)
        segments = [{"role": "single", "label": None, "start": 3.0, "end": 5.0,
                     "text": "Sans étiquette.", "words": []}]
        _, text = render_note(cfg, job, job.meta(), segments, None)
        assert "[00:00:03] Sans étiquette." in text
        assert "**" not in text.split("---")[2]  # no bold prefixes in the body

    def test_title_with_quotes_is_escaped(self, cfg):
        job = make_job(cfg)
        calendar = dict(CALENDAR, title='Point "budget" Q3: suite')
        _, text = render_note(cfg, job, job.meta(), SEGMENTS, calendar)
        assert 'title: "Point \\"budget\\" Q3: suite"' in text
