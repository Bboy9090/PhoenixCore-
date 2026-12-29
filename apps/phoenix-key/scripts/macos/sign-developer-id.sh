#!/usr/bin/env bash
# Sign an ARCWYRE Drive .app with a Developer ID Application identity from the
# local keychain: nested code first, then the bundle, hardened runtime and the
# Developer ID entitlements. Copies the app; never signs the source in place.
#
#   ARCWYRE_DEVELOPER_IDENTITY  required, e.g. "Developer ID Application: Name (TEAMID)"
#   ARCWYRE_EXPECTED_TEAM_ID    recommended; the signed TeamIdentifier must match
#   ARCWYRE_SIGNING_TEST_ADHOC=1  test mode: ad-hoc signature ("-"), no keychain,
#                                 no timestamp. The result is NOT Developer ID signed.
set -euo pipefail

SOURCE_APP="${1:-src-tauri/target/release/bundle/macos/ARCWYRE Drive.app}"
OUTPUT_APP="${2:-src-tauri/target/release/bundle/macos/ARCWYRE Drive (Developer ID).app}"
IDENTITY="${ARCWYRE_DEVELOPER_IDENTITY:-}"
EXPECTED_TEAM_ID="${ARCWYRE_EXPECTED_TEAM_ID:-}"
ENTITLEMENTS="${ARCWYRE_ENTITLEMENTS_PATH:-src-tauri/entitlements.developer-id.plist}"
ADHOC="${ARCWYRE_SIGNING_TEST_ADHOC:-0}"

fail() {
  echo "ARCWYRE Drive Developer ID signing failed: $*" >&2
  exit 1
}

[[ "$(uname -s)" == "Darwin" ]] || fail "signing needs macOS (codesign)"
[[ -d "$SOURCE_APP" ]] || fail "source app not found: $SOURCE_APP"
[[ "$OUTPUT_APP" == *.app ]] || fail "output must be a .app path"
[[ "$(cd "$(dirname "$SOURCE_APP")" && pwd)/$(basename "$SOURCE_APP")" != "$(mkdir -p "$(dirname "$OUTPUT_APP")" && cd "$(dirname "$OUTPUT_APP")" && pwd)/$(basename "$OUTPUT_APP")" ]] || fail "output must differ from the source app"
[[ ! -e "$OUTPUT_APP" ]] || fail "output already exists: $OUTPUT_APP (move it away first)"
[[ -f "$ENTITLEMENTS" ]] || fail "entitlements not found: $ENTITLEMENTS"
plutil -lint "$ENTITLEMENTS" >/dev/null || fail "entitlements do not parse"

if [[ "$ADHOC" == "1" ]]; then
  IDENTITY="-"
  TIMESTAMP="--timestamp=none"
else
  [[ -n "$IDENTITY" ]] || fail "ARCWYRE_DEVELOPER_IDENTITY is not set"
  [[ "$IDENTITY" != "-" ]] || fail "ad-hoc identity needs ARCWYRE_SIGNING_TEST_ADHOC=1"
  security find-identity -v -p codesigning | grep -F -- "$IDENTITY" >/dev/null || fail "signing identity is not in the keychain"
  [[ -n "$EXPECTED_TEAM_ID" ]] || echo "warning: ARCWYRE_EXPECTED_TEAM_ID is not set; the team will not be checked" >&2
  TIMESTAMP="--timestamp"
fi

ditto "$SOURCE_APP" "$OUTPUT_APP"

# Inside-out: nested Mach-O code, then nested bundles, then the app itself.
find "$OUTPUT_APP/Contents" -type f ! -path "$OUTPUT_APP/Contents/MacOS/*" | while IFS= read -r item; do
  if file -b "$item" | grep -q "Mach-O"; then
    codesign --force --options runtime "$TIMESTAMP" --sign "$IDENTITY" "$item"
  fi
done
if [[ -d "$OUTPUT_APP/Contents/Frameworks" ]]; then
  find "$OUTPUT_APP/Contents/Frameworks" -maxdepth 1 \( -name "*.framework" -o -name "*.app" \) | while IFS= read -r nested; do
    codesign --force --options runtime "$TIMESTAMP" --sign "$IDENTITY" "$nested"
  done
fi
codesign --force --options runtime "$TIMESTAMP" --entitlements "$ENTITLEMENTS" --sign "$IDENTITY" "$OUTPUT_APP"

codesign --verify --deep --strict --verbose=2 "$OUTPUT_APP"
bash "$(dirname "$0")/verify-macos-app.sh" "$OUTPUT_APP"

DETAILS="$(codesign -dv --verbose=4 "$OUTPUT_APP" 2>&1)"
printf '%s\n' "$DETAILS" | grep -Eq '^CodeDirectory .*\(.*runtime' || fail "hardened runtime flag is missing"
if [[ "$ADHOC" == "1" ]]; then
  echo "Ad-hoc test signing: PASS (not Developer ID; cannot be notarized or distributed)"
  echo "signing=adhoc"
else
  # Apple Development and Apple Distribution identities also carry a team, but
  # only a Developer ID Application identity can be notarized and distributed.
  printf '%s\n' "$DETAILS" | grep -q '^Authority=Developer ID Application' \
    || fail "the identity is not a Developer ID Application identity; it cannot be notarized or distributed"
  TEAM_ID="$(printf '%s\n' "$DETAILS" | awk -F= '/^TeamIdentifier=/ {print $2; exit}')"
  [[ -n "$TEAM_ID" && "$TEAM_ID" != "not set" ]] || fail "signed app has no TeamIdentifier"
  if [[ -n "$EXPECTED_TEAM_ID" && "$TEAM_ID" != "$EXPECTED_TEAM_ID" ]]; then
    fail "TeamIdentifier $TEAM_ID does not match ARCWYRE_EXPECTED_TEAM_ID"
  fi
  echo "Developer ID signing: PASS"
  echo "signing=developer-id"
  echo "team_id=$TEAM_ID"
fi
echo "output=$OUTPUT_APP"
