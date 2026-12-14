#!/bin/zsh
# scribe bootstrap — brings the whole Phase 1 stack up on a fresh Mac.
# Idempotent: safe to re-run (it refreshes builds/symlinks, never clobbers config).
#
# Run from the repo root:  ./bootstrap.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
BIN_DIR="$HOME/.local/bin"
CONFIG_DIR="$HOME/.config/scribe"
STATE_DIR="$HOME/.local/state/scribe"
AGENT_LABEL="com.alexisrichard.scribe.worker"

step() { print -P "%F{cyan}==>%f $1"; }

step "checking prerequisites"
for tool in ffmpeg ffprobe uv swift; do
    command -v "$tool" >/dev/null || { echo "missing: $tool (brew install ffmpeg uv; Xcode for swift)"; exit 1; }
done

step "building Swift helpers (scribe-transcribe, scribe-cal)"
(cd "$REPO/swift" && swift build -c release)

# The runtime must NOT live under ~/Documents (or Desktop/Downloads): launchd
# agents have no TCC grant for those folders and die with EPERM before main().
# Binaries are copied, not symlinked (a symlink into Documents hits the same
# wall), and the venv goes under ~/.local/share.
RUNTIME="$HOME/.local/share/scribe"

step "preparing a new runtime"
mkdir -p "$BIN_DIR" "$RUNTIME"
# The interpreter path in a console script must remain valid after activation.
RELEASE=$(mktemp -d "$RUNTIME/release.XXXXXXXX")
# Remove only this unused build. Keep any release that is still active.
function clean_unused_release() {
    if [[ -d "$RELEASE" && ! "$RUNTIME/venv" -ef "$RELEASE" ]]; then
        rm -rf "$RELEASE"
    fi
}
trap clean_unused_release EXIT
(cd "$REPO/pipeline" && UV_PROJECT_ENVIRONMENT="$RELEASE" \
    uv sync --frozen --no-dev --no-editable --reinstall-package scribe-pipeline)
touch "$RELEASE/.scribe-release"
for name in scribe-transcribe scribe-cal; do
    install -m 755 "$REPO/swift/.build/release/$name" "$RELEASE/bin/$name"
    cmp "$REPO/swift/.build/release/$name" "$RELEASE/bin/$name"
done

step "config"
previous_umask=$(umask)
umask 077
mkdir -p "$CONFIG_DIR" "$STATE_DIR"
if [[ ! -f "$CONFIG_DIR/config.toml" ]]; then
    cp "$REPO/config/config.example.toml" "$CONFIG_DIR/config.toml"
    echo "    created $CONFIG_DIR/config.toml — review the paths"
else
    echo "    keeping existing $CONFIG_DIR/config.toml"
fi
if [[ ! -f "$CONFIG_DIR/glossary.txt" ]]; then
    cp "$REPO/config/glossary.example.txt" "$CONFIG_DIR/glossary.txt"
    echo "    created $CONFIG_DIR/glossary.txt — append names as they come up"
fi

step "verifying configured models"
"$RELEASE/bin/python" "$REPO/scripts/install_models.py" "$CONFIG_DIR/config.toml"

# Config is the single source of truth for paths — read them back out of it
# rather than assuming ~/Scribe, so an edited config keeps launchd in sync.
JOBS_ROOT=$("$RELEASE/bin/python" - <<'PY'
import os, tomllib
with open(os.path.expanduser("~/.config/scribe/config.toml"), "rb") as f:
    print(os.path.expanduser(tomllib.load(f)["paths"]["jobs_root"]))
PY
)
ARCHIVE_DIR=$("$RELEASE/bin/python" - <<'PY'
import os, tomllib
with open(os.path.expanduser("~/.config/scribe/config.toml"), "rb") as f:
    print(os.path.expanduser(tomllib.load(f)["paths"]["archive"]))
PY
)

step "job directories ($JOBS_ROOT)"
mkdir -p "$JOBS_ROOT"/{inbox,processing,done,failed,.tmp} "$ARCHIVE_DIR"

umask "$previous_umask"

step "transcription engine"
# Engine, binary and locales come from config — single source of truth.
ENGINE_CFG=$("$RELEASE/bin/python" - <<'CFG'
import os, tomllib
with open(os.path.expanduser("~/.config/scribe/config.toml"), "rb") as f:
    cfg = tomllib.load(f)
t = cfg.get("transcribe", {})
w = t.get("whisper", {})
print(t.get("engine", "whisper"))
print(w.get("binary", "whisper-cli"))
print(" ".join(t.get("locales", {"fr": "fr-FR"}).values()))
CFG
)
ENGINE_LINES=(${(f)ENGINE_CFG})
ENGINE=$ENGINE_LINES[1]
WHISPER_BIN=$ENGINE_LINES[2]
LOCALES=(${=ENGINE_LINES[3]})

# An existing config predating D-21 has no [transcribe].engine key. It now
# resolves to "whisper" — say so loudly rather than silently changing which
# engine transcribes the user's meetings.
if ! grep -qE '^\s*engine\s*=' "$CONFIG_DIR/config.toml"; then
    echo "    NOTE: $CONFIG_DIR/config.toml has no [transcribe].engine key."
    echo "          Defaulting to \"whisper\" (D-21). Add engine = \"apple\" to keep SpeechAnalyzer."
fi

if [[ "$ENGINE" == "whisper" ]]; then
    # D-21. Re-run bootstrap after switching [transcribe].engine — each engine
    # fetches only what it needs.
    command -v "$WHISPER_BIN" >/dev/null || brew install whisper-cpp
fi

# SpeechAnalyzer locale models are provisioned for BOTH engines, not just the
# apple one: measured language detection (D-20) probes with scribe-transcribe
# whatever [transcribe].engine says, so a whisper-only machine still needs them
# — and would otherwise fail detection on the first job on a fresh Mac.
sw_vers -productVersion | grep -q '^2[6-9]\|^[3-9]' \
    || { echo "macOS 26+ required (SpeechAnalyzer backs language detection for every engine)"; exit 1; }
for locale in $LOCALES; do
    "$RELEASE/bin/scribe-transcribe" --prepare --locale "$locale"
done

step "linking ONNX Runtime"
"$REPO/scripts/link-onnxruntime.sh" "$RELEASE"

step "capture daemon (ScribeCapture.app)"
"$REPO/scripts/build-app.sh" >/dev/null
sed -e "s|__SCRIBE_BIN__|$BIN_DIR/scribe|g" \
    -e "s|__JOBS_ROOT__|$JOBS_ROOT|g" \
    -e "s|__HOME__|$HOME|g" \
    "$REPO/launchd/$AGENT_LABEL.plist.template" > "$RELEASE/worker.plist"
plutil -lint "$RELEASE/worker.plist"
"$RELEASE/bin/python" "$REPO/scripts/activate.py" \
    "$REPO/swift/.build/release/ScribeCapture.app" --release "$RELEASE"
echo "    /Applications/ScribeCapture.app (launch it once to grant permissions)"
print -P "%F{green}done.%f"
cat <<'EOF'

Remaining manual steps:
  1. Calendar access: run `scribe-cal --from 2026-01-01T00:00:00Z --to 2026-01-02T00:00:00Z`
     once from Terminal and click Allow on the prompt. Until granted, notes render
     untitled (the pipeline tolerates it). Re-grant after rebuilding scribe-cal —
     TCC keys on the binary's signature.
  2. Verify: `scribe status`, then drop a test job:
     python3 scripts/make_test_audio.py /tmp/scribe-test
     scribe process --mic /tmp/scribe-test/mic.wav --sys /tmp/scribe-test/sys.wav
     (launchd picks it up within seconds; check the vault)
EOF
