# Spec 01 — Capture daemon

**Status:** spike complete and green (2026-08-01). **Risk: retired — dual-track capture is proven on this machine.**
**Phase:** 2 (see ROADMAP.md)

A Swift menu bar app that detects meetings, records two synchronized audio tracks, and emits a
job folder. It does nothing else. It does not transcribe, summarize, or store notes.

---

## Read this first

**Spike run 2026-08-01 against macOS 26.6 (build 25G72) — most VERIFY items are now settled.**
The probe lives at `swift/Sources/scribe-capture-probe/`; re-run it after any OS update.

| Item | Result |
|---|---|
| `kAudioHardwarePropertyProcessObjectList` | **CONFIRMED** — 23 process objects enumerated |
| `kAudioProcessPropertyBundleID` | **CONFIRMED** — readable per object |
| `kAudioProcessPropertyIsRunningInput` / `Output` | **CONFIRMED** — self-test showed `IsRunningInput = 1` on our own process while capturing. The D-08 trigger signal is live and truthful. |
| `kAudioHardwarePropertyTranslatePIDToProcessObject` | **CONFIRMED** — pid → object (pid passed as qualifier data) |
| Property listener on the process list | **CONFIRMED** — `AudioObjectAddPropertyListenerBlock` registers; no polling needed |
| `CATapDescription(stereoMixdownOfProcesses:)` + `AudioHardwareCreateProcessTap` | **CONFIRMED** |
| `AudioHardwareCreateAggregateDevice` + `kAudioAggregateDeviceTapListKey` | **CONFIRMED** — private aggregate, mic sub-device + tap, `kAudioSubTapDriftCompensationKey` on |
| **One IOProc delivering both streams** | **CONFIRMED** — 2 streams (mic 1 ch, tap 2 ch), **identical frame counts from the same callback**. Sample alignment holds; the merge stage's correctness requirement is satisfied by construction. |
| **Tap audio content, sustained** | **CONFIRMED** — 60 s tone, 15 s capture: tap RMS 0.0884 in **15/15** seconds, flat. Tap does not decay or stop. |
| **Mic audio content, simultaneous** | **CONFIRMED** — 15/15 seconds, room level 0.0024 |
| Format | Aggregate ran at the input device's 48 kHz; tap arrived stereo Float32, mic mono Float32 |

### Meeting apps are multi-process: tap the BUNDLE FAMILY, never one process

Found by real testing on 2026-08-01, after three consecutive captures produced a
silent `sys.wav` that was initially misread as a permissions problem.

```
obj 129 pid 1392  com.google.Chrome         out=0   <- the main process renders NO audio
obj 125 pid 2213  com.google.Chrome.helper  out=1   <- the audio is here
obj 127 pid 2220  com.microsoft.teams2.modulehost   <- Teams, same story
```

Chrome, Teams, Slack, Electron apps and Claude all render audio in **helper**
processes. A tap on the main process is created successfully, starts
successfully, and delivers **pure silence forever**. Nothing in any return code
says so.

Two consequences, both implemented:

1. **The tap covers the whole family.** Collect every audio process object whose
   bundle id equals the app's or starts with `<app>.`, and pass the array to
   `CATapDescription(stereoMixdownOfProcesses:)`. The blocklist is applied here
   too, not only to the trigger.

   **Consent consequence, stated plainly:** the tap is scoped to one app, so a
   separate app (Spotify, system alerts) never reaches `sys.wav` — but for a
   *browser* the family is every tab. A YouTube video playing in another Chrome
   tab during a Meet call IS captured and transcribed. There is no way around
   this while the meeting itself is a browser tab; be aware of it when a call is
   recorded, and use the panic hotkey if something private plays.
2. **The allowlist matches families too.** It is
   `com.google.Chrome.helper` that holds the microphone, never
   `com.google.Chrome`, so exact-match allowlisting means **the trigger never
   fires for any browser or Electron meeting app**. Matching is prefix-based
   (`com.google.Chrome` matches its helpers); the blocklist uses the same rule
   so it still wins.

Verified with the production `CaptureEngine`:
`ScribeCapture --self-test com.google.Chrome 12` → mic ✓, tap ✓.

**VERIFY — Safari, still unconfirmed.** Safari does not use the `com.apple.Safari.`
prefix for audio; WebKit content processes appear as `com.apple.WebKit.*`. A
config alias map now exists for exactly this shape:

```toml
[capture.families]
"com.apple.Safari" = ["com.apple.WebKit"]
```

The mechanism is implemented and shipped with that default, **but it has not
been proven against real Safari audio** — an attempt on 2026-08-01 failed to get
Safari to play, and the only `com.apple.WebKit.GPU` object present belonged to a
thumbnail extension (`out=0`). To settle it: play audio in a Safari tab, then

```
open -a ScribeCapture --args --self-test com.apple.Safari 10
```

and check `capture.log` for `tap: carries audio`. If the alias is wrong, widen
it — the process list from `scribe-capture-probe --list-processes` while Safari
plays will show the real bundle id. Chrome is the daily driver, so this is not
blocking.

### Never trust "the tap started" — measure the samples

Both this bug and the TCC bug below present identically: success everywhere, and
silence on disk. The daemon therefore measures peak amplitude per track and
records digital silence in `meta.json` notes plus a notification, and
`--self-test <bundle-id> [seconds]` exists to check any app on demand.

**Run it as the app, not from a shell**, or it proves nothing about the daemon:
TCC grants attach to the *responsible* process, so a shell run is judged under
Terminal's grants (which are usually broader) and can pass while the daemon
still records silence.

```
open -a ScribeCapture --args --self-test com.google.Chrome 12   # correct
./ScribeCapture --self-test com.google.Chrome 12                # Terminal's grants
```

Results go to `~/.local/state/scribe/capture.log`. It refuses to run while a
real recording is in progress, and deletes its temporary capture unless
`--keep` is passed.

### TCC is per responsible process — this is why D-16 exists

Reproduced: the same signed binary captures **silence** from the tap when launched by an agent
shell, and full-level audio when launched from Terminal, with no error either way. macOS grants
"screen & system audio recording" against the *responsible* process and **fails silently** when
it is not granted.

Consequences for the daemon, all load-bearing:
- Ship as an `.app` with a stable bundle ID and a stable signature (D-16). The bundle is the
  grant holder; a bare CLI inherits its launcher's grant and behaves differently per launcher.
- **Never trust "the tap started" as proof of capture.** A silent tap is indistinguishable from
  a quiet meeting via return codes. The daemon must measure signal on both tracks early in a
  recording and warn if the tap is digitally silent (all-zero, not merely quiet).
- Re-granting is required after any signing-identity change.

### Two implementation facts the spike bought (both cost a crash to learn)

1. **The IOProc block must be created in a `nonisolated` context.** A closure formed inside a
   `@main` type's `main()` inherits `MainActor` isolation; Swift 6 then traps
   (`_dispatch_assert_queue_fail`) the instant the HAL calls it on its realtime IO thread.
   Build the block from a free `nonisolated` function and hand it state via an
   `@unchecked Sendable` class. This will bite the daemon identically.
2. **Read the crash report, not the exit code.** These failures surface as bare SIGTRAP
   (exit 133) with no stderr; `~/Library/Logs/DiagnosticReports/*.ips` has the real story.

### Running the spike

```
swift build -c release
./.build/release/scribe-capture-probe [--tap-only|--mic-only] <some-audio-file.wav>
```

Run it **from Terminal**, not from an agent shell, so the TCC prompts actually appear.
Anything still marked VERIFY below is unconfirmed; update this spec with what you find,
**including negative results.**

Prior art worth reading before writing a line:
- **Hyprnote** — open source (Rust/Tauri), solved exactly this problem in public.
- **AudioCap** — a focused open-source process-tap example.
- Apple's AudioTap sample code — thin, but authoritative on the API shape.

---

## Bundle and signing — do this before any capture code

Per D-16:

- Ship as an `.app` bundle with `LSUIElement = true` (menu bar only, no Dock icon).
- **Fix the bundle identifier now and never change it.** Suggested: `com.alexisrichard.scribe`.
- Obtain a signing identity (a free Apple developer account is sufficient for local use) and sign
  consistently. TCC grants key on bundle ID *plus* code signature — a changed signature silently
  drops permissions, and the resulting failures look like API bugs.
- `Info.plist` needs `NSMicrophoneUsageDescription` and a calendar usage string if the daemon
  invokes `scribe-cal` in-process. **VERIFY** whether macOS 26 requires an additional usage
  string for audio capture via process taps.

Expected TCC prompts: microphone, audio capture, and calendar. Grant them deliberately and note
in the README exactly which ones appeared — future-you on a new Mac will need that list.

---

## Trigger

Per D-08: **start when an allowlisted app acquires the microphone.** Not on output.

### Detection

macOS 14.2+ exposes audio process objects through the Core Audio HAL. **VERIFY** all of these
against macOS 26.5.1:

- `kAudioHardwarePropertyProcessObjectList` — enumerate audio processes
- `kAudioProcessPropertyBundleID` — identify them
- `kAudioProcessPropertyIsRunningInput` — the signal we care about
- `kAudioProcessPropertyIsRunningOutput` — used to pick the tap target

Register a property listener for changes rather than polling. If listener notifications turn out
to be unreliable, fall back to polling at ~2 s — but measure before assuming.

### Allowlist

Bundle IDs, in config, user-editable. **VERIFY each — several have changed across versions:**

| App | Bundle ID (verify) |
|---|---|
| Zoom | `us.zoom.xos` |
| Microsoft Teams | `com.microsoft.teams2` (new) / `com.microsoft.teams` (classic) |
| Google Chrome | `com.google.Chrome` |
| Safari | `com.apple.Safari` |
| Slack | `com.tinyspeck.slackmacgap` |
| Webex | `Cisco-Systems.Spark` |
| FaceTime | `com.apple.FaceTime` |

Also maintain a **blocklist** that wins over the allowlist, for apps that should never trigger a
recording regardless.

### Debounce — both edges

- **Start:** require ~10 s of sustained mic use before committing to a job. Kills mic tests,
  Slack huddle previews, and "can you hear me" false starts.
- **Stop:** require ~30 s of released mic before finalizing. Survives a mid-call device switch
  (AirPods connecting) without splitting one meeting into three jobs.

Both values belong in config.

### The muted-participant case — verify this early

Zoom and Teams mute in software and normally hold the input device open, so a meeting where you
never speak should still register as `IsRunningInput`. **This is an assumption and it is a silent
failure mode** — you would only discover it by losing a meeting you sat quietly through. Test it
deliberately: join a call, stay muted the entire time, confirm a job is produced.

---

## Capture

### What to tap

The triggering app determines the tap target. Zoom triggers → tap Zoom's output. Chrome triggers
→ tap Chrome's output. Unrelated system audio is never captured — this is the main thing a
BlackHole setup gets wrong.

### Mechanism

**VERIFY the whole of this section.**

1. Create a process tap for the target process: `CATapDescription` (there is an initializer
   along the lines of `init(stereoMixdownOfProcesses:)`) passed to `AudioHardwareCreateProcessTap`.
2. Create an **aggregate device** combining that tap and the current default input device —
   `AudioHardwareCreateAggregateDevice`, with the tap referenced via the aggregate's tap list key
   (`kAudioAggregateDeviceTapListKey` or equivalent).
3. Install a single `AudioDeviceIOProc` on the aggregate. One callback delivers both streams,
   sample-synchronized.
4. Write each stream to its own file via `AVAudioFile` / `ExtAudioFile`.

**The aggregate-device approach is the point.** Two independently-started recordings drift, and
the merge step (Spec 02) interleaves segments by timestamp — drift there means the transcript
attributes speech to the wrong side. Sample alignment is a correctness requirement, not a nicety.

### Format

- 48 kHz, both tracks. Do **not** record at 16 kHz — the pipeline downsamples for Whisper and the
  originals go to the archive.
- Mono per track is sufficient. If the tap only yields stereo, keep stereo and let the pipeline
  mix down.
- Write incrementally to disk. Never buffer a whole meeting in RAM — 16 GB machine, and a crash
  at minute 55 must not lose the meeting.

---

## Edge cases that will actually bite

These are the second weekend of work. Budget for them.

- **Default input device changes mid-recording** (AirPods connect/disconnect). The aggregate
  device's input member is now stale. Decide: rebuild the aggregate and continue the same job, or
  split. Prefer continue.
- **Sample-rate mismatch** between the tap and the mic. The aggregate device should reconcile,
  but verify rather than trust.
- **The tapped app quits mid-meeting.** Finalize the job cleanly; do not leave a zero-byte file.
- **Sleep / wake.** A closed lid mid-meeting must not corrupt the in-progress files.
- **Disk full.** Detect early and stop with a clear notification rather than writing garbage.
- **Daemon crash mid-recording.** Files written incrementally should still be a valid job — on
  next launch, detect an orphaned in-progress folder and finalize it into `inbox/`.

---

## Lifecycle — starting at login

Per D-22, the app registers itself as a login item via `SMAppService.mainApp` on the first run
of a copy installed in `/Applications`. **Not a LaunchAgent**: a plist that exec's
`Contents/MacOS/ScribeCapture` makes launchd the responsible process, which is the silent-tap
failure documented above under "TCC is per responsible process". `SMAppService` launches the
bundle the way Finder does, so the app remains its own responsible process.

Registration is one-shot, gated on `~/.local/state/scribe/login-item.registered`, so an opt-out
from the menu or System Settings is never quietly undone on the next launch. State is shown and
toggled by the "Start at login" menu item, which re-reads `SMAppService.status` every time the
menu opens — the user can change it in System Settings, and a stale checkmark would be a lie.

Verification that this is really registered, without a reboot — **one command, because it is
the only one that proves anything**:

```
sfltool dumpbtm | grep -A6 ScribeCapture   # Type: app, Disposition: [enabled, allowed, …]
```

Two checks that look like evidence and are not — both were tried first, and both are worthless
here (measured 2026-09-10):

- `launchctl print gui/$(id -u) | grep application.com.alexisrichard.scribe` — LaunchServices
  registers **every** running GUI app under `application.<bundle-id>.<hash>`. Twelve apps
  matched that shape on this machine. It proves scribe is *running*, not that it will start at
  login.
- `lsappinfo info -only responsibleid $(pgrep -x ScribeCapture)` returning NULL — Obsidian,
  Chrome and Dropbox all return NULL too. Every normally-launched GUI app does. Worse, the
  instance it measures was launched by Finder, not by the login-item path, so it says nothing
  about the case that matters.

**VERIFY — the reboot itself.** That the app comes back after a real restart *and still captures
non-silent system audio* has not been confirmed; only the registration has, and the two checks
above cannot close that gap. `SMAppService` services are not kickstartable
(`launchctl kickstart` → `102: Operation not supported on socket`), so the login path cannot be
simulated. Confirm on the next restart and record the result here, including a negative one.

---

## User interface

Deliberately minimal. Three requirements:

1. **An unambiguous recording indicator in the menu bar.** Per the consent posture in
   PROJECT_BRIEF, knowing whether you are recording must never require thinking. Distinct icon,
   not a subtle colour shift.
2. **A global hotkey for stop-and-discard.** Panic button. Stops immediately and deletes the
   in-progress files without producing a job.
3. **Manual start/stop**, for meetings the trigger misses and for in-person conversations at the
   desk.

Plus one setting, not a feature: a **"Start at login" toggle** (D-22). It earns its place in
the menu because an autostart the user cannot see or switch off is a consent problem.

Nothing else. No preferences window in v1 — config is a TOML file.

---

## Output

Writes a job folder per `Guidelines/ARCHITECTURE.md`. Critically:

- Assemble in a temp directory, then `rename()` into `inbox/` atomically.
- Write `meta.json` **last** — its presence is the completion signal.
- Populate `trigger_app`, `bundle_id`, `started_at`, `ended_at`, `source: "mac"`,
  `schema_version`.
- Invoke `scribe-cal` at finalization to attach calendar context while the time window is known
  precisely.

### Recording state file (contract with the pipeline — already implemented on the worker side)

The worker refuses to start a job while a recording is active, checked via
`~/.local/state/scribe/recording.json`:

```json
{ "recording": true, "job_id": "<current job>", "updated_at": "<ISO8601 UTC>" }
```

The daemon must write this on start/stop **and refresh `updated_at` at least every ~60 s while
recording** — the worker treats anything older than `recording_state_ttl_s` (default 300 s,
config) as *not recording*, so a crashed daemon cannot wedge the pipeline. Write it atomically
(temp + rename).

---

## Definition of done

Not "it compiles" and not "it produced a file." All of:

- [ ] A real Zoom call produces a job folder with both tracks present and non-empty.
- [ ] The two tracks are sample-aligned — verify by clapping once and confirming the transient
      lands at the same offset in both files.
- [ ] A meeting spent entirely muted still produces a job.
- [ ] Connecting AirPods mid-call does not split or corrupt the recording.
- [ ] Playing Spotify during a call does not appear in `sys.wav`.
- [ ] The panic hotkey leaves no residue in `inbox/`.
- [ ] Killing the daemon mid-recording leaves a recoverable job.
- [ ] This spec has been updated: every **VERIFY** either confirmed or corrected.
