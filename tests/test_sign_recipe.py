"""Recipe signing tool: RFC 8032 Ed25519 vectors and the CLI round trip.

The Rust verifier checks a fixture signed by this tool
(apps/phoenix-key/src-tauri/recipes/test-fixtures/python-signed.json), which
proves both sides build the same canonical JSON.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "recipes" / "sign_recipe.py"
sys.path.insert(0, str(SCRIPT.parent))
import sign_recipe as signer  # noqa: E402


class SignRecipeTests(unittest.TestCase):
    def test_rfc8032_vectors(self):
        vectors = [
            (
                "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
                "",
                "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
                "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
            ),
            (
                "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
                "72",
                "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
                "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
            ),
        ]
        for seed, message, public, signature in vectors:
            self.assertEqual(signer.public_key(bytes.fromhex(seed)).hex(), public)
            self.assertEqual(
                signer.sign(bytes.fromhex(seed), bytes.fromhex(message)).hex(),
                signature,
            )

    def test_fixture_is_current(self):
        fixture = json.loads(
            (
                ROOT
                / "apps/phoenix-key/src-tauri/recipes/test-fixtures/python-signed.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(signer.sign_recipe(fixture, bytes(range(32))), fixture)

    def test_cli_keygen_pubkey_sign(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            run = lambda *a: subprocess.run(
                [sys.executable, str(SCRIPT), *a], capture_output=True, text=True
            )  # noqa: E731
            made = run("keygen", "--out", str(tmp / "author.key"))
            self.assertEqual(made.returncode, 0, made.stderr)
            again = run("keygen", "--out", str(tmp / "author.key"))
            self.assertNotEqual(
                again.returncode, 0, "keygen must never overwrite a key"
            )
            pub = json.loads(run("pubkey", "--key", str(tmp / "author.key")).stdout)
            recipe = (
                ROOT / "apps/phoenix-key/src-tauri/recipes/check-this-computer.json"
            )
            signed_path = tmp / "signed.json"
            self.assertEqual(
                run(
                    "sign",
                    "--key",
                    str(tmp / "author.key"),
                    str(recipe),
                    "--out",
                    str(signed_path),
                ).returncode,
                0,
            )
            signed = json.loads(signed_path.read_text(encoding="utf-8"))
            self.assertEqual(signed["signature"]["key_id"], pub["key_id"])
            self.assertEqual(len(signed["signature"]["ed25519"]), 128)


if __name__ == "__main__":
    unittest.main()
