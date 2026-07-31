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
AGENT_PLIST="$HOME/Library/LaunchAgents/$AGENT_LABEL.plist"

step() { print -P "%F{cyan}==>%f $1"; }

step "checking prerequisites"
for tool in ffmpeg ffprobe uv swift; do
    command -v "$tool" >/dev/null || { echo "missing: $tool (brew install ffmpeg uv; Xcode for swift)"; exit 1; }
done
sw_vers -productVersion | grep -q '^2[6-9]\|^[3-9]' || { echo "macOS 26+ required (SpeechAnalyzer)"; exit 1; }

step "building Swift helpers (scribe-transcribe, scribe-cal)"
(cd "$REPO/swift" && swift build -c release)

# The runtime must NOT live under ~/Documents (or Desktop/Downloads): launchd
# agents have no TCC grant for those folders and die with EPERM before main().
# Binaries are copied, not symlinked (a symlink into Documents hits the same
# wall), and the venv goes under ~/.local/share.
RUNTIME="$HOME/.local/share/scribe"

step "installing binaries into $BIN_DIR"
mkdir -p "$BIN_DIR" "$RUNTIME"
rm -f "$BIN_DIR/scribe-transcribe" "$BIN_DIR/scribe-cal"
install -m 755 "$REPO/swift/.build/release/scribe-transcribe" "$BIN_DIR/scribe-transcribe"
install -m 755 "$REPO/swift/.build/release/scribe-cal" "$BIN_DIR/scribe-cal"

step "installing Python pipeline into $RUNTIME/venv"
# --no-editable: an editable install would reference src/ back inside the repo
# (under ~/Documents), reintroducing the TCC problem through the back door.
# --reinstall-package: uv otherwise reuses the cached wheel while the version
# number is unchanged, silently deploying stale code.
(cd "$REPO/pipeline" && UV_PROJECT_ENVIRONMENT="$RUNTIME/venv" \
    uv sync --no-editable --reinstall-package scribe-pipeline)
ln -sf "$RUNTIME/venv/bin/scribe" "$BIN_DIR/scribe"

step "config"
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

# Config is the single source of truth for paths — read them back out of it
# rather than assuming ~/Scribe, so an edited config keeps launchd in sync.
JOBS_ROOT=$("$RUNTIME/venv/bin/python" - <<'PY'
import os, tomllib
with open(os.path.expanduser("~/.config/scribe/config.toml"), "rb") as f:
    print(os.path.expanduser(tomllib.load(f)["paths"]["jobs_root"]))
PY
)
ARCHIVE_DIR=$("$RUNTIME/venv/bin/python" - <<'PY'
import os, tomllib
with open(os.path.expanduser("~/.config/scribe/config.toml"), "rb") as f:
    print(os.path.expanduser(tomllib.load(f)["paths"]["archive"]))
PY
)

step "job directories ($JOBS_ROOT)"
mkdir -p "$JOBS_ROOT"/{inbox,processing,done,failed,.tmp} "$ARCHIVE_DIR"

step "speech model (French)"
"$BIN_DIR/scribe-transcribe" --prepare --locale fr-FR

step "diarization models"
MODELS_DIR="$RUNTIME/models"
mkdir -p "$MODELS_DIR"
if [[ ! -f "$MODELS_DIR/sherpa-onnx-pyannote-segmentation-3-0/model.onnx" ]]; then
    curl -sL https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2 | tar xj -C "$MODELS_DIR"
fi
if [[ ! -f "$MODELS_DIR/nemo_en_titanet_small.onnx" ]]; then
    curl -sL -o "$MODELS_DIR/nemo_en_titanet_small.onnx" https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/nemo_en_titanet_small.onnx
fi
# sherpa-onnx wheels link libonnxruntime dynamically but don't bundle it; the
# onnxruntime package has it. Link it where sherpa's rpath looks.
SHERPA_LIB=$("$RUNTIME/venv/bin/python" -c "import importlib.util, pathlib; print(pathlib.Path(importlib.util.find_spec('sherpa_onnx').origin).parent / 'lib')")
ORT_DYLIB=$(ls "$RUNTIME"/venv/lib/python*/site-packages/onnxruntime/capi/libonnxruntime.*.dylib | head -1)
ln -sf "$ORT_DYLIB" "$SHERPA_LIB/"

step "launchd agent"
sed -e "s|__SCRIBE_BIN__|$BIN_DIR/scribe|g" \
    -e "s|__JOBS_ROOT__|$JOBS_ROOT|g" \
    -e "s|__HOME__|$HOME|g" \
    "$REPO/launchd/$AGENT_LABEL.plist.template" > "$AGENT_PLIST"
launchctl bootout "gui/$(id -u)/$AGENT_LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$AGENT_PLIST"
echo "    loaded $AGENT_LABEL"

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
