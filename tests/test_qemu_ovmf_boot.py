"""Unit and live QEMU/OVMF snapshot boot verification tests (Wave 21)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts" / "hardware") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "hardware"))

import verify_qemu_ovmf_boot as qemu_verify  # noqa: E402


class TestQemuOvmfBootGuard(unittest.TestCase):
    def test_refuses_device_paths_symlinks_directories_and_empty_files(self) -> None:
        for bad in ("/dev/disk0", "/dev/sda", r"\\.\PHYSICALDRIVE0", r"\\?\Volume{1}"):
            with self.assertRaises(qemu_verify.BootVerificationError):
                qemu_verify.validate_regular_image_path(Path(bad))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(qemu_verify.BootVerificationError):
                qemu_verify.validate_regular_image_path(root)

            empty = root / "empty.img"
            empty.write_bytes(b"")
            with self.assertRaises(qemu_verify.BootVerificationError):
                qemu_verify.validate_regular_image_path(empty)

            real = root / "real.img"
            real.write_bytes(b"abc")
            link = root / "link.img"
            link.symlink_to(real)
            with self.assertRaises(qemu_verify.BootVerificationError):
                qemu_verify.validate_regular_image_path(link)

            resolved = qemu_verify.validate_regular_image_path(real)
            self.assertEqual(resolved, real.resolve())

    def test_command_enforces_snapshot_readonly_and_isolated_networking(self) -> None:
        cmd = qemu_verify.build_qemu_command(
            qemu_bin=Path("/usr/local/bin/qemu-system-x86_64"),
            firmware_path=Path("/usr/share/ovmf/OVMF_CODE.fd"),
            image_path=Path("/tmp/disposable.img"),
            serial_log=Path("/tmp/serial.log"),
            debugcon_log=Path("/tmp/debugcon.log"),
        )
        joined = " ".join(cmd)
        self.assertIn("snapshot=on", joined)
        self.assertIn("readonly=on", joined)
        self.assertIn("-net none", joined)
        self.assertIn("-display none", joined)
        self.assertIn("-monitor none", joined)
        self.assertIn("-no-reboot", joined)
        self.assertIn("-boot order=c", joined)

    def test_receipt_hash_detects_tampering(self) -> None:
        with patch.object(qemu_verify, "find_qemu_binary", return_value=None):
            with patch.object(qemu_verify, "find_ovmf_firmware", return_value=None):
                receipt = qemu_verify.run_self_test(None, None)

        self.assertEqual(receipt["status"], "skipped_tool_unavailable")
        self.assertFalse(receipt["boot_verified"])
        self.assertFalse(receipt["physical_hardware_compatibility_proven"])
        self.assertTrue(qemu_verify.verify_receipt_sha256(receipt))

        tampered = dict(receipt)
        tampered["boot_verified"] = True
        self.assertFalse(qemu_verify.verify_receipt_sha256(tampered))

    def test_cli_fails_closed_without_allow_skip_when_tools_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "receipt.json"
            with patch.object(qemu_verify, "find_qemu_binary", return_value=None):
                with patch.object(qemu_verify, "find_ovmf_firmware", return_value=None):
                    rc_strict = qemu_verify.main(["--self-test"])
                    self.assertEqual(rc_strict, 2)

                    rc_allow = qemu_verify.main(
                        ["--self-test", "--allow-skip", "--output", str(out_path)]
                    )
                    self.assertEqual(rc_allow, 0)
                    saved = json.loads(out_path.read_text(encoding="utf-8"))
                    self.assertEqual(saved["status"], "skipped_tool_unavailable")
                    self.assertFalse(saved["boot_verified"])
                    self.assertTrue(qemu_verify.verify_receipt_sha256(saved))

    def test_live_qemu_ovmf_self_test_when_toolchain_available(self) -> None:
        qemu_bin = qemu_verify.find_qemu_binary()
        firmware = qemu_verify.find_ovmf_firmware()
        _, missing_build = qemu_verify.find_self_test_toolchain()
        if qemu_bin is None or firmware is None or missing_build:
            self.skipTest("QEMU/OVMF/UEFI self-test toolchain unavailable on this host")

        receipt = qemu_verify.run_self_test(qemu_bin, firmware, timeout_seconds=60.0)
        self.assertEqual(receipt["status"], "passed")
        self.assertTrue(receipt["boot_verified"])
        self.assertTrue(receipt["negative_corrupt_image_rejected"])
        self.assertTrue(receipt["positive_case"]["marker_observed"])
        self.assertTrue(receipt["positive_case"]["image_unmodified"])
        self.assertFalse(receipt["negative_case"]["marker_observed"])
        self.assertTrue(receipt["negative_case"]["image_unmodified"])
        self.assertFalse(receipt["physical_hardware_compatibility_proven"])
        self.assertEqual(receipt["host_disk_writes"], 0)
        self.assertTrue(qemu_verify.verify_receipt_sha256(receipt))


if __name__ == "__main__":
    unittest.main()
