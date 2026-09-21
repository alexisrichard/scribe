# scribe

Self-hosted meeting capture, transcription, and note pipeline. All data stays on hardware
Alexis controls. The transcript is the deliverable — no summarization, no AI notes (D-05).

Start with `Guidelines/PROJECT_BRIEF.md`, then `Guidelines/ARCHITECTURE.md` and
`Guidelines/DECISIONS.md`. Per-component specs live in `Specs/`.

## Layout

```
Guidelines/     brief, architecture, decisions (the "why")
Specs/          per-component specs + schemas (the contract)
pipeline/       Python worker — Phase 1, built (Specs/02)
swift/          scribe-transcribe (SpeechAnalyzer, alt engine) + scribe-cal (EventKit) helpers
launchd/        agent template (installed by bootstrap)
config/         config.toml + glossary examples (installed to ~/.config/scribe/)
scripts/        make_test_audio.py — synthetic French two-track corpus
bootstrap.sh    whole stack from a fresh checkout, idempotent
```

## Setup

```bash
./bootstrap.sh
```

Then run the "Remaining manual steps" it prints (calendar permission).

## Permissions (TCC) observed on macOS 26.5.1

- `whisper-cli` (default engine, D-21): no TCC surface at all — it reads a file the worker
  already owns. Model and VAD assets are fetched by `bootstrap.sh`.
- `scribe-transcribe` (SpeechAnalyzer, the alternative engine): **no prompt at all**; the French
  model auto-downloads on first use.
- `scribe-cal` (EventKit): calendar full-access prompt, once, keyed to the binary's signature —
  **re-grant after every rebuild** (run it once from Terminal and click Allow). Denied access
  is tolerated: notes render untitled.
- launchd agents get **no** access to `~/Documents`/Desktop/Downloads — this is why bootstrap
  installs the runtime under `~/.local/share/scribe` and copies binaries to `~/.local/bin`.

Phase 2 (capture daemon) will add: microphone, audio-capture. Record what actually appears.

## Autostart

`ScribeCapture.app` registers itself as a login item on the first run of the copy in
`/Applications`, so the menu bar indicator is present from every boot — a meeting can start at
any time. Toggle it from the menu ("Start at login") or in System Settings → General → Login
Items & Extensions; an opt-out there is never undone on the next launch.

Deliberately **not** a LaunchAgent, unlike the pipeline worker: launchd as the responsible
process is the silent-TCC trap in `Specs/01`. See D-22.
