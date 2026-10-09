import hashlib
import json
import unittest

from scripts.hardware import certify_windows_workspace_vm_boot as module


class WorkspaceVmBootCertificationTests(unittest.TestCase):
    def setUp(self):
        binding = {
            "boot_execution_receipt_sha256": "1" * 64,
            "vhdx_sha256": "2" * 64,
            "disk_unique_id": "fixture-vhd",
            "firmware": "UEFI",
            "secure_boot": "unresolved",
            "network_enabled": False,
            "host_disk_passthrough": False,
            "snapshot_required": True,
        }
        self.plan = {
            "schema": module.PLAN_SCHEMA,
            "binding": binding,
            "plan_sha256": hashlib.sha256(
                json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "execution_authorized": False,
            "boot_proven": False,
        }
        self.observation = {
            "evidence_id": "vm-run-001",
            "harness": "arcwyre-isolated-vm-harness",
            "firmware_loaded_vhdx": True,
            "windows_boot_manager_loaded": True,
            "windows_kernel_handoff_observed": True,
            "network_enabled": False,
            "host_disk_passthrough": False,
            "snapshot_present": True,
        }

    def test_complete_observation_certifies_isolated_boot_only(self):
        output = module.certify_vm_boot(self.plan, self.observation)
        result = output["result"]
        cert = output["certificate"]
        self.assertTrue(result["boot_proven"])
        self.assertTrue(cert["boot_proven"])
        self.assertFalse(cert["physical_disk_write_performed"])
        self.assertFalse(cert["host_nvram_updates"])
        self.assertFalse(cert["portable_hardware_boot_proven"])
        self.assertFalse(cert["windows_to_go_ready"])
        self.assertEqual("isolated-vhdx-vm-only", cert["scope"])
        self.assertEqual(64, len(result["result_sha256"]))
        self.assertEqual(64, len(cert["certificate_sha256"]))

    def test_missing_kernel_handoff_refuses_certification(self):
        bad = dict(self.observation, windows_kernel_handoff_observed=False)
        with self.assertRaises(module.VmBootCertificationError):
            module.certify_vm_boot(self.plan, bad)

    def test_network_or_host_disk_access_refuses_certification(self):
        for field in ("network_enabled", "host_disk_passthrough"):
            bad = dict(self.observation, **{field: True})
            with self.assertRaises(module.VmBootCertificationError):
                module.certify_vm_boot(self.plan, bad)

    def test_missing_snapshot_refuses_certification(self):
        bad = dict(self.observation, snapshot_present=False)
        with self.assertRaises(module.VmBootCertificationError):
            module.certify_vm_boot(self.plan, bad)

    def test_tampered_plan_refuses_certification(self):
        bad = dict(self.plan)
        bad["binding"] = dict(self.plan["binding"], network_enabled=True)
        with self.assertRaises(module.VmBootCertificationError):
            module.certify_vm_boot(bad, self.observation)


if __name__ == "__main__":
    unittest.main()
