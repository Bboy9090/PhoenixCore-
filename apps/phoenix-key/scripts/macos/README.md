# macOS Developer ID release scripts

Run these from `apps/phoenix-key` on a Mac. None of them stores credentials in the repository. Each reads the keychain or an environment variable at the moment it runs.

| Step | Command | Needs |
|---|---|---|
| Static config check (any OS) | `python3 scripts/macos/check-release-config.py` | nothing |
| Build | `npx tauri build --bundles app` | Xcode command-line tools |
| Preflight the built app | `bash scripts/macos/release-preflight.sh "src-tauri/target/release/bundle/macos/ARCWYRE Drive.app"` | nothing |
| Sign (copy) | `ARCWYRE_DEVELOPER_IDENTITY="Developer ID Application: … (TEAMID)" ARCWYRE_EXPECTED_TEAM_ID=TEAMID bash scripts/macos/sign-developer-id.sh` | Developer ID Application certificate in the login keychain |
| One-time notary profile | `ARCWYRE_NOTARY_KEY_PATH=… ARCWYRE_NOTARY_KEY_ID=… ARCWYRE_NOTARY_ISSUER_ID=… bash scripts/macos/configure-notary-profile.sh` | App Store Connect API key, or an Apple ID and app-specific password |
| Notarize, staple, Gatekeeper check | `ARCWYRE_NOTARY_KEYCHAIN_PROFILE=ARCWYRE-Drive bash scripts/macos/notarize.sh` | the profile above |

Notes:
- `sign-developer-id.sh` signs a copy. It refuses to overwrite an existing output and requires a Developer ID Application authority on the result and checks the TeamIdentifier when `ARCWYRE_EXPECTED_TEAM_ID` is set.
- `ARCWYRE_SIGNING_TEST_ADHOC=1` signs ad-hoc for tests. The result is **not** Developer ID signed, and `notarize.sh` refuses it.
- `notarize.sh` accepts a `.app` or a `.dmg`. It fails unless Apple returns `Accepted`. On a rejection it saves Apple's log next to the receipt.
- The CI release (`.github/workflows/macos-signed-release.yml`) signs during `tauri build` with the same entitlements. It then runs `verify-macos-app.sh` and requires `signing=developer-id` and `hardened_runtime=true` before notarizing.

Entitlements are deliberately empty (hardened runtime with no exceptions). `check-release-config.py` fails the build if risky exceptions appear: JIT, unsigned executable memory, disabled library validation, DYLD variables, `get-task-allow`, or the App Sandbox (the elevated disk helpers cannot run inside it).
