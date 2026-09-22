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
ENGINE_SOURCE = Path(__file__).resolve().parents[2] / "swift/Sources/ScribeCapture/CaptureEngine.swift"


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


def in_person_meta(**overrides):
    """Mirrors what JobWriter.finalize builds for an "In person meeting" — one
    mic-only track, no app, so no bundle_id and no trigger_app."""
    meta = daemon_meta(
        tracks=[{"file": "audio.wav", "role": "single", "sample_rate": 48000,
                 "channels": 1, "sha256": "c" * 64}])
    del meta["bundle_id"]
    del meta["trigger_app"]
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

    def test_overload_note(self):
        """Measured on a real Teams call 2026-09-22: mic peak 23.2, 10,399
        samples clipped by the Int16 write. The daemon detected silence but was
        blind to the opposite failure, so the archive was quietly distorted."""
        jsonschema.validate(
            daemon_meta(notes="mic track overloaded — peak 23.22 (27.3 dB over full scale); "
                              "samples above 1.0 are clipped by the Int16 write. Another "
                              "app's automatic gain control on the shared input is the "
                              "usual cause."),
            _load_schema())

    def test_in_person_capture_meta(self):
        jsonschema.validate(in_person_meta(), _load_schema())

    def test_recovered_in_person_capture_meta(self):
        jsonschema.validate(
            in_person_meta(time_source="derived-from-mtime",
                           notes="finalized after daemon crash"),
            _load_schema())


class TestInPersonJobReachesDiarization:
    """The trap this whole mode exists to avoid.

    `stages.diarize` gates on `roles != ["single"]` — an exact list comparison.
    A mic-only job labelled `role: "mic"` validates against the schema, archives
    and publishes perfectly, and is silently never diarized: every speaker in
    the room collapses under one label. That is precisely the broken transcript
    an in-person recording is supposed to fix, so assert the role explicitly
    rather than trusting that it validates.
    """

    def test_engine_labels_the_mic_only_track_single(self):
        """Asserts the SOURCE, not a fixture. CaptureEngine.stop() builds the
        track list; if its mic-only branch is ever changed to role "mic" the
        job still validates and still publishes, so nothing else would catch
        it."""
        source = ENGINE_SOURCE.read_text()
        match = re.search(
            r'role:\s*"(\w+)",\s*channels:\s*micChannels\)\]\s*\n\s*:\s*\[Track', source)
        assert match, (
            "could not find the mic-only branch of CaptureEngine.stop()'s track "
            "list — if it was restructured, re-point this guard rather than "
            "deleting it")
        assert match.group(1) == "single", (
            f'mic-only capture must be role "single" so stages.diarize runs; '
            f'CaptureEngine writes "{match.group(1)}", which would publish an '
            f'unlabelled transcript with every speaker merged')

    def test_engine_roles_are_all_in_the_schema_enum(self):
        source = ENGINE_SOURCE.read_text()
        roles = set(re.findall(r'role:\s*"(\w+)"', source))
        allowed = set(_load_schema()["properties"]["tracks"]["items"]
                      ["properties"]["role"]["enum"])
        assert roles, "no track roles found in CaptureEngine.swift"
        assert roles <= allowed, f"engine writes {roles - allowed}, schema allows {allowed}"

    def test_single_track_filename_matches_the_pipeline(self):
        """`audio.wav` is what enqueue.py writes for a single track and what
        ARCHITECTURE.md documents; the daemon must not invent its own name."""
        source = ENGINE_SOURCE.read_text()
        match = re.search(r'static let singleFilename = "([\w.]+)"', source)
        assert match, "singleFilename constant not found in CaptureEngine.swift"
        assert match.group(1) == "audio.wav"

    def test_the_mic_only_paths_actually_use_singleFilename(self):
        """Asserting the constant's VALUE is not enough: switching the two use
        sites to `dualMicFilename` while leaving the constant alone would emit
        `{"file": "mic.wav", "role": "single"}` and pass every other guard here.
        `startMicOnly` writes the file; `stop()` names it in the track list."""
        source = ENGINE_SOURCE.read_text()
        start = source.index("func startMicOnly(")
        end = source.index("private func fileSettings(")
        assert "CaptureEngine.singleFilename" in source[start:end], (
            "startMicOnly no longer writes singleFilename — it would record an "
            "in-person meeting into mic.wav")
        stop = source[source.index("func stop() -> Result?"):]
        stop = stop[:stop.index("private func micOnlyCleanup")]
        assert "CaptureEngine.singleFilename" in stop, (
            "stop() no longer reports singleFilename for the mic-only branch")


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
