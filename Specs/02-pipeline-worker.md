# Spec 02 — Pipeline worker

**Status: built and verified on real runs, 2026-07-27.** **Phase:** 1 (see ROADMAP.md)

Python (`pipeline/`), run as a launchd agent. Consumes job folders, produces markdown notes in
the vault and Opus audio in the archive. This is the only component that knows about
transcription engines, Obsidian, or retention.

**Engine: whisper.cpp `large-v3-turbo`, selectable, with Apple SpeechAnalyzer retained (D-21;
supersedes D-17's engine choice).** `[transcribe].engine` picks one; both emit the same schema.

VAD and the 16 kHz downsample are **not pipeline stages** — they are whisper's input
requirements and live inside its adapter in `engines.py`. **The VAD-timestamp problem this spec
warned about is real and had to be handled explicitly:** whisper.cpp remaps *segment* offsets out
of VAD-filtered time but leaves *token* offsets in it, so the adapter shifts tokens onto the
segment clock. Verified on whisper.cpp 1.9.2 (40 s silence + speech: segment `from: 40030`, its
own first token `from: 60`). Re-verify on every whisper.cpp upgrade.

---

## Runtime shape (as built)

- launchd agent `com.alexisrichard.scribe.worker`: `WatchPaths` on `inbox/` plus a 600 s
  `StartInterval` tick as a safety net (WatchPaths misses events under load; the tick also
  retries jobs deferred during a recording).
- Scan the inbox once per sorted batch. Recheck recording, metadata and discard requests before each claim.
  Scan again after the batch to pick up new arrivals.
- Exclusive lock at `~/.local/state/scribe/worker.lock` (flock). One job at a time.
- **Refuses to start a job while the capture daemon is recording**, via the state file
  `~/.local/state/scribe/recording.json`:
  `{"recording": true|false, "job_id": "...", "updated_at": "<ISO8601 UTC>"}`.
  The daemon (Phase 2) must refresh `updated_at` while recording; a timestamp older than
  `recording_state_ttl_s` (default 300 s) is treated as *not recording* so a crashed daemon
  cannot wedge the pipeline. **Verified:** fresh state defers, stale state does not.
- On startup, the worker moves stale processing jobs and their progress back to the inbox.
  The worker prunes old done entries according to the retention setting.
  It removes only manual import copies with the .scribe-import-copy marker after 24 hours.
  It keeps capture folders and folders of unknown origin.
- The worker checks recording state before each track and during each engine or language probe.
  When capture starts, it stops the tool and defers the job. Completed tracks remain in the cache.
- Logs to `~/.local/state/scribe/worker.log`. Anything landing in `failed/` writes a readable
  `failure.json` and emits a user notification. Failures contain a stage, a diagnostic code,
  a fixed explanation, a timestamp and optionally a segment index. Keep speech, raw tool
  output and note titles out of diagnostics. Use `scribe status --report` to share a summary
  and `scribe status --storage` to review local paths and the size of failed jobs.
  The worker keeps one previous log and rotates at 1 MiB or seven days. It expires
  files aged 14 days or more at the next write. The agent keeps no second copy.
- **The deployed runtime lives outside `~/Documents`** (`~/.local/share/scribe/venv`, binaries
  copied to `~/.local/bin`): launchd agents have no TCC grant for Documents and die with EPERM
  otherwise. Discovered the hard way; encoded in `bootstrap.sh`.

## Resumability (verified)

Each stage records completion in `processing/<job>/progress.json`; stages communicate through
files in `work/`, never memory. A worker SIGKILLed mid-transcription resumed with the completed
track cached and only transcribed the remaining one. `publish` is idempotent across the
crash window. Publication checks the exact top-level `job_id` in the initial front
matter and keeps user edits. A conflicting language gets a separate note.

`scribe resume` acquires the worker lock. It accepts a single pending, interrupted or
failed job and can persist a corrected user language. Before skipping stages, the
worker reconciles the saved language, locale and echo setting with the current
request. A language correction invalidates transcription and dependent steps.
The engine reuses only compatible tracks. An echo setting change recalculates echo
and its dependent steps. Validation and audio duration results remain available.

Echo analysis reads four seconds of PCM per block and keeps the RMS values. Speaker
analysis reads one second of PCM per block and retains only the range needed by
overlapping sentences. Exact timestamp pairs use an index. Older intervals use
the overlap rule. A new recording interrupts decoding, speaker processing and
Opus encoding. An interrupted step returns to the inbox without a completion mark.

---

## Stages (as built)

### 1. validate
`meta.json` against `schemas/job-meta.schema.json` (packaged copy; parity with `Specs/` is
itself a test). Track files must be bare filenames (no path escape), present, non-empty,
checksums verified when present and language mapped in config. Job ID must match
the folder name. The v1 schema accepts Mac, Windows, USB and manual jobs. A Windows
capture can include `process_name`. A job must have one `single` track or a `mic` and
a `sys` track. Check the roles again when a previous worker completed validation.

### 2. probe
`ffprobe` duration per track; longest must clear `min_duration_s` (default 30 s — below that
it is a misfire, not a meeting). Corrupt audio fails here with a readable reason.

### 3. transcribe
Engine-independent: `engines.transcribe_track` dispatches on `[transcribe].engine` and both
engines return the same schema, so nothing downstream knows which ran. See **D-21** for the
measured comparison and `Experiments/2026-08-20-engine-ab-french.md` for the raw evidence.

**Default — `whisper` (D-21):** `whisper.cpp` with `ggml-large-v3-turbo`, Metal enabled.

- **Language pinned** from `meta.json` (D-10). Default `fr`. Never auto-detect.
- **VAD mandatory** (D-11), whisper.cpp's built-in Silero. Segment offsets come back in
  original-audio time; **token offsets do not** — `engines._shift_into_segment` moves them onto
  the segment clock and clamps them there. Without it every note timestamp and every D-15 word
  stamp drifts by the accumulated removed silence, and dual-track merge order scrambles because
  each track has its own VAD. Pinned by a fixture built from real `--vad` output.
- **`--max-context 0` pinned.** Non-negotiable: on the default, `large-v3` emitted one sentence
  45 times across 38% of a real 54-minute meeting, with VAD on.
- 16 kHz mono downsample lives inside the adapter (whisper.cpp reads nothing else). Originals are
  untouched and archived at full rate.
- Word-level timestamps + per-word confidence from the token stream (D-15).
- **Known subtitle-boilerplate lines are dropped** (Radio-Canada, Amara.org, "Merci d'avoir
  regardé cette vidéo") — Whisper training artifacts it emits over silence, not speech. Matching
  is whole-segment and repeat-tolerant; a real sentence containing the phrase is never touched.
  Logged per drop, counted in `transcript.json.artifacts_dropped`. A narrow, documented exception
  to D-05 — see D-21.
- **Glossary not used on this path** — whisper's prompt needs cross-window context, which `-mc 0`
  disables. Stage 3 logs this rather than letting the file look active.
- Measured ~14× realtime (M1 Pro): a one-hour meeting in ~4 minutes.

**Language detection is SpeechAnalyzer-only, whichever engine transcribes.** The measured
detection in D-20 probes each configured locale with `scribe-transcribe` and scores word
confidences; whisper exposes no comparable per-locale probe. `bootstrap.sh` therefore provisions
the SpeechAnalyzer locale models for both engines, and macOS 26 remains a hard requirement even
on a whisper-only machine. Detection fails *open* to the configured default, so a missing model
degrades quality silently — which is why bootstrap fetches them unconditionally.

A winner must clear the 0.62 floor. It must lead by 0.06, or lead on confidence and have at least
100 words and 1.25 times the words of every other language (D-28). When no track gives an answer, the default stands and the note
carries `language_uncertain: true`. **This default matters:** whisper forced to a wrong language
translates the speech, and the translated text then defeats the echo match of D-25.

**Alternative — `apple` (D-17):** `scribe-transcribe --audio <track> --locale <pinned>
--glossary <file> --output <json>`, wrapping `SpeechAnalyzer`. Locale pinned, glossary via
`contextualStrings` (measured ineffective on real audio, D-18), ~133× realtime. Retained and
tested; switch with one config line, then re-run `bootstrap.sh` to provision its models.

### 3c. check — repetition tripwire (D-21)

Its own stage, engine-independent. `quality.find_repetition` sends the job to `failed/` on any of:
a line repeated ≥25 times and occupying ≥60 s (**flood** — catches "Sous-titrage Société
Radio-Canada" and bare "Merci." loops, too short for a word-count rule); a ≥5-word line repeated
≥8 times and occupying ≥60 s (**count**); or repeated lines covering >20% of the audio
(**coverage**). Thresholds sit above the measured false-positive case (genuine backchannel, 7.5%)
and below the real loop (38%).

A shorter local loop does not fail the job (D-26). `quality.find_loop_runs` finds ≥3 identical
≥5-word lines back to back; the first copy stays, and merge tags every later copy `loop: true`.
Render omits tagged lines from the note; `transcript.json` keeps them. The stage result records
the count as `loop_lines`, and the worker log has a warning.

A separate stage on purpose: a job whose `transcribe` completed under the pre-D-21 code resumes
*past* transcribe, and a stage name absent from every existing `progress.json` runs exactly once
for old and new jobs alike.

### 3b. diarize (D-20, D-21)
Single-track jobs only (dual-track roles are ground truth). Reads `transcript-single.json`,
splits it into the same sentences merge will emit, embeds each sentence with the config-pinned
sherpa-onnx speaker model (titanet; windows under 0.6 s are widened forward, except empty
spans, which are skipped rather than widened into whoever speaks next), and runs cosine k-means
with k = `num_speakers`, deterministically seeded. Writes one turn per sentence to
`work/diarization.json`. Neutral `S1`/`S2` labels in first-appearance order; treatment maps
them to people. No pyannote segmentation: its overlapping long turns mislabelled a whole
interview (D-21). **Fail-open**: any failure logs a warning and the transcript stays
unlabelled. ~0.01x realtime; the launchd plist needs `ProcessType: Interactive`, because
Background/Adaptive pin the work onto E-cores (measured 4–6x slower).

### 4. merge
Per-track segments are split to sentence level using word timings (French honorifics and
numbers guarded), then interleaved by start time. `mic` → **Me**, `sys` → **Them** (D-13);
`single` → unlabelled. Timestamps pass through untouched — a test asserts this.

Cross-talk bleed (see ARCHITECTURE.md) remains out of scope until observed.

### 5. enrich
`scribe-cal --from <start-5min> --to <end+5min>`; events scored by overlap with the job
window. Clear winner → attached; runner-up within 80 % of the winner → **all candidates
attached instead, no silent guessing**. A winner that covers under 25 % of the shorter span,
event or recording, is not a match either: every event in the window becomes a candidate
(D-27). Calendar denied/absent → `calendar: null`, note
renders untitled (verified). For `source: "mac"`, a calendar object already present in meta
is used as-is.

### 6. render
- **Note** per `schemas/note-frontmatter.md`; body `[HH:MM:SS] **Me:**/**Them:**` lines
  (no prefix for single-track). Slug from event title; no match → `YYYY-MM-DD-HHMM-untitled`.
- **`transcript.json`** with full word-level data — destined for the archive, not the vault.
- The year in `audio:`/`transcript_json:` paths, the vault folder, and the archive folder is
  **always the job-id's UTC year** — one source of truth, or links rot at the New Year
  boundary (found in review).

### 7. publish
Atomic temp+rename into `<vault>/<vault_transcripts_subdir>/<year>/` (default
`_scribe/transcripts` — raw transcripts are deliberately buried per D-19; the visible vault
layer is LLM-treated notes). LiveSync must never see a partial file.
Name collisions get `-2` suffixes; same-job re-publish is detected via frontmatter `job_id`.

### 8. archive

Before reusing a cached mix, verify its duration. If it is unreadable or truncated,
rebuild it from the original tracks. Check the temporary encode before moving it into
place. The checks on the archive destination still apply.
Encode to Opus (stereo: mic=left, sys=right, so the sides stay separable; mono for single) at
`opus_bitrate` (D-14), then copy `mix.opus`, `transcript.json`, `meta.json` to
`<archive>/<year>/<job-id>/`.

**Verification is double and fail-closed (invariant #1):**
- checksum re-read on the destination for every file (a truncated copy leaves the source
  untouched — tested);
- **duration cross-check**: archived `mix.opus` must cover the longest source track. This
  exists because ffmpeg's `join` ends at the *shortest* input — without `apad` + explicit
  `-t`, unequal tracks (the normal case) silently truncated the archive while checksums
  passed. Found by adversarial review, fixed, and verified with an 85 s/342 s pair.

### 9. cleanup
The worker keeps originals in `done/` for `done_keep_days` (default 3).
Before removal, it checks the archived mix, metadata and transcript against the recorded SHA-256 values.
An unavailable or changed archive blocks removal. The worker warns once and retries on each pass.
`scribe status` shows the warning. Only `retention --apply` records intentional expiry of the matching mix.

---

## Retention (verified)

`scribe retention` — separate pass, not per-job.

- `mix.opus` expires strictly after `audio_days` (default 90, D-14) from the UTC
  start in v1 metadata. Require the complete job ID to match the folder and year.
  The timestamp must match to the second. Older live Mac jobs may have an exact
  start one second later than the folder timestamp. Use that later time for expiry
  and exclude derived times from this exception. Skip ambiguous entries and repeat
  the check before deletion.
- `transcript.json`, `meta.json`, vault notes: forever. The delete path is hard-restricted to
  the audio filename.
- **Dry-run is the default**; deletion requires `--apply`. Verified: dry run touches nothing.

---

## Configuration

Everything in `~/.config/scribe/config.toml` — see `config/config.example.toml` for the
authoritative commented version (paths, tools, locale map, worker thresholds, bitrate,
retention). `$SCRIBE_CONFIG` overrides the location (used by tests).

---

## CLI

```
scribe status        # recording state, worker state, queue depths, failed details
scribe process <wav> [--language fr] [--started-at ISO] [--speakers N] [--run]
                     # --language omitted = measured detection with a confidence floor
                     #   (pooled 40s windows, engine word-confidence, refuses if unclear)
scribe process --mic a.wav --sys b.wav   # dual-track manual enqueue
scribe resume JOB_ID [--language en] [--run]
scribe worker        # drain the inbox (what launchd runs)
scribe retention [--apply]
```

With `--run`, return 0 for completion, 1 for failure or unconfirmed completion, and 3
if this job is still waiting or in progress. The count of other jobs has no effect.

`scribe process` enqueues source `"manual"` (schema updated): assembles in `.tmp/`, writes
`meta.json` last, atomic-renames into `inbox/` — the same contract as every capture source.

---

## Definition of done — all verified 2026-07-27

- [x] A hand-dropped French dual-track recording produces a correctly formatted, interleaved
      note in the vault (synthesized 85 s two-voice corpus; real-meeting accuracy check still
      owed — see D-17).
- [x] Timestamps in the note match the **archived Opus**: three segments spot-checked by
      channel RMS energy at the claimed offsets (speech on the claimed side, −95 dB+ silence
      on the other, silence during the 8 s pause).
- [x] A job SIGKILLed mid-transcription resumes without re-transcribing the finished track.
- [x] A job with no calendar match produces a usable untitled note.
- [x] Corrupt input lands in `failed/` with a readable `failure.json` and a notification.
- [x] Archive verification fails closed: simulated corrupted copy retains the source (test);
      truncated encode is caught by the duration cross-check (test + live run).
- [x] Retention dry-run output reviewed (seeded expired entry listed, nothing deleted;
      `--apply` removed audio only, kept transcript and meta).
