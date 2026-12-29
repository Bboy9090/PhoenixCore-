"""ARCWYRE Drive macOS signing/notarization scripts.

Everywhere: syntax, release-config policy, and refusals without credentials.
On macOS: builds a stand-in .app (a tiny clang binary), verifies it unsigned,
signs it ad-hoc through sign-developer-id.sh's test mode, and checks that
notarize.sh refuses anything that is not Developer ID signed. No Apple
credentials are used and nothing is submitted to Apple.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "apps" / "phoenix-key"
MACOS = APP_DIR / "scripts" / "macos"
CHECK = MACOS / "check-release-config.py"
SCRIPTS = sorted(MACOS.glob("*.sh"))
CONF = json.loads(
    (APP_DIR / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
)


def run(args, env=None, cwd=APP_DIR):
    full_env = {
        k: v for k, v in os.environ.items() if not k.startswith(("ARCWYRE_", "APPLE_"))
    }
    full_env.update(env or {})
    return subprocess.run(
        args, cwd=cwd, env=full_env, capture_output=True, text=True, timeout=300
    )


class StaticTests(unittest.TestCase):
    def test_scripts_parse_and_carry_no_hardcoded_team(self):
        self.assertGreaterEqual(len(SCRIPTS), 5)
        for script in SCRIPTS:
            result = run(["bash", "-n", str(script)])
            self.assertEqual(result.returncode, 0, f"{script.name}: {result.stderr}")
            text = script.read_text(encoding="utf-8")
            self.assertNotIn("86NUJ8M3B8", text)
            self.assertNotIn("bobfwtools", text.lower())

    def test_developer_id_success_needs_a_developer_id_authority(self):
        # Apple Development / Distribution identities also carry a team, so the
        # TeamIdentifier check alone cannot back a "developer-id" result.
        text = (MACOS / "sign-developer-id.sh").read_text(encoding="utf-8")
        check = text.index("grep -q '^Authority=Developer ID Application'")
        self.assertLess(check, text.index('echo "signing=developer-id"'))
        self.assertIn("fail ", text[check : check + 200])

    def test_repository_release_config_passes(self):
        result = run([sys.executable, str(CHECK)])
        self.assertEqual(result.returncode, 0, result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["entitlement_keys"], [])
        self.assertEqual(report["identifier"], CONF["tauri"]["bundle"]["identifier"])

    def test_policy_rejects_weakened_configs(self):
        base = json.loads(
            (APP_DIR / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
        )
        cases = {
            "allow-jit": ({"com.apple.security.cs.allow-jit": True}, {}),
            "library validation": (
                {"com.apple.security.cs.disable-library-validation": True},
                {},
            ),
            "sandboxed": ({"com.apple.security.app-sandbox": True}, {}),
            "no runtime": ({}, {"hardenedRuntime": False}),
            "committed identity": (
                {},
                {"signingIdentity": "Developer ID Application: Someone (ABCDE12345)"},
            ),
            "no entitlements": (None, {}),
        }
        for label, (entitlements, macos_overrides) in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                conf = json.loads(json.dumps(base))
                macos = conf["tauri"]["bundle"].setdefault("macOS", {})
                macos.update(macos_overrides)
                if entitlements is None:
                    macos.pop("entitlements", None)
                else:
                    (Path(tmp) / "ent.plist").write_bytes(plistlib.dumps(entitlements))
                    macos["entitlements"] = "ent.plist"
                (Path(tmp) / "tauri.conf.json").write_text(json.dumps(conf))
                result = run(
                    [
                        sys.executable,
                        str(CHECK),
                        "--config",
                        str(Path(tmp) / "tauri.conf.json"),
                    ]
                )
                self.assertEqual(
                    result.returncode, 1, f"{label} should fail: {result.stdout}"
                )
                self.assertTrue(json.loads(result.stdout)["problems"])

    def test_refusals_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Fake.app"
            app.mkdir()
            sign = run(
                [
                    "bash",
                    str(MACOS / "sign-developer-id.sh"),
                    str(app),
                    str(Path(tmp) / "Out.app"),
                ]
            )
            self.assertNotEqual(sign.returncode, 0)
            self.assertFalse((Path(tmp) / "Out.app").exists())
            notarize = run(
                [
                    "bash",
                    str(MACOS / "notarize.sh"),
                    str(app),
                    str(Path(tmp) / "r.json"),
                ]
            )
            self.assertNotEqual(notarize.returncode, 0)
            self.assertFalse((Path(tmp) / "r.json").exists())
            if sys.platform == "darwin":
                self.assertIn("ARCWYRE_DEVELOPER_IDENTITY is not set", sign.stderr)
                self.assertIn("ARCWYRE_NOTARY_KEYCHAIN_PROFILE", notarize.stderr)
            else:
                self.assertIn("needs macOS", sign.stderr)
                self.assertIn("needs macOS", notarize.stderr)


@unittest.skipUnless(
    sys.platform == "darwin" and shutil.which("clang"), "needs macOS with clang"
)
class AdhocSigningOnMacTest(unittest.TestCase):
    def make_app(self, tmp: Path) -> Path:
        app = tmp / "ARCWYRE Drive.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        (app / "Contents" / "Frameworks").mkdir()
        source = tmp / "main.c"
        source.write_text("int main(void){return 0;}\n")
        subprocess.run(
            [
                "clang",
                "-arch",
                "arm64",
                "-arch",
                "x86_64",
                "-o",
                str(app / "Contents/MacOS/arcwyre-drive"),
                str(source),
            ],
            check=True,
        )
        subprocess.run(
            [
                "clang",
                "-arch",
                "arm64",
                "-arch",
                "x86_64",
                "-dynamiclib",
                "-o",
                str(app / "Contents/Frameworks/libhelper.dylib"),
                str(source),
            ],
            check=True,
        )
        (app / "Contents" / "Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": CONF["tauri"]["bundle"]["identifier"],
                    "CFBundleShortVersionString": CONF["package"]["version"],
                    "CFBundleVersion": CONF["package"]["version"],
                    "CFBundleExecutable": "arcwyre-drive",
                    "CFBundlePackageType": "APPL",
                }
            )
        )
        return app

    def test_verify_sign_adhoc_and_notarize_refusal(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            app = self.make_app(tmp)

            unsigned = run(
                ["bash", str(MACOS / "release-preflight.sh"), str(app)],
                env={"ARCWYRE_REQUIRE_UNIVERSAL": "1"},
            )
            self.assertEqual(unsigned.returncode, 0, unsigned.stderr + unsigned.stdout)
            self.assertIn("architectures=", unsigned.stdout)
            self.assertRegex(unsigned.stdout, r"signing=(unsigned|adhoc)")

            out = tmp / "ARCWYRE Drive (Developer ID).app"
            signed = run(
                ["bash", str(MACOS / "sign-developer-id.sh"), str(app), str(out)],
                env={"ARCWYRE_SIGNING_TEST_ADHOC": "1"},
            )
            self.assertEqual(signed.returncode, 0, signed.stderr + signed.stdout)
            self.assertIn("signing=adhoc", signed.stdout)
            self.assertIn("hardened_runtime=true", signed.stdout)
            nested = run(
                [
                    "codesign",
                    "-dv",
                    "--verbose=4",
                    str(out / "Contents/Frameworks/libhelper.dylib"),
                ]
            )
            self.assertIn("Signature=adhoc", nested.stderr)

            again = run(
                ["bash", str(MACOS / "sign-developer-id.sh"), str(app), str(out)],
                env={"ARCWYRE_SIGNING_TEST_ADHOC": "1"},
            )
            self.assertNotEqual(again.returncode, 0)
            self.assertIn("already exists", again.stderr)

            refused = run(
                ["bash", str(MACOS / "notarize.sh"), str(out), str(tmp / "r.json")],
                env={"ARCWYRE_NOTARY_KEYCHAIN_PROFILE": "unused-test-profile"},
            )
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn(
                "not signed with a Developer ID Application identity", refused.stderr
            )
            self.assertFalse((tmp / "r.json").exists())


if __name__ == "__main__":
    unittest.main()
