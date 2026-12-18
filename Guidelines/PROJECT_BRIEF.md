# PROJECT BRIEF — scribe

## Overview

A fully self-hosted meeting capture and transcription stack, built ahead of a new job
starting 2026-09-07 (NeverHack). Two capture sources feed one processing pipeline that produces markdown transcripts
in an Obsidian vault synced between Mac and iPhone via a self-hosted CouchDB on a Hetzner VPS.

**Constraints that drive every decision:**
- All data on hardware Alexis controls (own Mac, own VPS). No third-party cloud services.
- No subscriptions.
- Invisible to meeting participants' software (no bot joins the call).
- Recording posture must support announcing it — see Consent below.

**Explicitly out of scope for v1:** summarization, AI-generated notes, speaker diarization
beyond the free me/them split, real-time transcription.

## Hardware and environment

| | |
|---|---|
| Mac | MacBook Pro, Apple M1 Pro, 16 GB RAM, macOS Tahoe 26.6.1 (build 25G76) |
| Server | Existing Hetzner VPS (specs TBC — check disk before sizing the archive) |
| Phone | iPhone, Obsidian mobile |
| Portable recorder | **Not purchased.** Phase 3, deferred. |

A new Mac is possible with the job. Everything must be reproducible from a bootstrap script.

## Language profile

**90% French, 10% English. No code-switching within a single meeting.** This is why the Whisper
language is pinned per job rather than auto-detected, and why the accuracy/speed trade favours
full `large-v3` over `large-v3-turbo`. **Superseded by D-21:** measured on a real French
meeting, `large-v3` looped over 38% of the timeline while `large-v3-turbo` stayed clean and read
the domain vocabulary better. Turbo is what runs.

## The four components

1. **Capture daemon** (`Specs/01-capture-daemon.md`) — Swift menu bar app. Core Audio process
   taps. Three explicit modes — Teams meeting / In person meeting / Other (D-23). Emits
   dual-track audio, or a single mic track for an in-person meeting, plus metadata.
2. **Pipeline worker** (`Specs/02-pipeline-worker.md`) — Python, launchd. VAD → transcribe →
   merge → markdown → vault → archive → retention.
3. **Vault sync** (`Specs/03-vault-sync.md`) — CouchDB + Caddy on Hetzner, Obsidian Self-hosted
   LiveSync with E2E encryption, encrypted restic backup.
4. **USB ingest** (`Specs/04-usb-ingest.md`) — deferred. Contract defined so it slots in later.

## Current state

**As of 2026-09-22: Phases 1 and 2 built, running, and proven on real meetings.
Phase 0 (vault sync) not started.**

Working end to end on this Mac, unattended:

- **Capture daemon** — `ScribeCapture.app` (menu bar, `com.alexisrichard.scribe`, signed with a
  stable Apple Development identity). Core Audio process taps are **proven** on macOS 26.6:
  tap + mic through one aggregate device, both tracks from a single IOProc, sample-aligned by
  construction. Recording starts only when a human picks a mode (D-23) — the auto-trigger and
  its debounce are gone. Mic-only capture for in-person meetings needs no system-audio grant.
  Starts at login via SMAppService (D-22). Panic hotkey ⌃⌥⌘D, crash recovery.
- **Pipeline worker** — launchd agent, verified on real French and English meetings.
  whisper.cpp `large-v3-turbo` with VAD and a repetition tripwire (D-21, engine selectable —
  Apple SpeechAnalyzer retained behind one config line), measured language detection with a
  confidence floor and word-count check (D-20, D-28), single-track diarization (per-sentence embeddings + k-means, D-21),
  crosstalk suppression for dual-track jobs (D-25), checksum-verified Opus archive, retention
  with dry-run default. It drains by itself: on 2026-09-22 a job was picked up 6 s after the
  recording stopped and published 2 min 21 s later, unprompted.
- **Vault** — `~/Documents/Vault/Neverhack`. Raw transcripts land buried in
  `_scribe/transcripts/`; the visible layer is LLM-treated notes owned by the NeverHack
  project (D-19). No LiveSync yet.

**Proven by real runs:**

| date | what it proved |
|---|---|
| 2026-09-21 | 68 min NeverHack onboarding, 13,616 words — but via the room mic, tap silent |
| 2026-09-21 | 60 min **in-person** meeting: one `single`-role track, diarized |
| 2026-09-22 | 35 min Teams call: **both tracks non-silent**, Me/Them from capture roles, calendar title and attendees |

**Dev setup:** `cd pipeline && uv sync && ../scripts/link-onnxruntime.sh .venv`, then
`.venv/bin/python -m pytest` (196 tests as of 2026-11-05). Without the link script,
`import sherpa_onnx` fails in any fresh venv.

**Deploying:** run `./bootstrap.sh` from a worktree that has *everything* merged. It installs
whatever worktree it is run from, wholesale — see the convention in `CLAUDE.md` and the
one-line staleness check there. Everything is on `main` as of 2026-09-22; keep it that way.

**2026-11-05:** two defects fixed on a branch, from a treatment of eight meetings. A calendar match
now needs 25 % coverage (D-27). A narrow language probe is settled by word count, and a language
guess is marked on the note (D-28). Published notes keep their old content.

### Definition of done — what is left

The `Specs/01` list is mostly closed. Still open:

- [ ] Clap alignment measured on a real call (the tracks are aligned by construction, but the
      transient has never been checked in both files).
- [ ] A meeting spent entirely muted still produces a job.
- [ ] Connecting AirPods mid-call does not split or corrupt the recording.
- [ ] "Other ▸" lists an app **once**, not once per helper process (implemented and unit-safe,
      never seen on screen).

### Known gaps, in priority order

1. **Recording on speakers puts the far end on both tracks.** D-25 suppresses the duplicate in
   the transcript, validated on a real meeting (132 duplicates, 129 suppressed, 3 kept by the
   audio veto). Headphones avoid it entirely and give better audio; the suppression is the
   safety net for when they are not to hand.
2. **Teams clips the microphone.** Once a VoIP client opens the shared input, macOS applies
   voice processing to it and the boosted samples reach every reader — measured float peak
   23.2, 10,399 samples clipped by the Int16 write (D-24). Not fixable from here and not a
   settings problem; the daemon now measures and records it.
3. **The menu bar icon is dropped during a call — cause proven, mitigated by hand.** macOS
   lays status icons out from the right and hides the ones at the **left end** when the row
   runs out of space before the notch (notch x 771–956 on this display; 139 pt free right of
   it). A Teams call takes about 190 pt: a ~150 pt meeting item ("3m: <meeting name>") and a
   ~40 pt audio and video indicator. The scribe item also **doubles from 33 pt to 74 pt when
   recording starts** (measured live), because of the bold symbol and the timer text. Measured
   on 2026-09-23: the icon vanished seconds after the recording started. The app had **no saved
   preferred position**, so it floated to the left end — the end macOS cuts. Fixed by hand:
   ⌘-dragged to the right end of the third-party icons (x=1355, saved position 342 from the
   right edge), which leaves ~399 pt of icons and space for macOS to eat first. **Trap:** a
   ⌘-drag to the left can park the icon **under the notch**, where it is invisible and
   unclickable — seen at saved position 821, item at x=883. No code guard yet; an explicit
   `autosaveName` plus a clamp that rejects a saved position under or left of the notch is the
   fix. Separately, `AppleMenuBarVisibleInFullscreen` was set to true on 2026-09-22, because
   Teams runs in a full-screen space and macOS hides the menu bar there by default. That is a
   real second cause, but it was not the cause of the dropped icon.
4. Device change mid-recording is **detected, not handled** — a watchdog finalizes the job and
   notifies after 20 s of silence; the spec's preferred "rebuild the aggregate and continue" is
   not built. The AirPods test will say how urgent this is.
5. Safari's audio family is **unverified** (`[capture.families]` ships a
   `com.apple.WebKit` guess). Chrome and Teams are the daily drivers. Note that a
   `com.apple.WebKit` alias is deliberately NOT added for Teams: it would tap every WebKit
   process on the machine, including Safari's.
6. Phase 0 (CouchDB + LiveSync + restic) not started — needs VPS access and passphrases.
7. `scribe-cal` calendar access **is granted** in the launchd context — a 2026-09-22 Teams job
   published with title, attendees and organiser. It still fails (exit 5) when run from an
   interactive or agent shell, so re-running `enrich` by hand loses the calendar. Notes render
   untitled whenever no event overlaps the job window, which is always true for a file enqueued
   with `scribe process`.

## Consent

Meetings will be recorded in France, where recording a conversation without participants'
knowledge is legally fraught even for personal use, and where the new employer will likely have
its own policy. The operating norm is to **announce it at the top of the meeting**. The menu bar
indicator exists to make the recording state impossible to forget — that is a functional
requirement, not decoration.

Confirm the employer's recording policy before the first day.

## Open questions

- **Where are work meetings physically taken?** If the job issues a managed laptop and Zoom runs
  there, this Mac cannot hear the call. The whole capture-daemon half of the project assumes
  meetings happen on this machine. Confirm on day one.
- **Hetzner VPS disk size** — determines whether the audio archive gets an offsite copy or stays
  Mac-local only.
- **Portable recorder choice** — deferred. Only hard requirement is that it mounts as plain USB
  Mass Storage with no proprietary companion app.
