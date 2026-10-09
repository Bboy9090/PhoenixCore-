import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.hardware import plan_windows_workspace_vm_boot as module


class WorkspaceVmBootPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vhd = Path(self.temp.name) / "workspace.vhdx"
        self.vhd.write_bytes(b"vhdxfilefixture")
        body = {
            "schema": module.EXECUTION_SCHEMA,
            "plan_sha256": "1" * 64,
            "vhdx_sha256": hashlib.sha256(self.vhd.read_bytes()).hexdigest(),
            "disk_unique_id": "fixture-vhd",
            "firmware_type": "UEFI",
            "host_nvram_updates": False,
            "physical_disk_write_performed": False,
            "bcdboot_exit_code": 0,
            "boot_artifacts": {"verified": True, "artifact_sha256": {}},
            "boot_files_configured": True,
            "boot_proven": False,
            "windows_to_go_ready": False,
            "next_required_action": "detach-vhd-and-run-isolated-vm-boot-test",
        }
        body["receipt_sha256"] = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.receipt = body

    def test_valid_receipt_produces_non_authorized_vm_plan(self):
        plan = module.plan_vm_boot(self.receipt, self.vhd)
        self.assertFalse(plan["execution_authorized"])
        self.assertFalse(plan["boot_proven"])
        self.assertFalse(plan["binding"]["network_enabled"])
        self.assertFalse(plan["binding"]["host_disk_passthrough"])
        self.assertTrue(plan["binding"]["snapshot_required"])
        self.assertEqual(64, len(plan["plan_sha256"]))

    def test_tampered_receipt_rejected(self):
        bad = dict(self.receipt)
        bad["boot_files_configured"] = False
        with self.assertRaises(module.VmBootPlanError):
            module.plan_vm_boot(bad, self.vhd)

    def test_changed_vhd_rejected(self):
        self.vhd.write_bytes(b"vhdxfilechanged")
        with self.assertRaises(module.VmBootPlanError):
            module.plan_vm_boot(self.receipt, self.vhd)

    def test_receipt_cannot_preclaim_boot_success(self):
        body = dict(self.receipt)
        body.pop("receipt_sha256")
        body["boot_proven"] = True
        body["receipt_sha256"] = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        with self.assertRaises(module.VmBootPlanError):
            module.plan_vm_boot(body, self.vhd)


if __name__ == "__main__":
    unittest.main()
