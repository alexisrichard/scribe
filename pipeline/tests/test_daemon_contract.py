"""The capture daemon's meta.json must validate against the schema the worker
loads. Review finding B1: the daemon shipped `language_source: "default"`,
which the enum rejects — every Mac recording would have landed in failed/.
This test is the guard that was missing; keep it in sync with JobWriter.swift.
"""

import json
import re
from pathlib import Path

import jsonschema
import pytest

from scribe_pipeline.stages import _load_schema

DAEMON_SOURCE = Path(__file__).resolve().parents[2] / "swift/Sources/ScribeCapture/JobWriter.swift"


def daemon_meta(**overrides):
    """Mirrors the dictionary JobWriter.finalize builds."""
    meta = {
        "schema_version": 1,
        "job_id": "2026-08-14T093012Z-a1b2c3",
        "source": "mac",
        "started_at": "2026-08-14T09:30:12Z",
        "ended_at": "2026-08-14T10:17:03Z",
        "time_source": "exact",
        "tracks": [
            {"file": "mic.wav", "role": "mic", "sample_rate": 48000, "channels": 1,
             "sha256": "a" * 64},
            {"file": "sys.wav", "role": "sys", "sample_rate": 48000, "channels": 2,
             "sha256": "b" * 64},
        ],
        "language": "fr",
        "language_source": "default",
        "bundle_id": "us.zoom.xos",
        "trigger_app": "zoom.us",
    }
    meta.update(overrides)
    return meta


class TestDaemonMetaValidates:
    def test_live_capture_meta(self):
        jsonschema.validate(daemon_meta(), _load_schema())

    def test_recovered_capture_meta(self):
        jsonschema.validate(
            daemon_meta(time_source="derived-from-mtime",
                        notes="finalized after daemon crash"),
            _load_schema())

    def test_with_calendar_match(self):
        jsonschema.validate(
            daemon_meta(calendar={"event_id": "x", "title": "Weekly sync",
                                  "organiser": "Claire", "attendees": ["Claire", "Marc"]}),
            _load_schema())

    def test_with_ambiguous_calendar_candidates(self):
        jsonschema.validate(
            daemon_meta(calendar={"candidates": [{"event_id": "a"}, {"event_id": "b"}]}),
            _load_schema())

    def test_silence_note(self):
        jsonschema.validate(
            daemon_meta(notes="sys track is digitally silent — system audio recording permission?"),
            _load_schema())


class TestDaemonSourceMatchesSchema:
    """Catch drift at its source: the literals in the Swift file must be values
    the schema accepts, without needing a Mac recording to find out."""

    def test_language_source_literal_is_default(self):
        """Asserts the SOURCE, not a fixture: the daemon cannot know a meeting's
        language, so it must declare 'default' — that is what makes the pipeline
        run detection instead of transcribing English as French. Reverting
        JobWriter.swift to "user" must fail this test."""
        source = DAEMON_SOURCE.read_text()
        match = re.search(r'"language_source":\s*"(\w+)"', source)
        assert match, "language_source literal not found in JobWriter.swift"
        allowed = _load_schema()["properties"]["language_source"]["enum"]
        assert match.group(1) in allowed, (
            f'JobWriter writes language_source="{match.group(1)}", schema allows {allowed}')
        assert match.group(1) == "default", (
            f'JobWriter must declare "default" so the pipeline detects the '
            f'language; it declares "{match.group(1)}"')

    def test_time_source_literals_are_in_enum(self):
        source = DAEMON_SOURCE.read_text()
        literals = set(re.findall(r'timeSource:\s*"([\w-]+)"', source))
        literals.add(re.search(r'timeSource:\s*String\s*=\s*"([\w-]+)"', source).group(1))
        allowed = set(_load_schema()["properties"]["time_source"]["enum"])
        assert literals <= allowed, f"daemon writes {literals - allowed}, not in {allowed}"

    def test_source_literal_is_mac(self):
        source = DAEMON_SOURCE.read_text()
        assert '"source": "mac"' in source
        assert "mac" in _load_schema()["properties"]["source"]["enum"]
