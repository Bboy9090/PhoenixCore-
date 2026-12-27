"""Tests for scripts/hardware/verify_os_image.py (read-only OS image verification).

The ChromeOS fixture is a subset of Google's real recovery2.json and
cloudready_recovery2.json feeds captured on 2026-12-22.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))

import verify_os_image as v  # noqa: E402

CATALOG = ROOT / "catalog" / "os_image_catalog.json"
FEED = json.loads(
    (ROOT / "tests" / "fixtures" / "chromeos_recovery_feed_sample.json").read_text()
)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in self.tmp.iterdir()] and None)

    def image(self, name, data=None):
        path = self.tmp / name
        path.write_bytes(data if data is not None else os.urandom(4096))
        return path


class CatalogModesTests(unittest.TestCase):
    def test_every_catalog_mode_is_implemented(self):
        catalog = json.loads(CATALOG.read_text())
        modes = {e["checksum_verification_mode"] for e in catalog["entries"]}
        self.assertTrue(
            modes
            <= {
                "official_publisher_manifest_or_user_supplied",
                "chromeos_recovery_manifest",
                "apple_signed_installer_bundle",
            },
            modes,
        )


class PublisherTests(Base):
    def setUp(self):
        super().setUp()
        self.entry = v.load_entry(CATALOG, "ubuntu-desktop-lts")
        self.iso = self.image("ubuntu-24.04.1-desktop-amd64.iso")
        self.sha = hashlib.sha256(self.iso.read_bytes()).hexdigest()

    def test_operator_hash_match_and_mismatch(self):
        ok = v.verify(entry=self.entry, image=self.iso, sha256=self.sha.upper())
        self.assertTrue(ok["verified"])
        self.assertEqual(ok["authenticity_claim"], "checksum-match-only")
        self.assertEqual(ok["bootability_claim"], "none")
        bad = v.verify(entry=self.entry, image=self.iso, sha256="1" * 63 + "2")
        self.assertFalse(bad["verified"])
        self.assertEqual(bad["authenticity_claim"], "not-verified")

    def test_gnu_and_bsd_manifests(self):
        gnu = f"{'0'*64}  other.iso\n{self.sha} *ubuntu-24.04.1-desktop-amd64.iso\n"
        r = v.verify(entry=self.entry, image=self.iso, manifest_text=gnu)
        self.assertTrue(r["verified"])
        self.assertIs(r["manifest_signature_verified"], False)
        bsd = f"SHA256 (ubuntu-24.04.1-desktop-amd64.iso) = {self.sha}\n"
        self.assertTrue(
            v.verify(entry=self.entry, image=self.iso, manifest_text=bsd)["verified"]
        )

    def test_manifest_without_or_with_conflicting_entry_is_refused(self):
        with self.assertRaisesRegex(v.VerificationError, "no SHA-256 entry"):
            v.verify(
                entry=self.entry,
                image=self.iso,
                manifest_text=f"{self.sha}  something-else.iso\n",
            )
        conflict = f"{self.sha}  ubuntu-24.04.1-desktop-amd64.iso\n{'a'*64}  ubuntu-24.04.1-desktop-amd64.iso\n"
        with self.assertRaisesRegex(v.VerificationError, "conflicting"):
            v.verify(entry=self.entry, image=self.iso, manifest_text=conflict)

    def test_needs_exactly_one_reference(self):
        with self.assertRaises(v.VerificationError):
            v.verify(entry=self.entry, image=self.iso)
        with self.assertRaises(v.VerificationError):
            v.verify(
                entry=self.entry, image=self.iso, sha256=self.sha, manifest_text="x"
            )
        with self.assertRaises(v.VerificationError):
            v.verify(entry=self.entry, image=self.iso, sha256="not-hex")

    def test_wrong_container_is_flagged(self):
        img = self.image("ubuntu.dmg")
        r = v.verify(
            entry=self.entry,
            image=img,
            sha256=hashlib.sha256(img.read_bytes()).hexdigest(),
        )
        self.assertIn(
            "not one of the entry's expected containers", r["container_warning"]
        )

    def test_pinned_catalog_hash_overrides_manifest(self):
        entry = dict(self.entry, published_sha256="b" * 64)
        r = v.verify(
            entry=entry, image=self.iso, manifest_text=f"{self.sha}  {self.iso.name}\n"
        )
        self.assertFalse(r["verified"])

    def test_receipt_digest_is_self_consistent(self):
        r = v.verify(entry=self.entry, image=self.iso, sha256=self.sha)
        body = dict(r)
        digest = body.pop("receipt_sha256")
        self.assertEqual(hashlib.sha256(v.canonical_json(body)).hexdigest(), digest)


class ChromeOSTests(Base):
    def loader(self, url):
        self.urls.append(url)
        return FEED

    def setUp(self):
        super().setUp()
        self.urls = []

    def fake_zip_matching(self, chosen):
        # Content can't reproduce Google's SHA-1, so patch the feed entry to the fake file.
        img = self.image(chosen["file"] + ".zip", os.urandom(2048))
        feed = [dict(e) for e in FEED]
        for e in feed:
            if e["url"] == chosen["url"]:
                e["sha1"] = hashlib.sha1(img.read_bytes()).hexdigest()
                e["zipfilesize"] = img.stat().st_size
        return img, feed

    def test_exact_board_newest_stable_selected(self):
        for board in ("hatch", "dedede", "corsola", "nissa"):
            chosen = v.select_chromeos_entry("chromeos-recovery", board, FEED)
            self.assertEqual(v.board_of(chosen["file"]), board)
            self.assertEqual(chosen["channel"].lower(), "stable")
            for e in FEED:
                if v.board_of(e["file"]) == board and e["channel"].lower() == "stable":
                    self.assertLessEqual(
                        v.version_key(e["version"]), v.version_key(chosen["version"])
                    )

    def test_loose_or_invalid_boards_refused(self):
        for board in ("go", "hat", "atch", "", "HATCH; rm", None):
            with self.subTest(board=board), self.assertRaises(v.VerificationError):
                v.select_chromeos_entry("chromeos-recovery", board, FEED)

    def test_flex_uses_reven_stable_and_flex_feed(self):
        chosen = v.select_chromeos_entry("chromeos-flex", None, FEED)
        self.assertEqual(v.board_of(chosen["file"]), "reven")
        self.assertIn("stable-channel", chosen["file"])
        entry = v.load_entry(CATALOG, "chromeos-flex")
        img, feed = self.fake_zip_matching(chosen)
        r = v.verify(
            entry=entry,
            image=img,
            feed_loader=lambda url: (self.urls.append(url), feed)[1],
        )
        self.assertTrue(r["verified"], r)
        self.assertEqual(self.urls, [v.CHROMEOS_FEEDS["chromeos-flex"]])
        self.assertEqual(r["method"], "chromeos_feed_zip_sha1_and_size")

    def test_zip_mismatch_and_truncation_fail(self):
        entry = v.load_entry(CATALOG, "chromeos-recovery")
        chosen = v.select_chromeos_entry("chromeos-recovery", "hatch", FEED)
        img, feed = self.fake_zip_matching(chosen)
        self.assertTrue(
            v.verify(entry=entry, image=img, board="hatch", feed_loader=lambda u: feed)[
                "verified"
            ]
        )
        img.write_bytes(img.read_bytes()[:-1])
        self.assertFalse(
            v.verify(entry=entry, image=img, board="hatch", feed_loader=lambda u: feed)[
                "verified"
            ]
        )
        real = v.verify(
            entry=entry,
            image=self.image("x.zip"),
            board="hatch",
            feed_loader=self.loader,
        )
        self.assertFalse(real["verified"])

    def test_extracted_bin_is_size_only_and_says_so(self):
        entry = v.load_entry(CATALOG, "chromeos-recovery")
        chosen = v.select_chromeos_entry("chromeos-recovery", "hatch", FEED)
        feed = [
            dict(e, filesize=4096) if e["url"] == chosen["url"] else e for e in FEED
        ]
        r = v.verify(
            entry=entry,
            image=self.image("chromeos.bin", b"\0" * 4096),
            board="hatch",
            feed_loader=lambda u: feed,
        )
        # Same length but no content digest: never verified, never an authenticity claim.
        self.assertFalse(r["verified"])
        self.assertTrue(r["size_matches_feed"])
        self.assertEqual(r["authenticity_claim"], "not-verified")
        self.assertEqual(r["method"], "chromeos_feed_extracted_size_only")
        self.assertIn("Not verified", r["trust_note"])
        corrupted = v.verify(
            entry=entry,
            image=self.image("chromeos2.bin", b"\1" * 4096),
            board="hatch",
            feed_loader=lambda u: feed,
        )
        self.assertFalse(corrupted["verified"])

    def test_ambiguous_unverifiable_and_foreign_host_refused(self):
        a = {
            "file": "chromeos_1.0.0_foo_recovery_stable-channel_k.bin",
            "channel": "STABLE",
            "version": "1.0.0",
            "url": "https://dl.google.com/a.zip",
            "sha1": "a" * 40,
            "zipfilesize": 10,
            "filesize": 20,
        }
        b = dict(a, url="https://dl.google.com/b.zip", sha1="b" * 40)
        for feed, msg in (
            ([a, b], "ambiguous"),
            ([dict(a, sha1="")], "SHA-1"),
            ([dict(a, url="https://evil.example/a.zip")], "host"),
        ):
            with self.subTest(msg), self.assertRaisesRegex(v.VerificationError, msg):
                v.select_chromeos_entry("chromeos-recovery", "foo", feed)


class AppleTests(Base):
    APPLE = "Authority=Software Signing\nAuthority=Apple Code Signing Certification Authority\nAuthority=Apple Root CA\n"

    def runner(self, table):
        calls = []

        def run(cmd):
            calls.append(cmd[0] + " " + cmd[1])
            return table[cmd[0] + " " + cmd[1]]

        run.calls = calls
        return run

    def setUp(self):
        super().setUp()
        self.entry = v.load_entry(CATALOG, "macos-installer")

    def test_requires_macos(self):
        with self.assertRaisesRegex(v.VerificationError, "requires macOS"):
            v.verify(
                entry=self.entry,
                image=self.image("InstallAssistant.pkg"),
                platform="linux",
            )

    def test_pkg_signed_apple_software(self):
        pkg = self.image("InstallAssistant.pkg")
        ok = self.runner(
            {"pkgutil --check-signature": (0, "Status: signed Apple Software\n")}
        )
        r = v.verify(entry=self.entry, image=pkg, tool_runner=ok, platform="darwin")
        self.assertTrue(r["verified"])
        dev = self.runner(
            {
                "pkgutil --check-signature": (
                    0,
                    "Status: signed by a developer certificate issued by Apple\n",
                )
            }
        )
        self.assertFalse(
            v.verify(entry=self.entry, image=pkg, tool_runner=dev, platform="darwin")[
                "verified"
            ]
        )

    def test_app_needs_apple_chain_and_gatekeeper(self):
        app = self.tmp / "Install macOS Sequoia.app"
        app.mkdir()
        self.addCleanup(app.rmdir)
        good = {
            "codesign --verify": (0, ""),
            "codesign -dvv": (0, self.APPLE),
            "spctl --assess": (0, ""),
        }
        self.assertTrue(
            v.verify(
                entry=self.entry,
                image=app,
                tool_runner=self.runner(good),
                platform="darwin",
            )["verified"]
        )
        third_party = dict(
            good,
            **{
                "codesign -dvv": (
                    0,
                    "Authority=Developer ID Application: Someone\nAuthority=Apple Root CA\n",
                )
            },
        )
        self.assertFalse(
            v.verify(
                entry=self.entry,
                image=app,
                tool_runner=self.runner(third_party),
                platform="darwin",
            )["verified"]
        )
        rejected = dict(good, **{"spctl --assess": (3, "rejected")})
        self.assertFalse(
            v.verify(
                entry=self.entry,
                image=app,
                tool_runner=self.runner(rejected),
                platform="darwin",
            )["verified"]
        )
        broken = dict(good, **{"codesign --verify": (1, "invalid signature")})
        self.assertFalse(
            v.verify(
                entry=self.entry,
                image=app,
                tool_runner=self.runner(broken),
                platform="darwin",
            )["verified"]
        )

    def test_unsigned_dmg_not_verified_with_guidance(self):
        dmg = self.image("macOS.dmg")
        run = self.runner(
            {
                "codesign --verify": (1, "code object is not signed at all"),
                "codesign -dvv": (1, ""),
            }
        )
        r = v.verify(entry=self.entry, image=dmg, tool_runner=run, platform="darwin")
        self.assertFalse(r["verified"])
        self.assertIn("installer app inside", r["trust_note"])


if __name__ == "__main__":
    unittest.main()
