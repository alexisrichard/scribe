#!/bin/zsh
# Assemble and sign ScribeCapture.app.
#
# TCC keys on bundle identifier PLUS code signature (D-16): a bare binary
# inherits its launcher's grants and behaves differently per launcher — proven
# during the Phase 2 spike, where the same binary captured silence from an agent
# shell and full audio from Terminal. The bundle is the grant holder, so it must
# exist from the first build and keep a stable identity forever.
#
# Usage: scripts/build-app.sh [--install]   (--install copies to /Applications)
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE_ID="com.alexisrichard.scribe"
APP_NAME="ScribeCapture"
BUILD_DIR="$REPO/swift/.build/release"
APP="$BUILD_DIR/$APP_NAME.app"

step() { print -P "%F{cyan}==>%f $1"; }

step "building executable"
(cd "$REPO/swift" && swift build -c release --product ScribeCapture)

step "assembling $APP_NAME.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BUILD_DIR/ScribeCapture" "$APP/Contents/MacOS/$APP_NAME"
cp "$REPO/swift/Sources/ScribeCapture/Info.plist" "$APP/Contents/Info.plist"
# The icon is the image in every notification banner. Regenerate it with
# scripts/make-icon.swift.
cp "$REPO/swift/Sources/ScribeCapture/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"

step "signing"
# Prefer a stable Apple Development identity; fall back to ad-hoc so the app at
# least runs. Ad-hoc signatures change every build, which drops TCC grants —
# hence the warning.
IDENTITY=$(security find-identity -v -p codesigning 2>/dev/null \
    | awk '/Apple Development/ {print $2; exit}')
if [[ -n "${IDENTITY:-}" ]]; then
    codesign --force --options runtime --timestamp=none \
        --sign "$IDENTITY" \
        --entitlements "$REPO/swift/Sources/ScribeCapture/ScribeCapture.entitlements" \
        "$APP"
    echo "    signed with Apple Development identity $IDENTITY"
else
    codesign --force --sign - \
        --entitlements "$REPO/swift/Sources/ScribeCapture/ScribeCapture.entitlements" \
        "$APP"
    print -P "%F{yellow}    WARNING: ad-hoc signature — TCC grants will reset on every rebuild.%f"
fi
codesign --verify --verbose=1 "$APP" 2>&1 | sed 's/^/    /'

if [[ "${1:-}" == "--install" ]]; then
    step "installing to /Applications"
    rm -rf "/Applications/$APP_NAME.app"
    cp -R "$APP" "/Applications/$APP_NAME.app"
    echo "    /Applications/$APP_NAME.app"
fi

print -P "%F{green}done.%f $APP"
cat <<'EOF'

First run:
  open <path to>/ScribeCapture.app
  Approve: Microphone, and Screen & System Audio Recording (System Settings →
  Privacy & Security). Both fail SILENTLY if denied — the daemon detects
  digital silence and notifies, but grant them up front.

  The menu bar shows a waveform when idle and a red record dot plus a timer
  while recording. Panic (stop and discard): ⌃⌥⌘D.
EOF
