# CLAUDE.md — scribe

Self-hosted meeting capture, transcription, and note pipeline. All data stays on hardware
Alexis controls. No subscriptions.

## Session start

1. Read `Guidelines/PROJECT_BRIEF.md` — overview and current state.
2. Read `Guidelines/ARCHITECTURE.md` — the pipeline and the job contract.
3. Read `Guidelines/DECISIONS.md` — what was decided and *why*. Do not relitigate settled
   decisions without new evidence; if you think one is wrong, say so explicitly and cite the
   evidence rather than quietly building something else.
4. Read the spec for whatever component you're touching in `Specs/`.

## What this project is not

- **Not a notes product.** No summarization, no AI chat, no templates. The transcript is the
  deliverable. Downstream use of the notes is a separate concern handled by hand or by Claude
  against the vault later.
- **Not multi-user.** One person, two devices (Mac + iPhone), one VPS.
- **Not real-time.** Everything downstream of capture is batch and async. Latency does not matter.

## Hard invariants

These have burned other people building this exact thing. Violating them loses data.

1. **Never delete source audio until the archive copy is verified.** Not "copied" — verified by
   checksum, on the destination. This applies to the USB ingest path especially.
2. **Every job folder carries `schema_version`.** Two capture sources feed one pipeline; they
   will diverge. Version the contract from the first commit.
3. **The pipeline never runs transcription while a recording is active.** 16GB M1 Pro. Queue and
   drain after the meeting ends.
4. **The transcription language is pinned per job, never auto-detected.** See
   `Specs/02-pipeline-worker.md`. (Engine is whisper.cpp `large-v3-turbo` per **D-21**, which
   superseded the SpeechAnalyzer half of D-17; the rule survives any engine.)
5. **VAD before transcription, always.** Whisper hallucinates confidently during silence: 40 s
   of *digitally silent* audio reproducibly yields "Sous-titrage Société Radio-Canada" (D-21).
   This is a live invariant, not a hypothetical — whisper is the engine. Proven to hold on
   2026-09-21, when a 68-minute silent `sys.wav` produced 0 segments.
6. **The vault holds text only.** Audio in the vault destroys LiveSync.
7. **The recording indicator must be unambiguous.** Consent posture depends on the human always
   knowing the state without thinking about it. Since **D-23** recording only ever starts from an
   explicit menu choice, so the indicator is also the only confirmation that the click worked.
8. **A one-track job carries `role: "single"`, never `role: "mic"`.** `stages.diarize` gates on
   `roles == ["single"]` exactly. A lone `"mic"` track validates, archives and publishes, and is
   silently never diarized — then `ROLE_LABELS["mic"]` attributes the whole room to "Me". Worse
   than unlabelled, and nothing downstream catches it.

## Conventions

- **Config lives in one file**, `~/.config/scribe/config.toml`. No hardcoded paths anywhere —
  a new Mac is likely within the year and the whole stack must come back from a bootstrap script.
- **A config key nothing reads is a bug, not clutter.** `[transcribe].engine` said `"whisper"`
  for a month while nothing deployed read it. When a setting is retired, delete it from the
  example config; when one is added, confirm it parses. New `[capture]` keys go **above**
  `[capture.families]` — TOML binds a bare key to the nearest table header above it.
- **`bootstrap.sh` deploys whatever git worktree you run it from, wholesale.** There is no
  per-feature deploy. Running it from a worktree that lacks another branch's work silently
  reverts that work, with no error and no log line. This is how production ran the wrong
  transcription engine for a month. Verify after any deploy:
  `~/.local/share/scribe/venv/bin/python -c "from scribe_pipeline import config as C; print(C.load().engine_name)"`
- **Job state is directory state.** `inbox/ → processing/ → done/ → failed/`. Debuggable with `ls`.
  Do not introduce a database for this.
- **`failed/` is a place you actually look.** Anything that lands there emits a notification.
- Swift for anything touching Core Audio, EventKit, or the Speech framework. Python for the
  pipeline worker.
- Shell out to helper binaries (`scribe-transcribe`, `scribe-cal`, `whisper-cli`, `ffmpeg`)
  rather than binding to frameworks from Python.
- **Deployed runtime lives outside `~/Documents`** (`~/.local/share/scribe`, `~/.local/bin`):
  launchd agents have no TCC grant for Documents/Desktop/Downloads and die with EPERM if the
  venv or binaries live there. `bootstrap.sh` handles this; don't "simplify" it into symlinks
  back into the repo.

## Git

Per global rules: **never commit to `main`.** Branch first — `git switch -c claude/<topic>`.
A global PreToolUse hook is meant to enforce this, but the habit is the real protection.

## Verification standard

Do not mark a component done without demonstrating it works on real input. For the capture
daemon specifically, "it compiled" and "it produced a file" are not the same as "it captured a
real meeting with both tracks aligned." Prove it with an actual call.

A tap can be created successfully, started successfully, and deliver silence forever — macOS
reports no error for either a wrong process family or an ungranted permission. **Never trust a
return code; measure the samples.** `--self-test <bundle-id>` and `--self-test-in-person` do
exactly that, and must be run via `open -n -a ScribeCapture --args …` so they are judged under the
bundle's own TCC grants (D-16).

## Known-unverified claims

Anything marked **VERIFY** in a spec is something written from general knowledge that has not
been confirmed against macOS 26.6.1 on this machine. Confirm before building on it, and update
the spec with what you find — including the negative results.

---

## Infrastructure

`INFRASTRUCTURE_DETAIL.md` at the repo root is the canonical infrastructure reference for this
project. Update it when the project gains a host, a domain, a deployment, or data that needs a
backup.

### Get help from the `devops` agent
A global `devops` agent is available. Use it for deployment, hosting, secrets, backups,
domains, TLS, monitoring, and the question "is this safe to run in production". Use it
**before** you act, not after something breaks. It reads the Infra registries directly and
answers without Alexis to relay the question.

### Secrets
- All credentials are in **1Password, "Infrastructure" vault**. That is the source of truth.
- **Never write a secret value into a file, a commit, or a message.** Names and locations only.
- To confirm a variable has a value: `grep -c '^VAR_NAME=.\+' .env` — `1` means set, `0` means not.
- SSH keys are in the 1Password agent behind Touch ID. **No private key files are on disk.**
  Do not create one. Do not add `IdentityFile` to an SSH configuration file.
- If you find a secret in the wrong place, tell Alexis and record it in
  `2 - Infra/registry/SECRETS.md` under Findings. **Do not rotate or delete it.** That is his call.

---

## Communication standard

Write all text in **ASD-STE100 Simplified Technical English** with the **Google developer
documentation style guide**. This applies to chat replies, documentation, code comments,
commit messages, and pull request descriptions.

- Write short sentences. Use a maximum of 20 words in an instruction.
- Write one instruction in one sentence.
- Use the active voice and the present tense.
- Use one word for one meaning. Do not use a synonym for variety.
- Do not use idioms or slang.
- Do not write "please", "simply", "easy", or "just". These words hide difficulty.
- Write "for example", not "e.g.". Write "that is", not "i.e.".
- Use sentence case in headings. Write descriptive link text.
