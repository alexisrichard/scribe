"""Rendering: the vault note and transcript.json.

The note is the readable artifact; transcript.json carries full word-level
timestamps and confidence into the archive (D-15). Timestamps in both refer to
the original/archived audio — nothing upstream compresses time.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import timedelta

from .config import Config
from .jobs import Job
from .util import hms, iso_utc, parse_iso, utc_now

FRONTMATTER_SCHEMA_VERSION = 1
TRANSCRIPT_SCHEMA_VERSION = 1


def slugify(title: str, max_len: int = 60) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")
    return slug[:max_len].rstrip("-") or "untitled"


def _yaml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_note(cfg: Config, job: Job, meta: dict, segments: list[dict],
                calendar: dict | None, speakers_detected: int | None = None,
                language_uncertain: bool = False) -> tuple[str, str]:
    """Returns (note filename, note text)."""
    started = parse_iso(meta["started_at"]).astimezone()
    ended = parse_iso(meta["ended_at"]).astimezone()
    date = started.strftime("%Y-%m-%d")
    time = started.strftime("%H:%M")
    duration_min = max(1, round((ended - started).total_seconds() / 60))
    # Archive paths and the vault year folder key on the job id's (UTC) year —
    # the same value everywhere, or links rot at the New Year boundary. Local
    # time is only for the human-facing date/time/heading.
    year = job.id[:4]

    title = None
    candidates = []
    if calendar:
        if calendar.get("event_id"):
            title = calendar.get("title") or None
        candidates = calendar.get("candidates") or []

    if title:
        note_name = f"{date}-{slugify(title)}.md"
    else:
        note_name = f"{date}-{started.strftime('%H%M')}-untitled.md"

    audio_rel = f"archive/{year}/{job.id}/mix.opus"
    transcript_rel = f"archive/{year}/{job.id}/transcript.json"
    audio_expires = (started + timedelta(days=cfg.retention_audio_days)).strftime("%Y-%m-%d")

    lines = ["---"]
    lines.append("type: meeting")
    lines.append(f"date: {date}")
    lines.append(f'time: "{time}"')
    lines.append(f"duration_min: {duration_min}")
    if title:
        lines.append(f"title: {_yaml_str(title)}")
    if calendar and calendar.get("attendees"):
        lines.append("attendees:")
        for attendee in calendar["attendees"]:
            lines.append(f"  - {_yaml_str(attendee)}")
    if calendar and calendar.get("organiser"):
        lines.append(f"organiser: {_yaml_str(calendar['organiser'])}")
    lines.append(f"language: {meta['language']}")
    if language_uncertain:
        # Detection gave no answer, so this is the configured default. Whisper
        # translates into a wrong pinned language (D-28). Treatment must know.
        lines.append("language_uncertain: true")
    if meta.get("time_source") and meta["time_source"] != "exact":
        # Phone exports carry export time, not recording time — tell treatment
        # the date/time above may be hours off.
        lines.append(f"time_source: {meta['time_source']}")
    lines.append(f"source: {meta['source']}")
    if speakers_detected:
        # Count of distinct machine-inferred labels actually present in the
        # body (S1, S2, ...). The treatment layer maps them to people.
        lines.append(f"speakers_detected: {speakers_detected}")
    if meta.get("trigger_app"):
        lines.append(f"trigger_app: {_yaml_str(meta['trigger_app'])}")
    lines.append(f"job_id: {job.id}")
    lines.append(f"audio: {audio_rel}")
    lines.append(f"transcript_json: {transcript_rel}")
    lines.append(f"audio_expires: {audio_expires}")
    if calendar and calendar.get("event_id"):
        lines.append(f"calendar_event: {_yaml_str(calendar['event_id'])}")
    if candidates:
        # Timing does not settle the match — surface every event rather than
        # guessing (Spec 02, stage 5). The human picks.
        lines.append("calendar_candidates:")
        for candidate in candidates:
            label = candidate.get("title") or candidate.get("event_id") or "?"
            lines.append(f"  - {_yaml_str(label)}")
    lines.append("tags: [meeting]")
    lines.append("---")
    lines.append("")

    heading = title or f"Meeting {date} {time}"
    lines.append(f"# {heading}")
    lines.append("")

    for segment in segments:
        text = segment["text"].strip()
        if not text:
            continue
        # The room echo of a line the tap already captured cleanly (D-25). It
        # stays in transcript.json; printing it here is what produced every
        # utterance twice, once as Them and once as a garbled Me.
        if segment.get("echo"):
            continue
        # A repeat inside a short whisper loop; the first copy is printed.
        if segment.get("loop"):
            continue
        stamp = f"[{hms(segment['start'])}]"
        if segment.get("label"):
            lines.append(f"{stamp} **{segment['label']}:** {text}")
        else:
            lines.append(f"{stamp} {text}")

    return note_name, "\n".join(lines) + "\n"


def render_transcript_json(job: Job, meta: dict, segments: list[dict], locale: str,
                           engine: str) -> dict:
    return {
        "schema_version": TRANSCRIPT_SCHEMA_VERSION,
        "job_id": job.id,
        "source": meta["source"],
        "language": meta["language"],
        "locale": locale,
        "engine": engine,
        "generated_at": iso_utc(utc_now()),
        "segments": segments,
    }
