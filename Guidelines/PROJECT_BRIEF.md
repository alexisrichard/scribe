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
| Mac | MacBook Pro, Apple M1 Pro, 16 GB RAM, macOS Tahoe 26.5.1 |
| Server | Existing Hetzner VPS (specs TBC — check disk before sizing the archive) |
| Phone | iPhone, Obsidian mobile |
| Portable recorder | **Not purchased.** Phase 3, deferred. |

A new Mac is possible with the job. Everything must be reproducible from a bootstrap script.

## Language profile

**90% French, 10% English. No code-switching within a single meeting.** This is why the Whisper
language is pinned per job rather than auto-detected, and why the accuracy/speed trade favours
full `large-v3` over `large-v3-turbo`.

## The four components

1. **Capture daemon** (`Specs/01-capture-daemon.md`) — Swift menu bar app. Core Audio process
   taps. Auto-triggers when an allowlisted app acquires the mic. Emits dual-track audio + metadata.
2. **Pipeline worker** (`Specs/02-pipeline-worker.md`) — Python, launchd. VAD → Whisper →
   merge → markdown → vault → archive → retention.
3. **Vault sync** (`Specs/03-vault-sync.md`) — CouchDB + Caddy on Hetzner, Obsidian Self-hosted
   LiveSync with E2E encryption, encrypted restic backup.
4. **USB ingest** (`Specs/04-usb-ingest.md`) — deferred. Contract defined so it slots in later.

## Current state

**As of 2026-07-27 (evening): Phase 1 built, deployed, and verified. Phases 0, 2, 3 not started.**

- **Pipeline worker is live**: launchd agent `com.alexisrichard.scribe.worker` watches
  `~/Scribe/inbox/`, 51 unit tests green, every Definition-of-Done item in
  `Specs/02-pipeline-worker.md` demonstrated on real runs (including crash-resume, fail-closed
  archive verification, and a truncation bug found by adversarial review and fixed).
- **Engine decision changed**: Apple SpeechAnalyzer instead of whisper.cpp — see **D-17**
  (supersedes D-09; no VAD stage, no downsample). Verified ~14× realtime on short clips,
  ~5× on real hour-long audio. **Real-audio test (2026-07-31)**: two ~1 h phone-recorded
  meetings (fr thick accent / en Italian accent) transcribed very readably, mean word
  confidence 0.90; systematic weakness is proper nouns and jargon — glossary seeded from
  the observed misses. Alexis to give the final quality verdict.
- **Helpers built**: `scribe-transcribe` (SpeechAnalyzer CLI) and `scribe-cal` (EventKit CLI),
  both in `swift/`. `bootstrap.sh` reproduces the whole stack on a fresh Mac.
- **Two deployment gotchas encoded in bootstrap.sh** (don't undo): runtime installs outside
  `~/Documents` (launchd + TCC), and the project wheel is force-reinstalled (uv caches by
  version).
- One demo job end-to-end in `~/Scribe/done/`, its note in `~/Documents/Vault/Meetings/2026/`.

Next: **Phase 0 (vault + sync)** needs Alexis present (VPS access, passphrases, iPhone). Then
Phase 2, the capture daemon — still the highest-uncertainty component; nothing in
`Specs/01-capture-daemon.md` verified against macOS 26.5.1 yet.

## Key commands

```bash
scribe status                      # recording state, queue depths, failures
scribe process <wav> [--run]       # manually enqueue (also --mic X --sys Y)
scribe worker                      # drain the inbox (launchd runs this)
scribe retention [--apply]         # audio expiry; dry-run by default
./bootstrap.sh                     # full stack from a fresh checkout
python3 scripts/make_test_audio.py <dir>   # synthetic French test corpus
cd pipeline && uv run pytest       # unit tests
```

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
