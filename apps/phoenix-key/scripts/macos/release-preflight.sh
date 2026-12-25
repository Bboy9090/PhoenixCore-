#!/usr/bin/env bash
# Pre-signing preflight for a built ARCWYRE Drive .app: static release config
# (hardened runtime, entitlements, no extra payload) plus the bundle checks.
set -euo pipefail
APP_PATH="${1:-src-tauri/target/release/bundle/macos/ARCWYRE Drive.app}"
HERE="$(dirname "$0")"
python3 "$HERE/check-release-config.py" >/dev/null || { python3 "$HERE/check-release-config.py" >&2; echo "ARCWYRE Drive macOS release preflight failed: release config" >&2; exit 1; }
bash "$HERE/verify-macos-app.sh" "$APP_PATH"
echo "ARCWYRE Drive macOS release preflight: PASS"
echo "source_revision=${GITHUB_SHA:-$(git rev-parse HEAD 2>/dev/null || echo unavailable)}"
