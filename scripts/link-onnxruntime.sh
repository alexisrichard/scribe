#!/bin/zsh
# sherpa-onnx wheels link @rpath/libonnxruntime.<ver>.dylib but don't bundle it;
# the pinned onnxruntime wheel ships it under a different install name, so
# preloading it doesn't satisfy dyld — it has to sit in sherpa's lib/ dir.
# Every venv needs this after each (re)install of sherpa-onnx: bootstrap runs it
# on the deployed venv; run it by hand on a dev venv after `uv sync`.
#   scripts/link-onnxruntime.sh pipeline/.venv
set -euo pipefail
VENV=${1:?usage: link-onnxruntime.sh <venv>}
VENV=${VENV:A}  # absolute: a relative symlink target would dangle
SHERPA_LIB=$("$VENV/bin/python" -c "import importlib.util, pathlib; print(pathlib.Path(importlib.util.find_spec('sherpa_onnx').origin).parent / 'lib')")
ORT_DYLIB=("$VENV"/lib/python*/site-packages/onnxruntime/capi/libonnxruntime.*.dylib(N))
if [[ ${#ORT_DYLIB[@]} -eq 0 ]]; then
    echo "ERROR: libonnxruntime dylib not found in $VENV — the onnxruntime"
    echo "wheel layout changed; diarization will fail. Check pipeline/pyproject.toml pin."
    exit 1
fi
ln -sf "${ORT_DYLIB[1]}" "$SHERPA_LIB/"
"$VENV/bin/python" -c "import sherpa_onnx" || { echo "ERROR: sherpa_onnx still fails to import in $VENV"; exit 1; }
