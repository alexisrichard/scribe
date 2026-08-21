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

step "transcription engine"
# Engine, and the whisper paths, come from config — single source of truth.
ENGINE_CFG=$("$RUNTIME/venv/bin/python" - <<'CFG'
import os, tomllib
with open(os.path.expanduser("~/.config/scribe/config.toml"), "rb") as f:
    cfg = tomllib.load(f)
t = cfg.get("transcribe", {})
w = t.get("whisper", {})
print(t.get("engine", "whisper"))
print(w.get("binary", "whisper-cli"))
print(os.path.expanduser(w.get("model", "~/whisper-models/ggml-large-v3-turbo.bin")))
print(os.path.expanduser(w.get("vad_model", "~/whisper-models/ggml-silero-v5.1.2.bin")))
print(" ".join(t.get("locales", {"fr": "fr-FR"}).values()))
CFG
)
ENGINE_LINES=(${(f)ENGINE_CFG})
ENGINE=$ENGINE_LINES[1]
WHISPER_BIN=$ENGINE_LINES[2]
WHISPER_MODEL=$ENGINE_LINES[3]
WHISPER_VAD=$ENGINE_LINES[4]
LOCALES=(${=ENGINE_LINES[5]})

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
    mkdir -p "${WHISPER_MODEL:h}" "${WHISPER_VAD:h}"
    # Download to temp then move: an interrupted download must never leave a
    # partial file that the existence guard then trusts forever.
    if [[ ! -f "$WHISPER_MODEL" ]]; then
        curl -fL --retry 3 -o "$WHISPER_MODEL.part" \
            "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/${WHISPER_MODEL:t}"
        mv "$WHISPER_MODEL.part" "$WHISPER_MODEL"
    fi
    if [[ ! -f "$WHISPER_VAD" ]]; then
        curl -fL --retry 3 -o "$WHISPER_VAD.part" \
            "https://huggingface.co/ggml-org/whisper-vad/resolve/main/${WHISPER_VAD:t}"
        mv "$WHISPER_VAD.part" "$WHISPER_VAD"
    fi
fi

# SpeechAnalyzer locale models are provisioned for BOTH engines, not just the
# apple one: measured language detection (D-20) probes with scribe-transcribe
# whatever [transcribe].engine says, so a whisper-only machine still needs them
# — and would otherwise fail detection on the first job on a fresh Mac.
sw_vers -productVersion | grep -q '^2[6-9]\|^[3-9]' \
    || { echo "macOS 26+ required (SpeechAnalyzer backs language detection for every engine)"; exit 1; }
for locale in $LOCALES; do
    "$BIN_DIR/scribe-transcribe" --prepare --locale "$locale"
done

step "diarization models"
# models_dir comes from config ([diarize].models_dir) — single source of truth.
MODELS_DIR=$("$RUNTIME/venv/bin/python" - <<'PY'
import os, tomllib
with open(os.path.expanduser("~/.config/scribe/config.toml"), "rb") as f:
    cfg = tomllib.load(f)
print(os.path.expanduser(cfg.get("diarize", {}).get("models_dir", "~/.local/share/scribe/models")))
PY
)
mkdir -p "$MODELS_DIR"
# curl --fail + download-to-temp-then-move: a failed or interrupted download
# must never leave a partial file that the existence guard then trusts forever.
if [[ ! -f "$MODELS_DIR/sherpa-onnx-pyannote-segmentation-3-0/model.onnx" ]]; then
    rm -rf "$MODELS_DIR/sherpa-onnx-pyannote-segmentation-3-0"
    curl -fL --retry 3 -o "$MODELS_DIR/.seg.tar.bz2" https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2
    tar xjf "$MODELS_DIR/.seg.tar.bz2" -C "$MODELS_DIR"
    rm "$MODELS_DIR/.seg.tar.bz2"
fi
if [[ ! -f "$MODELS_DIR/nemo_en_titanet_small.onnx" ]]; then
    curl -fL --retry 3 -o "$MODELS_DIR/.titanet.tmp" https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/nemo_en_titanet_small.onnx
    mv "$MODELS_DIR/.titanet.tmp" "$MODELS_DIR/nemo_en_titanet_small.onnx"
fi
# sherpa-onnx wheels link libonnxruntime dynamically but don't bundle it; the
# onnxruntime package has it. Link it where sherpa's rpath looks.
SHERPA_LIB=$("$RUNTIME/venv/bin/python" -c "import importlib.util, pathlib; print(pathlib.Path(importlib.util.find_spec('sherpa_onnx').origin).parent / 'lib')")
ORT_DYLIB=("$RUNTIME"/venv/lib/python*/site-packages/onnxruntime/capi/libonnxruntime.*.dylib(N))
if [[ ${#ORT_DYLIB[@]} -eq 0 ]]; then
    echo "ERROR: libonnxruntime dylib not found in the runtime venv — the onnxruntime"
    echo "wheel layout changed; diarization will fail. Check pipeline/pyproject.toml pin."
    exit 1
fi
ln -sf "${ORT_DYLIB[1]}" "$SHERPA_LIB/"

step "capture daemon (ScribeCapture.app)"
"$REPO/scripts/build-app.sh" --install >/dev/null
echo "    /Applications/ScribeCapture.app (launch it once to grant permissions)"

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
