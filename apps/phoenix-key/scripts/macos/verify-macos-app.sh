#!/usr/bin/env bash
# Verify a built ARCWYRE Drive .app bundle: identity, version, executable,
# architectures, payload and signature state. Read-only. Run from apps/phoenix-key.
set -euo pipefail

APP_PATH="${1:-src-tauri/target/release/bundle/macos/ARCWYRE Drive.app}"
CONF="${ARCWYRE_TAURI_CONF:-src-tauri/tauri.conf.json}"
REQUIRE_UNIVERSAL="${ARCWYRE_REQUIRE_UNIVERSAL:-0}"

fail() {
  echo "ARCWYRE Drive macOS app verification failed: $*" >&2
  exit 1
}

[[ -d "$APP_PATH" ]] || fail "app bundle not found: $APP_PATH"
PLIST="$APP_PATH/Contents/Info.plist"
[[ -f "$PLIST" ]] || fail "Info.plist missing"
[[ -f "$CONF" ]] || fail "tauri config not found: $CONF"

EXPECTED_ID="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["tauri"]["bundle"]["identifier"])' "$CONF")"
EXPECTED_VERSION="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["package"]["version"])' "$CONF")"

plist_value() { /usr/libexec/PlistBuddy -c "Print :$1" "$PLIST" 2>/dev/null || true; }
BUNDLE_ID="$(plist_value CFBundleIdentifier)"
VERSION="$(plist_value CFBundleShortVersionString)"
EXECUTABLE="$(plist_value CFBundleExecutable)"

[[ "$BUNDLE_ID" == "$EXPECTED_ID" ]] || fail "bundle id is '$BUNDLE_ID', expected '$EXPECTED_ID'"
[[ "$VERSION" == "$EXPECTED_VERSION" ]] || fail "version is '$VERSION', expected '$EXPECTED_VERSION'"
[[ -n "$EXECUTABLE" ]] || fail "CFBundleExecutable is empty"
BIN="$APP_PATH/Contents/MacOS/$EXECUTABLE"
[[ -f "$BIN" ]] || fail "main executable missing: $EXECUTABLE"
file -b "$BIN" | grep -q "Mach-O" || fail "main executable is not a Mach-O binary"

ARCHS="$(lipo -archs "$BIN" 2>/dev/null || true)"
[[ -n "$ARCHS" ]] || fail "cannot read executable architectures"
if [[ "$REQUIRE_UNIVERSAL" == "1" ]]; then
  [[ " $ARCHS " == *" x86_64 "* && " $ARCHS " == *" arm64 "* ]] || fail "universal build required, found: $ARCHS"
fi

# The helpers are embedded in the binary and staged at run time. A loose script
# or interpreter in the bundle means the build drifted.
if find "$APP_PATH" -type f \( -iname '*.py' -o -iname '*.pyc' -o -name 'node' \) -print -quit | grep -q .; then
  fail "unexpected script or interpreter payload inside the bundle"
fi

SIGNATURE_DETAILS="$(codesign -dv --verbose=4 "$APP_PATH" 2>&1 || true)"
SIGNING="unsigned"
if printf '%s\n' "$SIGNATURE_DETAILS" | grep -q '^Authority=Developer ID Application'; then
  SIGNING="developer-id"
elif printf '%s\n' "$SIGNATURE_DETAILS" | grep -q '^Authority='; then
  SIGNING="other-identity"
elif printf '%s\n' "$SIGNATURE_DETAILS" | grep -q '^Signature=adhoc'; then
  # The Apple silicon linker ad-hoc signs every binary it links; that alone
  # is not a bundle signature.
  if printf '%s\n' "$SIGNATURE_DETAILS" | grep -Eq '^CodeDirectory .*\(.*linker-signed'; then
    SIGNING="unsigned"
  else
    SIGNING="adhoc"
  fi
fi
if [[ "$SIGNING" != "unsigned" ]]; then
  codesign --verify --deep --strict "$APP_PATH" >/dev/null 2>&1 || fail "codesign verification failed ($SIGNING)"
fi
RUNTIME="false"
if printf '%s\n' "$SIGNATURE_DETAILS" | grep -Eq '^CodeDirectory .*flags=0x[0-9a-f]*\(.*runtime'; then
  RUNTIME="true"
fi

echo "ARCWYRE Drive macOS app verification: PASS"
echo "bundle_id=$BUNDLE_ID"
echo "version=$VERSION"
echo "executable=$EXECUTABLE"
echo "architectures=$ARCHS"
echo "signing=$SIGNING"
echo "hardened_runtime=$RUNTIME"
