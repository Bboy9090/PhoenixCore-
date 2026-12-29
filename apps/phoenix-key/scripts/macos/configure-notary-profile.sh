#!/usr/bin/env bash
# Store notarization credentials in the macOS keychain as a notarytool profile,
# so notarize.sh never needs a password in the environment.
#
# App Store Connect API key (preferred):
#   ARCWYRE_NOTARY_KEY_PATH (.p8), ARCWYRE_NOTARY_KEY_ID, ARCWYRE_NOTARY_ISSUER_ID
# Apple ID:
#   ARCWYRE_APPLE_ID, ARCWYRE_APPLE_TEAM_ID; notarytool prompts for the
#   app-specific password unless ARCWYRE_APP_SPECIFIC_PASSWORD is set.
set -euo pipefail

PROFILE="${1:-ARCWYRE-Drive}"
fail() { echo "ARCWYRE Drive notary profile setup failed: $*" >&2; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || fail "needs macOS (xcrun notarytool)"

if [[ -n "${ARCWYRE_NOTARY_KEY_PATH:-}${ARCWYRE_NOTARY_KEY_ID:-}${ARCWYRE_NOTARY_ISSUER_ID:-}" ]]; then
  [[ -f "${ARCWYRE_NOTARY_KEY_PATH:-}" ]] || fail "ARCWYRE_NOTARY_KEY_PATH must point to an App Store Connect .p8 key"
  [[ -n "${ARCWYRE_NOTARY_KEY_ID:-}" ]] || fail "ARCWYRE_NOTARY_KEY_ID is not set"
  [[ -n "${ARCWYRE_NOTARY_ISSUER_ID:-}" ]] || fail "ARCWYRE_NOTARY_ISSUER_ID is not set"
  xcrun notarytool store-credentials "$PROFILE" \
    --key "$ARCWYRE_NOTARY_KEY_PATH" --key-id "$ARCWYRE_NOTARY_KEY_ID" --issuer "$ARCWYRE_NOTARY_ISSUER_ID"
  AUTH_MODE="app-store-connect-api-key"
else
  [[ -n "${ARCWYRE_APPLE_ID:-}" ]] || fail "set ARCWYRE_APPLE_ID and ARCWYRE_APPLE_TEAM_ID, or the API-key variables"
  [[ -n "${ARCWYRE_APPLE_TEAM_ID:-}" ]] || fail "ARCWYRE_APPLE_TEAM_ID is not set"
  ARGS=(--apple-id "$ARCWYRE_APPLE_ID" --team-id "$ARCWYRE_APPLE_TEAM_ID")
  if [[ -n "${ARCWYRE_APP_SPECIFIC_PASSWORD:-}" ]]; then
    ARGS+=(--password "$ARCWYRE_APP_SPECIFIC_PASSWORD")
  fi
  xcrun notarytool store-credentials "$PROFILE" "${ARGS[@]}"
  AUTH_MODE="apple-id"
fi

xcrun notarytool history --keychain-profile "$PROFILE" >/dev/null
echo "ARCWYRE Drive notarization profile: PASS"
echo "profile=$PROFILE"
echo "auth_mode=$AUTH_MODE"
echo "next: ARCWYRE_NOTARY_KEYCHAIN_PROFILE=$PROFILE bash scripts/macos/notarize.sh <signed app or dmg>"
