# ROADMAP

Job starts August 2026. The goal is a working Mac capture path before day one; everything else
can land afterward.

Sequencing rationale: Phase 0 is lowest-risk and useful immediately. Phase 1 is the shared core
and can be built against hand-dropped audio, which decouples it from the project's riskiest
component. Phase 2 is that riskiest component, and it is the daily driver. Phase 3 is occasional
use and the hardware is not even bought.

---

## Phase 0 — Vault and sync ⬜ NOT STARTED (needs VPS access; the vault folder exists locally)
**Spec:** `Specs/03-vault-sync.md`

- CouchDB + Caddy on the Hetzner VPS
- LiveSync with E2E encryption, Mac then iPhone
- Vault structure, frontmatter conventions
- Local hourly git commits; restic backup **with a tested restore**

**Why first:** lowest risk, immediately useful, and it means notes can be taken by hand from day
one even if nothing else ships. Also front-loads the fiddliest operational work while there is
still slack in the calendar.

**Do before this phase:** check the VPS disk size.

---

## Phase 1 — Pipeline worker ✅ BUILT (2026-07-27) — **DONE 2026-07-27**
**Spec:** `Specs/02-pipeline-worker.md`

- [x] launchd worker, directory state machine, resumability
- [x] transcription → merge → render → publish → archive (engine selectable, D-21: whisper.cpp
      large-v3-turbo by default with VAD + repetition tripwire; Apple SpeechAnalyzer retained)
- [x] `scribe-cal` + `scribe-transcribe` helpers
- [x] Retention pass (dry-run default)
- [x] Real-audio test run 2026-07-31: two ~1 h phone-recorded meetings (fr, thick accent; en,
      Italian accent — worst-case room audio). Both processed clean; transcripts read well,
      mean word confidence 0.90 (fr). Weakness is proper nouns/jargon ("SOC"→"suck",
      "cyber"→"cider") — glossary seeded from the misses. **Final quality verdict is
      Alexis's call** after reading the notes; if accepted, D-17's open item closes.

**Fed by hand-dropped `.wav` files.** No capture component required. This is deliberate: it gets
the whole downstream half working and validated on real French audio while the Core Audio risk is
still untouched.

**Good test corpus:** record a few real conversations on the iPhone first. French, realistic room
noise, several speakers. Better than clean test audio for finding where `large-v3` actually fails.

---

## Phase 2 — Capture daemon ✅ BUILT (2026-08-01), pending a real-meeting Definition of Done
**Spec:** `Specs/01-capture-daemon.md`

- Bundle ID + signing identity **first**
- Process-object trigger on mic acquisition
- Process tap + aggregate device, dual-track
- Menu bar indicator, panic hotkey, manual start/stop
- The edge cases listed in the spec — budget a second weekend for these

**Highest risk in the project.** Every Core Audio detail in the spec is marked VERIFY and none of
it is confirmed against macOS 26.5.1.

**Escape hatch:** if process taps prove intractable, the BlackHole + aggregate device + ffmpeg
approach produces the same job folder and costs nothing downstream (D-07). Reconsider rather than
grinding — the contract exists precisely so this swap is cheap.

---

## Phase 3 — USB ingest
**Spec:** `Specs/04-usb-ingest.md`

Deferred. Hardware not purchased. Try the iPhone/Apple Watch route first (see the spec) before
buying anything — it may be sufficient for occasional in-person meetings.

---

## Deliberately not planned

- **Summarization / AI notes.** Out of scope (D-05). Revisit once the employer's data-handling
  policy is known.
- **Speaker diarization.** Dual-track covers the Mac path (D-13). Only relevant to Phase 3, and
  only if unlabelled transcripts turn out to be genuinely unusable.
- **iPhone LLM access to the vault.** Blocked by E2E encryption (D-03) and not worth a decrypting
  sidecar.
- **Cross-talk suppression.** Assumes headphones. Do not build until observed.

---

## Before day one

Independent of any code:

- [ ] **Confirm the employer's recording policy.**
- [ ] **Confirm where work meetings physically happen.** If the job issues a managed laptop and
      Zoom runs there, this Mac cannot hear the call and Phase 2 does not apply as designed. This
      is the single assumption that could invalidate half the project.
- [ ] Decide the phrasing for announcing recording at the top of a meeting.
