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

The menu bar turns red and shows **Starting…** before Scribe opens the audio devices.
The timer starts when capture is live. Stop and discard work during startup.

## Development

[macOS CI](.github/workflows/ci.yml) runs on branch pushes, pull requests and merge
groups. The `macos-checks` status requires the Swift and Python jobs. Use this status
in the branch ruleset to require both before merging. The tests use synthetic audio.
They do not require microphone access or install the app.

## Storage and diagnostics

Keep recordings, the archive and the state directory on local storage outside the vault.
Scribe checks the folders at startup. The vault receives Markdown transcripts. Anyone
with access through sync, a backup or an assistant can read them. Scribe cannot detect
every folder monitored by other software.

- `scribe status --storage` shows the local paths and the size of failed jobs. A failed
  job can contain the only copy of a recording. Review it locally before deleting anything.
- `scribe status --report` prints JSON with queue counts and failure details limited to
  job ID, stage, diagnostic code and an optional segment index. Review before sharing.
  The job ID includes the recording time. The report excludes paths and meeting content.
- `worker.log` and `capture.log` rotate weekly or around 1 MiB, keeping one previous file.
  On the next write, Scribe removes logs at least 14 days old. Older installations may
  have written sensitive information into logs and failure reports. Their contents are
  never rewritten by the reporting command.

## Processing and recovery

`scribe process` returns 0 after it queues the input. With `--run`, the result applies to
that job even if the worker handles other recordings.

| Exit code | Result |
| --- | --- |
| 0 | The job finished. |
| 1 | Enqueue or processing failed, or completion could not be confirmed. Check `scribe status`. |
| 3 | The job is still queued or in progress. Keep its ID. Do not enqueue it a second time. |

Both apps accept v1 jobs from macOS, Windows, USB and manual import. They deploy separate
copies of the schema. Each recording must have one `single` track or a `mic` and a `sys`
track. For an older one-track job labelled `mic`, check the original first. If it contains
the whole room, import the original as a single file with `scribe process <file> --language fr`
using the correct language. If a meeting track is missing, recover that track first.
Keep the failed job until you verify the new note and archive.

### Resume a failed or interrupted job

Run `scribe status` to find a failed job ID. Use the full folder name, including any
`-attempt2` suffix. For a queued or interrupted job, use its ID in `inbox/` or
`processing/`. Wait for the worker to become idle.

```text
scribe resume JOB_ID
scribe resume JOB_ID --language en --run
```

The first command queues the job with its existing language. The second explicitly
selects English for all tracks and runs the worker. Use a language in
`[transcribe.locales]`. The exit codes for `--run` are the same as for `scribe process`.
The worker reuses compatible tracks, recalculates dependent steps when needed and
leaves the source audio in the job. Completed jobs in `done/` cannot be requeued.

When the recorder starts, the worker pauses background audio work and retries the
unfinished step later. Disabling echo filtering also disables cached echo marks.
Publication checks the job ID in the initial note header. A conflicting language
gets a separate filename so that existing annotations remain intact.

The worker checks a cached mix before reuse and rebuilds it from the originals if needed.
`scribe retention` previews expiry. Only `--apply` deletes audio. The archive year, job ID
and UTC start in v1 metadata must agree. Older live Mac captures marked `time_source = exact`
may start exactly one second later than the job ID. The later time determines expiry.
Scribe skips ambiguous entries for manual review.

## Model verification

Bootstrap uses the locked Python dependencies and checks the SHA-256 of each selected
Whisper, VAD and speaker model against [the pinned inventory](scripts/model-pins.json).
It checks the cache before downloading and only replaces a managed model after a
successful check. Apple speech assets remain managed by macOS.

To verify the selected files offline after installation, run this from the checkout.

```bash
~/.local/share/scribe/venv/bin/python scripts/install_models.py --verify-only ~/.config/scribe/config.toml
```

For a local model, place the file yourself and configure its trusted SHA-256 using
`model_sha256` or `vad_model_sha256` under `[transcribe.whisper]`, or
`embedding_model_sha256` under `[diarize]`. These files are verified locally and
never downloaded or replaced. Unknown filenames require an explicit digest.
Keep model URLs and digests together when updating the inventory. Check the digest
against the publisher's metadata before changing it.

## Permissions (TCC) observed on macOS 26.5.1

- `whisper-cli` (default engine, D-21): no TCC surface at all — it reads a file the worker
  already owns. Model and VAD assets are fetched by `bootstrap.sh`.
- `scribe-transcribe` (SpeechAnalyzer, the alternative engine): **no prompt at all**; the French
  model auto-downloads on first use.
- `scribe-cal` (EventKit): calendar full-access prompt, once, keyed to the binary's signature —
  **re-grant after every rebuild** (run it once from Terminal and click Allow). Denied access
  is tolerated: notes render untitled.
- launchd agents get **no** access to `~/Documents`/Desktop/Downloads — this is why bootstrap
  installs a versioned runtime under `~/.local/share/scribe` and links its tools into `~/.local/bin`.

Phase 2 (capture daemon) will add: microphone, audio-capture. Record what actually appears.

## Autostart

`ScribeCapture.app` registers itself as a login item on the first run of the copy in
`/Applications`, so the menu bar indicator is present from every boot — a meeting can start at
any time. Toggle it from the menu ("Start at login") or in System Settings → General → Login
Items & Extensions; an opt-out there is never undone on the next launch.

Deliberately **not** a LaunchAgent, unlike the pipeline worker: launchd as the responsible
process is the silent-TCC trap in `Specs/01`. See D-22.

## Update recovery

Bootstrap prepares the tools and the Python environment in a new release folder.
It checks the app signature and runs the configuration check before and after the app swap.
A failed startup check, worker registration or launch request restores the previous files.
If Scribe is already running, finish your meeting. Quit Scribe and reopen it to use the update.
