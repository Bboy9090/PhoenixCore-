import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = (
    Path(__file__).parents[1]
    / "scripts"
    / "hardware"
    / "capture_macos_drive_evidence.py"
)
SPEC = importlib.util.spec_from_file_location(
    "capture_macos_drive_evidence", MODULE_PATH
)
MOD = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MOD)


def make_disk_info(
    *,
    target="/dev/disk2",
    internal=False,
    external=True,
    removable=True,
    system_image=False,
    bus_protocol="USB",
    size=32 * 1024**3,
    virtual_or_physical="Physical",
    writable_media=True,
    disk_uuid=None,
    mount_point="",
):
    return {
        "DeviceIdentifier": Path(target).name,
        "DeviceNode": target,
        "WholeDisk": True,
        "Internal": internal,
        "External": external,
        "Removable": removable,
        "RemovableMedia": removable,
        "SystemImage": system_image,
        "BusProtocol": bus_protocol,
        "TotalSize": size,
        "DeviceBlockSize": 512,
        "MediaName": "SanDisk USB 3.2",
        "IORegistryEntryName": "SanDisk USB 3.2 Media",
        "VirtualOrPhysical": virtual_or_physical,
        "WritableMedia": writable_media,
        "Writable": writable_media,
        "DiskUUID": disk_uuid,
        "MountPoint": mount_point,
    }


class TestMacOSDriveEvidence(unittest.TestCase):
    def test_accepts_unmounted_external_usb_with_hardware_serial(self):
        receipt = MOD.build_receipt(
            target="/dev/disk2",
            disk_info=make_disk_info(),
            hardware_serial="USB_SER_001",
            source_commit="a" * 40,
            evidence_source="fixture",
        )
        self.assertEqual(
            receipt["schema_version"], "bws.macos-physical-drive-evidence/v1"
        )
        self.assertTrue(receipt["disk"]["write_candidate"])
        self.assertEqual(receipt["disk"]["serial_number"], "USB_SER_001")
        self.assertIsNotNone(receipt["disk"]["stable_identity_sha256"])
        self.assertEqual(receipt["bytes_written"], 0)
        self.assertFalse(receipt["physical_write_attempted"])
        self.assertEqual(
            receipt["next_required_action"],
            "macos-writer-remains-locked-pending-separate-executor-qualification",
        )

    def test_rejects_partition_and_rdisk_paths(self):
        for bad in ["/dev/disk2s1", "/dev/rdisk2", "/tmp/disk2.img", "disk2"]:
            with self.assertRaises(MOD.EvidenceError):
                MOD.parse_target(bad)

    def test_blocks_internal_disk0_with_apfs_root_mount_even_when_system_image_false(
        self,
    ):
        all_disks = {
            "AllDisksAndPartitions": [
                {
                    "DeviceIdentifier": "disk0",
                    "Partitions": [
                        {"DeviceIdentifier": "disk0s2", "Content": "Apple_APFS"}
                    ],
                },
                {
                    "DeviceIdentifier": "disk1",
                    "APFSPhysicalStores": [{"DeviceIdentifier": "disk0s2"}],
                    "APFSVolumes": [
                        {"DeviceIdentifier": "disk1s4s1", "MountPoint": "/"}
                    ],
                },
            ]
        }
        receipt = MOD.build_receipt(
            target="/dev/disk0",
            disk_info=make_disk_info(
                target="/dev/disk0",
                internal=True,
                external=False,
                removable=False,
                system_image=False,
                bus_protocol="PCI-Express",
            ),
            all_disks_data=all_disks,
            hardware_serial="NVME001",
            source_commit="b" * 40,
            evidence_source="fixture",
        )
        reasons = receipt["disk"]["write_block_reasons"]
        self.assertFalse(receipt["disk"]["write_candidate"])
        self.assertIn("target-is-internal-disk", reasons)
        self.assertIn("target-is-system-disk", reasons)

    def test_blocks_external_macos_boot_ssd(self):
        all_disks = {
            "AllDisksAndPartitions": [
                {
                    "DeviceIdentifier": "disk4",
                    "Partitions": [
                        {"DeviceIdentifier": "disk4s1", "Content": "Apple_APFS"}
                    ],
                },
                {
                    "DeviceIdentifier": "disk5",
                    "APFSPhysicalStores": [{"DeviceIdentifier": "disk4s1"}],
                    "APFSVolumes": [
                        {
                            "DeviceIdentifier": "disk5s1",
                            "MountPoint": "/System/Volumes/Data",
                        }
                    ],
                },
            ]
        }
        receipt = MOD.build_receipt(
            target="/dev/disk4",
            disk_info=make_disk_info(
                target="/dev/disk4",
                internal=False,
                external=True,
                removable=False,
                system_image=False,
                bus_protocol="USB",
            ),
            all_disks_data=all_disks,
            hardware_serial="EXTBOOT9",
            source_commit="c" * 40,
            evidence_source="fixture",
        )
        self.assertFalse(receipt["disk"]["write_candidate"])
        self.assertIn("target-is-system-disk", receipt["disk"]["write_block_reasons"])

    def test_blocks_mounted_virtual_readonly_and_missing_identity(self):
        mounted = MOD.build_receipt(
            target="/dev/disk2",
            disk_info=make_disk_info(),
            all_disks_data={
                "AllDisksAndPartitions": [
                    {
                        "DeviceIdentifier": "disk2",
                        "Partitions": [
                            {
                                "DeviceIdentifier": "disk2s1",
                                "MountPoint": "/Volumes/USB",
                            }
                        ],
                    }
                ]
            },
            hardware_serial="USB1",
            source_commit="d" * 40,
            evidence_source="fixture",
        )
        self.assertFalse(mounted["disk"]["write_candidate"])
        self.assertIn(
            "target-or-child-partition-is-mounted",
            mounted["disk"]["write_block_reasons"],
        )

        virtual = MOD.build_receipt(
            target="/dev/disk2",
            disk_info=make_disk_info(
                virtual_or_physical="Virtual", bus_protocol="Disk Image"
            ),
            hardware_serial="VIRT1",
            source_commit="d" * 40,
            evidence_source="fixture",
        )
        self.assertFalse(virtual["disk"]["write_candidate"])
        self.assertIn("target-is-virtual-disk", virtual["disk"]["write_block_reasons"])

        readonly = MOD.build_receipt(
            target="/dev/disk2",
            disk_info=make_disk_info(
                writable_media=False, bus_protocol="Secure Digital"
            ),
            hardware_serial="SD1",
            source_commit="d" * 40,
            evidence_source="fixture",
        )
        self.assertFalse(readonly["disk"]["write_candidate"])
        self.assertIn("target-is-read-only", readonly["disk"]["write_block_reasons"])

        no_id = MOD.build_receipt(
            target="/dev/disk2",
            disk_info=make_disk_info(disk_uuid=None),
            hardware_serial=None,
            source_commit="d" * 40,
            evidence_source="fixture",
        )
        self.assertFalse(no_id["disk"]["write_candidate"])
        self.assertIn(
            "stable-device-identity-missing", no_id["disk"]["write_block_reasons"]
        )

    def test_live_host_disk0_smoke_check_blocks_safely(self):
        if sys.platform != "darwin":
            self.skipTest("macOS host required for live /dev/disk0 check")
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "disk0.json"
            disk_info, all_disks, hw_serial = MOD.query_macos_disk("/dev/disk0")
            receipt = MOD.build_receipt(
                target="/dev/disk0",
                disk_info=disk_info,
                all_disks_data=all_disks,
                hardware_serial=hw_serial,
                source_commit="e" * 40,
                evidence_source="live",
            )
            MOD.write_atomic(receipt, out)
            loaded = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(loaded["hardware_observed"])
            self.assertFalse(loaded["physical_write_attempted"])
            self.assertEqual(loaded["bytes_written"], 0)
            self.assertFalse(loaded["disk"]["write_candidate"])
            self.assertIn(
                "target-is-internal-disk", loaded["disk"]["write_block_reasons"]
            )
            self.assertIn(
                "target-is-system-disk", loaded["disk"]["write_block_reasons"]
            )


if __name__ == "__main__":
    unittest.main()
