#!/usr/bin/env bash
# Submit a Developer ID signed ARCWYRE Drive .app or .dmg to Apple's notary
# service, require "Accepted", staple the ticket and check Gatekeeper.
#
# Credentials, preferred first:
#   ARCWYRE_NOTARY_KEYCHAIN_PROFILE  a profile made by configure-notary-profile.sh
#   APPLE_ID + APPLE_APP_SPECIFIC_PASSWORD + APPLE_TEAM_ID  (CI runners)
set -euo pipefail

TARGET="${1:-src-tauri/target/release/bundle/macos/ARCWYRE Drive (Developer ID).app}"
RECEIPT_PATH="${2:-arcwyre-drive-notarization-receipt.json}"
PROFILE="${ARCWYRE_NOTARY_KEYCHAIN_PROFILE:-}"

fail() {
  echo "ARCWYRE Drive notarization failed: $*" >&2
  exit 1
}

[[ "$(uname -s)" == "Darwin" ]] || fail "notarization needs macOS (xcrun notarytool)"
[[ -e "$TARGET" ]] || fail "not found: $TARGET"
if [[ -z "$PROFILE" ]]; then
  [[ -n "${APPLE_ID:-}" && -n "${APPLE_APP_SPECIFIC_PASSWORD:-}" && -n "${APPLE_TEAM_ID:-}" ]] \
    || fail "set ARCWYRE_NOTARY_KEYCHAIN_PROFILE, or APPLE_ID, APPLE_APP_SPECIFIC_PASSWORD and APPLE_TEAM_ID"
fi

DETAILS="$(codesign -dv --verbose=4 "$TARGET" 2>&1 || true)"
printf '%s\n' "$DETAILS" | grep -q '^Authority=Developer ID Application' || fail "not signed with a Developer ID Application identity"
codesign --verify --deep --strict --verbose=2 "$TARGET" || fail "codesign verification failed before submission"
if [[ -d "$TARGET" ]]; then
  printf '%s\n' "$DETAILS" | grep -Eq '^CodeDirectory .*\(.*runtime' || fail "hardened runtime flag is missing"
fi

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT
if [[ -d "$TARGET" ]]; then
  SUBMIT="$WORK_DIR/arcwyre-drive-notarization.zip"
  ditto -c -k --keepParent "$TARGET" "$SUBMIT"
else
  SUBMIT="$TARGET"
fi

if [[ -n "$PROFILE" ]]; then
  AUTH=(--keychain-profile "$PROFILE")
else
  AUTH=(--apple-id "$APPLE_ID" --password "$APPLE_APP_SPECIFIC_PASSWORD" --team-id "$APPLE_TEAM_ID")
fi
xcrun notarytool submit "$SUBMIT" "${AUTH[@]}" --wait --output-format json > "$RECEIPT_PATH"

read -r STATUS SUBMISSION_ID < <(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("status","") or "-", d.get("id","") or "-")' "$RECEIPT_PATH")
if [[ "$STATUS" != "Accepted" ]]; then
  if [[ "$SUBMISSION_ID" != "-" ]]; then
    xcrun notarytool log "$SUBMISSION_ID" "${AUTH[@]}" "${RECEIPT_PATH%.json}-log.json" || true
  fi
  fail "Apple returned status '$STATUS' (expected 'Accepted'); see ${RECEIPT_PATH%.json}-log.json"
fi

xcrun stapler staple "$TARGET"
xcrun stapler validate "$TARGET"
if [[ -d "$TARGET" ]]; then
  spctl -a -vv --type execute "$TARGET"
else
  spctl -a -vv --type open --context context:primary-signature "$TARGET"
fi

echo "ARCWYRE Drive notarization: PASS"
echo "status=$STATUS"
echo "submission_id=$SUBMISSION_ID"
echo "receipt=$RECEIPT_PATH"
echo "target=$TARGET"
