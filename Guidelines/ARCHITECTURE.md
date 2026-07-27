# ARCHITECTURE

## The central idea

One pipeline, two ingest sources. The capture daemon and the USB ingest script are dumb
front-ends whose only job is producing a **job folder**. Everything expensive and interesting
happens once, downstream, behind that contract.

```
  Mac capture daemon ─┐
                      ├──▶  inbox/<job-id>/  ──▶  pipeline worker  ──▶  vault + archive
  USB ingest ─────────┘         (contract)
```

This is what makes the capture layer swappable. If Core Audio process taps turn out to be a
swamp on macOS 26, a BlackHole-based fallback can emit the same job folder and nothing
downstream changes.

## Job contract

A job is a directory. Its name is `<ISO8601 UTC start>-<short random>`, e.g.
`2026-08-14T093012Z-a1b2c3`. The short suffix exists so two sources starting in the same second
cannot collide.

```
inbox/2026-08-14T093012Z-a1b2c3/
  mic.wav        # 48 kHz, from the input device. Present for source=mac.
  sys.wav        # 48 kHz, from the process tap. Present for source=mac.
  audio.wav      # single track. Present for source=usb instead of mic/sys.
  meta.json      # see Specs/schemas/job-meta.schema.json
```

Rules:

- **A job folder is only visible to the worker once it is complete.** Write to a temp path and
  `rename()` into `inbox/` atomically. A half-written folder that gets picked up produces a
  truncated transcript and no error.
- `meta.json` is written **last**, and its presence is the completion signal.
- `schema_version` is mandatory. The USB path will diverge from the Mac path.

## Pipeline states

Directory state, not database state. Moves are atomic renames on the same filesystem.

```
inbox/       worker has not started
processing/  worker owns it; contains progress.json for resumability
done/        finished; retained briefly then pruned (job folder, not the archive)
failed/      needs a human; emits a notification
```

The worker takes an exclusive lock (`~/.local/state/scribe/worker.lock`) so only one job runs at
a time. On startup it moves anything stale in `processing/` back to `inbox/` — a job interrupted
by a reboot must resume, not vanish.

## Pipeline stages

1. **Validate** — meta.json against schema, audio files present and non-trivial in length.
2. **Prepare** — downsample each track to 16 kHz mono for Whisper. Originals are kept for the
   archive; never record at 16 kHz.
3. **VAD** — Silero, per track. Strips non-speech. Non-optional: `large-v3` hallucinates
   confidently during silence.
4. **Transcribe** — whisper.cpp, `large-v3`, language pinned from `meta.json`, glossary injected
   as `initial_prompt`. Each track independently.
5. **Merge** — interleave both tracks' segments sorted by start time. `mic.wav` → **Me**,
   `sys.wav` → **Them**.
6. **Enrich** — calendar lookup via the `scribe-cal` helper. Title, attendees, event ID.
7. **Render** — markdown note with frontmatter; `transcript.json` with full segment data.
8. **Publish** — note into the vault, atomically.
9. **Archive** — encode audio to Opus, write to the archive, **verify by checksum**, then and
   only then release the source.
10. **Cleanup** — job folder to `done/`.

Each stage writes its completion to `progress.json`, so a resumed job re-enters where it stopped
rather than re-transcribing an hour of audio.

## Component boundaries

| Component | Language | Runs as | Owns |
|---|---|---|---|
| Capture daemon | Swift | Menu bar `.app` (LSUIElement) | Core Audio taps, trigger, indicator |
| `scribe-cal` | Swift | CLI, invoked by others | EventKit lookup → JSON |
| Pipeline worker | Python | launchd agent | Everything after the job contract |
| USB ingest | Swift or Python | launchd agent | DiskArbitration, copy, verify, cleanup |

`scribe-cal` is a separate binary rather than logic inside the daemon because the USB path needs
the same lookup after the fact, and because EventKit's TCC grant is easier to reason about when
it belongs to one small thing.

## Filesystem layout

```
~/.config/scribe/config.toml          # the only place paths live
~/.config/scribe/glossary.txt         # proper nouns for Whisper's initial_prompt
~/.local/state/scribe/                # locks, logs, ingest manifest
~/Scribe/inbox|processing|done|failed/
<archive root>/2026/<job-id>/         # mix.opus, transcript.json, meta.json
<vault>/Meetings/2026/                # the notes
```

The archive root is configurable and should point at an external SSD if one is available. It is
deliberately **outside the vault** — audio in an Obsidian vault destroys LiveSync.

## Known problem: cross-talk bleed

If the meeting plays through speakers rather than headphones, the far end's voice lands in
`mic.wav` as well as `sys.wav`. Both get transcribed, and the merged transcript double-prints
everything the other party said, attributing half of it to **Me**.

v1 assumes headphones and does not solve this. If it becomes a real problem, the cheap mitigation
is energy-gating the mic track against the sys track before transcription; the correct one is
acoustic echo cancellation. Do not build either until the problem is observed — headphones are
the normal case for calls.

## Trust boundaries

- **The VPS is untrusted storage.** It is rented hardware. It sees only LiveSync ciphertext and
  restic ciphertext. Nothing on the VPS can read a note.
- **Consequence:** no server-side process can operate on vault contents. Any LLM access to notes
  happens on the Mac, where plaintext lives. This is a deliberate trade — see DECISIONS.md.
- Audio never leaves the Mac and its archive volume.
