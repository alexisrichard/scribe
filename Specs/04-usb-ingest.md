# Spec 04 — USB ingest (portable recorder)

**Status:** deferred. Hardware not purchased. **Phase:** 3.

This file exists so the contract is fixed and the path slots into the pipeline without touching
anything downstream. Do not build it until a recorder has been bought and the Mac path works.

---

## Hardware requirement

**Non-negotiable: the device must mount as plain USB Mass Storage with no proprietary companion
app.** Everything else is preference.

Beyond that: WAV or high-bitrate MP3, timestamps in the filename or file metadata, 10 h+ battery,
a physical record switch, omni microphones. For meetings in a room, pickup pattern matters more
than bitrate.

Candidates to price when the time comes — verify current availability, some lines have been
discontinued:

- Sony ICD-UX570 series — pocketable, slide-out USB-A built in
- Zoom H1essential — 32-bit float, best audio quality, larger, microSD
- OM System WS-883
- Tascam DR-05X

---

## Ingest flow

Triggered on volume mount. Either a small Swift daemon on `NSWorkspace.didMountNotification` /
DiskArbitration, or Hammerspoon's volume watcher. Prefer the Swift daemon — the project already
has Swift components and Hammerspoon is another moving part.

1. **Gate on the volume's UUID.** Only fire for the known device. Mounting any random USB stick
   must do nothing.
2. **Identify new files** against `~/.local/state/scribe/ingest-manifest.json`, keyed by content
   hash. A re-plug must not reprocess.
3. **Copy** to a staging directory.
4. **Verify by checksum on the destination.**
5. Assemble a job folder and `rename()` it into `inbox/`. `source: "usb"`, single `audio.wav`,
   `started_at` derived from the recorder's file metadata.
6. **Only after the pipeline has completed the job and verified its archive copy**, delete the
   file from the device.
7. Update the manifest. Eject.

### The cardinal rule

**Never delete from the device before the archive is verified.** Not after the copy — after the
*archive*. This is invariant #1 in CLAUDE.md and it is the mistake that loses recordings
permanently, because the device is the only copy until the archive exists.

If the pipeline fails, the file stays on the device and stays in the manifest as pending. Leave
it. A full device is a recoverable problem; a deleted recording is not.

---

## Differences from the Mac path

| | Mac | USB |
|---|---|---|
| Tracks | `mic.wav` + `sys.wav` | single `audio.wav` |
| Speaker labels | Me / Them, free (D-13) | none — all speakers in one track |
| Calendar match | captured at recording time | looked up after the fact from file timestamps |
| Clock accuracy | exact | depends on the recorder's clock |

Two consequences worth planning for:

- **Speaker labels are absent.** This is the one place real diarization (pyannote) would earn its
  complexity, since several people share one microphone. Still deferred — get the path working
  with unlabelled transcripts first and see whether it is actually a problem.
- **Recorder clocks drift and are often set wrong.** Calendar matching depends on the timestamp
  being right. Check the device clock when it is first set up, and treat a calendar match on the
  USB path as a suggestion rather than a fact — attach candidates, do not overwrite.

---

## Alternative worth considering first

Before buying anything: iPhone Voice Memos, or an Apple Watch, recording to iCloud and landing in
a watched folder on the Mac. Zero hardware, zero USB automation, and it skips this entire spec.
Audio quality in a room is mediocre and it ties up the phone — but for occasional in-person
meetings that may be an acceptable trade, and it can be tested in an afternoon.
