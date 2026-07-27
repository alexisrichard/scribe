# Spec 02 — Pipeline worker

**Status:** not started. **Phase:** 1 (see ROADMAP.md)

Python, run as a launchd agent. Consumes job folders, produces markdown notes in the vault and
Opus audio in the archive. This is the only component that knows about Whisper, Obsidian, or
retention.

Build this **before** the capture daemon. It can be developed and debugged entirely against
hand-dropped `.wav` files, which decouples it from the riskiest part of the project (D-07).

---

## Runtime shape

- launchd agent, `WatchPaths` on `inbox/` plus a periodic tick as a safety net (WatchPaths misses
  events under load — do not rely on it alone).
- Exclusive lock at `~/.local/state/scribe/worker.lock`. One job at a time.
- **Refuses to start a job while the capture daemon is recording.** 16 GB M1 Pro; transcription
  will contend with a live call. Queue and drain afterward. Check via a state file the daemon
  maintains, not by process inspection.
- On startup, move stale `processing/` jobs back to `inbox/` — an interrupted job must resume,
  not vanish.
- Logs to `~/.local/state/scribe/worker.log`. Anything landing in `failed/` emits a user
  notification.

## Resumability

Each stage records completion in `processing/<job>/progress.json`. A resumed job re-enters at the
first incomplete stage. Re-transcribing an hour of audio because the machine slept is the failure
this prevents.

---

## Stages

### 1. Validate
`meta.json` against `schemas/job-meta.schema.json`. Audio present, non-zero, longer than a floor
(~30 s — below that it is a misfire, not a meeting). Failures go to `failed/` with a reason.

### 2. Prepare
Downsample each track to 16 kHz mono for Whisper via `ffmpeg`. Keep originals. If a track is
stereo, mix down.

### 3. VAD — mandatory (D-11)
Silero VAD per track. Strip non-speech before transcription.

`large-v3` hallucinates confidently during silence — repeated phrases, invented sentences. This
is the single most common way local Whisper setups produce embarrassing output. Not an
optimisation.

Preserve the mapping from post-VAD timestamps back to original-audio timestamps. The merge step
and `transcript.json` both need real wall-clock offsets, not VAD-compressed ones. **Getting this
mapping wrong is subtle and produces a transcript that looks fine but whose timestamps drift.**

### 4. Transcribe
`whisper.cpp`, model `large-v3` (D-09), Metal enabled. Each track independently.

- **Language pinned** from `meta.json` (D-10). Default `fr`. Never auto-detect.
- **Glossary injected** as `initial_prompt` from `~/.config/scribe/glossary.txt` (D-12) —
  colleague names, project names, acronyms. Whisper has an `initial_prompt` length limit
  (**VERIFY** the current figure); if the glossary outgrows it, prioritise recent additions
  rather than silently truncating.
- Word-level timestamps on (D-15).

### 5. Merge
Interleave both tracks' segments sorted by start time. `mic.wav` → **Me**, `sys.wav` → **Them**
(D-13).

Single-track jobs (`source: "usb"`) skip this and produce unlabelled segments.

See the cross-talk bleed problem in `Guidelines/ARCHITECTURE.md` — v1 assumes headphones and does
not solve it. Do not build mitigation until the problem is observed.

### 6. Enrich
Invoke `scribe-cal` with the job's time window. Returns JSON: event title, attendees, event ID,
organiser. For `source: "mac"` this was already captured at finalization; re-running is harmless
and covers the USB path.

Match on time overlap. If several events overlap, prefer the one with the greatest overlap; if
still ambiguous, attach all candidates to frontmatter and let the human sort it out — **do not
guess silently.**

### 7. Render
Two artifacts:

- **`<date>-<slug>.md`** — the readable note. Frontmatter per `schemas/note-frontmatter.md`,
  then the interleaved transcript:

  ```
  [00:03:12] **Them:** ...
  [00:03:20] **Me:** ...
  ```

- **`transcript.json`** — full segment data with word-level timestamps and confidence, into the
  archive, not the vault (D-15).

Slug comes from the calendar event title. With no calendar match, fall back to
`YYYY-MM-DD-HHMM-untitled`.

### 8. Publish
Write the note into `<vault>/Meetings/<year>/`. Atomic write (temp + rename) — LiveSync watches
this directory and must never see a partial file.

### 9. Archive
Encode to Opus 24–32 kbps (D-14), write to `<archive>/<year>/<job-id>/` alongside
`transcript.json` and `meta.json`.

**Verify the archive copy by checksum on the destination before releasing the source.** Not
"copied" — verified. This is invariant #1 in CLAUDE.md.

### 10. Cleanup
Job folder → `done/`. Prune `done/` entries older than a few days (the folder, not the archive).

---

## Retention

Separate periodic job, not part of per-job processing.

- Audio (`mix.opus`) expires at 90 days (D-14).
- `transcript.json`, `meta.json`, and vault notes are kept forever.
- **Dry-run mode, and it is the default.** A retention pass that deletes the wrong glob is
  unrecoverable. Log what would be deleted; require an explicit flag to act.

---

## Configuration

Everything in `~/.config/scribe/config.toml`. No hardcoded paths — a new Mac is likely.

```toml
[paths]
inbox     = "~/Scribe/inbox"
archive   = "/Volumes/Scribe/archive"
vault     = "~/Documents/Vault"
glossary  = "~/.config/scribe/glossary.txt"

[whisper]
binary        = "..."
model         = "large-v3"
default_lang  = "fr"

[retention]
audio_days = 90
```

---

## Definition of done

- [ ] A hand-dropped 45-minute French `.wav` produces a correctly formatted note in the vault.
- [ ] Timestamps in the rendered note match the original audio — spot-check three points against
      the archived Opus, not against the VAD-stripped intermediate.
- [ ] A job interrupted mid-transcription resumes without re-transcribing.
- [ ] A job with no matching calendar event still produces a usable note.
- [ ] Corrupt input lands in `failed/` with a readable reason and a notification, not a stack
      trace in a log nobody reads.
- [ ] Archive verification demonstrably fails closed: simulate a truncated copy and confirm the
      source is retained.
- [ ] Retention dry-run output reviewed by a human before it is ever run for real.
