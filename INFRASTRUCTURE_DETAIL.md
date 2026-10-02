# INFRASTRUCTURE_DETAIL — scribe

| | |
|---|---|
| **Schema version** | 1.0 |
| **Last updated** | 2026-08-21 |
| **Updated by** | Claude Code session `claude/infra-reference-document-f3e24c` |
| **Repo** | `git@github.com:alexisrichard/scribe.git` |
| **Local path** | `~/Documents/Projects/scribe` |
| **Criticality** | `high` — not revenue-generating, but the data is irreplaceable: a meeting that is not captured cannot be re-captured, and a new job starts 2026-09-07 |
| **Infra status** | `changing` — the transcription engine was swapped in production today (2026-08-21) from an **unmerged branch**; see §5 and §17 |

---

## 1. Purpose

**What this project is (2–3 sentences):**
Self-hosted meeting capture, transcription and note pipeline. A signed macOS menu-bar app
(`ScribeCapture.app`) taps meeting-app audio + microphone into dual-track job folders; a
launchd-driven Python worker transcribes them and publishes markdown transcripts into an
Obsidian vault, then archives the audio as Opus. All data stays on hardware Alexis controls.

**Who or what uses it:** One person, on one Mac (MacBookPro18,1). No other consumers. An
iPhone is planned as a second vault client once Phase 0 (LiveSync) exists — it does not exist
today.

**What breaks if it goes down, and how urgently:** Nothing is served to anyone, so there is no
outage in the usual sense. The failure that matters is *silent*: if the capture daemon is not
running (it is **not running right now** — see §11/§12) or the worker agent is unloaded, a
meeting is simply never recorded, and the loss is permanent and unannounced.

**Is it revenue-generating, client-facing, or internal?** Internal / personal. Not
client-facing. Not revenue-generating.

---

## 2. Stack & runtime

| | |
|---|---|
| Language + version | Python 3.12.12 (runtime venv, verified `~/.local/share/scribe/venv/bin/python --version`); Swift 6.3.3 / swift-driver 1.148.6, target `arm64-apple-macosx26.0` |
| Framework | None (stdlib `argparse` CLI + launchd). Swift side: AppKit menu-bar app, Core Audio process taps, EventKit, Speech (`SpeechAnalyzer`) |
| Package manager / lockfile | `uv` (`pipeline/uv.lock`, committed); SwiftPM (`swift/Package.swift`) |
| Datastore(s) + version | **None.** Job state is directory state under `~/Scribe/{inbox,processing,done,failed}` — a database is explicitly forbidden by `CLAUDE.md` |
| Cache / queue | The `inbox/` directory is the queue; launchd `WatchPaths` + 600 s `StartInterval` drains it. Lock files: `~/.local/state/scribe/worker.lock`, `capture.lock` |
| Object storage | N/A — audio archive is a local directory, `~/Scribe/archive/<year>/<job-id>/` |
| Other services | N/A today. A Hetzner VPS running CouchDB + Caddy is *specified* (`Specs/03-vault-sync.md`) but **not started** |

**Target CPU architecture:** `arm64` only. Verified: Apple M1 Pro, 16 GB RAM, 10 cores,
macOS **26.6.1** (build 25G76). `codesign` reports the app as `Mach-O thin (arm64)`.
> Note: `Guidelines/PROJECT_BRIEF.md` still says macOS 26.5.1. The machine is on 26.6.1.

**Any native/system dependencies:**

| Dependency | Verified path | Version |
|---|---|---|
| `ffmpeg` / `ffprobe` | `/opt/homebrew/bin/ffmpeg` | 8.1.2 |
| `whisper-cli` (whisper.cpp) | `/opt/homebrew/bin/whisper-cli` | brew `whisper-cpp` 1.9.2 (+ `ggml` 0.20.2) |
| `uv` | `~/.local/bin/uv` | installed |
| `swift` | `/usr/bin/swift` | 6.3.3 (Xcode toolchain) |
| Whisper model | `~/whisper-models/ggml-large-v3-turbo.bin` | present, 1,624,555,275 bytes |
| Whisper VAD model | `~/whisper-models/ggml-silero-v5.1.2.bin` | present, 885,098 bytes |
| Diarization models | `~/.local/share/scribe/models/` (`sherpa-onnx-pyannote-segmentation-3-0`, `nemo_en_titanet_small.onnx`) | present |
| Apple SpeechAnalyzer locale models | `fr-FR`, `en-US` — provisioned by `scribe-transcribe --prepare` | ⚠️ UNVERIFIED (2026-08-21) — no CLI flag exposes what is downloaded; still required even on the whisper engine because measured language detection (D-20) probes with SpeechAnalyzer |

---

## 3. Environments

There is **one environment**: this MacBook Pro. There is no server, no container, no CI.

### Production
| | |
|---|---|
| Exists? | **yes** |
| Status | 🟡 degraded — the worker agent is loaded and healthy, but the capture daemon (`ScribeCapture.app`) is **not running**, so no meeting would be captured right now |
| Provider + account | Local hardware — MacBook Pro `MacBookPro18,1`, user `alexisrichard` (uid 501) |
| Region | N/A — physical machine |
| Host / resource ID | launchd agent `com.alexisrichard.scribe.worker` in domain `gui/501`; app bundle id `com.alexisrichard.scribe` at `/Applications/ScribeCapture.app` |
| Public URL | **None.** Nothing about scribe listens on any port (verified `lsof -nP -iTCP -sTCP:LISTEN`) |
| Deploys from branch | ⚠️ **`claude/whisper-engine`, not `main`** — see below |
| Currently deployed commit | **`06a4592`** ("Drop known Whisper subtitle-boilerplate lines (D-21)"), tip of `claude/whisper-engine`. Proven by byte-identical checksums on all 14 deployed `.py` files vs. `git archive claude/whisper-engine` |
| Deployed on | **2026-08-21 11:26 CEST** (mtime of `~/.local/bin/scribe-{cal,transcribe}`, `/Applications/ScribeCapture.app`, and `~/Library/LaunchAgents/com.alexisrichard.scribe.worker.plist` — all 11:26, matching the `claude/whisper-engine` tip committed 11:26:05) |

> ⚠️ **Drift, and it is deliberate-but-untracked.** `main` is at `b3b51b9`.
> `claude/whisper-engine` is **4 commits ahead of `main` and not merged**. What is running on
> this Mac today is the whisper.cpp engine (D-21), which does not exist on `main` at all.
> `main`'s `Guidelines/DECISIONS.md` stops at D-20 and its `PROJECT_BRIEF.md` still claims
> Apple SpeechAnalyzer is the engine. **Reading `main` gives you a false picture of
> production.** The branch *is* pushed (`origin/claude/whisper-engine` = `06a4592`).
>
> Swift sources are **identical** between `main` and `claude/whisper-engine`
> (`git diff --stat main claude/whisper-engine -- swift/` is empty), so the installed
> `ScribeCapture.app`, `scribe-transcribe` and `scribe-cal` are the same code either way.
> Only the Python pipeline diverges.

### Staging
**Does not exist.** No staging Mac, no second user account, no container.

**Is one wanted?** Not a separate machine — that would need hardware Alexis does not have. But
the thing staging would buy here *is* wanted and does not exist: a way to try a pipeline change
against real audio without overwriting the only installed runtime. Today `./bootstrap.sh`
overwrites `~/.local/share/scribe/venv` in place, and the engine swap of 2026-08-21 went
straight to the only environment there is. See §15 R-02.

### Local / development
| | |
|---|---|
| How to run | Tests: `cd pipeline && uv run --frozen pytest -q` (verified 2026-08-21: **80 passed in 3.28 s**). Manual job: `scribe process --mic <mic.wav> --sys <sys.wav>`. Synthetic corpus: `python3 scripts/make_test_audio.py /tmp/scribe-test` |
| Ports exposed | None |
| Differs from prod how? | `uv run` inside `pipeline/` builds an editable-ish dev venv at `pipeline/.venv` from the *worktree* source; production runs the non-editable copy installed into `~/.local/share/scribe/venv`. **The two can and currently do diverge** (this worktree is on `main`-equivalent code; production is on `claude/whisper-engine`). Dev runs read the same live `~/.config/scribe/config.toml`, the same `~/Scribe` job dirs and the same real vault — there is no isolation |

> ⚠️ There are **4 git worktrees** on this machine sharing one clone. Notably the primary
> checkout `~/Documents/Projects/scribe` is parked on `claude/specs` (`c350446`, 2026-07-27),
> which is older than everything else. Deploy from the wrong worktree and you silently ship
> July code. `git worktree list` before bootstrapping.

---

## 4. Build

**Build command** (all three artefacts are built by the bootstrap; individually):
```bash
cd ~/Documents/Projects/scribe/.claude/worktrees/project-setup-context-b5141f/swift && swift build -c release
```
```bash
cd ~/Documents/Projects/scribe/.claude/worktrees/project-setup-context-b5141f && ./scripts/build-app.sh --install
```
> The path above is the worktree that currently has `claude/whisper-engine` checked out
> (verified with `git worktree list`). Substitute whichever worktree holds the ref you intend
> to deploy — do **not** assume `~/Documents/Projects/scribe` is it.

**Produces:**
- `swift/.build/release/scribe-transcribe`, `swift/.build/release/scribe-cal` (arm64 Mach-O)
- `swift/.build/release/ScribeCapture.app` → copied to `/Applications/ScribeCapture.app`
- A Python wheel for `scribe-pipeline` 0.1.0, installed into `~/.local/share/scribe/venv`

**Registry or artifact location:** N/A — no registry. Artifacts are copied into
`~/.local/bin` and `/Applications`. Nothing is published anywhere.

**Build platform flag needed?** No. Single-architecture arm64 host, arm64 target, no
cross-compilation, no containers.

**Typical build duration:** ⚠️ UNVERIFIED (2026-08-21) — not measured this session (a full
`swift build -c release` was not re-run). Python install is seconds; `uv sync` reported
"Installed 17 packages in 48 ms" for the dev venv.

**Build-time environment variables required** (names only):
- `UV_PROJECT_ENVIRONMENT` — set by `bootstrap.sh` to point `uv sync` at
  `~/.local/share/scribe/venv`. Not a secret.
- No other build-time variables. No `.env` file exists or is read anywhere in this project.

**Code signing:** `scripts/build-app.sh` signs with the first `Apple Development` identity from
`security find-identity`. Verified on the installed bundle:
`Authority=Apple Development: alexis.benjamin.richard@gmail.com (XRWHSX3D89)`,
`TeamIdentifier=9NGD4CN7PL`, `flags=0x10000(runtime)`, signed 2026-08-21 11:26:27.
If no Development identity is found the script falls back to **ad-hoc signing, which resets
every TCC grant on every build** — the script warns, but the warning scrolls past.

---

## 5. Deploy

| | |
|---|---|
| **Trigger** | Manual only. No CI (`.github/` does not exist), no webhook, no push-to-deploy |
| **Runs from** | The local machine, from a repo worktree under `~/Documents/Projects/scribe` |
| **Typical duration** | ⚠️ UNVERIFIED (2026-08-21) — not timed. Dominated by `swift build -c release` and any first-time model downloads (the whisper model is 1.6 GB) |
| **Requires downtime?** | Yes, briefly and implicitly: `launchctl bootout` + `bootstrap` cycles the worker, and `build-app.sh --install` does `rm -rf /Applications/ScribeCapture.app`. **Never deploy while a meeting is being recorded** — it will kill the capture |
| **Can it be run concurrently?** | No. Two concurrent bootstraps would race on the same venv, the same `/Applications` bundle and the same launchd label |

**Exact deploy command** (copy-pasteable — this is the whole deploy, it is idempotent):
```bash
cd ~/Documents/Projects/scribe/.claude/worktrees/project-setup-context-b5141f && git status --short && git rev-parse --abbrev-ref HEAD && ./bootstrap.sh
```
> The `git status`/`rev-parse` prefix is not decoration: `bootstrap.sh` deploys **the working
> tree you run it from**, not a tag, not `main`, and it prints nothing about which commit it
> just shipped. Confirm the branch before you let it run.

After it finishes, two manual steps it prints and does not do:
1. Grant calendar access once, from Terminal (TCC keys on the binary signature, so this is
   required **after every rebuild of `scribe-cal`**):
   ```bash
   scribe-cal --from 2026-01-01T00:00:00Z --to 2026-01-02T00:00:00Z
   ```
2. Launch the capture daemon — `bootstrap.sh` installs it but never starts it and does not
   register it as a login item:
   ```bash
   open -a ScribeCapture
   ```

**Exact rollback command:**
```bash
cd ~/Documents/Projects/scribe/.claude/worktrees/project-setup-context-b5141f && git switch --detach <known-good-sha> && ./bootstrap.sh
```
Then re-verify with the §11 version marker, and re-grant calendar access (step 1 above).

⚠️ **The rollback is incomplete on its own, in two ways:**
- **Config is not rolled back.** `bootstrap.sh` explicitly never clobbers
  `~/.config/scribe/config.toml` ("keeping existing"). Rolling the code back to a pre-D-21 commit
  while `engine = "whisper"` remains in config would leave the older code reading a key it does
  not understand. A pre-D-21 snapshot exists at `~/.config/scribe/config.toml.pre-d21`
  (2026-08-21 09:48) — restore it as part of a rollback across the D-21 boundary:
  ```bash
  cp ~/.config/scribe/config.toml.pre-d21 ~/.config/scribe/config.toml
  ```
- **A cheaper engine-only rollback exists and should be preferred.** D-21 is config-switchable;
  reverting the engine does not require reverting the code:
  ```bash
  sed -i '' 's/^engine = "whisper"/engine = "apple"/' ~/.config/scribe/config.toml && cd ~/Documents/Projects/scribe/.claude/worktrees/project-setup-context-b5141f && ./bootstrap.sh
  ```

**Previous known-good version to roll back to:** `b3b51b9` (tip of `main`, 2026-08-01 — the
Apple SpeechAnalyzer stack that ran in production from 2026-07-27 to 2026-08-21). There are
**no git tags** in this repo (`git tag` is empty), so rollback targets are raw SHAs and nobody
has written down which SHAs were ever live. §17 now starts that record.

**Deploy ordering constraints:** None between components — `bootstrap.sh` handles ordering
internally (Swift helpers before the venv, because it shells out to `scribe-transcribe
--prepare`; models before the launchd agent). The one real constraint is temporal: **do not
deploy during a recording.**

---

## 6. Configuration — environment variables

⛔ NAMES ONLY.

This project **does not use environment variables for configuration** and has no `.env` file
anywhere (verified: no `.env` in the repo, none in `~/.config/scribe`, and `.env` is
gitignored defensively). Configuration lives entirely in one TOML file. This is a `CLAUDE.md`
invariant, not an accident.

| Variable name | Environments | Required? | Secret? | Sourced from | Notes |
|---|---|---|---|---|---|
| `PATH` | prod (launchd agent) | yes | no | `launchd/…plist` `EnvironmentVariables`, written by `bootstrap.sh` | Verified live as `~/.local/bin:/opt/homebrew/bin:/usr/bin:/bin`. Required because launchd's default `PATH` omits Homebrew and would break `ffmpeg` / `whisper-cli` lookup |
| `UV_PROJECT_ENVIRONMENT` | build only | yes | no | exported inline by `bootstrap.sh` | Points `uv sync` at the deployed venv |
| `HOME` | prod | yes | no | launchd | Substituted into the plist at install time |

**The real configuration surface** is `~/.config/scribe/config.toml` (gitignored; the committed
template is `config/config.example.toml`). Keys verified present in the live file:
`[paths]` `jobs_root`/`archive`/`vault`/`glossary`/`vault_transcripts_subdir`/`state_dir`;
`[tools]`; `[transcribe]` `default_language`/**`engine`**; `[transcribe.whisper]`
`binary`/`model`/`vad_model`/`threads`/`max_context`; `[transcribe.locales]`; `[worker]`;
`[archive]`; `[retention]`; `[diarize]`; `[capture]` `allowlist`/`blocklist`;
`[capture.families]`. **No key in this file is a secret** — verified by grepping the live file
for `pass|secret|token|key|cred|auth`: zero matches.

Live path values, all verified to exist: `~/Scribe`, `~/Scribe/archive`,
`~/Documents/Vault/Neverhack`, `~/.config/scribe/glossary.txt`, `~/.local/state/scribe`.
(`vault_transcripts_subdir = "_scribe/transcripts"` is a relative fragment, not a path;
the resolved directory `~/Documents/Vault/Neverhack/_scribe/transcripts` does exist.)

**Is there a committed `.env.example` listing all required names?** N/A — no env-var config.
The equivalent, `config/config.example.toml`, **is** committed and is complete.

**Variables added or changed since the last deploy:**
`[transcribe].engine` and the whole `[transcribe.whisper]` table were added on 2026-08-21
(D-21). They are present in the live config *and* in `config.example.toml` on
`claude/whisper-engine` — but **absent from `config/config.example.toml` on `main`**. A fresh
bootstrap from `main` produces a config with no `engine` key.

**Variables set locally but missing in prod (or vice versa):** N/A — one environment.

---

## 7. Secrets

⛔ NAMES AND LOCATIONS ONLY.

| Logical name | Type | Consumed by | Stored where | Last rotated | Notes |
|---|---|---|---|---|---|
| Apple Development signing identity `XRWHSX3D89` (team `9NGD4CN7PL`) | code-signing cert + private key | `scripts/build-app.sh` via `codesign` | macOS login Keychain | ⚠️ UNKNOWN | Not a deploy secret, but losing it is disruptive: a new identity changes the signature and **drops every TCC grant** (mic, audio capture, calendar) |
| LiveSync end-to-end encryption passphrase (D-03) | passphrase | Obsidian LiveSync plugin | **Does not exist yet** — Phase 0 not started | N/A | When created: if lost, the vault is unrecoverable *including every backup*. Must go in a password manager before it is ever used |
| CouchDB vault database user + admin password (Spec 03) | password | CouchDB / Caddy on the Hetzner VPS | **Does not exist yet** | N/A | |
| restic repository password (D-04) | passphrase | `restic` | **Does not exist yet** — `restic` is not installed on this Mac (verified) | N/A | |

**Any secret you suspect has ever been committed to git, pasted into a chat, or shared?**
**No — and this was checked, not assumed.**
- No `.env`, `config.toml`, `*.pem`, `*.key`, or credential-named file has *ever* been added in
  any commit on any ref: `git log --all --diff-filter=A --name-only` filtered for those
  patterns returns nothing.
- A `git grep` across **every revision on every ref** for `AKIA…`, `sk-…`, `ghp_…`,
  `BEGIN … PRIVATE KEY`, and quoted `password =` assignments returns **zero matches**.
- The live `~/.config/scribe/config.toml` contains no secret-shaped keys and is gitignored.
- `.gitignore` correctly excludes `config.toml`, `*.pem`, `*.key`, `.env`, and all audio and
  transcript artefacts.

⚠️ One adjacent finding, out of scope for this repo but worth Infra's attention: unrelated
private keys sit unencrypted in `~/.ssh/` on this machine (`openclaw-keypair.pem`,
`serveur-wow-alexis.pem`, `id_ed25519`). Not scribe's, not committed anywhere by scribe —
recorded only because they share the blast radius of this laptop.

**Third-party account credentials this project depends on:**
- **Apple Developer account** (`alexis.benjamin.richard@gmail.com`) — signing identity in the
  login Keychain. Free-tier Development certs expire; expiry date ⚠️ UNKNOWN.
- **GitHub** (`git@github.com:alexisrichard/scribe.git`) — SSH key auth, key in `~/.ssh/`.
- **Hetzner** — the VPS is referenced throughout `Specs/03` and `PROJECT_BRIEF.md` but **I could
  not verify it exists**: there is no Hetzner host in `~/.ssh/config` (the only entry is
  `openclaw` → an AWS-range address, unrelated to scribe), no credentials, no reachable
  endpoint. ⚠️ UNKNOWN whether this VPS is provisioned. See §15 R-01.
- **Hugging Face / GitHub releases** — anonymous model downloads at bootstrap time. No
  credential.

---

## 8. Data & persistence

| | |
|---|---|
| Stateful stores | (1) Job dirs `~/Scribe/{inbox,processing,done,failed,.tmp}` — all **empty** right now. (2) Audio+transcript archive `~/Scribe/archive/<year>/<job-id>/{mix.opus,transcript.json,meta.json}` — **6 job folders**, all under `2026/`. (3) Obsidian vault `~/Documents/Vault/Neverhack` — **5 transcripts** under `_scribe/transcripts/2026/` plus the treated-note layers. (4) Runtime state `~/.local/state/scribe/` — logs, `recording.json`, lock files |
| Where the data physically lives | Internal APFS volume of this MacBook Pro. Nowhere else. No external SSD is attached (`[paths].archive` is still the default `~/Scribe/archive`, not the external drive D-14 anticipates) |
| Approximate size | `~/Scribe` **30 MB** total (archive is essentially all of it). Vault **292 KB**. Both trivially small — the constraint is the host disk, which is 99 % full (§13) |
| Contains personal data / PII? | **Yes, and of the most sensitive kind available here.** Verbatim recordings and transcripts of real conversations with named third parties, including two real 50-minute meetings; the vault path structure contains people's names (e.g. `_scribe/transcripts/2026/2026-07-31-0934-<name>.md`); the glossary at `~/.config/scribe/glossary.txt` holds proper nouns. Recorded in France, where consent posture is a legal matter — see `Guidelines/PROJECT_BRIEF.md` §Consent |
| Backup method | **None.** Verified: `tmutil destinationinfo` → *"No destinations configured"*; `restic` is **not installed**; the vault is **not** inside Dropbox or iCloud (`~/Documents/Vault/Neverhack` resolves to a plain local path). `rclone` is installed but nothing configures it for scribe |
| Backup frequency | N/A — no backup exists |
| Backup destination | N/A — no backup exists. D-04 specifies restic → Hetzner. Not built |
| **Has a restore ever been tested?** | **Never — there is nothing to restore from.** |
| Retention policy | `[retention].audio_days = 90` — archived audio expires after 90 days, transcripts are kept forever (D-14). `[worker].done_keep_days = 3` prunes `done/` job folders after archive verification. Verified live: `scribe retention` (dry-run by default) reports *"nothing older than 90 days"* |

> 🔴 **This is the single largest risk in this document.** Unrepeatable, personally sensitive
> meeting recordings and transcripts exist in exactly one place, on one laptop, with no backup
> of any kind and no tested restore path. The 90-day retention timer is *already running* on the
> oldest archived audio (2026-07-27). Loss of this Mac is total loss of the data. See §15 R-03.

**Migrations:**
- **Tool:** none, and none is wanted — there is no database. Schema evolution is handled by
  `schema_version` on every job folder (`Specs/schemas/job-meta.schema.json`, validated by the
  worker at the `validate…` stage), which is a `CLAUDE.md` hard invariant.
- **Command:** N/A.
- **Reversible? Is there a `down` migration?** N/A. Job-folder state transitions are directory
  moves and are reversible by moving the folder back to `inbox/`.
- **Any pending/unapplied migrations right now?** N/A. All job queues are empty
  (`scribe status`: inbox 0, processing 0, failed 0, done 0).

---

## 9. Networking & exposure

| | |
|---|---|
| Ports exposed publicly | **None, by this project.** Verified with `lsof -nP -iTCP -sTCP:LISTEN`: no scribe process listens on any socket. scribe is a local pipeline with no network server |
| Ports exposed only internally | None |
| Domain(s) | None. N/A — no HTTP surface exists |
| DNS managed at | N/A |
| TLS certificate issuer + expiry | N/A — no TLS surface. (Spec 03 plans Caddy + Let's Encrypt on the future VPS) |
| Auto-renewal? | N/A |
| CDN / proxy in front | N/A |
| Firewall / security group rules | ⚠️ UNVERIFIED (2026-08-21) — macOS application firewall state not checked; it is moot for scribe, which listens on nothing |

**Outbound** network use, verified from source: model downloads at bootstrap only
(`huggingface.co`, `github.com` releases) plus `brew install whisper-cpp`. The pipeline itself
makes no network calls at runtime — transcription is fully local (whisper.cpp / SpeechAnalyzer),
which is the whole point of the project.

**Is anything exposed to the internet that shouldn't be?**
**Not by scribe.** However, two findings on the same host, recorded because Infra asked about
the machine's exposure and they will otherwise go unnoticed:

1. ⚠️ **Two containers from an unrelated `finance` project are bound to `0.0.0.0` on this
   laptop**, verified by `docker ps` and `lsof`:
   `finance-backend-1` on `0.0.0.0:8200` and `finance-frontend-1` on `0.0.0.0:8090`, both up
   and running. `0.0.0.0` means every network this laptop joins — café Wi-Fi, client office,
   hotel — can reach them, not just localhost. **Not scribe's, and not for this document to
   fix**, but it belongs in Infra's picture of this host. Filed as §15 R-05 so it reaches the
   `finance` project's own record.
2. Standard Apple/third-party listeners are also on wildcard addresses (`rapportd` :52423,
   ControlCenter :5000 and :7000 — AirPlay Receiver, Spotify :57621/:59480, Dropbox :17500).
   These are OS/app defaults, not project infrastructure. AirPlay Receiver on :5000/:7000 can be
   turned off in System Settings → General → AirDrop & Handoff if that exposure is unwanted.

---

## 10. Dependencies

**This project needs (upstream):**

| Dependency | Type | Failure impact |
|---|---|---|
| macOS 26+ with Core Audio process-tap API | OS / infra | Total. Capture is impossible; `bootstrap.sh` hard-exits below macOS 26 |
| TCC grants: Microphone, Audio Capture, Calendars | OS permission | **Silent and total.** A denied audio grant produces a successfully-created tap that delivers digital silence forever, with no error anywhere (this exact failure cost a full debugging session — see `MORNING.md`). Calendar denial is graceful: notes render "untitled" |
| Homebrew `whisper-cpp` + `ggml` | external binary | Transcription fails on the active engine. Fallback exists: flip `[transcribe].engine = "apple"` |
| `ffmpeg` / `ffprobe` | external binary | Job fails at the `probe…`/`archive…` stages |
| Apple SpeechAnalyzer locale models | OS-provided model | Language detection (D-20) fails even on the whisper engine — bootstrap provisions them for *both* engines for exactly this reason |
| Hugging Face + GitHub releases | external API | Bootstrap-time only, on a fresh machine. Zero runtime impact — models are already on disk |
| Apple Developer signing identity | external account | Cannot rebuild the app with a stable identity; ad-hoc fallback drops all TCC grants on every build |
| Hetzner VPS | infra | **No current impact — nothing uses it yet.** Blocks Phase 0 (vault sync + offsite backup) entirely |

**These need this project (downstream):**
The **NeverHack Obsidian vault** (`~/Documents/Vault/Neverhack`) consumes scribe's output.
Per D-19 the vault has two layers: scribe writes raw transcripts *buried* in
`_scribe/transcripts/`, and a separate LLM-treatment pass (owned by the NeverHack project,
driven by `_scribe/treatment.md`) produces the visible notes. If scribe stops producing
transcripts, the treatment layer starves — but no automated system breaks; a human notices.
No other consumers. Nothing calls scribe over a network.

**External / third-party APIs (rate limits, cost):**
**None at runtime — by design (D-06, and the "all data on hardware Alexis controls"
constraint).** No API keys, no metered services, no per-transcript cost. The only third-party
fetches are anonymous, one-time model downloads at bootstrap.

---

## 11. Health & observability

| | |
|---|---|
| Health-check endpoint | N/A — no HTTP surface. The equivalent is `scribe status`, verified working: prints `recording: no / worker: idle / inbox: 0 / processing: 0 / failed: 0 / done: 0` |
| **Version marker** | ⚠️ **None exists in the product.** See below |
| Where logs go | `~/.local/state/scribe/worker.log` (pipeline), `capture.log` (daemon), `launchd.out.log` / `launchd.err.log` (agent stdio, path set in the plist) |
| How to read logs | `tail -f ~/.local/state/scribe/worker.log` · `tail -f ~/.local/state/scribe/capture.log` · `tail -50 ~/.local/state/scribe/launchd.err.log` |
| Metrics / dashboards | N/A — none, and none wanted at this scale |
| Alerting | Partial. macOS notifications fire on capture events and on anything landing in `failed/` (a `CLAUDE.md` invariant: "`failed/` is a place you actually look"). There is **no alert for the failure that actually matters** — the capture daemon not running at all. Nothing notices silence |
| **Who or what would notice if this broke at 3am?** | **Nobody, and nothing.** No meetings happen at 3am, but the honest answer is that the current state — daemon not running — has persisted since 2026-08-02 and was found by this audit, not by any monitor |

**Version marker — the gap, and the workaround that actually works.**

The product has no version marker. Every candidate is a constant that does not change between
deploys, so all of them would have "confirmed" today's engine swap even if nothing had shipped:
`scribe --version` does not exist (`argparse` exposes only `-v` for verbose); the installed
wheel is pinned at `scribe-pipeline 0.1.0` in `pyproject.toml` and has not moved;
`ScribeCapture.app` reports `CFBundleShortVersionString 0.1.0` / `CFBundleVersion 1`;
`scribe-transcribe` and `scribe-cal` reject `--help` and expose no version flag.

Until a real marker exists (§15 R-04), **this checksum comparison is the proof**, and it is what
established §3's "currently deployed commit". Verified working 2026-08-21 — it correctly
reported `DRIFT` against `main` and `MATCH` against `claude/whisper-engine`:

```bash
REF=claude/whisper-engine; D=$(cd ~/.local/share/scribe/venv/lib/python3.12/site-packages/scribe_pipeline && find . -name '*.py' | sort | xargs shasum | shasum | cut -d' ' -f1); T=$(mktemp -d); git -C ~/Documents/Projects/scribe archive "$REF" pipeline/src/scribe_pipeline | tar -x -C "$T"; R=$(cd "$T/pipeline/src/scribe_pipeline" && find . -name '*.py' | sort | xargs shasum | shasum | cut -d' ' -f1); rm -rf "$T"; [ "$D" = "$R" ] && echo "MATCH $REF" || echo "DRIFT deployed=$D ref=$R"
```

A weaker but instant smoke test for the D-21 boundary specifically — `engines.py` and
`quality.py` exist only on `claude/whisper-engine`:
```bash
ls ~/.local/share/scribe/venv/lib/python3.12/site-packages/scribe_pipeline/engines.py
```

> ⚠️ This is exactly the trap the template warns about, and this project has the ingredients for
> it: `bootstrap.sh` already carries `--reinstall-package scribe-pipeline` with the comment
> *"uv otherwise reuses the cached wheel while the version number is unchanged, silently
> deploying stale code."* The stale-wheel failure has been anticipated in the deploy script but
> there is still no way to *observe* which code is live. The checksum above closes that until a
> marker exists.

---

## 12. Operational runbook

**Start:**
```bash
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.alexisrichard.scribe.worker.plist && open -a ScribeCapture
```

**Stop:**
```bash
launchctl bootout "gui/$(id -u)/com.alexisrichard.scribe.worker" && osascript -e 'tell application "ScribeCapture" to quit'
```
> ⚠️ The `osascript` quit is ⚠️ UNVERIFIED (2026-08-21) — the app is an `LSUIElement` menu-bar
> agent and was not running, so quitting it could not be tested. `pkill -f ScribeCapture` is the
> blunt fallback. Quitting mid-recording loses the in-flight capture; use the panic hotkey
> **⌃⌥⌘D** (stop and discard) if that is what you mean.

**Restart / recover:**
```bash
launchctl kickstart -k "gui/$(id -u)/com.alexisrichard.scribe.worker" && ~/.local/bin/scribe status
```

**Verify the whole stack, from cold:**
```bash
~/.local/bin/scribe status && launchctl print "gui/$(id -u)/com.alexisrichard.scribe.worker" | grep -E 'state|last exit code' && pgrep -fl ScribeCapture || echo 'CAPTURE DAEMON NOT RUNNING'
```

**Known failure modes and their fixes:**

| Symptom | Cause | Fix |
|---|---|---|
| **No job appears after a meeting** | `ScribeCapture.app` is not running. It is not a login item and `bootstrap.sh` does not start it — verified: it is **not running right now**, and `osascript` login-item enumeration does not list it | `open -a ScribeCapture`. Confirm the menu-bar waveform icon is present. Permanent fix: §15 R-06 |
| **Both tracks silent / tap "succeeds" but produces nothing** | Meeting apps render audio in **helper processes** (`com.google.Chrome.helper`), so tapping the main bundle id yields a valid tap that delivers digital silence forever, with no error. Fixed for `<bundle>.*` families; Safari needs the `[capture.families]` alias | `open -n -a ScribeCapture --args --self-test com.google.Chrome 12`, then check `capture.log` for `tap: carries audio ✓`. **Must** be run via `open -n -a` — running the binary from a terminal is judged under Terminal's TCC grants and can pass while the daemon fails |
| **Notes render "untitled"** | `scribe-cal` has no Calendars grant. TCC keys on the binary signature, so **every rebuild revokes it**. Confirmed in the live data: transcripts named `2026-08-01-2226-untitled.md` | Run `scribe-cal --from 2026-01-01T00:00:00Z --to 2026-01-02T00:00:00Z` once from **Terminal** and click Allow |
| **Worker never picks up a job** | launchd `WatchPaths` misses fsevents under load — a known API weakness the design already compensates for | Wait for the 600 s `StartInterval` tick, or force it: `launchctl kickstart -k "gui/$(id -u)/com.alexisrichard.scribe.worker"` |
| **Jobs pile up in `inbox/` during a meeting** | Correct behaviour, not a bug: the worker is gated on `recording.json` so transcription never competes with a live recording (`CLAUDE.md` invariant 3) | Nothing. It drains when recording stops |
| **Worker refuses to start, thinks a recording is live** | Stale `~/.local/state/scribe/recording.json` after a daemon crash. Live file is currently `recording: false`, `updated_at: 2026-08-01T20:47:51Z` — far older than `recording_state_ttl_s = 300`, so it is correctly treated as "not recording" | Self-healing via the TTL. If needed: `rm ~/.local/state/scribe/recording.json` |
| **`libonnxruntime` not found / diarization fails** | `sherpa-onnx` wheels link the dylib but do not bundle it | Re-run `./bootstrap.sh` — it symlinks the `onnxruntime` dylib into sherpa's rpath and hard-fails with a clear message if the wheel layout changed |
| **Agent dies with EPERM before `main()`** | Runtime was placed under `~/Documents`/Desktop/Downloads, where launchd agents have no TCC grant | Keep the runtime at `~/.local/share/scribe` + `~/.local/bin`. Do **not** "simplify" bootstrap into symlinks back into the repo (`CLAUDE.md`) |

**Known deploy gotchas — things that have bitten before:**
1. **`bootstrap.sh` deploys the working tree you run it from.** Four worktrees exist and the
   primary checkout is parked on a July commit. Check `git rev-parse --abbrev-ref HEAD` first.
2. **Rebuilding `scribe-cal` silently revokes its Calendars grant** (TCC keys on signature).
3. **Ad-hoc signing fallback** in `build-app.sh` resets *all* TCC grants on every build. It
   warns; the warning scrolls past.
4. **`uv` will reuse a cached wheel** while the version string is unchanged, deploying stale
   code. `--reinstall-package scribe-pipeline` guards this — do not remove it.
5. **`bootstrap.sh` never touches an existing `config.toml`.** Deploying code that expects new
   config keys does not add them. D-21's own bootstrap prints a NOTE when `[transcribe].engine`
   is missing — that path is a warning, not a fix.
6. **`build-app.sh --install` does `rm -rf /Applications/ScribeCapture.app`.** Never during a
   recording.

---

## 13. Resources & cost

| Resource | Spec | State | Est. cost/month |
|---|---|---|---|
| MacBook Pro `MacBookPro18,1` | Apple M1 Pro, 16 GB RAM, 10 cores, macOS 26.6.1 | in use, owned | €0 (sunk) |
| launchd agent `com.alexisrichard.scribe.worker` | `ProcessType Interactive` (performance cores — Background/Adaptive measured 4–6× slower diarization) | loaded, idle, `last exit code = 0`, 5 runs | €0 |
| `~/Scribe` (jobs + archive) | 30 MB | 6 archived jobs | €0 |
| Vault `~/Documents/Vault/Neverhack` | 292 KB | 5 transcripts | €0 |
| Whisper models `~/whisper-models/` | 1.6 GB | on disk | €0 |
| Diarization models `~/.local/share/scribe/models/` | ⚠️ UNVERIFIED size | on disk | €0 |
| Hetzner VPS | ⚠️ UNKNOWN — existence not verified | ⚠️ UNKNOWN | ⚠️ UNKNOWN |

**Total verifiable running cost: €0/month.** This is a design goal ("no subscriptions"), and it
is currently met.

**Is anything running that doesn't need to be?** Not within scribe — the worker is event-driven
and idle. (The two `finance` containers on this host are another project's; see §9.)

**Is anything undersized or hitting limits?**
🔴 **Yes — the host disk.** `/System/Volumes/Data` is **99 % full: 873 GB used, 12 GB
available** of 926 GB. scribe is a rounding error today, but its steady state is *growth*:
~11 MB per recorded hour of Opus (D-14) held for 90 days, plus raw dual-track WAV in
`processing/` during each job. WAV at 48 kHz is roughly 100× the Opus size, so a single
50-minute meeting transits several hundred MB of scratch before it compresses. With 12 GB of
headroom on a disk that is also the only copy of the data, a full disk mid-meeting is a
plausible way to lose a recording. D-14's "point at an external SSD when one exists" is
looking less optional than it did.

---

## 14. Security posture

| | |
|---|---|
| Authentication on the app | **N/A — none, and none needed.** No network surface, no multi-user model. Access control is macOS user-account login on a single-user laptop |
| Authorization model | macOS TCC. The signed bundle `com.alexisrichard.scribe` is the grant holder for Microphone, Audio Capture and Calendars (D-16: the bundle exists from the first commit precisely so grants have a stable identity). ⚠️ Current grant state **UNVERIFIED (2026-08-21)** — reading `~/Library/Application Support/com.apple.TCC/TCC.db` returned *"authorization denied"* (this shell lacks Full Disk Access). `MORNING.md` records that mic + audio-capture grants were confirmed allowed on 2026-08-01; the calendar grant is documented as **not** granted |
| Is admin/debug tooling publicly reachable? | No. The only debug surfaces are the `--self-test` flag and local log files. Nothing listens on a socket |
| OS / base image patching | Manual macOS updates. No base images, no containers in this project. Currently 26.6.1 (25G76) — current as of writing |
| Dependency vulnerability scanning | **None configured for this project.** No CI, no Dependabot (`.github/` does not exist), no scheduled `pip-audit` — though `pip-audit` *is* installed on this machine (`~/.local/bin/pip-audit`) and could be pointed at `pipeline/uv.lock`. Dependency surface is small and pinned: 4 direct runtime deps (`jsonschema`, `numpy`, `onnxruntime==1.27.0`, `sherpa-onnx`), lockfile committed |
| Anything running as root that shouldn't? | **No.** The launchd agent runs in `gui/501` as the user, never as root. `bootstrap.sh` invokes no `sudo`. Verified via `launchctl print` |

**The real security property of this project is data-at-rest, and it is weak:**
- Verbatim recordings and transcripts of identified third parties sit **unencrypted at the
  application layer** on the laptop. The protection is FileVault, whose status is
  ⚠️ UNVERIFIED (2026-08-21) — worth confirming (`fdesetup status`), because it is the only thing
  standing between a stolen laptop and the recordings.
- ✅ `CLAUDE.md` invariant 6 ("the vault holds text only") **holds** — verified: zero
  `.wav`/`.opus`/`.mp3`/`.m4a` files anywhere under the vault.
- ✅ `.gitignore` correctly prevents audio, transcripts, and config from ever being committed,
  and history confirms none ever were (§7).
- ⚠️ **Consent posture is a functional requirement here, not a nicety** (`CLAUDE.md` invariant
  7): recording in France without participants' knowledge is legally fraught. Two things
  currently weaken it: the menu-bar indicator cannot warn anyone while **the daemon is not
  running at all**, and tapping a browser *family* captures **every Chrome tab**, not just the
  meeting one (documented in `Specs/01`). The employer's recording policy is still unconfirmed
  (`PROJECT_BRIEF.md` open question) with the start date 2026-09-07, ~2.5 weeks out.

---

## 15. ▶ Requests TO Infra

| # | Date | Request | Why / urgency | Status |
|---|---|---|---|---|
| R-01 | 2026-08-21 | **Confirm whether the Hetzner VPS exists, and hand over host + access.** Specs and the brief both assume "the existing Hetzner VPS", but I found no evidence of it on this machine — no host in `~/.ssh/config`, no credentials, no endpoint | Blocks Phase 0 entirely: CouchDB + Caddy vault sync (D-02/D-03) *and* the restic offsite backup (D-04). Also needs a disk-size answer before the archive can be sized. **High** — it is the prerequisite for R-03 | `open` |
| R-02 | 2026-08-21 | **A way to test a pipeline change without overwriting the only runtime.** Not a staging host — a second venv prefix or a `--prefix` flag on `bootstrap.sh` would do | `./bootstrap.sh` overwrites `~/.local/share/scribe/venv` in place. The 2026-08-21 engine swap went straight to the only environment that exists, with no rehearsal and no A/B | `open` |
| R-03 | 2026-08-21 | **Backup for `~/Scribe/archive` and `~/Documents/Vault/Neverhack` — any backup at all, plus one tested restore.** Restic to the VPS per D-04 is the designed answer; a Time Machine destination would be a same-day stopgap | 🔴 **Highest-severity item in this document.** Irreplaceable, personally-sensitive recordings exist in exactly one place, with zero backups and no restore ever tested. 90-day audio retention is already counting down on the oldest job | `open` |
| R-04 | 2026-08-21 | **A version marker in the deployed artefact** — e.g. `bootstrap.sh` writes the deployed SHA to `~/.local/state/scribe/deployed.json`, and `scribe status` prints it | Today, proving which code is live requires a checksum comparison against a git ref (§11). Every built-in version string is a constant that has not moved across engine swaps. `bootstrap.sh` already guards against stale wheels but gives no way to *observe* the result | `open` |
| R-05 | 2026-08-21 | **Route to the `finance` project:** its two containers bind `0.0.0.0:8200` and `0.0.0.0:8090` on this laptop and are running now — reachable from any network this machine joins | Not scribe's, but it is this host's exposure and nobody is tracking it. Low effort to fix (`127.0.0.1:` prefix in the compose port mappings) | `open` |
| R-06 | 2026-08-21 | **Decide the autostart contract for `ScribeCapture.app`** — login item / `SMAppService`, or an explicit documented manual step | The daemon is installed but not running and is not registered anywhere; `bootstrap.sh` never starts it. The failure mode is a meeting that is silently never recorded. With the job starting 2026-09-07 this needs an answer, not a habit | `open` |

---

## 16. ◀ Directives FROM Infra

| # | Date | Directive | Rationale | Deadline | Status |
|---|---|---|---|---|---|
| — | — | *None received yet — this is the project's first submission to Infra.* | | | |

---

## 17. CHANGE LOG

| Date | Change | Env | Commit | By | Outcome |
|---|---|---|---|---|---|
| 2026-08-21 | Created this file | — | `b3b51b9` (`claude/infra-reference-document-f3e24c`) | Claude Code session | ✅ |
| 2026-08-21 | **Transcription engine swapped in production: Apple SpeechAnalyzer → whisper.cpp `large-v3-turbo` (D-21).** Deployed via `./bootstrap.sh` from an **unmerged branch**. Added `[transcribe].engine` + `[transcribe.whisper]` to live config; previous config saved to `config.toml.pre-d21`. Also rebuilt/reinstalled Swift helpers and `ScribeCapture.app`, and reinstalled the launchd agent | prod | `06a4592` (`claude/whisper-engine`) | ⚠️ reconstructed by this audit from file mtimes (all 11:26) + deployed-source checksums — **not** logged at deploy time | ✅ deployed; ⚠️ **not merged to `main`, and `main`'s own docs still describe the superseded engine** |
| 2026-07-27 → 2026-08-01 | Prior production state: Apple SpeechAnalyzer engine (D-17), pipeline + capture daemon built and proven on real meetings | prod | `b3b51b9` (`main`) | ⚠️ reconstructed — inferred from git history and worker logs, not logged at the time | ✅ superseded 2026-08-21 |

> Rows before today are reconstructed after the fact and marked as such. From now on, every
> `./bootstrap.sh` run — including failed ones and rollbacks — gets a row **at the time it
> happens**, with the SHA it deployed.

---

## 18. Open questions & blockers

- [ ] **Should `claude/whisper-engine` be merged to `main`, or reverted?** Production has run
      off an unmerged branch since 2026-08-21. Right now `main` is *actively misleading*: its
      `DECISIONS.md` stops at D-20 and its `PROJECT_BRIEF.md` names the wrong engine. Either
      outcome is fine; the current in-between is the problem.
- [ ] **Does the Hetzner VPS exist?** (§15 R-01.) Everything in Phase 0 hangs on the answer.
- [ ] **Where will work meetings physically happen?** From `PROJECT_BRIEF.md`: if NeverHack
      issues a managed laptop and Zoom runs there, this Mac cannot hear the call and the entire
      capture half of the project is inert. Confirm on day one (2026-09-07).
- [ ] **What is NeverHack's recording policy?** Consent posture (§14) is a functional
      requirement. Unconfirmed, ~2.5 weeks out.
- [ ] **Is FileVault on?** (§14.) Currently unverified, and it is the only thing protecting the
      recordings if the laptop is stolen. `fdesetup status` answers it.
- [ ] **Is the calendar grant still ungranted?** Documented as not granted, and the evidence
      supports it (transcripts named `…-untitled.md`). `scribe-cal` was rebuilt 2026-08-21,
      which would have revoked it anyway. Could not read `TCC.db` to confirm directly.
- [ ] **The Definition of Done in `Specs/01` is still untouched:** no real meeting has ever been
      captured by the daemon end to end (clap alignment across both tracks, a fully-muted
      meeting still producing a job, an AirPods switch not splitting the job). This is a product
      gap rather than an infra one, but it is the reason "prod is healthy" cannot yet be said
      without qualification.
- [ ] **Should `~/Scribe/archive` move to an external SSD (D-14)?** The host disk is 99 % full
      with 12 GB free (§13), and that disk is also the only copy of the data.
- [ ] **Safari capture remains unverified.** `[capture.families]` ships a `com.apple.WebKit`
      guess; the 2026-08-01 Safari self-test in `capture.log` recorded `sys peak 0.0000`. That
      is consistent with the alias not working, but it is *also* consistent with nothing having
      been playing — it is not proof either way, and it has not been retested.
