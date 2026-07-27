# PROJECT BRIEF — scribe

## Overview

A fully self-hosted meeting capture and transcription stack, built ahead of a new job starting
August 2026. Two capture sources feed one processing pipeline that produces markdown transcripts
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

**As of 2026-07-27: design locked, nothing built.**

This repository currently contains specifications only. No code has been written. The next
session should start with Phase 0 (see `ROADMAP.md`) — vault and sync — because it is the lowest
risk, unblocks daily note-taking immediately, and is useful even if the capture daemon slips.

The highest-uncertainty item in the whole project is the Core Audio process tap API. Nothing in
`Specs/01-capture-daemon.md` has been verified against macOS 26.5.1 yet.

## Key commands

_None yet — populate as components land._

Expected shape once built:

```bash
scribe status          # daemon state, queue depth, last job
scribe process <path>  # manually enqueue an audio file
scribe retention       # run the audio expiry pass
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
