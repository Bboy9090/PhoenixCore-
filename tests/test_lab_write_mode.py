import unittest
import os
import json
import tempfile
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).parent.parent))


class TestLabWriteMode(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.ledger_path = os.path.join(self.test_dir, "ledger.jsonl")

        # Create a dummy image
        self.image_path = os.path.join(self.test_dir, "test_image.img")
        with open(self.image_path, "wb") as f:
            f.write(b"dummy image data" * 64)

        self.target_path = os.path.join(self.test_dir, "target_drive.img")

    def tearDown(self):
        import shutil

        shutil.rmtree(self.test_dir)
        if "BOOTFORGE_ENABLE_LAB_WRITE" in os.environ:
            del os.environ["BOOTFORGE_ENABLE_LAB_WRITE"]

    def test_01_lab_write_blocks_without_env_var(self):
        """1. Lab write blocks without env var."""
        import subprocess

        cmd = [
            sys.executable,
            "usb_creator.py",
            "--lab-write-usb",
            "--target-drive",
            self.target_path,
            "--image",
            self.image_path,
            "--append-writer-contract-ledger",
            self.ledger_path,
            "--typed-confirmation",
            "I UNDERSTAND THIS WILL OVERWRITE THE SELECTED USB DRIVE",
            "--destructive-acknowledgement",
            "I CONFIRM THIS IS A REMOVABLE TEST USB DRIVE",
        ]
        # Exclude environment variable explicitly
        env = os.environ.copy()
        if "BOOTFORGE_ENABLE_LAB_WRITE" in env:
            del env["BOOTFORGE_ENABLE_LAB_WRITE"]
        res = subprocess.run(cmd, env=env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertTrue(data["blocked"])
        self.assertIn(
            "Missing or invalid BOOTFORGE_ENABLE_LAB_WRITE",
            "".join(data["block_reasons"]),
        )

    def test_02_lab_write_blocks_without_typed_confirmation(self):
        """2. Lab write blocks without typed confirmation."""
        os.environ["BOOTFORGE_ENABLE_LAB_WRITE"] = "I_ACCEPT_REAL_USB_WRITE_RISK"
        import subprocess

        cmd = [
            sys.executable,
            "usb_creator.py",
            "--lab-write-usb",
            "--target-drive",
            self.target_path,
            "--image",
            self.image_path,
            "--append-writer-contract-ledger",
            self.ledger_path,
            "--typed-confirmation",
            "wrong",
            "--destructive-acknowledgement",
            "I CONFIRM THIS IS A REMOVABLE TEST USB DRIVE",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertTrue(data["blocked"])
        self.assertIn(
            "Typed confirmation phrase mismatch.", "".join(data["block_reasons"])
        )

    def test_03_lab_write_blocks_without_destructive_acknowledgement(self):
        """3. Lab write blocks without destructive acknowledgement."""
        os.environ["BOOTFORGE_ENABLE_LAB_WRITE"] = "I_ACCEPT_REAL_USB_WRITE_RISK"
        import subprocess

        cmd = [
            sys.executable,
            "usb_creator.py",
            "--lab-write-usb",
            "--target-drive",
            self.target_path,
            "--image",
            self.image_path,
            "--append-writer-contract-ledger",
            self.ledger_path,
            "--typed-confirmation",
            "I UNDERSTAND THIS WILL OVERWRITE THE SELECTED USB DRIVE",
            "--destructive-acknowledgement",
            "wrong",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertTrue(data["blocked"])
        self.assertIn(
            "Destructive acknowledgement phrase mismatch.",
            "".join(data["block_reasons"]),
        )

    def test_04_lab_write_blocks_without_ledger_path(self):
        """4. Lab write blocks without ledger path."""
        os.environ["BOOTFORGE_ENABLE_LAB_WRITE"] = "I_ACCEPT_REAL_USB_WRITE_RISK"
        import subprocess

        cmd = [
            sys.executable,
            "usb_creator.py",
            "--lab-write-usb",
            "--target-drive",
            self.target_path,
            "--image",
            self.image_path,
            "--typed-confirmation",
            "I UNDERSTAND THIS WILL OVERWRITE THE SELECTED USB DRIVE",
            "--destructive-acknowledgement",
            "I CONFIRM THIS IS A REMOVABLE TEST USB DRIVE",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertTrue(data["blocked"])
        self.assertIn("Ledger path is missing", "".join(data["block_reasons"]))

    def test_05_file_backed_lab_writer_writes_exact_bytes(self):
        """5. File-backed lab writer writes exact bytes to target file."""
        os.environ["BOOTFORGE_ENABLE_LAB_WRITE"] = "I_ACCEPT_REAL_USB_WRITE_RISK"
        import subprocess

        cmd = [
            sys.executable,
            "usb_creator.py",
            "--lab-write-usb",
            "--target-drive",
            self.target_path,
            "--image",
            self.image_path,
            "--append-writer-contract-ledger",
            self.ledger_path,
            "--typed-confirmation",
            "I UNDERSTAND THIS WILL OVERWRITE THE SELECTED USB DRIVE",
            "--destructive-acknowledgement",
            "I CONFIRM THIS IS A REMOVABLE TEST USB DRIVE",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertFalse(data["blocked"])
        self.assertEqual(data["bytes_written"], os.path.getsize(self.image_path))
        self.assertTrue(os.path.exists(self.target_path))
        self.assertEqual(
            os.path.getsize(self.target_path), os.path.getsize(self.image_path)
        )

    def test_06_file_backed_lab_writer_verifies_sha256(self):
        """6. File-backed lab writer verifies SHA256 matches."""
        os.environ["BOOTFORGE_ENABLE_LAB_WRITE"] = "I_ACCEPT_REAL_USB_WRITE_RISK"
        import subprocess

        cmd = [
            sys.executable,
            "usb_creator.py",
            "--lab-write-usb",
            "--target-drive",
            self.target_path,
            "--image",
            self.image_path,
            "--append-writer-contract-ledger",
            self.ledger_path,
            "--typed-confirmation",
            "I UNDERSTAND THIS WILL OVERWRITE THE SELECTED USB DRIVE",
            "--destructive-acknowledgement",
            "I CONFIRM THIS IS A REMOVABLE TEST USB DRIVE",
            "--verify-after-write",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertTrue(data["verification_passed"])

    def test_07_file_backed_lab_writer_rejects_mismatched_sha256(self):
        from real_writer_interface import FileBackedLabWriterAdapter, RealWriterRequest

        req = RealWriterRequest(
            target_drive=self.target_path,
            image_path=self.image_path,
            image_sha256="0" * 64,
            lab_mode=True,
        )
        res = FileBackedLabWriterAdapter().execute_write(req)
        self.assertTrue(res.blocked)
        self.assertFalse(res.verification_passed)
        self.assertTrue(any("mismatch" in r.lower() for r in res.block_reasons))

    def test_08_file_backed_lab_writer_blocks_raw_system_symlink_dir_and_self_targets(
        self,
    ):
        from real_writer_interface import FileBackedLabWriterAdapter, RealWriterRequest

        adapter = FileBackedLabWriterAdapter()
        bad_targets = [
            "/dev/disk0",
            r"\\.\PHYSICALDRIVE0",
            "/etc/phoenix_test.img",
            self.test_dir,  # directory
            self.image_path,  # same file as source
        ]
        symlink_target = os.path.join(self.test_dir, "link_target.img")
        real_target = os.path.join(self.test_dir, "real_target.img")
        with open(real_target, "wb") as f:
            f.write(b"preserve")
        os.symlink(real_target, symlink_target)
        bad_targets.append(symlink_target)

        for target in bad_targets:
            res = adapter.execute_write(
                RealWriterRequest(
                    target_drive=target,
                    image_path=self.image_path,
                    lab_mode=True,
                )
            )
            self.assertTrue(res.blocked, f"Expected {target} to be blocked")
            self.assertFalse(res.write_attempted, f"Expected no write to {target}")

        with open(real_target, "rb") as f:
            self.assertEqual(f.read(), b"preserve")

    def test_09_cli_lab_write_blocks_raw_device_before_mutating_contract(self):
        import subprocess

        os.environ["BOOTFORGE_ENABLE_LAB_WRITE"] = "I_ACCEPT_REAL_USB_WRITE_RISK"
        cmd = [
            sys.executable,
            "usb_creator.py",
            "--lab-write-usb",
            "--target-drive",
            "/dev/disk0",
            "--image",
            self.image_path,
            "--append-writer-contract-ledger",
            self.ledger_path,
            "--typed-confirmation",
            "I UNDERSTAND THIS WILL OVERWRITE THE SELECTED USB DRIVE",
            "--destructive-acknowledgement",
            "I CONFIRM THIS IS A REMOVABLE TEST USB DRIVE",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertTrue(data["blocked"])
        self.assertFalse(data["write_attempted"])


if __name__ == "__main__":
    unittest.main()
