import tempfile
import unittest
from pathlib import Path

from scripts.hardware import plan_windows_disposable_vhd as module


class DisposableVhdPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)

    def test_valid_plan_is_read_only_and_workspace_bound(self):
        plan = module.plan_disposable_vhd(self.workspace, 16 * 1024**3)
        self.assertFalse(plan["execution_authorized"])
        self.assertFalse(plan["physical_writes_authorized"])
        binding = plan["binding"]
        self.assertEqual(str(self.workspace / "workspace.vhdx"), binding["vhdx_path"])
        self.assertFalse(binding["caller_drive_letters_allowed"])
        self.assertFalse(binding["physical_disk_target_allowed"])
        self.assertEqual("GPT", binding["partition_style"])
        self.assertEqual("FAT32", binding["esp_filesystem"])
        self.assertEqual("NTFS", binding["windows_filesystem"])
        self.assertEqual(64, len(plan["plan_sha256"]))

    def test_small_or_invalid_sizes_fail_closed(self):
        for value in (True, 0, 1024, 4 * 1024**3, "16GiB"):
            with self.assertRaises(module.DisposableVhdPlanError):
                module.plan_disposable_vhd(self.workspace, value)

    def test_invalid_esp_sizes_fail_closed(self):
        for value in (True, 1, 50 * 1024**2, 2 * 1024**3):
            with self.assertRaises(module.DisposableVhdPlanError):
                module.plan_disposable_vhd(
                    self.workspace, 16 * 1024**3, esp_size_bytes=value
                )

    def test_missing_workspace_rejected(self):
        with self.assertRaises(module.DisposableVhdPlanError):
            module.plan_disposable_vhd(self.workspace / "missing", 16 * 1024**3)


if __name__ == "__main__":
    unittest.main()
