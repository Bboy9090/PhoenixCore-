import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).parent.parent))
import usb_creator
import writer_safety_contract


class TestMacOSCrossPlatformSafety(unittest.TestCase):
    def test_find_suspicious_path_allows_macos_user_tmpdir_but_blocks_system_paths(
        self,
    ):
        self.assertIsNone(
            writer_safety_contract.find_suspicious_path_segment(
                "/var/folders/d0/t46gxvp110g3rp88kgdppkkr0000gn/T/export.json"
            )
        )
        self.assertIsNone(
            writer_safety_contract.find_suspicious_path_segment(
                "/private/var/folders/xx/abc/T/ledger.jsonl"
            )
        )
        self.assertEqual(
            "/var",
            writer_safety_contract.find_suspicious_path_segment("/var/log/audit.json"),
        )
        self.assertEqual(
            "/var",
            writer_safety_contract.find_suspicious_path_segment("/var/db/ledger.jsonl"),
        )
        self.assertEqual(
            "/etc",
            writer_safety_contract.find_suspicious_path_segment("/etc/passwd.json"),
        )

    def test_get_drive_root_preserves_windows_drive_letter_on_posix(self):
        self.assertEqual("E:\\", usb_creator.get_drive_root("E:\\"))
        self.assertEqual("C:\\", usb_creator.get_drive_root("c:/Users/test"))

    def test_validate_export_safety_allows_temp_export_against_windows_target_drive(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmpdir:
            export_path = Path(tmpdir) / "audit.json"
            usb_creator.validate_export_safety(
                str(export_path), target_drive="E:\\", format_type="json"
            )

    def test_load_tool_registry_still_fails_closed_on_tampered_manifest(self):
        with patch.object(usb_creator, "ed25519_verify", return_value=False):
            with self.assertRaises(SystemExit) as ctx:
                usb_creator.load_tool_registry()
            self.assertEqual(1, ctx.exception.code)


if __name__ == "__main__":
    unittest.main()


class TestVarFoldersTraversal(unittest.TestCase):
    def test_var_folders_traversal_is_blocked(self):
        from writer_safety_contract import find_suspicious_path_segment

        self.assertIsNotNone(find_suspicious_path_segment("/var/folders/../log/x.json"))
        self.assertIsNotNone(
            find_suspicious_path_segment("/private/var/folders/ab/../../db/x.json")
        )
        self.assertIsNotNone(find_suspicious_path_segment("/var/log/x.json"))
        self.assertIsNone(find_suspicious_path_segment("/var/folders/ab/cd/T/x.json"))
