# Engine A/B on real French meeting audio — 2026-08-20

Closes the open item in **D-17**: *"French accuracy vs whisper large-v3 on real meeting audio is
unproven either way. Judge on the first real recorded meetings."*

Prompted by [Talkify](https://github.com/tornikegomareli/Talkify), an MIT-licensed macOS dictation
app built on the same `SpeechAnalyzer` API scribe uses. Nothing in Talkify is adoptable — it is a
live-dictation product — but it prompted the question, and its own latency benchmark showed Apple's
engine placing *last on accuracy* among seven engines on an English phrase.

## Corpus

`~/Scribe/archive/2026/2026-07-31T073849Z-qojk8h` — 54 minutes (3237 s), real French business
call (ERP replacement, SOC, ESN), single track, `source: manual`. The proper nouns in
`~/.config/scribe/glossary.txt` were seeded from this very meeting, which makes it a fair
proper-noun scorecard.

Only `mix.opus` survives; the source WAV expired under D-14 retention. All engines were therefore
run on the **same** Opus decode (`ffmpeg -ar 16000 -ac 1`), so the codec penalty is common-mode.

## Controls (run first, because the comparison is meaningless without them)

| Control | Result | Consequence |
|---|---|---|
| Apple engine, same file, twice | 9275 / 9275 words **identical (100.00%)** | Bit-deterministic. Every disagreement below is real signal, not run-to-run noise |
| 48 kHz vs 16 kHz decode of the same Opus | 99.18% agreement | Resampling for whisper costs nothing |
| **Original WAV vs 32 kbps archive Opus** (same engine) | **95.27% agreement** | **The archive codec costs ~4.7% of words.** See "Finding 3" |

## Results

| Engine | Wall clock | ×realtime | Words | Segments | Agreement w/ Apple |
|---|---:|---:|---:|---:|---:|
| **Apple SpeechAnalyzer** (incumbent, D-17) | **24.3 s** | **133×** | 9275 | 221 | — |
| whisper large-v3-**turbo** + Silero VAD | 237 s | 13.6× | 9506 | 2987 | 88.9% |
| whisper **large-v3** + Silero VAD | 598 s | 5.4× | 7891 | 348 | 53.2% (collapsed — see Finding 2) |
| whisper **large-v3** + VAD + `-mc 0` | 491 s | 6.6× | 9402 | 732 | 86.1% |

Agreement must be read against the 95.3% codec ceiling, not against 100%.

Difference breakdown, Apple vs turbo: 8250 words equal, 897 substituted, 456 whisper-only,
363 Apple-only.

## Finding 1 — Apple silently drops speech; whisper does not

Method: build the word-coverage timeline for each engine, find spans ≥2 s where one engine emitted
nothing, and measure the acoustic energy of those spans. Hallucination-into-silence and
dropped-speech look identical in a diff; RMS tells them apart.

- **25 gaps, 76 s, ~152 words** where Apple emitted nothing and turbo emitted ≥3 words.
- Median RMS of those gaps: **−16.6 dBFS**. Median RMS of speech Apple *did* transcribe:
  **−16.7 dBFS**. Statistically identical — this is speech at normal conversational level, not
  silence whisper invented.
- **Mirror check: 8 gaps where turbo emitted nothing contained 0 Apple words.** The asymmetry is
  one-directional.

~1.6% of the meeting is missing from the Apple transcript with no marker of any kind — the
sentence simply ends and the next begins.

## Finding 2 — large-v3 catastrophically hallucinated, *with VAD enabled*

One sentence emitted **45 times**, occupying **1231 s = 38% of the meeting timeline**. Output
collapsed to 7891 words. D-11's mandatory VAD was active and did not prevent it. turbo on identical
input: 3 duplicate short segments totalling 1 s.

This inverts D-09's original premise (large-v3 over turbo, because turbo is a distillation that
gives up accuracy). On this audio the distillation is the *reliable* one.

**Retry with `-mc 0`** (no cross-window context carry, whisper.cpp's `--max-context 0`):
**0 repeated segments**, 9402 words, 86.1% agreement, 491 s. The loop is a configuration
failure, not a model defect — but it is the *default* configuration, and it destroyed 38% of a
meeting silently. Any whisper path scribe ships must pin `-mc 0` and must run a mechanical
repetition check.

`-mc 0` large-v3 is still **2× slower than turbo and no better on vocabulary** (Guido 2 vs 3,
Orange Cyberdéfense 0 vs 1, SOC 8 vs 10). turbo is the better whisper configuration on this audio.

## Finding 2b — cross-check: Apple's gaps replicate against a second engine

Re-running the gap analysis against large-v3 `-mc 0` (architecturally independent of turbo):
**all 29** of Apple's ≥2 s gaps are filled, with **509 words** at median **−16.5 dBFS**. The
mirror check finds Apple filling only 1 of large-v3's 3 gaps, with 4 words. Two independent
engines, same one-directional result.

## Finding 3 — the 32 kbps archive is not a faithful re-transcription source

The WAV-vs-Opus control (95.27%) is a property of D-14, not of this experiment. Re-transcribing the
back catalogue in two years produces a transcript ~5% different from what the original audio would
have given, and that 5% falls hardest on exactly the low-energy, hard-to-hear words that matter.
D-17's escape hatch ("the archive keeps the audio 90 days, so A/B re-transcription is possible") is
weaker than it reads.

## Finding 4 — proper nouns: whisper wins without any glossary

Every term below is in `glossary.txt`, seeded from this meeting because Apple got it wrong. turbo
gets them with **no prompt, no glossary, no biasing of any kind**.

| Actual | whisper turbo | Apple |
|---|---|---|
| au FIC | au FIC | **aux flics** |
| Orange Cyberdéfense | Orange CyberDéfense | **Och Défense** |
| discuter avec Guido | discuter avec Guido | **name omitted entirely** |
| que Guido te donnera | que Guido te donnera | **que Gui demande** |
| transformation SOC | SOC | **transformation SO** |
| l'ERP actuel | l'ERP actuel | **le RP actuel** |
| Copilot | le copilot | **Cyot / Cot** |

Glossary term hit counts (Apple / turbo): SOC 4/10, Guido 0/3, FIC 0/1, Orange Cyberdéfense 0/1,
Kraken 2/5, ERP 3/7, CRA 1/2, ESN 2/2.

This is the error class **D-18** concluded could not be fixed at transcription time and pushed
downstream to Claude. That conclusion was correct *for Apple's engine* — `contextualStrings`
measured ineffective. It is not a property of local ASR in general: a different engine simply does
not make the error.

## Finding 5 — on ordinary words, no engine is demonstrably better (honest null result)

Three-way vote, treating the two whisper runs as independent witnesses:

| Pair | Agreement |
|---|---:|
| turbo vs large-v3 `-mc 0` | 87.9% |
| Apple vs turbo | 86.8% |
| Apple vs large-v3 `-mc 0` | 85.0% |

The whisper runs agree with each other barely more than either agrees with Apple. Of the 428
Apple-vs-turbo substitution blocks, large-v3 sides with **Apple 182 times** and with **turbo 158
times**, with 88 three-way splits.

**There is no evidence Apple is worse at ordinary word recognition.** The case against Apple rests
entirely on Findings 1 and 4 — omission and proper nouns — both of which are one-directional and
independently confirmed.

## Verdict

The two failure modes are qualitatively different, and that is the real decision:

- **Apple omits.** ~1.6% of speech vanishes with no marker. Silent, unrecoverable, invisible in
  review. It never invents.
- **whisper fabricates.** large-v3 produced 20 minutes of confident fiction on the default config.
  Detectable mechanically — a repeated-n-gram check found it in milliseconds.

Recommendation: **switch stage 4 to whisper large-v3-turbo, VAD on, `-mc 0` pinned**, and add a
repetition check that routes offending jobs to `failed/`. Reasoning: omission cannot be detected or
repaired downstream, fabrication can; proper nouns are the highest-value tokens in work notes and
D-18 already conceded them as unfixable under Apple; and 4 minutes per meeting is free in an async
pipeline where latency is explicitly a non-goal.

Cost: D-11 comes back into force (VAD mandatory), a 1.5 GB model enters the bootstrap, and
transcription goes from 24 s to 4 minutes per meeting.

Keep Apple if the priority is *never fabricate a sentence that was not said* — that is a coherent
position for a work meeting record, and this data supports it. It is not the position D-05 implies.

## Not a finding

- Apple's 4 repetition flags are genuine speech disfluency ("c'est c'est c'est"), not hallucination.
- Segment granularity differs wildly (221 vs 2987) but that is VAD chunking, not quality.
- No ground truth exists, so none of this is absolute WER. Where the two engines agree they may
  both be wrong. Finding 1 is energy-based and does not depend on adjudication; Finding 4 was
  adjudicated by hand against known vocabulary.

## Reproduction

`/private/tmp/.../scratchpad/ab/` — `compare.py` (differential aligner), `gaps.py` (energy-based
gap adjudication), `mirror.py` (reverse coverage check), `terms.py` (glossary scorecard).
