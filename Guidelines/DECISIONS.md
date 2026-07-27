# DECISIONS

Decisions taken during the design session on 2026-07-27, with the reasoning. If you want to
overturn one, bring evidence and update this file — don't quietly build something else.

---

### D-01 — One pipeline, two ingest sources, joined by a directory contract

Both capture paths produce identical job folders; everything downstream is written once.

**Why:** the alternative is two parallel implementations that drift. It also means the pipeline
can be built and debugged by dragging any `.wav` into `inbox/`, long before either capture
front-end exists, and that the capture layer stays swappable if Core Audio disappoints.

---

### D-02 — Obsidian, synced via self-hosted CouchDB + LiveSync

Rejected: Obsidian Sync (subscription), iCloud Drive (Apple's servers), Syncthing (iOS
background sync is unreliable), git-only (painful on iPhone).

**Why:** LiveSync is the only free option that is genuinely self-hosted, real-time, and works
properly on iOS. Cost is operational fiddliness and occasional conflict resolution.

**Note:** Obsidian is not "self-hosted" — it is local-first. The only thing being hosted is sync.

---

### D-03 — LiveSync end-to-end encryption is on

**Why:** the VPS is rented hardware. Work meeting content will be in this vault. CouchDB stores
ciphertext; the VPS is a dumb relay.

**Accepted cost:** no server-side process can read the vault. This kills the idea of running an
MCP endpoint on the VPS for iPhone-based LLM access to notes. That access, if it ever happens,
stays on the Mac. Judged worth it — the alternative is a decrypting sidecar holding the
passphrase on someone else's machine.

---

### D-04 — Vault backup is restic to Hetzner, not a server-side git repo

Local git repo in the vault for history and undo (Mac-only, plaintext, never pushed). Encrypted
restic snapshots to the VPS for offsite.

**Why:** the obvious "hourly git commit on the server" idea contradicts D-03 — it would put
plaintext on the VPS. restic gives versioned, encrypted, offsite backup with the same trust
posture. Sync is not backup; LiveSync conflicts are the failure mode that eats notes.

---

### D-05 — No summarization in v1

The transcript is the deliverable. No LLM stage in the pipeline.

**Why:** scope discipline, and the employer's data-handling policy is not yet known. Downstream
use is handled separately, by hand or by Claude operating on the vault on the Mac.

**Consequence:** transcription quality *is* product quality, with nothing downstream to paper
over errors. This is why D-08 and D-09 lean toward accuracy over speed.

---

### D-06 — Build the capture daemon natively; do not adopt Granola / Hyprnote / MacWhisper

**Why:** those are notes products. Under D-05 the only thing wanted from them is a two-track
audio file and a timestamp, and none are built to hand that over. Adopting one means running an
entire product to scrape its storage, gluing against a schema that changes on their release
cadence. Adopting made sense when the AI layer was in scope; it doesn't now.

**But:** Hyprnote is open source and solved the Core Audio capture problem in public. Read its
audio layer, along with the `AudioCap` project and Apple's AudioTap sample. Adopt the ~400 lines
that matter, not the product wrapped around them.

---

### D-07 — Go straight to the native recorder; no BlackHole stopgap

A BlackHole + Multi-Output Device + ffmpeg setup was offered as a week-1 stopgap to unblock
pipeline development. **Declined.**

**Why declined:** avoids throwaway work and the daily annoyance of hijacked system audio routing.

**Accepted risk:** the riskiest, least-documented part of the project is now front-loaded, and
nothing works end-to-end until it lands. Mitigation: the D-01 contract means the pipeline can
still be developed in parallel against hand-dropped audio files. **If process taps prove
intractable on macOS 26.5.1, the BlackHole fallback remains available and costs nothing
downstream** — reconsider rather than grinding.

---

### D-08 — Trigger on microphone acquisition by an allowlisted app, not on audio output

**Why:** Spotify, YouTube, and notification sounds produce output constantly; essentially
nothing except a call takes the *mic*. This also solves the browser case cleanly — "Chrome is
playing audio" is meaningless, "Chrome grabbed the mic" is almost always Meet.

Rejected: calendar-only triggering (fails on ad-hoc calls, which are most of them), manual
hotkey (loses the first minutes of every forgotten meeting), always-on rolling buffer (heaviest
on disk, most invasive posture to run all day).

**Bonus:** the trigger and the capture share one Core Audio surface, and the triggering app tells
you which process to tap — so unrelated system audio is never captured.

---

### D-09 — Whisper `large-v3`, not `large-v3-turbo`

**Why:** turbo is a distillation and gives up accuracy. Under D-05 the transcript is the
deliverable, the pipeline is async so latency is irrelevant, and the primary language is French
where the margin matters more. ~4–6× realtime on M1 Pro: a one-hour meeting in 10–15 minutes.

---

### D-10 — Language is pinned per job, never auto-detected

Default `fr`, with a per-job override for the English 10%.

**Why:** Whisper's auto-detect flips to English on quiet openings, and once it does the entire
transcript is garbage. The language profile (90/10, no code-switching within a meeting) makes
pinning safe.

---

### D-11 — VAD is mandatory, not an optimisation

Silero VAD strips non-speech before transcription.

**Why:** `large-v3` hallucinates confidently during silence — repeated phrases, invented
sentences. This is the single most common way local Whisper setups produce embarrassing output.

---

### D-12 — A glossary file feeds Whisper's `initial_prompt`

`~/.config/scribe/glossary.txt`, appended to as names are learned.

**Why:** proper nouns — colleagues, projects, company acronyms — are exactly what work notes
depend on and exactly what French Whisper gets wrong. Cheap to build, compounding value.

---

### D-13 — Dual-track recording instead of diarization

Mic on one file, tapped process audio on another. **Me** vs **Them** falls out for free.

**Why:** that split is most of what diarization buys, at zero cost and zero error rate. It also
allows independent gain staging. Real diarization (pyannote) is only needed for the in-person
recorder path, where several people share one microphone — defer it there.

---

### D-14 — Audio archive is Mac-local, outside the vault; retention 90 days

Opus at 24–32 kbps (~11 MB/hour vs ~115 MB/hour for WAV). Transcripts and notes kept forever,
audio expires at 90 days.

**Why:** audio in the vault destroys LiveSync. Hetzner VPS disks are small and storage growth
there costs money. 90 days of Opus is ~5 GB, so an offsite copy on the VPS is feasible if the
disk allows — check before assuming.

---

### D-15 — Emit `transcript.json` with word-level timestamps alongside the markdown

**Why:** costs nothing today; it is what any future summarizer, search index, or jump-to-audio
feature needs. Adding it later means re-transcribing the entire back catalogue.

---

### D-16 — The capture daemon is a signed `.app` bundle from the first commit, never a bare CLI

**Why:** TCC attributes permissions to bundle identifier *plus* code signature. A bare binary run
from Terminal inherits Terminal's grants, which works until it doesn't and produces baffling
failures. Changing the signature silently drops existing grants. Fix the bundle ID and get a
signing identity before writing capture code.
