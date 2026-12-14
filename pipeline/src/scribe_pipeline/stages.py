"""The pipeline stages, in order.

Each stage is a function (cfg, job) -> dict; the returned dict is recorded in
progress.json alongside the completion timestamp. Stages communicate through
files in the job's work/ directory, never through memory — that is what makes
a resumed job re-enter cleanly at the first incomplete stage.

Engine note: there is no VAD or downsample *stage*. Both are whisper's input
requirements, not the pipeline's, so they live inside the whisper adapter in
engines.py (D-21). That adapter — not whisper.cpp — is what keeps timestamps in
original-audio time: whisper remaps its VAD *segment* offsets and leaves the
*token* offsets in filtered time, so `engines._shift_into_segment` is the only
thing standing between this pipeline and silently drifting word stamps. Stage 3
is engine-independent: see engines.py and DECISIONS.md D-17/D-21.
"""

from __future__ import annotations

import importlib.resources
import json
import logging
import math
import re
import shutil
from pathlib import Path

import jsonschema

from . import engines, quality
from .config import Config
from .jobs import Job
from .recording import JobDeferred, require_idle, run as run_audio
from .util import (
    ToolError,
    atomic_write_json,
    ffprobe_duration_s,
    parse_iso,
    read_json,
    run,
    sha256_file,
)

log = logging.getLogger("scribe")

ROLE_LABELS = {"mic": "Me", "sys": "Them", "single": None}


class StageError(Exception):
    """A stage failed in a way a human needs to look at."""


def _load_schema() -> dict:
    ref = importlib.resources.files("scribe_pipeline") / "schemas" / "job-meta.schema.json"
    return json.loads(ref.read_text(encoding="utf-8"))


# --- 1. validate -------------------------------------------------------------

def validate_track_roles(meta: dict) -> list[str]:
    """Never label a room recording as the user's own words."""
    roles = [track["role"] for track in meta["tracks"]]
    if len(set(roles)) != len(roles):
        raise StageError(f"duplicate track roles: {roles}")
    if sorted(roles) not in (["single"], ["mic", "sys"]):
        raise StageError(f"track roles must be ['single'] or ['mic', 'sys'], got {roles}")
    return roles


def validate(cfg: Config, job: Job) -> dict:
    try:
        meta = job.meta()
    except (json.JSONDecodeError, OSError) as e:
        raise StageError(f"meta.json unreadable: {e}") from e

    try:
        jsonschema.validate(meta, _load_schema())
    except jsonschema.ValidationError as e:
        raise StageError(f"meta.json fails schema: {e.message}") from e

    if meta["job_id"] != job.id:
        raise StageError(f"meta job_id '{meta['job_id']}' does not match folder name '{job.id}'")

    for track in meta["tracks"]:
        # The contract says "relative to the job folder" — enforce it, or a
        # crafted meta.json could point stages at arbitrary paths.
        if Path(track["file"]).name != track["file"]:
            raise StageError(f"track file must be a bare filename: {track['file']!r}")
        audio = job.path / track["file"]
        if not audio.exists():
            raise StageError(f"track file missing: {track['file']}")
        if audio.stat().st_size == 0:
            raise StageError(f"track file empty: {track['file']}")
        if expected := track.get("sha256"):
            actual = sha256_file(audio)
            if actual != expected:
                raise StageError(
                    f"checksum mismatch on {track['file']}: meta says {expected[:12]}…, file is {actual[:12]}…"
                )

    roles = validate_track_roles(meta)

    # Only a configured language can reach the engine (D-10).
    if meta["language"] not in cfg.locales:
        raise StageError(
            f"language '{meta['language']}' has no locale mapping in config [transcribe.locales]"
        )

    return {"tracks": roles}


# --- 2. probe ----------------------------------------------------------------

def probe(cfg: Config, job: Job) -> dict:
    """Duration check. Below the floor it is a misfire, not a meeting."""
    meta = job.meta()
    durations = {}
    for track in meta["tracks"]:
        audio = job.path / track["file"]
        durations[track["role"]] = ffprobe_duration_s(cfg.tool_ffprobe, audio)

    longest = max(durations.values())
    if longest < cfg.min_duration_s:
        raise StageError(
            f"longest track is {longest:.1f}s, below the {cfg.min_duration_s:.0f}s floor — misfire?"
        )
    return {"durations_s": durations}


# --- 3. transcribe -----------------------------------------------------------

def transcribe(cfg: Config, job: Job) -> dict:
    """Each track independently, language/locale pinned from meta (D-10).

    Engine-independent (D-21): engines.transcribe_track decides whether that
    means whisper.cpp or SpeechAnalyzer. The glossary (D-12) only reaches the
    Apple path; see the note below.

    When meta says the language is only the configured DEFAULT (the capture
    daemon cannot know what language a meeting will be in), run the measured
    detection first (D-20) and pin the winner. If detection gives no answer, the
    configured default stands and the note says so (D-28).
    """
    meta = job.meta()
    job.work.mkdir(exist_ok=True)
    if cfg.transcribe_engine == "whisper" and cfg.glossary.exists():
        # Not wired: whisper's prompt mechanism needs context carried across
        # windows, which is exactly what -mc 0 disables (D-21).
        log.info("%s: glossary is not used by the whisper engine (D-21)", job.id)
    language, detected = _resolve_language(cfg, job, meta)
    locale = cfg.locale_for(language)
    durations = (job.stage_result("probe") or {}).get("durations_s", {})

    stats = {}
    for track in meta["tracks"]:
        role = track["role"]
        out = job.work / f"transcript-{role}.json"
        if out.exists():
            cached = read_json(out)
            # Old engines only wrote the locale. Keep a compatible track even
            # after an engine update, but never mix two language pins.
            if cached.get("locale") == locale and cached.get("language", language) == language:
                log.info("%s: transcript-%s.json already present, skipping", job.id, role)
                stats[role] = "cached"
                continue

        require_idle(cfg)
        result = engines.transcribe_track(
            cfg, job.path / track["file"],
            language=language, locale=locale, out=out,
            work_prefix=job.work / f"whisper-{role}",
            duration_s=durations.get(role, 3600.0),
        )
        if "language" not in result:
            # SpeechAnalyzer and older adapters return only the locale.
            atomic_write_json(out, {**result, "language": language, "locale": locale})
        stats[role] = f"{len(result['segments'])} segments in {result['elapsed_s']:.1f}s"
        log.info("%s: transcribed %s with %s (%s)", job.id, role,
                 result.get("engine", cfg.engine_name), stats[role])

    # Report the engine that produced the bytes, not the one the config names
    # now: a job interrupted under one engine and resumed under another keeps
    # the first engine's cached transcripts.
    produced_by = sorted({
        read_json(job.work / f"transcript-{t['role']}.json").get("engine", cfg.engine_name)
        for t in meta["tracks"]
    })
    if len(produced_by) > 1:
        log.warning("%s: tracks were transcribed by different engines: %s",
                    job.id, ", ".join(produced_by))

    return {"locale": locale, "language": language, "language_source": job.meta().get("language_source"),
            "engine": " + ".join(produced_by),
            "tracks": stats, **({"detected": detected} if detected else {})}


# --- 3c. check --------------------------------------------------------------

def check(cfg: Config, job: Job) -> dict:
    """Refuse to publish a looped transcript (D-21).

    Its own stage rather than a tail on `transcribe`, deliberately: a job whose
    `transcribe` completed before this check existed resumes *past* transcribe,
    and a stage name absent from every existing progress.json runs exactly once
    for old and new jobs alike.
    """
    meta = job.meta()
    durations = (job.stage_result("probe") or {}).get("durations_s", {})
    checked, loops = {}, {}
    for track in meta["tracks"]:
        role = track["role"]
        transcript = read_json(job.work / f"transcript-{role}.json")
        finding = quality.find_repetition(
            transcript["segments"],
            transcript.get("audio_duration_s") or durations.get(role, 0.0),
        )
        if finding is not None:
            raise StageError(f"{role}: {quality.describe(finding)}")
        checked[role] = len(transcript["segments"])
        # A short local loop does not fail the job: merge tags its repeats
        # and render omits them. Counted here so the omission is on record.
        repeats = quality.find_loop_runs(transcript["segments"])
        if repeats:
            loops[role] = len(repeats)
            log.warning("%s: %s has %d repeated loop lines, omitted from the note "
                        "(kept in transcript.json with loop: true)", job.id, role, len(repeats))
    return {"segments_checked": checked, **({"loop_lines": loops} if loops else {})}


def _resolve_language(cfg: Config, job: Job, meta: dict) -> tuple[str, dict | None]:
    """Pin the language for this job.

    `language_source == "default"` means the capture side only knew the
    configured default (the daemon cannot know what language a meeting will be
    in), so run the measured detection. Three properties matter here:

    * **Idempotent** — the decision is cached in work/language.json, so a
      resumed job cannot re-detect and end up transcribing its two tracks in
      different languages.
    * **Fail-open** — detection is an enhancer. Any failure keeps the configured
      default; a job must never land in failed/ because a probe broke. The
      default is then a guess, so render marks the note `language_uncertain`.
    * **Durable** — a confident detection is written back into meta.json, so the
      archived record agrees with the archived transcript.
    """
    cached_path = job.work / "language.json"
    if cached_path.exists() and meta.get("language_source") != "user":
        cached = read_json(cached_path)
        if cached["language"] == meta["language"]:
            return cached["language"], cached.get("detected")

    language = meta["language"]
    detected = None
    if meta.get("language_source") == "default":
        from .language import LanguageDetectionError, detect_language

        # Prefer the track most likely to contain speech. On a dual-track mac
        # job the mic is *your* voice — in a listen-mostly meeting it may hold
        # almost nothing, which is exactly when detection matters most.
        durations = (job.stage_result("probe") or {}).get("durations_s", {})
        order = sorted(meta["tracks"],
                       key=lambda track: durations.get(track["role"], 0.0),
                       reverse=True)
        order.sort(key=lambda track: 0 if track["role"] == "sys" else 1)
        for track in order:
            require_idle(cfg)
            try:
                language, scores = detect_language(cfg, job.path / track["file"])
                detected = {"language": language, "scores": scores, "track": track["role"]}
                log.info("%s: language detected as %s from %s (meta had default %s)",
                         job.id, language, track["role"], meta["language"])
                break
            except JobDeferred:
                raise
            except LanguageDetectionError:
                log.info("%s: detection inconclusive on %s", job.id, track["role"])
            except Exception:  # noqa: BLE001 — enhancer, never fails the job
                log.warning("%s: detection failed on %s", job.id, track["role"])
        if detected is None:
            language = meta["language"]
            log.warning("%s: detection gave no answer on any track, keeping configured "
                        "default %s; the note is marked language_uncertain", job.id, language)

    # meta.json first: a resume after this write skips detection and reads the new
    # pin. In the other order, a resume returns from the cache and never re-pins.
    if detected is not None and language != meta["language"]:
        # Re-pin the durable record too, or archive/meta.json permanently
        # contradicts archive/transcript.json and the vault note.
        updated = {**meta, "language": language, "language_source": "detected"}
        atomic_write_json(job.meta_path, updated)
        log.info("%s: meta.json re-pinned to %s", job.id, language)

    atomic_write_json(cached_path, {"language": language, "detected": detected})
    return language, detected


# --- 3b. diarize -------------------------------------------------------------

def diarize(cfg: Config, job: Job) -> dict:
    """Speaker turns for single-track jobs (D-20). An enhancer, never a blocker:
    any failure logs a warning and the transcript stays unlabelled. Dual-track
    jobs skip — mic/sys roles are ground truth."""
    meta = job.meta()
    roles = [t["role"] for t in meta["tracks"]]
    if roles != ["single"]:
        return {"skipped": "dual-track roles are ground truth"}
    # A re-run must never leave an older run's labels for merge to apply.
    (job.work / "diarization.json").unlink(missing_ok=True)
    if not cfg.diarize_enabled:
        return {"skipped": "disabled in config"}

    from .diarize import MissingModel, run_diarization

    track = meta["tracks"][0]
    audio = job.path / track["file"]
    num_speakers = int(meta.get("num_speakers") or cfg.diarize_num_speakers)
    try:
        # Embed exactly the sentences merge will emit, so every turn maps 1:1
        # onto a transcript line (D-21).
        transcript = read_json(job.work / f"transcript-{track['role']}.json")
        spans = [(s["start"], s["end"])
                 for segment in transcript["segments"]
                 for s in _split_sentences(segment)]
        turns = run_diarization(cfg, audio, spans, num_speakers)
        require_idle(cfg)
    except JobDeferred:
        raise
    except MissingModel:
        log.warning("%s: speaker model missing", job.id)
        return {"skipped": "failed: speaker model missing"}
    except Exception:  # noqa: BLE001 — quality enhancer, never fails the job
        log.warning("%s: diarization failed, transcript stays unlabelled", job.id)
        return {"skipped": "failed: diarization"}
    if not turns:
        log.warning("%s: diarization produced no turns; transcript stays unlabelled", job.id)
        return {"skipped": "no turns"}

    job.work.mkdir(exist_ok=True)
    atomic_write_json(job.work / "diarization.json", {
        "engine": f"sherpa-onnx {cfg.diarize_embedding_model} per-sentence + k-means",
        "num_speakers": num_speakers,
        "turns": turns,
    })
    return {"turns": len(turns), "num_speakers": num_speakers}


# --- 4. merge ----------------------------------------------------------------

_SENTENCE_ENDINGS = (".", "!", "?", "…")

# Words that end with '.' without ending a sentence: French honorifics and
# bare numbers ("M. Dupont", "le 3. point"). Small on purpose.
_ABBREVIATIONS = {"m.", "mme.", "mlle.", "dr.", "st."}


def _is_abbreviation(text: str) -> bool:
    lowered = text.lower()
    return lowered in _ABBREVIATIONS or (lowered.endswith(".") and lowered[:-1].isdigit())



def _split_sentences(segment: dict) -> list[dict]:
    """Split a transcriber result segment into sentence-level segments using
    word timings. Finer segments interleave better across tracks and read
    better as transcript lines. Timestamps stay in original-audio time."""
    words = segment.get("words") or []
    if not words:
        return [segment] if segment["text"].strip() else []

    out: list[dict] = []
    current: list[dict] = []
    for word in words:
        current.append(word)
        # French quotes close as `. »` — strip closing punctuation AND the
        # (possibly narrow no-break) space that precedes it.
        stripped = word["text"].rstrip("\u00bb\"')]\u00a0\u202f ")
        if stripped.endswith(_SENTENCE_ENDINGS) and not _is_abbreviation(stripped):
            out.append(_sentence_from(current))
            current = []
    if current:
        out.append(_sentence_from(current))
    return out


def _sentence_from(words: list[dict]) -> dict:
    return {
        "start": words[0]["start"],
        "end": words[-1]["end"],
        "text": " ".join(w["text"] for w in words),
        "words": words,
    }


def merge(cfg: Config, job: Job) -> dict:
    """Interleave all tracks' sentences by start time. mic -> Me, sys -> Them (D-13)."""
    meta = job.meta()
    merged: list[dict] = []
    for track in meta["tracks"]:
        role = track["role"]
        transcript = read_json(job.work / f"transcript-{role}.json")
        repeats = set(quality.find_loop_runs(transcript["segments"]))
        for index, segment in enumerate(transcript["segments"]):
            for sentence in _split_sentences(segment):
                merged.append({"role": role, "label": ROLE_LABELS[role], **sentence,
                               **({"loop": True} if index in repeats else {})})

    # Tag, do not drop: a suppressed line stays in transcript.json with
    # echo: true and is simply omitted from the note.
    echo_path = job.work / "echo.json"
    echoed = 0
    if cfg.echo_enabled and echo_path.exists():
        spans = read_json(echo_path)["suppressed"]
        for sentence in merged:
            if sentence["role"] != "mic":
                continue
            mid = (sentence["start"] + sentence["end"]) / 2
            if any(start <= mid <= end for start, end in spans):
                sentence["echo"] = True
                echoed += 1

    merged.sort(key=lambda s: s["start"])

    labelled = 0
    diarization_path = job.work / "diarization.json"
    if diarization_path.exists():
        from .diarize import label_segments
        turns = read_json(diarization_path)["turns"]
        labelled = label_segments(merged, turns)

    looped = sum(1 for sentence in merged if sentence.get("loop"))
    atomic_write_json(job.work / "merged.json", {"segments": merged})
    return {"segments": len(merged), "diarize_labelled": labelled,
            **({"echo_suppressed": echoed} if echoed else {}),
            **({"loop_tagged": looped} if looped else {})}


# --- 4b. echo ----------------------------------------------------------------

def suppress_echo(cfg: Config, job: Job) -> dict:
    """Mark mic sentences that are the room echo of a tap line (D-25).

    An enhancer, never a blocker: any failure logs and leaves the transcript
    untouched, exactly like diarize. Nothing is deleted — merge tags the
    sentences and render omits them from the note.
    """
    meta = job.meta()
    out = job.work / "echo.json"
    out.unlink(missing_ok=True)
    if {t["role"] for t in meta["tracks"]} != {"mic", "sys"}:
        return {"skipped": "not a dual-track job"}
    if not cfg.echo_enabled:
        return {"skipped": "disabled in config"}

    try:
        from .echo import detect
        result = detect(cfg, job, meta)
        require_idle(cfg)
    except JobDeferred:
        raise
    except Exception:  # noqa: BLE001
        log.warning("%s: echo detection failed, transcript keeps both copies", job.id)
        return {"skipped": "failed: echo detection"}

    if "suppressed" not in result:
        return result
    atomic_write_json(out, result)
    log.info("%s: echo — %d duplicate mic lines, %d suppressed, %d kept by the audio veto",
             job.id, result["duplicates"], len(result["suppressed"]), result["vetoed"])
    return {"duplicates": result["duplicates"],
            "suppressed": len(result["suppressed"]),
            "vetoed": result["vetoed"]}


# --- 5. enrich ---------------------------------------------------------------

def enrich(cfg: Config, job: Job) -> dict:
    """Calendar lookup via scribe-cal. Absence of calendar access is not a
    failure — the note still renders, untitled. Ambiguous overlap attaches all
    candidates rather than guessing (Spec 02 stage 5)."""
    meta = job.meta()
    started = parse_iso(meta["started_at"])
    ended = parse_iso(meta["ended_at"])

    calendar = meta.get("calendar")  # the mac daemon may have attached it already
    source = "meta"
    if not calendar:
        source = "scribe-cal"
        calendar = _lookup_calendar(cfg, started, ended)

    atomic_write_json(job.work / "calendar.json", {"calendar": calendar})
    return {"source": source, "matched": bool(calendar and calendar.get("event_id"))}


# An event must cover this share of the shorter span, event or recording, to
# count as a match (D-27). The lowest coverages on 75 real jobs are 0.07 to 0.08
# and are wrong. The lowest coverage that a transcript confirms is 0.36.
MIN_MATCH_COVERAGE = 0.25


def _lookup_calendar(cfg: Config, started, ended) -> dict | None:
    from datetime import timedelta

    from .util import iso_utc

    window_from = iso_utc(started - timedelta(seconds=cfg.calendar_slack_s))
    window_to = iso_utc(ended + timedelta(seconds=cfg.calendar_slack_s))
    try:
        proc = run([cfg.tool_cal, "--from", window_from, "--to", window_to], timeout_s=60)
    except ToolError:
        log.warning("calendar lookup unavailable, note will be untitled")
        return None

    events = json.loads(proc.stdout).get("events", [])
    scored = []
    for event in events:
        overlap = _overlap_s(parse_iso(event["start"]), parse_iso(event["end"]), started, ended)
        scored.append((overlap, event))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    if not scored or scored[0][0] <= 0:
        return None

    top_overlap, top = scored[0]
    if len(scored) > 1 and scored[1][0] >= 0.8 * top_overlap:
        # Two events cover this meeting almost equally — do not guess silently.
        return {"candidates": [event for overlap, event in scored if overlap > 0]}
    event_span = (parse_iso(top["end"]) - parse_iso(top["start"])).total_seconds()
    shorter_span = min(event_span, (ended - started).total_seconds())
    if top_overlap < MIN_MATCH_COVERAGE * shorter_span:
        # The event touches only one edge of the recording. A meeting that overruns
        # into the next slot does this, and the true event can overlap even less.
        # Timing cannot decide, so list every event in the lookup window.
        return {"candidates": [event for _, event in scored]}
    return {
        "event_id": top["event_id"],
        "title": top["title"],
        "organiser": top.get("organiser"),
        "attendees": top.get("attendees", []),
    }


def _overlap_s(a_start, a_end, b_start, b_end) -> float:
    latest_start = max(a_start, b_start)
    earliest_end = min(a_end, b_end)
    return max(0.0, (earliest_end - latest_start).total_seconds())


# --- 6. render ---------------------------------------------------------------

def render(cfg: Config, job: Job) -> dict:
    from .render import render_note, render_transcript_json

    meta = job.meta()
    merged = read_json(job.work / "merged.json")["segments"]
    calendar = read_json(job.work / "calendar.json")["calendar"]
    transcribe_result = job.stage_result("transcribe") or {}
    locale = transcribe_result.get("locale", "")
    # A job whose transcribe stage completed under pre-D-21 code has no engine
    # in its progress.json — exactly the resume window `check` exists for. Fall
    # back to the transcripts themselves, never to what config says today.
    engine = transcribe_result.get("engine") or _engine_from_transcripts(cfg, job, meta)
    # The transcribe stage may have re-pinned a default; the note must say what
    # was actually used, not what the capture side guessed.
    meta = {**meta, "language": transcribe_result.get("language", meta["language"])}

    # Detection ran on a default and no track gave an answer: the pin is a guess.
    language_uncertain = (meta.get("language_source") == "default"
                          and not transcribe_result.get("detected"))

    # speakers_detected reports MACHINE-INFERRED speakers only. Dual-track
    # Me/Them labels are ground truth from the capture roles, not inference —
    # reporting them here would imply diarization ran when it did not.
    speakers_detected = None
    if (job.work / "diarization.json").exists():
        inferred = sorted({s["label"] for s in merged
                           if (s.get("label") or "").startswith("S") and not s.get("loop")})
        speakers_detected = len(inferred) or None

    note_name, note_text = render_note(cfg, job, meta, merged, calendar,
                                       speakers_detected=speakers_detected,
                                       language_uncertain=language_uncertain)
    (job.work / "note.md").write_text(note_text, encoding="utf-8")
    atomic_write_json(job.work / "transcript.json",
                      render_transcript_json(job, meta, merged, locale, engine))
    return {"note_name": note_name}


def _engine_from_transcripts(cfg: Config, job: Job, meta: dict) -> str:
    """Provenance of last resort: what the per-track transcripts say made them."""
    engines_used = set()
    for track in meta["tracks"]:
        path = job.work / f"transcript-{track['role']}.json"
        if path.exists():
            engines_used.add(read_json(path).get("engine", ""))
    return " + ".join(sorted(e for e in engines_used if e)) or cfg.engine_name



# --- 7. publish --------------------------------------------------------------

def _same_note(path: Path, job_id: str, language: str) -> bool:
    """Read only the top-level scalars in the initial Scribe front matter."""
    fields = {}
    try:
        with path.open(encoding="utf-8-sig") as stream:
            if stream.readline().rstrip() != "---":
                return False
            for line in stream:
                if line.rstrip() in ("---", "..."):
                    return fields.get("job_id") == job_id and fields.get("language", language) == language
                match = re.fullmatch(r"""(["']?)(job_id|language)\1[ \t]*:[ \t]*(.*)""", line.rstrip())
                if match:
                    _, key, value = match.groups()
                    if key in fields:
                        return False
                    if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
                        value = value[1:-1]
                    fields[key] = value
    except UnicodeDecodeError:
        pass
    return False


def publish(cfg: Config, job: Job) -> dict:
    """Note into the vault, atomically — LiveSync watches this directory and
    must never see a partial file. Never overwrite an existing note.

    Idempotent across the crash window between writing the note and recording
    the stage: adopt a matching note and preserve any user annotations.
    """
    meta = job.meta()
    year = job.id[:4]  # must match the archive path year (see render.py)
    note_name = (job.stage_result("render") or {})["note_name"]
    if Path(note_name).name != note_name or Path(note_name).suffix != ".md":
        raise StageError("Expected a Markdown filename for publication.")
    note_text = (job.work / "note.md").read_text(encoding="utf-8")

    target_dir = cfg.transcript_directory(year)
    target_dir.mkdir(parents=True, exist_ok=True)

    target = target_dir / note_name
    stem, suffix = target.stem, target.suffix
    counter = 2
    while target.exists():
        if _same_note(target, job.id, meta["language"]):
            log.info("%s: note already published", job.id)
            return {"vault_path": str(target.relative_to(cfg.vault))}
        target = target_dir / f"{stem}-{counter}{suffix}"
        counter += 1

    from .util import atomic_write_text
    atomic_write_text(target, note_text)
    log.info("%s: note published", job.id)
    return {"vault_path": str(target.relative_to(cfg.vault))}


# --- 8. archive --------------------------------------------------------------

class ArchiveVerifyError(StageError):
    """The archive copy did not verify. The source is retained (invariant #1)."""


def archive(cfg: Config, job: Job) -> dict:
    """Encode to Opus, write to the archive, verify on the destination, and
    only then may the source ever be released (invariant #1 — the job folder is
    not pruned from done/ until well after this).

    Verification is two things, both fail-closed:
    - checksum: the destination copy is byte-identical to the encode;
    - duration: the destination mix.opus covers the longest source track. The
      checksum alone would happily verify a truncated encode.
    """
    meta = job.meta()
    year = job.id[:4]
    dest_dir = cfg.archive / year / job.id
    dest_dir.mkdir(parents=True, exist_ok=True)

    durations = [ffprobe_duration_s(cfg.tool_ffprobe, job.path / track["file"])
                 for track in meta["tracks"]]
    if not all(math.isfinite(seconds) and seconds > 0 for seconds in durations):
        raise ArchiveVerifyError("Cannot verify source duration.")
    source_duration = max(durations)
    mix = job.work / "mix.opus"
    if mix.exists():
        try:
            _verify_mix_duration(cfg, mix, source_duration)
        except (ToolError, ArchiveVerifyError):
            log.warning("%s: rebuilding invalid cached audio mix", job.id)
        else:
            return _store_archive(cfg, job, mix, dest_dir, source_duration)
    _encode_mix(cfg, job, meta, mix, source_duration)
    return _store_archive(cfg, job, mix, dest_dir, source_duration)


def _store_archive(cfg: Config, job: Job, mix: Path, dest_dir: Path, source_duration: float) -> dict:
    """Only copy a previously checked mix. Verify the destination independently."""

    checksums = {}
    for source in (mix, job.work / "transcript.json", job.meta_path):
        checksums[source.name] = _copy_verified(source, dest_dir / source.name)

    (dest_dir / ".audio-expired.json").unlink(missing_ok=True)
    _verify_mix_duration(cfg, dest_dir / "mix.opus", source_duration)

    return {"dest": str(dest_dir), "sha256": checksums, "duration_s": source_duration}


def _encode_mix(cfg: Config, job: Job, meta: dict, out: Path, duration_s: float) -> None:
    """Dual-track -> stereo (mic left, sys right) so the sides stay separable.
    Single-track -> mono. Opus at the configured bitrate (D-14).

    apad + explicit -t: ffmpeg's join filter ends at the SHORTEST input, and
    real capture tracks never have exactly equal lengths — without padding the
    archive would be silently truncated to the shorter track.
    """
    tracks = {t["role"]: job.path / t["file"] for t in meta["tracks"]}
    tmp = out.with_name(".mix.opus.tmp")
    if "mic" in tracks and "sys" in tracks:
        cmd = [
            cfg.tool_ffmpeg, "-y", "-loglevel", "error",
            "-i", str(tracks["mic"]), "-i", str(tracks["sys"]),
            "-filter_complex",
            "[0:a]aformat=channel_layouts=mono,apad[l];"
            "[1:a]aformat=channel_layouts=mono,apad[r];"
            "[l][r]join=inputs=2:channel_layout=stereo[a]",
            "-map", "[a]", "-t", f"{duration_s:.3f}",
            "-c:a", "libopus", "-b:a", cfg.opus_bitrate,
            "-f", "opus", str(tmp),
        ]
    else:
        only = next(iter(tracks.values()))
        cmd = [
            cfg.tool_ffmpeg, "-y", "-loglevel", "error",
            "-i", str(only),
            "-ac", "1", "-c:a", "libopus", "-b:a", cfg.opus_bitrate,
            "-f", "opus", str(tmp),
        ]
    try:
        run_audio(cmd, cfg=cfg, timeout_s=3600)
        _verify_mix_duration(cfg, tmp, duration_s)
        require_idle(cfg)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)


def _verify_mix_duration(cfg: Config, dest_mix: Path, source_duration: float,
                         tolerance_s: float = 2.0) -> None:
    """The destination audio must cover the longest source track."""
    dest_duration = ffprobe_duration_s(cfg.tool_ffprobe, dest_mix)
    if not math.isfinite(dest_duration) or dest_duration <= 0 or dest_duration < source_duration - tolerance_s:
        dest_mix.unlink(missing_ok=True)
        raise ArchiveVerifyError(
            f"archived mix.opus is {dest_duration:.1f}s but the longest source track "
            f"is {source_duration:.1f}s — truncated encode; sources retained"
        )


def _copy_verified(source: Path, dest: Path) -> str:
    """Copy + fsync + re-read checksum on the destination + atomic rename.
    Fails closed: on mismatch the temp copy is removed and the source kept."""
    import os

    source_hash = sha256_file(source)
    tmp = dest.with_name(f".{dest.name}.tmp")
    with open(source, "rb") as src, open(tmp, "wb") as dst:
        shutil.copyfileobj(src, dst)
        dst.flush()
        os.fsync(dst.fileno())

    dest_hash = sha256_file(tmp)
    if dest_hash != source_hash:
        tmp.unlink(missing_ok=True)
        raise ArchiveVerifyError(
            f"archive copy of {source.name} failed verification "
            f"(source {source_hash[:12]}…, destination {dest_hash[:12]}…); source retained"
        )
    os.rename(tmp, dest)
    return dest_hash


PIPELINE = [
    ("validate", validate),
    ("probe", probe),
    ("transcribe", transcribe),
    ("check", check),
    ("diarize", diarize),
    ("echo", suppress_echo),
    ("merge", merge),
    ("enrich", enrich),
    ("render", render),
    ("publish", publish),
    ("archive", archive),
]
