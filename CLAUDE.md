# CLAUDE.md — scribe

Self-hosted meeting capture, transcription, and note pipeline. All data stays on hardware
Alexis controls. No subscriptions.

## Session start

1. Read `Guidelines/PROJECT_BRIEF.md` — overview and current state.
2. Read `Guidelines/ARCHITECTURE.md` — the pipeline and the job contract.
3. Read `Guidelines/DECISIONS.md` — what was decided and *why*. Do not relitigate settled
   decisions without new evidence; if you think one is wrong, say so explicitly and cite the
   evidence rather than quietly building something else.
4. Read the spec for whatever component you're touching in `Specs/`.

## What this project is not

- **Not a notes product.** No summarization, no AI chat, no templates. The transcript is the
  deliverable. Downstream use of the notes is a separate concern handled by hand or by Claude
  against the vault later.
- **Not multi-user.** One person, two devices (Mac + iPhone), one VPS.
- **Not real-time.** Everything downstream of capture is batch and async. Latency does not matter.

## Hard invariants

These have burned other people building this exact thing. Violating them loses data.

1. **Never delete source audio until the archive copy is verified.** Not "copied" — verified by
   checksum, on the destination. This applies to the USB ingest path especially.
2. **Every job folder carries `schema_version`.** Two capture sources feed one pipeline; they
   will diverge. Version the contract from the first commit.
3. **The pipeline never runs transcription while a recording is active.** 16GB M1 Pro. Queue and
   drain after the meeting ends.
4. **The transcription language is pinned per job, never auto-detected.** See
   `Specs/02-pipeline-worker.md`. (Engine is Apple SpeechAnalyzer per D-17; the rule survives
   any engine.)
5. **If a Whisper engine is ever used, VAD before transcription, always** — large-v3
   hallucinates on silence. Not applicable to SpeechAnalyzer (verified; see D-11/D-17).
6. **The vault holds text only.** Audio in the vault destroys LiveSync.
7. **The recording indicator must be unambiguous.** Consent posture depends on the human always
   knowing the state without thinking about it.

## Conventions

- **Config lives in one file**, `~/.config/scribe/config.toml`. No hardcoded paths anywhere —
  a new Mac is likely within the year and the whole stack must come back from a bootstrap script.
- **Job state is directory state.** `inbox/ → processing/ → done/ → failed/`. Debuggable with `ls`.
  Do not introduce a database for this.
- **`failed/` is a place you actually look.** Anything that lands there emits a notification.
- Swift for anything touching Core Audio, EventKit, or the Speech framework. Python for the
  pipeline worker.
- Shell out to helper binaries (`scribe-transcribe`, `scribe-cal`, `ffmpeg`) rather than
  binding to frameworks from Python.
- **Deployed runtime lives outside `~/Documents`** (`~/.local/share/scribe`, `~/.local/bin`):
  launchd agents have no TCC grant for Documents/Desktop/Downloads and die with EPERM if the
  venv or binaries live there. `bootstrap.sh` handles this; don't "simplify" it into symlinks
  back into the repo.

## Git

Per global rules: **never commit to `main`.** Branch first — `git switch -c claude/<topic>`.
A global PreToolUse hook enforces this, but the habit is the real protection.

## Verification standard

Do not mark a component done without demonstrating it works on real input. For the capture
daemon specifically, "it compiled" and "it produced a file" are not the same as "it captured a
real meeting with both tracks aligned." Prove it with an actual call.

## Known-unverified claims

Anything marked **VERIFY** in a spec is something written from general knowledge that has not
been confirmed against macOS 26.5.1 on this machine. Confirm before building on it, and update
the spec with what you find — including the negative results.
