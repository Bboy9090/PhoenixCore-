import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location(
    "workspace_boot_plan",
    Path(__file__).resolve().parent.parent
    / "scripts/hardware/plan_windows_workspace_boot.py",
)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class WorkspaceBootPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        applied = self.root / "applied-files"
        required = {
            "Windows/System32/ntoskrnl.exe": b"fixture kernel",
            "Windows/System32/config/SYSTEM": b"fixture system hive",
            "Windows/System32/config/SOFTWARE": b"fixture software hive",
            "Windows/System32/config/BCD-Template": b"fixture template",
        }
        for relative, payload in required.items():
            artifact = applied / relative
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_bytes(payload)
        image = self.root / "source.wim"
        image.write_bytes(b"fixture source")
        self.vhd = self.root / "workspace.vhdx"
        self.vhd.write_bytes(b"vhdxfile" + bytes(64))
        self.receipt = {
            "schema": "arcwyre.windows_offline_image_application.v1",
            "workspace_directory": str(self.root),
            "applied_directory": str(applied),
            "raw_disk_operations_performed": False,
            "selected_image": {
                "index": 1,
                "name": "Windows",
                "architecture": "x64",
                "edition": "Professional",
                "metadata_complete": True,
            },
            "source_sha256": module.application._hash(image),
            "applied_manifest": module.application.preparation.media.capture_media_manifest(
                applied
            ),
        }
        self.facts = {
            "disk_unique_id": "fixture disk",
            "bus_type": "File Backed Virtual",
            "is_boot": False,
            "is_system": False,
            "partition_style": "GPT",
            "esp_partition_number": 1,
            "windows_partition_number": 2,
            "esp_filesystem": "FAT32",
            "windows_filesystem": "NTFS",
            "image_path": str(self.vhd),
        }

    def test_deterministic_plan_never_authorizes_execution(self):
        first = module.plan_workspace_boot(self.receipt, self.vhd, self.facts)
        second = module.plan_workspace_boot(self.receipt, self.vhd, self.facts)
        self.assertEqual(first, second)
        self.assertFalse(first["execution_authorized"])
        self.assertFalse(first["windows_to_go_ready"])

    def test_cli_emits_same_read_only_plan(self):
        receipt_path = self.root / "application.json"
        facts_path = self.root / "facts.json"
        receipt_path.write_text(json.dumps(self.receipt), encoding="utf-8")
        facts_path.write_text(json.dumps(self.facts), encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = module.main(
                [
                    "--receipt-json",
                    str(receipt_path),
                    "--vhd-path",
                    str(self.vhd),
                    "--volume-facts-json",
                    str(facts_path),
                ]
            )
        plan = json.loads(output.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(
            plan, module.plan_workspace_boot(self.receipt, self.vhd, self.facts)
        )
        self.assertFalse(plan["execution_authorized"])
        self.assertFalse(plan["physical_writes_authorized"])
        self.assertFalse(plan["boot_proven"])

    def test_caller_drive_letters_rejected(self):
        self.facts["drive_letter"] = "C"
        with self.assertRaises(RuntimeError):
            module.plan_workspace_boot(self.receipt, self.vhd, self.facts)

    def test_changed_applied_bytes_rejected(self):
        template = self.root / "applied-files/Windows/System32/config/BCD-Template"
        template.write_bytes(b"changed")
        with self.assertRaises(RuntimeError):
            module.plan_workspace_boot(self.receipt, self.vhd, self.facts)

    def test_required_applied_artifacts_are_bound_into_plan(self):
        plan = module.plan_workspace_boot(self.receipt, self.vhd, self.facts)
        hashes = plan["binding"]["applied_artifact_sha256"]
        self.assertEqual(
            set(hashes),
            {
                "Windows/System32/ntoskrnl.exe",
                "Windows/System32/config/SYSTEM",
                "Windows/System32/config/SOFTWARE",
                "Windows/System32/config/BCD-Template",
            },
        )
        self.assertTrue(all(len(value) == 64 for value in hashes.values()))

    def test_selected_image_metadata_is_bound_and_required(self):
        plan = module.plan_workspace_boot(self.receipt, self.vhd, self.facts)
        self.assertEqual(1, plan["binding"]["selected_image"]["index"])
        self.assertTrue(plan["binding"]["selected_image"]["metadata_complete"])

        missing = dict(self.receipt)
        missing.pop("selected_image")
        with self.assertRaises(RuntimeError):
            module.plan_workspace_boot(missing, self.vhd, self.facts)

        incomplete = dict(self.receipt)
        incomplete["selected_image"] = {"index": 1, "metadata_complete": False}
        with self.assertRaises(RuntimeError):
            module.plan_workspace_boot(incomplete, self.vhd, self.facts)

    def test_missing_or_empty_required_applied_artifact_rejected(self):
        kernel = self.root / "applied-files/Windows/System32/ntoskrnl.exe"
        kernel.unlink()
        self.receipt["applied_manifest"] = (
            module.application.preparation.media.capture_media_manifest(
                self.root / "applied-files"
            )
        )
        with self.assertRaises((RuntimeError, OSError)):
            module.plan_workspace_boot(self.receipt, self.vhd, self.facts)

        kernel.write_bytes(b"")
        self.receipt["applied_manifest"] = (
            module.application.preparation.media.capture_media_manifest(
                self.root / "applied-files"
            )
        )
        with self.assertRaises(RuntimeError):
            module.plan_workspace_boot(self.receipt, self.vhd, self.facts)

    def test_physical_system_or_equal_partitions_rejected(self):
        for field, value in (
            ("bus_type", "USB"),
            ("is_system", True),
            ("windows_partition_number", 1),
        ):
            facts = {**self.facts, field: value}
            with self.assertRaises(RuntimeError):
                module.plan_workspace_boot(self.receipt, self.vhd, facts)

    def test_vhd_header_and_workspace_scope_required(self):
        self.vhd.write_bytes(b"not vhdx")
        with self.assertRaises(RuntimeError):
            module.plan_workspace_boot(self.receipt, self.vhd, self.facts)


if __name__ == "__main__":
    unittest.main()
