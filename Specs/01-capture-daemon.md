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
2. **Every bundle-id match is family-wide.** It is `com.google.Chrome.helper`
   that holds the microphone and renders the audio, never `com.google.Chrome`,
   so exact matching breaks for every browser and Electron meeting app. Matching
   is prefix-based (`com.google.Chrome` matches its helpers); the blocklist,
   the quick list and the "Other ▸" collapse all use the same rule.

   This used to be stated about the *allowlist*, which is gone with the
   auto-trigger (D-23). The trap it describes is not: it is why "Other ▸" must
   collapse helpers into app families before display, and why the quick list
   needs both Teams ids.

Verified with the production `CaptureEngine`:
`ScribeCapture --self-test com.google.Chrome 12` → mic ✓, tap ✓.

**VERIFY — Safari, still unconfirmed.** Safari does not use the `com.apple.Safari.`
prefix for audio; WebKit content processes appear as `com.apple.WebKit.*`. A
config alias map now exists for exactly this shape:

```toml
[capture.families]
"com.apple.Safari" = ["com.apple.WebKit"]
```

**Negative result, 2026-09-21:** the alias map was implemented but *dead* for
anything you configured. `MiniTOML` kept the quotes on quoted keys, so this
table produced the key `"com.apple.Safari"` (quotes included) while the lookup
uses the bare bundle id. Every configured entry was dropped and only
`Config.defaultFamilies` was ever in effect — invisible because the built-in
default is byte-identical to the line above. Bundle ids contain dots, so
`[capture.families]` keys *must* be quoted; the table could never have worked
for a new app. Fixed, with parser tests in `pipeline/tests/test_capture_config.py`.
Widening the Safari alias below now actually takes effect.

The mechanism is implemented and shipped with that default, **but it has not
been proven against real Safari audio** — an attempt on 2026-08-01 failed to get
Safari to play, and the only `com.apple.WebKit.GPU` object present belonged to a
thumbnail extension (`out=0`). To settle it: play audio in a Safari tab, then

```
open -n -a ScribeCapture --args --self-test com.apple.Safari 10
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
open -n -a ScribeCapture --args --self-test com.google.Chrome 12   # correct
open -a ScribeCapture --args --self-test com.google.Chrome 12      # no-op if the daemon runs
./ScribeCapture --self-test com.google.Chrome 12                   # Terminal's grants
```

**Use `open -n`.** The daemon runs all the time, and `open -a` without `-n` only
activates the running instance. The arguments are discarded with no error, and
no self-test runs. `-n` starts a second instance that receives `--args`. Each
self-test exits before the daemon's instance lock, so the two do not conflict.
Measured on macOS 26.6.1, 2026-10-02: a running app did not receive argv from
`open -a … --args`, and a second instance from `open -n -a … --args` did.

Results go to `~/.local/state/scribe/capture.log`. It refuses to run while a
real recording is in progress, and deletes its temporary capture unless
`--keep` is passed.

### Notifications must be measured too

The daemon reports a lost track only by notification. From the first run until
2026-10-02, the log held 112 `notification (suppressed)` lines and 0 delivered
ones. The daemon asked for permission once at launch and cached the answer. That
request failed (`Requested authorization [ didGrant: 0 hasError: 1 ]` in the system
log at the launches of 2026-09-21 and 2026-09-22), and the code discarded the error.
Nothing ever logged the status. One of those lines was "lost the meeting audio",
2 minutes into a 3-hour meeting.

The first deploy of the fix (2026-10-02 13:33) logged the answer at launch:
`authorization request (launch) granted=false, status denied`, with no prompt.
So macOS held a "Don't Allow" for `com.alexisrichard.scribe`, and no app can ask
again after that. The error text for that state is the one the old code
discarded: "Notifications are not allowed for this application". When the
denial happened is not known. The fix is manual: System Settings →
Notifications → scribe → Allow notifications.

`com.apple.ncprefs` is not a reliable record of this on macOS 26: test bundle
IDs that macOS had answered for, both allowed and denied, were not in it.

`Notifications.post` now reads the live status for each post. When the status is
`notDetermined`, it asks again, so the prompt appears. Each post logs
`notification (posting): …` at once, then one outcome line with the real status:

| Log line | Meaning |
|---|---|
| `notification: …` | Accepted, and the settings show a banner or an alert |
| `notification (not on screen: …)` | Accepted, but style None or alerts off: Notification Center only |
| `notification (suppressed: …)` | Not authorized |
| `notification (failed: …)` | Authorized, but the system refused the request |

To count suppressions, grep `notification (suppressed` with no closing
parenthesis: the old lines end in `)`, the new ones in `: status …)`. At quit,
the app waits up to 3 s for posts in flight, because quit itself posts
"Meeting captured". To check delivery on demand:

```
open -n -a ScribeCapture --args --test-notification
```

The log line `test-notification: accepted by the system, settings show it on screen`
is the pass condition. `open` does not return the app's exit status, so the log
is the only signal through `open`. Exit codes, for a direct run of the binary: 0 on
screen, 10 accepted but not on screen, 8 suppressed or failed, 9 the prompt got no
answer in 120 s. **VERIFY:** "on screen" is read from `alertStyle` and
`alertSetting`; that these two fields predict a visible banner is not yet confirmed.

Proven on 2026-10-02 with a test copy of this build (bundle ID
`com.alexisrichard.scribe.notiftest3`, in `~/Applications`): the post found
`notDetermined`, asked again, the prompt was allowed, and `usernoted` logged
`Presenting <NotificationRecord app:"com.alexisrichard.scribe.notiftest3" …>`.
A bundle ID that is already `denied` gets no prompt. It must be allowed in System
Settings.

**App icon.** The image in every banner is the app icon,
`Resources/AppIcon.icns`, drawn by `scripts/make-icon.swift`: the idle menu bar
`waveform` on indigo, never red (invariant #7). Until 2026-10-02 the bundle had
no icon, and banners showed a blank placeholder. NotificationCenter caches app
info, and it keeps the blank icon after an icon is added. Measured on 2026-10-02
with test copies: a new bundle ID at an old path showed blank, an old bundle ID
at a new path showed blank, and a new ID at a new path showed the icon. The
production app keeps its path and bundle ID, and its banners stayed blank after
the deploy. These did not help, each measured with a test banner on 2026-10-02:
a new `CFBundleVersion` (1 → 2), a restart of the `NotificationCenter` process,
and a restart of `usernoted`. LaunchServices resolves the new icon for
`/Applications/ScribeCapture.app` correctly, so the stale copy is in a cache
that those processes read. **VERIFY:** a restart of the Mac, which rebuilds the
system IconServices store, shows the icon in banners.

A "Don't Allow" answer sets the status to `denied`, and the log then says
`suppressed: … status denied`. Change it in System Settings → Notifications →
scribe. **VERIFY:** the prompt is a banner, and **Allow** is inside its
**Options** menu. On 2026-10-02 two test prompts were answered "allow: NO" in
1.5 s and 24 s, so the banner is easy to dismiss by mistake.

A second failure gives the same error text with the status `notDetermined`: a
bundle under `/private/tmp`. There, `usernoted` logs "Failed to find or validate
client of identifier", and no prompt appears. From `~/Applications` and
`/Applications`, the same probe got a normal prompt. A stale LaunchServices
record for the same bundle ID did not cause it. Because each line now logs the
status, the two failures are easy to tell apart: `denied` against
`notDetermined`.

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

## Starting a recording

**Superseded by D-23.** The original design auto-started when an allowlisted app acquired the
microphone (D-08). That is removed. Recording begins only when a human picks a mode.

### The three modes

| Menu item | Tapped | Tracks | Job role(s) |
|---|---|---|---|
| **Teams meeting** | first `[capture].quick` family with an audio process | mic + tap | `mic`, `sys` |
| **In person meeting** | nothing | mic only | `single` |
| **Other ▸** | the app the user picks | mic + tap | `mic`, `sys` |

The items name *situations*, not mechanisms: choosing correctly must not require knowing what a
process tap is. Two rules follow.

**Nothing may refuse.** "In person meeting" needs only the microphone, so it always works.
"Teams meeting" falls back to mic-only when the call has no audio process yet — clicking record
before joining is the natural order, and the previous behaviour (`cannot start — X has no audio
process yet`) was a dead end.

**The mode is declared, never inferred.** Being connected to Teams while recording an in-person
conversation is ordinary; no available signal distinguishes it from being *in* the Teams call.

### "Other ▸" is populated when it opens

`AudioProcessCatalog.audioApps` enumerates process objects and collapses them to app families
via the running-application list, because the HAL reports helper bundle ids
(`com.google.Chrome.helper`, often several) and never `com.google.Chrome`. Uncollapsed, the
menu shows three identical rows labelled with a bundle id.

**Only an app with a Dock icon (`.regular` activation policy) can own a row.** A helper is
also a running application of its own: on 2026-12-02, `com.microsoft.teams2.helper` ran as
"Microsoft Teams WebView" (accessory policy), with a longer bundle id than Teams. The
longest-match rule picked the helper itself, and the menu listed Teams three times, Chrome
twice and Claude twice. Picking one of those rows tapped only that helper's family, not
the whole app. The HAL also reports system daemons and menu bar agents (`com.apple.audiomxd`,
PowerChime, Control Centre, scribe itself). They have no `.regular` owner.

**Three tiers, nothing hidden.** An app missing from a list must not be a dead end.

| Tier | Where it shows | What goes there |
|---|---|---|
| meeting | "Other ▸" | Dock apps in `[capture].meeting_apps` (browsers and meeting apps by default) |
| other | "Other ▸ Other apps ▸" | every other Dock app that has an audio process |
| system | "Other ▸ Other apps ▸ System processes ▸" | processes with no Dock owner, named as before |

That took the top level from 23 rows to 2 on 2026-12-02.

**A `[capture].quick` app never shows in "Other ▸".** It already has its own item, "Teams
meeting", and a second row would tap the same family. On 2026-12-07 Teams showed in both
places. The cost: when two `quick` apps play audio at the same time, "Teams meeting" taps only
the first, and the second cannot be picked from "Other ▸".

**VERIFY — FaceTime.** FaceTime and Continuity calls probably play in `com.apple.avconferenced`,
not in FaceTime.app. A FaceTime row would then tap silence, so FaceTime is not in the default
`meeting_apps`. To record a FaceTime call, try "System processes ▸ avconferenced" and check
`sys.wav`. If that works, add `"com.apple.FaceTime" = ["com.apple.avconferenced"]` to
`[capture.families]` and FaceTime to `meeting_apps`.

**Zoom — verified on 2026-12-07.** Zoom (`us.zoom.xos`) shows in "Other ▸" as "zoom.us" with
no family entry. It has a second audio process, `us.zoom.caphost`, which the family rule does
not attach to Zoom. During the zoom.us/test call, `us.zoom.xos` had `IsRunningOutput = 1` and
`caphost` had 0. `--self-test us.zoom.xos 10` gave mic peak 0.15 and sys peak 0.70, so both
tracks carry audio. Zoom plays call audio in its own process, and `caphost` needs no alias.

**VERIFY — Skype for Business.** On 2026-12-07, Skype for Business 16.31
(`com.microsoft.SkypeForBusiness`) had one audio process object, under its own bundle id, and
no helper app in its bundle. It shows in "Other ▸". No call was made, because no account was
available, so call audio is not verified. To verify, run `--self-test
com.microsoft.SkypeForBusiness 15` during a real call, and check which process has
`IsRunningOutput = 1`.

**Known side effect — Safari takes all WebKit audio while it runs.** The `com.apple.WebKit`
alias also matches the WebKit processes of other apps (Mail, Outlook, any WKWebView app). While
Safari runs, their audio shows as the Safari row, and a Safari tap records it too.

`ScribeCapture --list-apps` prints the same two lists and exits. Use it to check the
catalog without opening the menu.

Deliberately **not** filtered by `IsRunningOutput`: a call that is silent at the instant the
menu opens would disappear from the list, and a missing entry is a dead end whereas a spurious
one costs a glance.

### Blocklist

`[capture].blocklist` still wins over everything, including an explicit pick from "Other ▸".
`[capture].allowlist` is gone — it only ever decided what the auto-trigger could start on its
own.

### What the quick list must contain

Both Teams bundle ids. `bundleID(_:belongsTo:)` matches exactly or on a dot-prefix, so
`com.microsoft.teams` does **not** match `com.microsoft.teams2`: new and classic Teams are
separate families.

---

## Capture

### What to tap

The **chosen mode** determines the tap target (D-23; it used to be the triggering app).
"Teams meeting" taps the quick-list family, "Other ▸" taps the picked app, "In person meeting"
taps nothing at all. Unrelated system audio is never captured — this is the main thing a
BlackHole setup gets wrong — and a mic-only capture additionally needs no Screen & System Audio
Recording grant, because there is no tap.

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
- **Disk capacity.** Check free space on the recording volume every five seconds.
  Subtract 64 MiB from the estimate. Use the actual sample rate and the channel count across all tracks.
  Warn once at ten minutes and once at two minutes. A write error still stops capture.
- **Background save.** Stop audio and clear the recording indicator first.
  Compute hashes and query the calendar in a background task. Show “Saving” while idle.
  A new recording can start during the save. Quit waits for pending saves.
- **Daemon crash mid-recording.** Files written incrementally should still be a valid job — on
  next launch, the app checks for orphaned recordings. It repeats this check every ten minutes when idle.
  Wait for all tracks to stay quiet for 60 seconds. Use the longest track for the duration threshold.
  Keep uncertain recordings for review. A pending discard takes priority over recovery.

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
   in-progress files without producing a job. The app verifies deletion before it reports success.
   If a file remains, the app reports the failure and retries when idle.
3. **Three explicit start items plus stop/discard** (D-23): "Teams meeting", "In person
   meeting", "Other ▸". Start items are hidden while recording and stop/discard hidden while
   idle, so the menu never offers an action that would silently do nothing. The in-person item
   is what makes a desk conversation recordable at all — it was a requirement here from the
   start, and could not be met while every start path demanded an app to tap.

Plus one setting, not a feature: a **"Start at login" toggle** (D-22). It earns its place in
the menu because an autostart the user cannot see or switch off is a consent problem.

Nothing else. No preferences window in v1 — config is a TOML file.

---

## Output

Writes a job folder per `Guidelines/ARCHITECTURE.md`. Critically:

- Assemble in a temp directory, then `rename()` into `inbox/` atomically.
- Use the request time for the staging folder and the worker gate. At the inbox move,
  keep the random suffix and use the audio start time for both the job ID and
  `started_at`. Recovery retains the staging ID and records the derived time source.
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

Before opening audio devices, set the gate and show a red **Starting…** indicator.
Keep refreshing the gate until startup fails or recording ends. Start the elapsed
timer only when audio is active. During startup a discard marks the staging folder
immediately and waits for device cleanup before deleting it.

The daemon must write this on start/stop **and refresh `updated_at` at least every ~60 s while
recording** — the worker treats anything older than `recording_state_ttl_s` (default 300 s,
config) as *not recording*, so a crashed daemon cannot wedge the pipeline. Write it atomically
(temp + rename).

---

### Verifying the mic-only path without a meeting

```
open -n -a ScribeCapture --args --self-test-in-person 10
```

Reports into `~/.local/state/scribe/capture.log`: the input layout, the measured
peak, and — the part that matters — `roles=["single"]`. Must be run via `open -n -a`
so it is judged under the bundle's own TCC grants (D-16); running the binary from
a shell measures Terminal's permissions instead and can pass while the daemon fails.

Confirmed on macOS 26.6, 2026-09-21: `mic-only input layout: [1]`, `mic peak 0.1283`,
`["audio.wav"] roles=["single"] mic carries audio`.

---

## Definition of done

Not "it compiles" and not "it produced a file." All of:

- [ ] A real call started from **Teams meeting** produces a job folder with both tracks
      present and non-empty.
- [ ] The two tracks are sample-aligned — verify by clapping once and confirming the transient
      lands at the same offset in both files.
- [ ] **In person meeting** produces a one-track job with `role: "single"` and `audio.wav`,
      emits no "no meeting audio" warning, and comes back from the pipeline diarized
      (`S1`/`S2` in the note, `speakers_detected` in the frontmatter).
- [ ] **Teams meeting** clicked *before* joining the call starts immediately, mic-only, and
      says so — the case that failed on 2026-09-21.
- [ ] **Other ▸** lists Chrome once, not once per helper process.
- [ ] Connecting AirPods mid-call does not split or corrupt the recording.
- [ ] Playing Spotify during a call does not appear in `sys.wav`.
- [ ] The panic hotkey leaves no residue in `inbox/`.
- [ ] Killing the daemon mid-recording leaves a recoverable job.
- [ ] This spec has been updated: every **VERIFY** either confirmed or corrected.
