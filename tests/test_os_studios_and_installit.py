import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MAIN_RS = REPO_ROOT / "apps" / "phoenix-key" / "src-tauri" / "src" / "main.rs"
OS_STUDIO_RS = (
    REPO_ROOT / "apps" / "phoenix-key" / "src-tauri" / "src" / "os_studio_planner.rs"
)
RECOVERY_INSTALL_RS = (
    REPO_ROOT
    / "apps"
    / "phoenix-key"
    / "src-tauri"
    / "src"
    / "recovery_install_engine.rs"
)
CHECK_BOUNDARIES = (
    REPO_ROOT / "apps" / "phoenix-key" / "scripts" / "check-boundaries.mjs"
)
RECOVERY_DESK_TSX = REPO_ROOT / "apps" / "phoenix-key" / "src" / "RecoveryDesk.tsx"


class TestOsStudiosBootItBackInstallIt(unittest.TestCase):
    def test_os_studio_planner_enforces_fat32_macos_chromebook_and_portable_boundaries(
        self,
    ) -> None:
        src = OS_STUDIO_RS.read_text(encoding="utf-8")
        self.assertIn("4_294_967_295", src)
        self.assertIn("createinstallmedia", src)
        self.assertIn("exact_chromebook_board_id_required", src)
        self.assertIn("discontinued", src)
        self.assertIn("phoenix_key.os_studio_plan.v1", src)

    def test_recovery_install_engine_enforces_backup_encryption_and_stage_truth(
        self,
    ) -> None:
        src = RECOVERY_INSTALL_RS.read_text(encoding="utf-8")
        self.assertIn("phoenix_key.bootitback_plan.v1", src)
        self.assertIn("phoenix_key.installit_verification.v1", src)
        self.assertIn("bobclone_raw_disk_writes_prohibited: true", src)
        self.assertIn("internal_disk_auto_erase_prohibited: true", src)
        self.assertIn("embedded_credentials_prohibited", src)

    def test_tauri_commands_registered_across_direct_and_store_safe_surfaces(
        self,
    ) -> None:
        main_src = MAIN_RS.read_text(encoding="utf-8")
        boundaries_src = CHECK_BOUNDARIES.read_text(encoding="utf-8")
        desk_src = RECOVERY_DESK_TSX.read_text(encoding="utf-8")
        for cmd in (
            "plan_os_studio_workflow",
            "plan_bootitback_recovery",
            "evaluate_installit_verification",
        ):
            self.assertEqual(
                main_src.count(cmd),
                4,
                f"Expected definition + 2 invoke_handler entries + wrapper usage consistency for {cmd}",
            )
            self.assertIn(f'"{cmd}"', boundaries_src)
            self.assertIn(f'"{cmd}"', desk_src)
