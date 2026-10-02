# Morning notes — 2026-08-01, late

Everything is committed on `claude/project-setup-context-b5141f` and running. 80 tests green.
The daemon is live in your menu bar on the newest build.

## The headline

**I found and fixed the real reason the tap was silent — it was never permissions.**

The TCC database showed both grants already allowed. The bug was mine: **Chrome renders audio
in helper processes.** There is no `com.google.Chrome` audio object at all; the audio lives in
`com.google.Chrome.helper`. My tap targeted the main process, which produces nothing — so it
was created successfully, started successfully, and delivered silence forever, with no error
anywhere.

Verified fixed with the production engine, twice:

```
self-test: com.google.Chrome -> 3 audio process object(s)
  obj 123 pid 2213 out=1 com.google.Chrome.helper   <- the audio
  obj 127 pid 1392 out=0 com.google.Chrome          <- what I was tapping
  mic: carries audio ✓
  tap: carries audio ✓
```

This also fixed a **worse latent bug**: the auto-trigger matched the allowlist exactly, but the
microphone is held by `com.google.Chrome.helper` — so the daemon would **never have
auto-started for Chrome, Teams, Slack or any Electron app.** Matching is now family-aware.

## What you should do first

One real call — that is the only thing left unproven. During it, **clap once**; I'll confirm
the transient lands at the same offset in both tracks (the alignment guarantee every transcript
depends on).

If you want a 15-second sanity check first, play something in Chrome and run:

```bash
open -n -a ScribeCapture --args --self-test com.google.Chrome 12
```

then look at `~/.local/state/scribe/capture.log` for `tap: carries audio ✓`. It must be run via
`open -n -a` — running the binary from a terminal is judged under Terminal's permissions and can
pass while the daemon fails.

## Also fixed tonight (second adversarial review, 9 majors)

- **The panic button could be defeated.** After the family change, identity was tracked by
  helper PID; Chrome swapping helpers cleared the suppression latch and restarted a recording
  you had explicitly killed. Identity is now the app, not the PID. The same bug would have
  split one meeting into two jobs mid-call.
- **The blocklist didn't win.** It filtered the trigger but not the tap, so a blocklisted
  process was still recorded.
- **Language detection was wired dangerously**: it read `mic.wav` (your own voice — nearly
  silent in a listen-mostly meeting, exactly when detection matters), it failed the whole job
  if ffmpeg hiccupped, it re-ran on resume and could pin two tracks in different languages, and
  its result never reached `meta.json` so the archive contradicted its own transcript. All
  fixed, with tests for each path.
- Menu bar icon (your report) — red palette symbol + red bold timer, visible on any background.
- New: **"Check audio permissions…"** in the menu, and a mid-recording watchdog that notifies
  if the tap goes quiet for two minutes (a helper restart can silently lose the far end).

## Honest open items

1. **No real meeting captured yet.** The `Specs/01` Definition of Done is untouched: muted
   meeting, AirPods switch, Spotify isolation, clap alignment.
2. **Device change mid-recording is detected, not handled.** The watchdog finalizes and
   notifies after 20 s of silence; the spec's preferred "rebuild the aggregate and continue"
   isn't built. Your AirPods test decides how urgent that is.
3. **Safari is unverified.** A `[capture.families]` alias ships
   (`com.apple.Safari` → `com.apple.WebKit`) but I could not get Safari to play audio to prove
   it. Chrome is the daily driver, so I left it as a marked VERIFY rather than claim a fix.
4. **Calendar access still not granted** — notes render untitled until you approve
   `scribe-cal` once from Terminal.
5. Phase 0 (CouchDB + LiveSync + restic) not started; it needs your VPS access and passphrases.

## One thing I'd flag

Tapping a browser family means **every Chrome tab is captured**, not just the meeting one — a
YouTube video in another tab during a Meet call lands in the transcript. That is unavoidable
while the meeting is a browser tab, but it is a consent change worth knowing, and it is now
stated in `Specs/01` rather than contradicted by an old "Spotify never leaks in" comment.
