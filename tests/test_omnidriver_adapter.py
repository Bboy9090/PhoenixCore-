"""Tests for Wave 18 OmniDriver read-only adapter."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts" / "hardware") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "hardware"))

import inspect_omnidriver_readiness as omni  # noqa: E402


class TestOmniDriverReadiness(unittest.TestCase):
    def test_exact_match_integrity_and_receipt_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "amtptp.cat").write_bytes(b"cat-fixture")
            (root / "AmtPtpDevice.inf").write_text(
                '[Version]\nClass=HIDClass\nProvider=%Mfg%\nCatalogFile=amtptp.cat\n[Apple.NTamd64]\n"Pad"=P,HID\\VID_05AC&PID_0340&MI_02\n[Strings]\nMfg="Apple"\n',
                encoding="utf-8",
            )
            receipt = omni.inspect_omnidriver_readiness(
                root, ["HID\\VID_05AC&PID_0340&MI_02", "PCI\\VEN_10DE&DEV_0001"]
            )
            self.assertEqual(receipt["packages_indexed"], 1)
            self.assertEqual(len(receipt["matches"]), 1)
            self.assertEqual(receipt["matches"][0]["match_tier"], "exact_hardware_id")
            self.assertEqual(receipt["matches"][0]["evidence_class"], "EXACT_ID_MATCH")
            self.assertEqual(
                receipt["matches"][0]["provenance_state"], "integrity_verified"
            )
            self.assertEqual(
                receipt["unmatched_hardware_ids"], ["PCI\\VEN_10DE&DEV_0001"]
            )
            self.assertFalse(receipt["installed"])
            self.assertFalse(receipt["working_verified"])
            self.assertTrue(omni.verify_receipt_sha256(receipt))

    def test_refuses_symlink_repository_and_flags_heuristic_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "drv.inf").write_text(
                '[Version]\nClass=SCSIAdapter\n[Intel]\n"N"=S,PCI\\VEN_8086&DEV_09AB\n',
                encoding="utf-8",
            )
            link = root.parent / f"{root.name}-sym"
            link.symlink_to(root)
            try:
                with self.assertRaises(omni.DriverInspectionError):
                    omni.inspect_omnidriver_readiness(link, ["PCI\\VEN_8086&DEV_09AB"])
            finally:
                link.unlink(missing_ok=True)

            heuristic = omni.inspect_omnidriver_readiness(
                root, ["PCI\\VEN_8086&DEV_FFFF"]
            )
            self.assertEqual(len(heuristic["matches"]), 1)
            self.assertEqual(
                heuristic["matches"][0]["match_tier"], "heuristic_vendor_family"
            )
            self.assertEqual(
                heuristic["matches"][0]["evidence_class"], "VENDOR_FAMILY_CANDIDATE"
            )
            self.assertEqual(heuristic["matches"][0]["provenance_state"], "candidate")


if __name__ == "__main__":
    unittest.main()
