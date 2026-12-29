"""Publisher signatures on checksum manifests, checked only with trusted keys.

Keys are generated for each run (throwaway Ed25519 test keys, example.invalid
addresses); no real publisher key or fingerprint is embedded anywhere.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
import image_library  # noqa: E402
import verify_manifest_signature as vms  # noqa: E402
import verify_os_image  # noqa: E402

ENTRY = {
    "id": "test-linux",
    "name": "Test Linux",
    "checksum_verification_mode": "official_publisher_manifest_or_user_supplied",
    "expected_container_types": ["ISO"],
}


def gpg(home: Path, *args: str, stdin: bytes | None = None) -> bytes:
    env = dict(os.environ, GNUPGHOME=str(home))
    proc = subprocess.run(
        ["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "", *args],
        input=stdin,
        capture_output=True,
        env=env,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr.decode(errors="replace"))
    return proc.stdout


class Signer:
    def __init__(self, root: Path, name: str):
        self.home = root / f"gnupg-{name}"
        self.home.mkdir(mode=0o700)
        gpg(
            self.home,
            "--quick-gen-key",
            f"Test {name} <{name}@example.invalid>",
            "ed25519",
            "sign",
            "never",
        )
        listing = gpg(self.home, "--with-colons", "--list-keys").decode()
        self.fingerprint = next(
            l.split(":")[9] for l in listing.splitlines() if l.startswith("fpr:")
        )
        self.public = root / f"{name}.asc"
        self.public.write_bytes(gpg(self.home, "--armor", "--export", self.fingerprint))

    def detached(self, data: Path, armor: bool = False) -> bytes:
        return gpg(
            self.home,
            *(["--armor"] if armor else []),
            "--detach-sign",
            "--output",
            "-",
            str(data),
        )

    def clearsign(self, data: Path) -> bytes:
        return gpg(self.home, "--clearsign", "--output", "-", str(data))


@unittest.skipUnless(
    shutil.which("gpg") and shutil.which("gpgv"), "GnuPG not installed"
)
class ManifestSignatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.publisher = Signer(cls.tmp, "publisher")
        cls.attacker = Signer(cls.tmp, "attacker")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(dir=self.tmp))
        self.image = self.work / "test-linux-1.0-amd64.iso"
        self.image.write_bytes(os.urandom(256 * 1024))
        self.sha = hashlib.sha256(self.image.read_bytes()).hexdigest()
        self.manifest = self.work / "SHA256SUMS"
        self.manifest.write_text(
            f"{self.sha} *{self.image.name}\n{'0' * 64}  other.iso\n"
        )
        self.trusted = [
            {
                "fingerprint": self.publisher.fingerprint,
                "key_path": str(self.publisher.public),
            }
        ]

    def test_fingerprint_of_public_key(self):
        info = vms.key_fingerprints(self.publisher.public)
        self.assertEqual(info["fingerprint"], self.publisher.fingerprint.upper())
        self.assertIn("publisher@example.invalid", " ".join(info["user_ids"]))

    def test_detached_and_armored_signatures_verify_with_a_trusted_key(self):
        for armor in (False, True):
            with self.subTest(armor=armor):
                sig = self.publisher.detached(self.manifest, armor)
                result = vms.verify(
                    self.manifest.read_bytes(),
                    sig,
                    [self.publisher.public],
                    {self.publisher.fingerprint},
                )
                self.assertTrue(result["verified"], result)
                self.assertEqual(
                    result["signer_fingerprint"], self.publisher.fingerprint.upper()
                )

    def test_tampered_untrusted_and_missing_keys(self):
        sig = self.publisher.detached(self.manifest)
        tampered = self.manifest.read_bytes().replace(self.sha.encode(), b"f" * 64)
        self.assertEqual(
            vms.verify(
                tampered, sig, [self.publisher.public], {self.publisher.fingerprint}
            )["status"],
            "bad-signature",
        )
        evil = self.attacker.detached(self.manifest)
        untrusted = vms.verify(
            self.manifest.read_bytes(),
            evil,
            [self.publisher.public],
            {self.publisher.fingerprint},
        )
        self.assertFalse(untrusted["verified"])
        self.assertEqual(untrusted["status"], "untrusted-signer")
        # Key file present but its fingerprint not in the trusted set: still refused.
        sneaky = vms.verify(
            self.manifest.read_bytes(),
            evil,
            [self.attacker.public],
            {self.publisher.fingerprint},
        )
        self.assertFalse(sneaky["verified"])
        self.assertEqual(
            vms.verify(self.manifest.read_bytes(), sig, [], set())["status"],
            "no-trusted-keys",
        )

    def test_clearsigned_manifest_ignores_text_outside_the_signature(self):
        signed = self.publisher.clearsign(self.manifest).decode()
        smuggled = signed + f"\n{'e' * 64}  {self.image.name}\n"
        receipt = verify_os_image.verify(
            entry=ENTRY,
            image=self.image,
            manifest_text=smuggled,
            trusted_keys=self.trusted,
        )
        self.assertTrue(receipt["verified"], receipt)
        self.assertTrue(receipt["manifest_signature_verified"])
        self.assertEqual(receipt["expected_sha256"], self.sha)
        self.assertEqual(receipt["authenticity_claim"], "publisher-signed-checksum")

    def test_two_clearsigned_blocks_never_verify(self):
        signed = self.publisher.clearsign(self.manifest)
        evil_manifest = self.work / "evil"
        evil_manifest.write_text(f"{'e' * 64}  {self.image.name}\n")
        doubled = signed + b"\n" + self.attacker.clearsign(evil_manifest)
        result = vms.verify(
            doubled, None, [self.publisher.public], {self.publisher.fingerprint}
        )
        self.assertFalse(result["verified"])
        self.assertIsNone(result["signed_text"])

    def test_verify_os_image_end_to_end(self):
        sig = self.publisher.detached(self.manifest)
        ok = verify_os_image.verify(
            entry=ENTRY,
            image=self.image,
            manifest_text=self.manifest.read_text(),
            manifest_signature=sig,
            trusted_keys=self.trusted,
        )
        self.assertEqual(ok["method"], "publisher_signed_manifest_sha256")
        self.assertEqual(
            ok["manifest_signer_fingerprint"], self.publisher.fingerprint.upper()
        )
        with self.assertRaisesRegex(
            verify_os_image.VerificationError, "changed after the publisher signed"
        ):
            verify_os_image.verify(
                entry=ENTRY,
                image=self.image,
                manifest_text=self.manifest.read_text().replace(
                    "other.iso", "else.iso"
                ),
                manifest_signature=sig,
                trusted_keys=self.trusted,
            )
        untrusted = verify_os_image.verify(
            entry=ENTRY,
            image=self.image,
            manifest_text=self.manifest.read_text(),
            manifest_signature=self.attacker.detached(self.manifest),
            trusted_keys=self.trusted,
        )
        self.assertTrue(untrusted["verified"])
        self.assertFalse(untrusted["manifest_signature_verified"])
        self.assertEqual(untrusted["authenticity_claim"], "checksum-match-only")
        plain = verify_os_image.verify(
            entry=ENTRY, image=self.image, manifest_text=self.manifest.read_text()
        )
        self.assertEqual(plain["manifest_signature_status"], "not-signed")

    def test_crlf_manifest_verifies_from_its_original_bytes(self):
        crlf = self.manifest.with_name("SHA256SUMS.crlf")
        crlf.write_bytes(self.manifest.read_bytes().replace(b"\n", b"\r\n"))
        sig = self.publisher.detached(crlf)
        ok = verify_os_image.verify(
            entry=ENTRY,
            image=self.image,
            manifest_text=crlf.read_bytes(),
            manifest_signature=sig,
            trusted_keys=self.trusted,
        )
        self.assertTrue(ok["manifest_signature_verified"])
        self.assertTrue(ok["verified"])

    def test_library_trust_list_verify_remove(self):
        lib = self.work / "library"
        catalog = self.work / "catalog.json"
        catalog.write_text(json.dumps({"entries": [ENTRY]}))
        run = lambda *a: json.loads(
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/hardware/image_library.py"),
                    "--catalog",
                    str(catalog),
                    *a,
                ],
                capture_output=True,
                text=True,
            )
            .stdout.strip()
            .splitlines()[-1]
        )  # noqa: E731
        refused = run(
            "trust-key",
            "--library",
            str(lib),
            "--key",
            str(self.publisher.public),
            "--label",
            "Publisher",
            "--confirm",
            "TRUST yes",
        )
        self.assertFalse(refused["ok"])
        self.assertIn(self.publisher.fingerprint.upper(), refused["detail"])
        secret = self.work / "secret.asc"
        secret.write_bytes(
            gpg(
                self.publisher.home,
                "--armor",
                "--export-secret-keys",
                self.publisher.fingerprint,
            )
        )
        self.assertFalse(
            run(
                "trust-key",
                "--library",
                str(lib),
                "--key",
                str(secret),
                "--label",
                "x",
                "--confirm",
                f"TRUST {self.publisher.fingerprint.upper()}",
            )["ok"]
        )
        trusted = run(
            "trust-key",
            "--library",
            str(lib),
            "--key",
            str(self.publisher.public),
            "--label",
            "Publisher",
            "--confirm",
            f"TRUST {self.publisher.fingerprint.upper()}",
        )
        self.assertTrue(trusted["ok"], trusted)
        keys = run("list-keys", "--library", str(lib))["keys"]
        self.assertEqual(
            [k["fingerprint"] for k in keys], [self.publisher.fingerprint.upper()]
        )
        self.assertEqual(len(image_library.trusted_keys(image_library.Library(lib))), 1)
        self.assertTrue(
            run(
                "remove-key",
                "--library",
                str(lib),
                "--fingerprint",
                self.publisher.fingerprint,
            )["ok"]
        )
        self.assertEqual(run("list-keys", "--library", str(lib))["keys"], [])


if __name__ == "__main__":
    unittest.main()
