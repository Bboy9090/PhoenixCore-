import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.hardware import execute_windows_workspace_boot as module


class WorkspaceBootExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vhd = self.root / "workspace.vhdx"
        self.vhd.write_bytes(b"vhdxfile" + b"fixture")
        binding = {
            "source_sha256": "1" * 64,
            "selected_image": {"index": 1, "metadata_complete": True},
            "applied_manifest_sha256": "2" * 64,
            "applied_artifact_sha256": {"Windows/System32/ntoskrnl.exe": "3" * 64},
            "vhdx_sha256": hashlib.sha256(self.vhd.read_bytes()).hexdigest(),
            "volume_facts": {
                "disk_unique_id": "fixture-vhd",
                "bus_type": "File Backed Virtual",
                "is_boot": False,
                "is_system": False,
                "partition_style": "GPT",
                "esp_partition_number": 1,
                "windows_partition_number": 2,
                "esp_filesystem": "FAT32",
                "windows_filesystem": "NTFS",
                "image_path": str(self.vhd),
            },
        }
        self.plan = {
            "schema": module.PLAN_SCHEMA,
            "binding": binding,
            "plan_sha256": hashlib.sha256(
                json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "execution_authorized": False,
            "physical_writes_authorized": False,
        }
        self.win = self.root / "win"
        self.esp = self.root / "esp"
        (self.win / "Windows/System32").mkdir(parents=True)
        (self.esp / "EFI/Microsoft/Boot").mkdir(parents=True)

    def test_tampered_plan_or_vhd_is_rejected(self):
        bad = dict(self.plan)
        bad["binding"] = dict(self.plan["binding"], source_sha256="9" * 64)
        with self.assertRaises(module.WorkspaceBootExecutionError):
            module.validate_plan(bad)

        self.vhd.write_bytes(b"vhdxfilechanged")
        with self.assertRaises(module.WorkspaceBootExecutionError):
            module.validate_plan(self.plan)

    def test_bcdboot_command_is_uefi_and_explicit_system_partition(self):
        command = module.build_bcdboot_command(
            self.win, self.esp, resolver=lambda name: "C:/Windows/System32/bcdboot.exe"
        )
        self.assertEqual("C:/Windows/System32/bcdboot.exe", command[0])
        self.assertEqual(["/s", str(self.esp.absolute()), "/f", "UEFI"], command[-4:])
        self.assertNotIn("/p", command)
        self.assertNotIn("/m", command)

    def test_missing_boot_artifacts_fail_readback(self):
        with self.assertRaises(module.WorkspaceBootExecutionError):
            module.verify_boot_artifacts(self.esp)

    def test_mocked_native_execution_emits_unproven_receipt(self):
        (self.esp / "EFI/Microsoft/Boot/bootmgfw.efi").write_bytes(b"efi")
        (self.esp / "EFI/Microsoft/Boot/BCD").write_bytes(b"bcd")
        completed = subprocess.CompletedProcess([], 0, "Boot files created", "")
        with patch.object(sys, "platform", "win32"):
            receipt = module.execute_boot_files(
                self.plan,
                self.win,
                self.esp,
                runner=lambda *args, **kwargs: completed,
                resolver=lambda name: "C:/Windows/System32/bcdboot.exe",
            )
        self.assertTrue(receipt["boot_files_configured"])
        self.assertFalse(receipt["boot_proven"])
        self.assertFalse(receipt["windows_to_go_ready"])
        self.assertFalse(receipt["host_nvram_updates"])
        self.assertFalse(receipt["physical_disk_write_performed"])
        self.assertEqual(64, len(receipt["receipt_sha256"]))

    def test_non_windows_never_runs_bcdboot(self):
        with patch.object(sys, "platform", "darwin"):
            with self.assertRaises(module.WorkspaceBootExecutionError):
                module.execute_boot_files(
                    self.plan,
                    self.win,
                    self.esp,
                    runner=lambda *args, **kwargs: self.fail(
                        "runner should not be called"
                    ),
                    resolver=lambda name: "/native/bcdboot.exe",
                )


if __name__ == "__main__":
    unittest.main()
