import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.hardware import verify_windows_disposable_vhd_execution as module


class DisposableVhdExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.vhd = self.workspace / "workspace.vhdx"
        self.vhd.write_bytes(b"vhdxfilefixture")
        binding = {
            "workspace_directory": str(self.workspace),
            "vhdx_path": str(self.vhd),
            "size_bytes": 16 * 1024**3,
            "partition_style": "GPT",
            "esp_size_bytes": 260 * 1024**2,
            "esp_filesystem": "FAT32",
            "windows_filesystem": "NTFS",
            "caller_drive_letters_allowed": False,
            "physical_disk_target_allowed": False,
            "host_disk_passthrough_allowed": False,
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
        self.observed = {
            "disk_unique_id": "fixture-vhd-disk",
            "bus_type": "File Backed Virtual",
            "is_boot": False,
            "is_system": False,
            "partition_style": "GPT",
            "esp_partition_number": 1,
            "windows_partition_number": 2,
            "esp_filesystem": "FAT32",
            "windows_filesystem": "NTFS",
            "image_path": str(self.vhd),
            "physical_disk_write_performed": False,
            "host_disk_passthrough": False,
        }

    def test_valid_observation_emits_bound_receipt(self):
        receipt = module.verify_execution(self.plan, self.observed)
        self.assertTrue(receipt["ready_for_workspace_boot_planning"])
        self.assertFalse(receipt["physical_disk_write_performed"])
        self.assertEqual("File Backed Virtual", receipt["bus_type"])
        self.assertEqual(64, len(receipt["receipt_sha256"]))

    def test_physical_or_system_claims_are_rejected(self):
        for field, value in (
            ("bus_type", "USB"),
            ("is_boot", True),
            ("is_system", True),
            ("physical_disk_write_performed", True),
        ):
            bad = dict(self.observed, **{field: value})
            with self.assertRaises(module.DisposableVhdExecutionError):
                module.verify_execution(self.plan, bad)

    def test_wrong_path_or_missing_identity_rejected(self):
        bad = dict(self.observed, image_path=str(self.workspace / "other.vhdx"))
        with self.assertRaises(module.DisposableVhdExecutionError):
            module.verify_execution(self.plan, bad)
        bad = dict(self.observed, disk_unique_id="")
        with self.assertRaises(module.DisposableVhdExecutionError):
            module.verify_execution(self.plan, bad)

    def test_equal_partition_indexes_rejected(self):
        bad = dict(self.observed, windows_partition_number=1)
        with self.assertRaises(module.DisposableVhdExecutionError):
            module.verify_execution(self.plan, bad)

    def test_tampered_plan_rejected(self):
        bad = dict(self.plan)
        bad["binding"] = dict(self.plan["binding"], physical_disk_target_allowed=True)
        with self.assertRaises(module.DisposableVhdExecutionError):
            module.verify_execution(bad, self.observed)


if __name__ == "__main__":
    unittest.main()
