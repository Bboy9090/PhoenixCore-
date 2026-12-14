"""Wave 27 Adversarial Storage Safety & Mobile Pairing Matrix Tests (Section XXX)."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
if str(REPO_ROOT / "scripts" / "hardware") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "hardware"))

import device_scanner  # noqa: E402
import inspect_omnidriver_readiness as omni  # noqa: E402
import real_writer_interface as rwi  # noqa: E402
import usb_creator  # noqa: E402
import validate_os_image_catalog as cat  # noqa: E402
import verify_mobile_pairing_contract as mobile  # noqa: E402
import verify_qemu_ovmf_boot as qemu_verify  # noqa: E402


def _scan_payload(devices: list[dict]) -> dict:
    return {
        "schema": "bootforge.device_scan.v2",
        "platform": "darwin",
        "device_count": len(devices),
        "devices": devices,
    }


def _usb_dev(
    drive_path: str,
    *,
    display_name: str = "SanDisk Ultra",
    size_bytes: int = 32_000_000_000,
    stable_id: str | None = "serial-001",
    is_system: bool = False,
    is_removable: bool = True,
    is_external: bool = True,
    is_read_only: bool = False,
) -> dict:
    return {
        "drive_path": drive_path,
        "display_name": display_name,
        "size_bytes": size_bytes,
        "size_human": "32.0 GB",
        "stable_id": stable_id,
        "is_system": is_system,
        "is_removable": is_removable,
        "is_external": is_external,
        "is_fixed": not is_removable,
        "is_read_only": is_read_only,
        "is_eligible": is_removable
        and is_external
        and not is_system
        and not is_read_only,
        "mountpoints": [],
        "bus_protocol": "USB",
    }


class TestAdversarialStorageSafetyMatrix(unittest.TestCase):
    def test_blocks_protected_system_readonly_missing_and_re_enumerated_drives(
        self,
    ) -> None:
        # No removable drives
        empty_scan = _scan_payload([])
        self.assertEqual(device_scanner.get_eligible_devices(empty_scan), [])

        # System disk & read-only disk filtered out from eligible devices
        sys_disk = _usb_dev(
            "/dev/disk0",
            display_name="Apple SSD",
            is_system=True,
            is_removable=False,
            is_external=False,
        )
        ro_disk = _usb_dev(
            "/dev/disk4",
            display_name="ReadOnly USB",
            is_read_only=True,
            stable_id="ro-1",
        )
        mixed = _scan_payload([sys_disk, ro_disk])
        self.assertEqual(device_scanner.get_eligible_devices(mixed), [])

        # Same-name, same-capacity distinct drives retain unique stable_id and block cross-device swap
        usb_a = _usb_dev("/dev/disk4", display_name="SanDisk 32G", stable_id="SER-AAA")
        usb_b = _usb_dev("/dev/disk4", display_name="SanDisk 32G", stable_id="SER-BBB")
        lock = rwi.build_removable_target_identity_lock(
            "/dev/disk4", _scan_payload([usb_a])
        )
        self.assertTrue(rwi.validate_removable_target_identity_lock(lock))

        # Target replaced with different serial at same /dev/disk4 path MUST fail rescan
        comp = rwi.rescan_and_compare_target_identity(lock, _scan_payload([usb_b]))
        self.assertFalse(comp["match"])
        self.assertTrue(comp["drift_detected"])

    def test_write_plan_blocks_system_disk_and_insufficient_capacity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "large.img"
            img.write_bytes(b"X" * 4096)

            with patch.object(
                usb_creator,
                "build_drive_safety_payload",
                return_value={
                    "drive": {
                        "root": "/dev/disk0",
                        "total_gb": 500.0,
                        "eligible_for_dry_run": False,
                        "eligible_for_future_write": False,
                        "warnings": ["target-is-system-disk"],
                    },
                },
            ):
                plan = usb_creator.build_write_plan_payload("/dev/disk0", str(img))
            self.assertTrue(plan["blocked"])
            self.assertFalse(plan["eligible"])

            # Insufficient capacity (image 16 GB > drive 4 GB) in write-plan audit
            with patch.object(
                usb_creator,
                "build_drive_safety_payload",
                return_value={
                    "drive": {
                        "root": "/dev/disk4",
                        "total_size_gb": 4.0,
                        "free_size_gb": 4.0,
                        "is_removable_or_external": True,
                        "eligible_for_dry_run": True,
                        "eligible_for_future_write": True,
                        "warnings": [],
                    },
                },
            ):
                with patch.object(
                    usb_creator,
                    "build_image_inspection_payload",
                    return_value={
                        "image": {
                            "exists": True,
                            "supported": True,
                            "size_bytes": 16 * 1024**3,
                            "sha256": "a" * 64,
                            "extension": ".iso",
                        }
                    },
                ):
                    cap_plan = usb_creator.build_write_plan_audit_payload(
                        "/dev/disk4", str(img)
                    )
            self.assertFalse(cap_plan["eligible"])

    def test_blocks_raw_devices_in_qemu_untrusted_catalog_bad_drivers_and_mobile_attacks(
        self,
    ) -> None:
        # Raw block paths refused by QEMU/OVMF verifier
        for bad in ("/dev/disk0", "/dev/rdisk2", r"\\.\PHYSICALDRIVE0"):
            with self.assertRaises(qemu_verify.BootVerificationError):
                qemu_verify.validate_regular_image_path(Path(bad))

        # Corrupt / untrusted catalog URL rejected
        raw_cat = json.loads(
            (REPO_ROOT / "catalog" / "os_image_catalog.json").read_text(
                encoding="utf-8"
            )
        )
        evil_cat = copy.deepcopy(raw_cat)
        evil_cat["entries"][0][
            "official_checksum_source_url"
        ] = "https://untrusted.example.invalid/hash.txt"
        with self.assertRaises(cat.CatalogValidationError):
            cat.validate_catalog_data(evil_cat)

        # Symlinked driver directory rejected
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "drivers"
            real.mkdir()
            sym = root / "sym_drivers"
            sym.symlink_to(real)
            with self.assertRaises(omni.DriverInspectionError):
                omni.inspect_omnidriver_readiness(sym, ["PCI\\VEN_8086&DEV_1234"])

        # Mobile pairing adversarial checks: expired, revoked, write attempt, tampered plan, duplicate replay
        session, secret = mobile.create_session(
            "desk-host", ttl_seconds=120, now_unix=5000
        )
        env = mobile.sign_plan_envelope(
            session.session_id, secret, "b" * 64, "plan:propose", "nonce-a", 5010
        )
        self.assertTrue(
            mobile.verify_plan_envelope(session, secret, env, 5020)["accepted"]
        )
        self.assertEqual(
            mobile.verify_plan_envelope(session, secret, env, 5021)["failure_code"],
            "duplicate_execution_request",
        )
        bad_env = dict(env, plan_sha256="c" * 64, nonce="nonce-b")
        self.assertEqual(
            mobile.verify_plan_envelope(session, secret, bad_env, 5022)["failure_code"],
            "tampered_recovery_plan",
        )
        write_env = mobile.sign_plan_envelope(
            session.session_id, secret, "b" * 64, "format_media", "nonce-c", 5023
        )
        self.assertEqual(
            mobile.verify_plan_envelope(session, secret, write_env, 5024)[
                "failure_code"
            ],
            "unauthorized_mobile_request",
        )
        fresh = mobile.sign_plan_envelope(
            session.session_id, secret, "b" * 64, "plan:read", "nonce-d", 5025
        )
        self.assertEqual(
            mobile.verify_plan_envelope(session, secret, fresh, 9999)["failure_code"],
            "expired_mobile_pairing",
        )
        session.revoked = True
        self.assertEqual(
            mobile.verify_plan_envelope(session, secret, fresh, 5026)["failure_code"],
            "pairing_revoked",
        )


if __name__ == "__main__":
    unittest.main()
