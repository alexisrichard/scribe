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

### D-09 — Whisper `large-v3`, not `large-v3-turbo` — **superseded by D-17**

**Why:** turbo is a distillation and gives up accuracy. Under D-05 the transcript is the
deliverable, the pipeline is async so latency is irrelevant, and the primary language is French
where the margin matters more. ~4–6× realtime on M1 Pro: a one-hour meeting in 10–15 minutes.

**Superseded 2026-07-27:** the engine is Apple SpeechAnalyzer (D-17). This decision predates
that API being an option; the whisper.cpp path was never built.

---

### D-10 — Language is pinned per job, never auto-detected

Default `fr`, with a per-job override for the English 10%.

**Why:** Whisper's auto-detect flips to English on quiet openings, and once it does the entire
transcript is garbage. The language profile (90/10, no code-switching within a meeting) makes
pinning safe.

---

### D-11 — VAD is mandatory, not an optimisation — **scoped by D-17, back in force under D-21**

Silero VAD strips non-speech before transcription.

**Why:** `large-v3` hallucinates confidently during silence — repeated phrases, invented
sentences. This is the single most common way local Whisper setups produce embarrassing output.

**Scoped 2026-07-27:** this is a mitigation for a Whisper failure mode. SpeechAnalyzer (D-17)
handles silence natively — verified with an 8 s mid-meeting silence producing no hallucinated
output. If a Whisper engine is ever added, VAD becomes mandatory again for that path.

**Back in force 2026-08-20 (D-21):** the whisper engine is the default, so VAD is mandatory
again — and is not sufficient on its own. Default `large-v3` looped over 38% of a real meeting
*with VAD enabled*; `--max-context 0` plus the `quality.find_repetition` tripwire are the actual
mitigations. VAD remains pinned for the whisper path.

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

---

### D-17 — Transcription engine is Apple SpeechAnalyzer, not whisper.cpp (2026-07-27) — **engine choice superseded by D-21**

Decided with Alexis during the Phase 1 build session, prompted by his direct experience with
Apple's on-device transcription being good. Supersedes D-09; scopes D-11.

**What:** stage 4 shells out to `scribe-transcribe`, a small Swift CLI wrapping the
`SpeechAnalyzer` / `SpeechTranscriber` API (macOS 26+). Locale pinned per job (D-10 unchanged),
glossary injected via `AnalysisContext.contextualStrings` (D-12 mechanism changed, intent
unchanged), word-level timestamps + confidence via `audioTimeRange` /
`transcriptionConfidence` attributes (D-15 unchanged).

**Why:**
- Verified on this machine (macOS 26.5.1): fr_FR supported, ~14× realtime for file
  transcription (85 s of audio in ~1.5 s per track), model managed by the OS (~zero setup),
  no TCC prompt for file-based analysis.
- No hallucination-on-silence failure mode → no VAD stage → the entire class of
  VAD-timestamp-remapping bugs disappears. Timestamps come out in original-audio time.
- No 16 kHz downsample stage: the engine takes original files directly.
- No 3 GB model download, no whisper.cpp build, native arm64 + ANE.

**Accepted costs / open items:**
- French accuracy vs whisper large-v3 on real meeting audio is unproven either way; published
  comparisons are mostly English. **Judge on the first real recorded meetings** — the archive
  keeps the audio 90 days, so A/B re-transcription is possible if quality disappoints.
- Contextual-string biasing was observed to be weak on invented proper nouns in synthetic
  tests. If real names keep failing, the stronger tool is `SFCustomLanguageModelData`
  (custom LM + pronunciations) — do not build until observed on real audio.
- The engine is not versioned by us: an OS update can change transcription behaviour
  silently. `transcript.json` records `engine` per job for forensics.

**Escape hatch:** stage 4 is one function behind the job contract. A whisper.cpp path (with
its mandatory VAD, per D-11) can be added as a config-selectable engine without touching
anything else. Nothing downstream knows which engine ran.

---

### D-18 — Downstream treatment constraint relaxed: transcript text may go to Claude (2026-07-31)

Alexis's call after the first real meetings. The pipeline itself stays LLM-free (D-05 stands:
the vault transcript is a faithful, verbatim record and no pipeline stage rewrites it). But
**downstream treatment of notes — recaps, cleanup, analysis — is Alexis's own workflow, is done
with Claude by default, and sending transcript *text* to the Claude API is accepted.** Audio
never leaves the Mac (unchanged). Per-meeting discretion: specific sensitive meetings can be
excluded from any cloud treatment.

**Evidence that motivated it:** glossary/contextualStrings biasing measured ineffective on real
audio (A/B on identical clips, byte-identical output with and without glossary) — the
proper-noun error class cannot be fixed at transcription time with this engine's cheap
mechanism, so correction, where wanted, happens downstream.

**Consequence for D-17:** the glossary file stays (it documents org vocabulary and feeds any
future engine or custom LM), but it is not load-bearing for accuracy today.
**Revisit** once the employer's data-handling policy is known — it may narrow what "may go to
Claude" covers for work meetings.

---

### D-19 — Two-layer vault: buried verbatim transcripts, LLM-treated notes as the visible layer (2026-07-31)

Alexis's call after reading the first real transcripts: the analyzed note is what he works
with; the raw transcript is reference material.

**What:** the pipeline publishes raw transcripts to `<vault>/_scribe/transcripts/<year>/`
(config: `[paths] vault_transcripts_subdir`). The visible vault layer — meeting notes,
`People/`, `Projects/` — is produced by *treatment*: Claude, session-based (no automation,
no pipeline stage), following the spec at `<vault>/_scribe/treatment.md`. Treatment may
create/update People and Project notes (append-only style). Speaker attribution is inferred
from a People "pool" (aliases, garble variants, content cues) with an explicit
`attribution_confidence` field.

**Why session-based:** per-meeting discretion (D-18), no surprise API costs, and the
treatment quality benefits from full-vault context that a headless prompt would lack.
Revisit automation once the template stabilizes.

**Boundaries preserved:** the pipeline stays LLM-free (D-05); raw transcripts are never
modified; audio references still expire per D-14.

**Scope note:** scribe is general-purpose — NeverHack is its first consumer, not its
definition. Treatment specs are per-vault (`_scribe/treatment.md` in each), so other life
domains can adopt the same pipeline with different treatment rules. The single `vault` path
in config is the current limitation; multi-vault routing is future work if needed.

---

### D-20 — Transcript-quality upgrades: time provenance, measured language detection, diarization (2026-07-31)

Response to the treatment layer's three pipeline asks (see the NeverHack handoff of
2026-07-31). Scope reminder: scribe stops at the raw transcript; these all serve making that
transcript more trustworthy and more attributable.

**1. Time provenance.** `meta.json` and the raw note now carry
`time_source: exact | user | derived-from-mtime`. Phone exports only carry export time — the
derived date can be hours off, and treatment must know. Mac capture (Phase 2) will write
`exact`.

**2. Language detection with a confidence floor.** `scribe process` without `--language`
transcribes three pooled 40 s windows (15 %/45 %/75 % of the file) in every configured locale
and compares the engine's own word-confidence. A winner must clear a 0.62 floor with a 0.06
margin, else the enqueue REFUSES and asks for an explicit flag. D-10 amended, not overturned:
transcription still always runs pinned; the pin may now be chosen measurably, never guessed.
Thresholds calibrated on the two real meetings (fr thick accent 0.89 vs 0.00; en Italian
accent 0.83 vs 0.69) — n=2, marked for recalibration as data accumulates.

**3. Speaker diarization for single-track jobs.** sherpa-onnx (ONNX, no PyTorch): pyannote
segmentation 3.0 + NeMo titanet embeddings, fixed cluster count (default 2, per-job
`--speakers N` / meta `num_speakers`). Output: neutral `S1`/`S2` labels in first-appearance
order on the raw transcript; the treatment layer maps labels to people. Dual-track jobs skip
(mic/sys roles are ground truth, D-13). **Fail-open**: diarization failure logs a warning and
the transcript stays unlabelled — an enhancer must never cost a meeting.

**Evidence:** on the 54 min French meeting, all six ground-truth speaker windows land on the
correct label at ~95 %+ purity; ~0.08× realtime. The embedding model choice is load-bearing
and config-pinned: the 3D-Speaker eres2net alternative collapsed both voices into one cluster
on the same audio. Also measured: `contextualStrings` glossary biasing has NO effect on these
errors (A/B byte-identical) — D-17's glossary caveat upgraded from "weak" to "ineffective for
correction; kept as documentation and future-engine input".

**Deployment note:** sherpa-onnx wheels dynamically link a specific libonnxruntime version
without bundling it; bootstrap pins `onnxruntime` and links its dylib into sherpa's rpath.

---

### D-21 — Transcription engine switches to whisper.cpp `large-v3-turbo` (2026-08-20)

Supersedes the engine half of **D-17**; un-scopes **D-11**; weakens the evidence behind **D-18**.

Decided on measured evidence from a real 54-minute French meeting
(`Experiments/2026-08-20-engine-ab-french.md`), prompted by the Talkify project surfacing Apple's
`SpeechAnalyzer` in public — the same API scribe already ran.

**What:** stage 4 dispatches through `engines.transcribe_track`. `[transcribe].engine` selects
`"whisper"` (default now) or `"apple"`. The whisper path pins VAD (D-11 applies again),
`--max-context 0`, and the language code from meta (D-10 unchanged). Both engines emit the
identical schema; nothing downstream knows which ran. `transcript.json` records the real engine
per job — it was previously hardcoded to `apple-speechanalyzer`, which would have quietly lied.

**Why — three measured findings, not preference:**

1. **SpeechAnalyzer silently drops speech.** 25–29 spans ≥2 s, ~76–86 s of audio, where Apple
   emitted nothing. Median RMS in those spans: **−16.6 dBFS**, identical to speech Apple *did*
   transcribe (−16.7). Not silence being hallucinated into — real conversation being lost. Two
   independent whisper configurations fill all of them; the mirror check finds Apple recovering
   4 words across whisper's gaps. ~1.6% of the meeting, with no marker of any kind.
2. **It loses exactly the vocabulary work notes are made of.** "au FIC" → "aux flics",
   "Orange Cyberdéfense" → "Och Défense", "Copilot" → "Cyot", "l'ERP" → "le RP", and *Guido*
   dropped entirely. Every one of those is in `glossary.txt` because it was hand-collected from
   this meeting. turbo gets them with no prompt and no biasing.
3. **On ordinary words there is no difference.** Three-way vote: the two whisper runs agree with
   each other 87.9%, barely above their 86.8% / 85.0% agreement with Apple. Across 428
   substitutions, large-v3 sided with Apple 182 times and turbo 158. The case rests entirely on
   (1) and (2), both one-directional and independently confirmed.

**Why turbo and not `large-v3`** (reversing D-09's reasoning, which was never tested on real
audio): default large-v3 emitted one sentence **45 times across 38% of the meeting timeline** with
VAD enabled. `--max-context 0` fixes it completely, but even fixed it is 2× slower than turbo and
no better on vocabulary (Guido 2 vs 3, Orange Cyberdéfense 0 vs 1). The distillation is the
reliable one here.

**The trade, stated plainly:** Apple's failure mode is *omission* — silent, unrecoverable, and
invisible in review. whisper's is *fabrication* — loud, and mechanically detectable. We accept
fabrication risk because it can be caught: `quality.find_repetition` runs on every transcript,
including cached ones on a resumed job, and routes a looped transcript to `failed/`. Thresholds
come from the measured runs (clean turbo: 3 repeats / 1 s passes; the loop: 45 repeats / 1231 s
fails). Nothing catches an omission.

**Accepted costs:**
- A 1.5 GB model and whisper.cpp enter the bootstrap; `[transcribe].engine` decides which engine's
  assets get provisioned, so switching engines means re-running `bootstrap.sh`.
- Transcription goes from ~133× realtime to ~14× — 4 minutes for a one-hour meeting. Irrelevant:
  the pipeline is async by design and refuses to run during a recording anyway.
- The 16 kHz downsample returns, scoped inside the whisper adapter rather than as a pipeline stage.
  **D-17's claim that the VAD-timestamp-remapping bug class disappears does NOT hold for this
  engine.** whisper.cpp remaps *segment* offsets out of VAD-filtered time but leaves *token*
  offsets in it (verified on 1.9.2: 40 s of silence then speech gives segment `from: 40030` whose
  own first token reports `from: 60`). The first cut of this change believed the tokens and drifted
  every word stamp by the accumulated removed silence — 14 s on a 180 s clip — which reads
  perfectly and is entirely wrong. `engines._shift_into_segment` now moves tokens onto the segment
  clock; a fixture from real `--vad` output pins it. Re-verify on every whisper.cpp upgrade.
- **Word timestamps are coarser than SpeechAnalyzer's.** whisper stamps several
  tokens at a segment's start with zero duration, where Apple gave clean per-word bounds.
  Sentence splitting and the merge order are unaffected (they use first-start/last-end) **except
  for a one-word sentence, whose single zero-duration token makes the whole span empty**
  (found 2026-09-21; that is one of the two producers the diarization guard below exists for).
  D-15's future jump-to-audio would be less precise. whisper.cpp's `-dtw` flag ran without error and left
  `t_dtw` at -1 — no measurable gain — so no config knob was shipped for it. **VERIFY** on a newer
  whisper.cpp before assuming this is permanent.
- **A narrow exception to D-05's verbatim rule: four known Whisper subtitle-boilerplate lines
  are dropped outright** ("Sous-titrage Société Radio-Canada", the Amara.org credits, "Merci
  d'avoir regardé cette vidéo"). Whisper was trained on subtitled audio and these sat at the end
  of thousands of clips where the sound fades, so silence makes the model reproduce them with
  full confidence — 40 s of *digitally silent* audio yields the Radio-Canada credit twice
  (reproduced on this machine, fixture in `tests/fixtures/whisper-silence-hallucination.json`).
  They are provably not speech, so removing them makes the record more faithful, not less. Two
  safeguards: matching is whole-segment (a real sentence that merely contains the phrase is
  untouched — the filter discards lines, it never edits one), and every drop is logged with its
  timestamp, with the count in `transcript.json`. VAD remains the real protection; this is the
  backstop for when VAD passes low-level noise.
- **Language detection (D-20) still runs on SpeechAnalyzer** whatever the transcribe engine is —
  it scores that engine's word confidences and whisper offers no equivalent probe. So macOS 26
  stays a hard requirement and `bootstrap.sh` provisions Apple's locale models on a whisper-only
  machine. A whisper-based probe is the real fix; not built.
- **The glossary is not wired to whisper.** Its prompt mechanism needs context carried across
  windows, which is what `-mc 0` disables. The file stays (D-18: it documents org vocabulary), and
  stage 4 logs that it is inactive rather than letting it look load-bearing.

**Consequence for D-18:** its stated evidence was that proper-noun repair "cannot be fixed at
transcription time with this engine's cheap mechanism". That limitation is Apple-specific, not
inherent to local ASR — the errors that motivated relaxing the cloud constraint largely do not
occur with this engine. D-18 is not reversed (D-19's treated-notes layer wants an LLM anyway, and
the employer policy question is still open), but it should be revisited on its own merits rather
than treated as forced.

**Escape hatch, unchanged:** `engine = "apple"` restores the previous behaviour in one line. Both
paths stay tested.

---

### D-21 — Diarization labels sentences by embedding, not by pyannote turns (2026-09-17)

**Amends D-20 §3.** The diarize stage no longer runs pyannote segmentation. It embeds every
transcript sentence (the same split merge emits) with the config-pinned speaker model. It
fits cosine k-means (k = `num_speakers`, deterministic farthest-first seeding) on the
sentences of at least 0.6 s, then assigns every sentence, sub-second ones included, to the
nearest centroid. It writes one turn per sentence, so merge's mapping is exact.
`label_segments` now matches an exact span first and otherwise scores turns by IoU rather
than absolute overlap. That way a long turn cannot swallow the short turns it overlaps, and
a short sentence inside a longer one gets its own turn. Every diarize run first deletes
`diarization.json`, so a failed re-run can't leave old labels behind for merge.

**Why:** on a 14 min French two-speaker phone interview, pyannote emitted long turns of one
speaker (S1 2.4–72.3 s) overlapping short turns of the other, and max-overlap labelled 99.8 %
of speech S1. The turns themselves were wrong, so no mapping rule could recover: on the same
turns IoU reached 55 % agreement (6/8 hand-checked anchor lines), and "largest segment
fraction, shorter turn wins" reached 54 % (4/8). Per-sentence titanet embeddings + k-means
with **no anchors** gave a 52/48 split and 8/8 anchors. eres2net also got 8/8, but agreed
less well with the two-model reference (94 % vs 99 %), so titanet stays the pin.

**Why fit only on ≥ 0.6 s sentences:** a small change to the windows of sub-second
sentences, which are 14 % of the interview's lines, once flipped the entire partition,
long sentences included, to 53 % agreement. Farthest-first seeding picks outliers, and noisy
short embeddings are outliers. With those rows excluded from the fit, the same perturbation
still scored 99.4 %. On the archived meetings the exclusion is neutral (dzydur, qojk8h). On
vw0c11 it moved 11 lines, against labels already known to be imperfect. Short windows are
widened forward to 0.6 s. Centring them instead measured no better on dzydur and much worse
on the interview. **Amended 2026-09-21:** *empty* spans (`end <= start`) are skipped, not
widened. Widening assumes a short span is a short utterance, which holds for SpeechAnalyzer
but not for whisper, which produces empty spans two ways: a zero-duration token at a segment's
start (see the word-timing note above) is a whole sentence whenever that sentence is one word
— "Oui." — and `engines._shift_into_segment` clamps words into their segment, collapsing
trailing words to `(seg_end, seg_end)` if a segment's token clock outruns its file-time width.
The first needs no clamp and happens on today's engine; the second is what a whisper.cpp
upgrade moving the token time-base would trigger. Widening either forward by 0.6 s embeds the
audio *after* the sentence, plausibly the next speaker, and labels the line from their voice.
Neither has been observed on a real meeting (0 empty spans in 1218 whisper segments), so this
is a guard, not a fix for a measured miss; `run_diarization` now logs the count it skipped,
since fail-open means the only other symptom is quietly fewer labels.

**Non-regression:** run through the real stages on the two meetings D-20 validated, the new
labels agree with the archived ones on 97.9 % (fr, 54 min) and 97.1 % (en, 58 min) of speech
duration. The English disagreements are mostly sub-second backchannels. On lines under 1 s
the two engines agree only 49 % of the time, which is a coin flip. The old engine usually
gave such a line the label of the long turn around it. **Neither version has been checked by
ear, so sub-second labels are unreliable either way.**
On the 37 min 3-speaker meeting, k = 2 matches the archive at 97.6 %. Whether k = 3 separates
Alexis from Arthur Bataille (the known titanet merge) is **not yet checked against ground truth**.

**Cost:** ~0.01× realtime (27 s for 54 min), down from ~0.08×. The pyannote segmentation
model is no longer downloaded by bootstrap.

**Still true:** fail-open; `num_speakers` is a cluster count, so a value above the real number
of voices makes a spurious cluster. Label names depend on who speaks first, so on the same
audio they may come out swapped relative to D-20-era archives (dzydur does).

**Deployment note (D-20's, now scripted):** `scripts/link-onnxruntime.sh <venv>` places the
dylib link and verifies the import. Bootstrap runs it on the runtime venv. A dev venv needs it
by hand after every `uv sync` that reinstalls sherpa-onnx, because `uv sync` alone leaves
`import sherpa_onnx` broken. Preloading onnxruntime's dylib doesn't help: its install name
(`libonnxruntime.1.dylib`) isn't the one sherpa requests.

### D-22 — The capture daemon starts at login via `SMAppService`, never a LaunchAgent (2026-09-10)

A meeting can start at any time and a capture daemon that isn't running captures nothing, so
`ScribeCapture.app` registers itself as a login item the first time an installed copy runs.

**Why not a LaunchAgent**, which is how the worker is started and would have been the obvious
symmetry: TCC grants "screen & system audio recording" against the **responsible process**
(Specs/01, D-16). A LaunchAgent that exec's `Contents/MacOS/ScribeCapture` makes launchd the
responsible process — precisely the shape that produced a successfully-started tap delivering
digital silence, with no error anywhere, during the Phase 2 spike. `SMAppService.mainApp`
launches the `.app` the way a double-click does, so the app stays its own responsible process
and keeps its grants. The worker's only TCC surface is the `scribe-cal` calendar fallback in
`enrich`, whose denial degrades to an untitled note rather than to silent data loss — which is
why launchd responsibility is tolerable there and not here.

**Verified 2026-09-10** on macOS 26.5.1 by `sfltool dumpbtm`, which shows the entry as
`Name: ScribeCapture`, `Type: app (0x2)`, `Disposition: [enabled, allowed, notified] (0xb)`,
Team Identifier 9NGD4CN7PL, `URL: file:///Applications/ScribeCapture.app/`. That is the
System Settings → Login Items record itself, and it is the **only** command here that proves
anything — see the warning in Specs/01 about two checks that look like evidence and are not.

**Still unverified: an actual reboot.** That the app returns after a real login *and still
captures non-silent system audio* cannot be shown without one; `SMAppService` services are not
kickstartable, so the login path cannot be simulated. Registration is proven, the grant
surviving it is not.

**Registration is one-shot**, gated on a marker at `~/.local/state/scribe/login-item.registered`
(which records the bundle path and timestamp, so `cat` says what was decided and about which
copy). Turning it off — in the menu or in System Settings — must survive the next launch; a
daemon that silently re-enables its own autostart is exactly the pattern people rightly hate.
So the menu's own opt-out writes the marker too, rather than relying on the automatic path
having written it first. The state is visible and reversible from the menu ("Start at login"),
per the consent posture: nothing scribe does to the machine should be invisible.

Registration is refused — on the automatic path **and** from the menu — unless the bundle is
under `/Applications`, since registration records the running bundle's path and would otherwise
pin the login item to `swift/.build/release`, which the next `build-app.sh` deletes.


---

### D-23 — Recording starts only when a human picks a mode; the auto-trigger is removed (2026-09-21)

**Supersedes the trigger half of D-08.** D-08's second half stands: the tap is still scoped to
one app's process family, never all system audio.

**What:** the menu offers three items — **Teams meeting** (tap the first `[capture].quick`
family that is rendering audio, plus mic), **In person meeting** (microphone only), and
**Other ▸** (any app currently making sound). `AudioProcessMonitor` and its debounce state
machine are gone, along with `[capture].allowlist`, `start_debounce_s` and `stop_debounce_s`,
which existed only to serve the auto-trigger.

**Why — the frontmost-window heuristic failed twice in four hours on 2026-09-21.** Manual start
picked its tap target from `NSWorkspace.frontmostApplication`. At 09:55 the frontmost window
was the Claude desktop app: it tapped `com.anthropic.claudefordesktop` and recorded **68
minutes of digital silence** (sys peak exactly 0.0000) through a real onboarding meeting, while
reporting healthy. At 11:48 the frontmost window was Obsidian, which has no audio process
object, and it refused outright. The meeting survived only because output was the laptop
speakers, so the built-in mic picked up the whole room.

The heuristic is wrong by construction: during a meeting you are looking at your notes, not at
the call. No signal available to the machine distinguishes "Teams is running" from "Teams is
what I am in" — being connected to Teams while recording an in-person conversation is an
ordinary Tuesday. **The mode must be declared, not inferred.**

**What this costs, accepted deliberately:** D-08 rejected manual triggering because it "loses
the first minutes of every forgotten meeting". That is now the failure mode. It buys a consent
posture that is simpler to reason about — nothing is ever captured unless a human chose it —
and removes the class of bug where the daemon records the wrong thing convincingly.

**Why "In person meeting" is a separate capture path, not a flag.** `CaptureEngine.start`
creates the process tap unconditionally, puts it in an aggregate device, and requires a
two-buffer input layout. Mic-only is `startMicOnly`: a plain IOProc on the default input
device, no tap, no aggregate, no drift compensation. It also needs **only the Microphone TCC
grant** — Screen & System Audio Recording is never touched, because nothing is being tapped.

**The role is the whole point.** A mic-only capture writes one track with `role: "single"` and
filename `audio.wav`, never `role: "mic"`. `stages.diarize` gates on `roles == ["single"]`
exactly; a one-track job labelled `"mic"` validates, archives and publishes, and is *silently
never diarized* — every voice in the room merged under one label. `tests/test_daemon_contract.py`
asserts the Swift literal, because nothing downstream would catch the regression.

**"Teams meeting" never refuses.** If no `quick` family has an audio process yet — you clicked
record before joining, which is the natural order — it starts mic-only and says so. True
late-attach (upgrading to dual-track when Teams appears) would require rebuilding the aggregate
device mid-recording, which is the unbuilt "device change mid-recording" gap; it is not
attempted here.

---

### D-24 — The daemon measures overload as well as silence (2026-09-22)

**What:** `CaptureEngine.Result` carries the measured peak of each track, and `endCapture`
writes a note into `meta.notes` and notifies when a peak exceeds 1.0.

**Why — measured on a real Teams call, 2026-09-22** (job `2026-09-22T075933Z-0ujsip`):

| capture | peak | samples at full scale |
|---|---|---|
| 2026-09-21 dual-track, no call holding the mic | −2.50 dB | 1 |
| 2026-09-21 in-person, raw input device | −5.64 dB | 1 |
| **2026-09-22, Teams in a live call** | **0.00 dB (float peak 23.2)** | **10,399** |

The distinguishing factor is not the aggregate device — the first row used one too. It is that
Teams held the microphone (`IsRunningInput = 1` on `com.microsoft.teams2.modulehost`). macOS
applies voice processing to a shared input stream once a VoIP client opens it, and the boosted
samples reach every reader of that device. Alexis's input slider was untouched, and no analog
path produces 23× full scale.

**The source is not clipped — we clip it.** Those samples are valid in float; the damage is
done by the Int16 write, and Int16 stays (float32 costs ~2 GB/meeting-hour and RIFF's 32-bit
size field wraps at ~3.1 h — review M6). So the daemon cannot prevent this, and the user cannot
fix it in System Settings. What it can do is stop being silent about it.

**The asymmetry this closes:** a tap without permission returns zeros and no error, so the
daemon has measured digital silence since the spike. Overload is the mirror image — equally
invisible, equally destructive to a transcript — and nothing looked for it. Both failure modes
are now measured, and both land in `meta.notes` where the job keeps them.

**Not addressed here:** whether the clipping is recoverable. It is not, for an already-written
job. A future engine could apply a fixed pad on detecting float > 1.0, at the cost of a level
change mid-file.


---

### D-25 — Crosstalk suppression needs two signals, and deletes nothing (2026-09-22)

**Amends D-13.** Dual-track was chosen *instead of* diarization because mic/sys roles are
ground truth. That holds only on headphones. On speakers the far end reaches both tracks —
cleanly through the tap, and again through the air into the microphone — so every remote
utterance is transcribed twice, once as "Them" and once as a garbled "Me". Reported from a real
meeting: *"the tags are unusable on their own."*

Measured on job `2026-09-22T075933Z-0ujsip` (35 min, Teams, speakers): **75%** of substantial
`sys` segments had a near-duplicate in `mic`; **22%** of the mic track was echo.

**Why not text alone.** It cannot separate "the speaker bled into my mic" from "I repeated back
what he just said", which is ordinary in a meeting. On this recording a text-only rule would
have deleted *"pour ETUS pour moi c'est un truc à part"* — Alexis's own words, 0.97 similar to
a line Gizzi had just spoken.

**Why not timing.** The acoustic delay is ~20 ms, confirmed twice independently: the global
envelope correlation peaks at +0.02 s, and the median text delta is +0.02 s. But whisper's
segment boundaries are not utterance boundaries, so the apparent offset spans ±7 s and the echo
copy frequently appears to start *before* its own source. "An echo cannot precede its source"
is true of the audio and useless on the segments.

**What is used instead — two independent signals that must agree:**

1. **Text** — the mic line closely matches a nearby tap line. High recall.
2. **Audio veto** — mic energy measured *while the tap is silent*, relative to the segment's
   overall energy. Your voice exists when the far end is quiet; an echo cannot. Measured
   separation on this call: **echo 0.06 (p90 0.29), own speech 1.00 (p10 0.90)**.

Plain envelope correlation was tried first and rejected: it separated in the bulk (0.68 vs
0.04) but flagged ~17% of genuine speech, because it cannot handle both people talking at once.

Result on the real meeting: 132 text duplicates, **129 suppressed, 3 kept by the audio veto**.

**Nothing is deleted.** Suppressed sentences stay in `transcript.json` with `echo: true` and
are omitted from the rendered note. Hard invariant #1 is about not losing source data, and a
heuristic — however well measured — has no business destroying transcript text.

**No capture-time warning.** Recording on speakers is normal and the pipeline now handles it.

**Rejected: acoustic echo cancellation** (subtracting the tap from the mic). It operates on the
archived audio, so a mistake is permanent, and it buys nothing the transcript-level fix does
not already deliver.

---

### D-26 — A short local loop is marked, not failed (2026-10-02)

**Amends D-21's repetition tripwire.**

Job `2026-10-01T135407Z-iyff0y` (2 h 56 min, Teams) went to `failed/` at `check`. The mic
transcript had one local whisper loop: "Il t'a plu pour le chicha du charbon." ×5, then "Il t'a
plu pour le charbon." ×8, back to back, 14 s in all. The **count** rule (a ≥5-word line ×8)
had no span condition, so 0.1% of the audio blocked the other 2,314 segments. A NeverHack session
had to read the work JSON directly to use the meeting.

**What changed:**

1. **count** now also needs the line to occupy ≥60 s, the same span line as **flood**. A job
   fails only when a loop holds real time: ≥60 s of one line, or >20% of the audio (**coverage**,
   unchanged).
2. **A run of ≥3 identical ≥5-word lines back to back is marked.** The first copy stays. Merge
   tags each later copy `loop: true`, and render omits it from the note. `transcript.json` keeps
   every line — the D-25 rule: a heuristic does not delete transcript text.

**Evidence:** on the 16 transcripts in `done/` (2026-09-28 to 2026-10-01), `find_loop_runs`
marks nothing and `find_repetition` passes all of them. On iyff0y it marks 11 lines (4 + 7) and
passes the job. The measured large-v3 loop (×45, 1231 s) still fails.

**Accepted costs:**
- A substantial line repeated 8 or more times, never 3 times back to back, and under 60 s in
  total now publishes unmarked. The old code failed it. No such case is on record.
- Matching is exact, as in `find_repetition`. An alternating loop (A B A B) or a punctuation
  variant ("charbon." against "charbon") is not marked.

---

### D-27 — A calendar match needs coverage, not only the largest overlap (2026-11-05)

**Amends Spec 02, stage 5.**

Job `2026-11-03T142928Z-qpneio` (14:29:28Z to 15:02:27Z) published under the 15:00Z to 15:30Z
event. The true event is the one at 14:00Z to 14:30Z. The meeting started late and ran into the
next slot. Both events overlap the recording: the wrong one by 147 s and the true one by 32 s.
The matcher took the largest overlap, and 32 s is below 80% of 147 s, so the near-equal rule did
not apply. The true event has the smaller overlap, so no overlap ranking
can find it.

**What changed:** the top event must cover at least 25% of the shorter span, event or recording.
Below that, `calendar.candidates` lists every event that `scribe-cal` returned, including an
event that ended inside the 5-minute slack. The note is untitled and carries
`calendar_candidates`. The near-equal rule and the no-overlap result do not change.

**Why the shorter span:** a 15-minute slot can hold a 68-minute meeting, and a 17-minute recording
can sit in a 60-minute slot. Coverage of the recording alone, or of the event alone, marks both as
weak.

**Evidence:** a replay on all 107 archived jobs against the calendar, of which 75 overlap an
event. The lowest coverages are 0.07 (twice, the 2026-09-21 onboarding against an unrelated event)
and 0.08 (this job). The next is 0.34. The lowest coverage that a transcript confirms is 0.36:
job `2026-10-06T065436Z-lxhr22` repeats its event's topic word 17 times. The floor sits inside
that gap. The replay used
only start and end times, so it does not prove each match above the floor. In the replay,
`2026-11-02T144920Z-dje1q1` at 0.34 keeps its title and is unconfirmed.

**Rejected:** preferring the event that holds the recording start. It gives the right answer here,
but a recording that starts one minute before the next meeting then takes the previous event.

**Accepted costs:**
- A true match below 25% loses its title and shows as a candidate. Treatment resolves it by hand.
- A very short event can still pass. A 5-minute event at the tail of this recording covers 0.49.
  No such case is on record.
- `JobWriter.swift` has the same gate, because enrich uses a calendar in `meta.json` as it stands.
  The daemon lookup has failed on all 99 logged jobs, so that path does not run today.

---

### D-28 — Word count settles a narrow language probe (2026-11-05)

**Amends D-20. D-10 stands: the pin is measured, never left to whisper.**

Job `2026-11-05T082712Z-9ybzc5` is an English call that published as `language: fr`. Whisper
`-l fr` then translated the speech into French. The cause is a chain:

1. The daemon writes `language: fr`, `language_source: default` on every job.
2. Detection measured en 0.779 against fr 0.764 on `sys`, and en 0.776 against fr 0.755 on `mic`.
   English led on both tracks, but the margins are below `MIN_MARGIN` (0.06).
3. Fail-open kept the default, with one INFO log line and no mark on the note.
4. `-l fr` forces the French language token on the decoder. `translate` is false in
   `whisper-mic-raw.json`. On the same 30 s of `mic.wav`, `-l en` gives the English sentence that
   `sys` has, and `-l fr` gives a French translation of it with garbled words.

**Second effect, on D-25.** The garbled **Me** lines are not Alexis. They are the far end's voice
from the speakers, on the mic track. D-25 compares text, so a French echo does not match its
English `sys` line, and it publishes as **Me**. A wrong language therefore also breaks echo
suppression.

**Why the margin failed.** French speech collapses in the en locale (mostly under 0.4, with one
outlier at 0.70). English speech does not collapse in the fr locale (0.64 to 0.76), so a real
English meeting can miss 0.06.
Three earlier jobs missed it on `sys`, and `mic` rescued them. This job is the first where both
tracks missed.

**What changed:**

1. A winner below the margin is accepted when it has at least 100 words and 1.25 times the words
   of every other language. Two independent signals must agree: higher confidence and more words.
   The floors do not change. A language that leads on words only is refused.
2. When detection gives no answer on any track, the note carries `language_uncertain: true` and
   the log line is a warning. The default is a guess, and D-20 says never a silent guess.
3. `_resolve_language` writes `meta.json` before `language.json`. In the old order, a crash
   between the two left `meta.json` on the old pin for good.

**Evidence:** `pipeline/tests/fixtures/language-scores.json` holds all 108 probes from
`worker.log` (96 jobs). The en/fr word ratio is at most 0.77 on French meetings (88 probes) and at
least 1.36 on English meetings (11 probes). The new rule changes five probes, all on English
meetings, and contradicts none. The smallest winner it decides has 101 words. This is consistency,
not accuracy against a human label: `meeting` in the fixture is the verdict of the old rule, plus
this job. Only this job and one 3-minute job with no words ever kept the default.

A replay of this job with the fix, on the real audio, in an isolated config: detection pins `en`
from `sys`, French **Me** lines go from 200 to 0 (word-marker count), and suppressed echoes go
from 60 to 99.

**Rejected for now:** the whisper-based probe that D-21 calls the real fix. The word count solves
the measured failure with no new call into whisper. Revisit it if a probe appears in the gap
between 0.77 and 1.36.

**Accepted cost:** n=11 for English meetings. All are English against French. A third configured
locale has no data.

