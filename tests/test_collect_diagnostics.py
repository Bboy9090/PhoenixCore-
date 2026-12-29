"""Diagnostics collector: parsing per platform, health verdicts, serial redaction."""

from __future__ import annotations

import json
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
import collect_diagnostics as diag  # noqa: E402

LSBLK = json.dumps(
    {
        "blockdevices": [
            {
                "name": "sda",
                "size": "500107862016",
                "type": "disk",
                "model": "Samsung SSD 860 ",
                "serial": "S3Z9NB0K123456",
                "tran": "sata",
                "rota": "0",
                "rm": "0",
            },
            {
                "name": "nvme0n1",
                "size": "1000204886016",
                "type": "disk",
                "model": "WD Blue SN570",
                "serial": "21234X800123",
                "tran": "nvme",
                "rota": "0",
                "rm": "0",
            },
            {
                "name": "sdb",
                "size": "32010928128",
                "type": "disk",
                "model": "Flash Disk",
                "serial": None,
                "tran": "usb",
                "rota": "0",
                "rm": "1",
            },
            {"name": "loop0", "size": "1000", "type": "loop"},
        ]
    }
)
SMART_SATA_FAILING = {
    "smart_status": {"passed": False},
    "temperature": {"current": 41},
    "power_on_time": {"hours": 31000},
    "ata_smart_attributes": {
        "table": [
            {"id": 5, "raw": {"value": 120}},
            {"id": 197, "raw": {"value": 8}},
            {"id": 198, "raw": {"value": 0}},
        ]
    },
}
SMART_NVME_WORN = {
    "smart_status": {"passed": True},
    "temperature": {"current": 38},
    "nvme_smart_health_information_log": {
        "critical_warning": 0,
        "percentage_used": 93,
        "media_errors": 0,
        "available_spare": 100,
    },
}
SMART_UNSUPPORTED = {
    "smartctl": {
        "messages": [{"string": "/dev/sdb: Unknown USB bridge", "severity": "error"}]
    }
}


def fake_runner(table: dict[str, tuple[int, str]]):
    def run(cmd: list[str]) -> tuple[int, str]:
        for key, value in table.items():
            if key in " ".join(cmd):
                return value
        return 1, ""

    return run


class VerdictTests(unittest.TestCase):
    def test_verdicts_follow_raw_values(self):
        self.assertEqual(
            diag.verdict(diag.smart_summary(SMART_SATA_FAILING))[0], "failing"
        )
        level, reasons = diag.verdict(diag.smart_summary(SMART_NVME_WORN))
        self.assertEqual(level, "attention")
        self.assertIn("93%", reasons[0])
        self.assertEqual(diag.verdict({"smart_passed": True})[0], "healthy")
        self.assertEqual(
            diag.verdict({"smart_passed": True, "reallocated_sectors": 3})[0],
            "attention",
        )
        self.assertEqual(diag.verdict({"os_health": "Unhealthy"})[0], "failing")
        self.assertEqual(diag.verdict(None)[0], "unknown")
        self.assertEqual(
            diag.verdict({"temperature_c": 40})[0],
            "unknown",
            "temperature alone is not a health status",
        )


class LinuxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "etc").mkdir()
        (root / "etc/os-release").write_text('PRETTY_NAME="Ubuntu 24.04 LTS"\n')
        (root / "proc").mkdir()
        (root / "proc/cpuinfo").write_text(
            "processor : 0\nmodel name : Intel(R) Core(TM) i7-8650U CPU @ 1.90GHz\n"
        )
        (root / "proc/meminfo").write_text("MemTotal:       16314416 kB\n")
        (root / "proc/uptime").write_text("3600.5 100.0\n")
        dmi = root / "sys/class/dmi/id"
        dmi.mkdir(parents=True)
        (dmi / "sys_vendor").write_text("Dell Inc.\n")
        (dmi / "product_name").write_text("Latitude 7490\n")
        (dmi / "bios_version").write_text("1.30.0\n")
        bat = root / "sys/class/power_supply/BAT0"
        bat.mkdir(parents=True)
        for name, value in {
            "type": "Battery",
            "capacity": "81",
            "cycle_count": "412",
            "energy_full": "45000000",
            "energy_full_design": "60000000",
            "status": "Discharging",
        }.items():
            (bat / name).write_text(value + "\n")
        ac = root / "sys/class/power_supply/AC"
        ac.mkdir(parents=True)
        (ac / "type").write_text("Mains\n")
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def test_linux_report(self):
        run = fake_runner(
            {
                "lsblk": (0, LSBLK),
                "/dev/sda": (4, json.dumps(SMART_SATA_FAILING)),
                "/dev/nvme0n1": (0, json.dumps(SMART_NVME_WORN)),
                "/dev/sdb": (2, json.dumps(SMART_UNSUPPORTED)),
            }
        )
        report = diag.collect("linux", run, self.root, smartctl="smartctl")
        self.assertEqual(report["host"]["model"], "Latitude 7490")
        self.assertEqual(report["host"]["memory_bytes"], 16314416 * 1024)
        self.assertEqual(report["host"]["uptime_seconds"], 3600)
        devices = {d["device"]: d for d in report["disks"]}
        self.assertEqual(set(devices), {"/dev/sda", "/dev/nvme0n1", "/dev/sdb"})
        self.assertEqual(devices["/dev/sda"]["verdict"], "failing")
        self.assertEqual(devices["/dev/sda"]["health"]["reallocated_sectors"], 120)
        self.assertEqual(devices["/dev/nvme0n1"]["verdict"], "attention")
        self.assertEqual(devices["/dev/sdb"]["verdict"], "unknown")
        self.assertIn(
            "Unknown USB bridge", devices["/dev/sdb"]["health"]["messages"][0]
        )
        self.assertTrue(devices["/dev/sda"]["serial"].startswith("sha256:"))
        self.assertNotIn("S3Z9NB0K123456", json.dumps(report))
        self.assertEqual(
            report["batteries"],
            [
                {
                    "name": "BAT0",
                    "charge_percent": 81,
                    "cycle_count": 412,
                    "health_percent": 75,
                    "status": "Discharging",
                }
            ],
        )
        self.assertEqual(report["tools_missing"], [])

    def test_serials_included_on_request_and_missing_smartctl_reported(self):
        run = fake_runner({"lsblk": (0, LSBLK)})
        report = diag.collect(
            "linux", run, self.root, include_serials=True, smartctl=""
        )
        self.assertIn("S3Z9NB0K123456", json.dumps(report))
        self.assertTrue(any("smartctl" in t for t in report["tools_missing"]))
        self.assertTrue(all(d["verdict"] == "unknown" for d in report["disks"]))

    def test_failed_drive_scan_is_reported_not_an_empty_healthy_list(self):
        for result in ((127, ""), (0, "not json")):
            run = fake_runner({"lsblk": result})
            report = diag.collect("linux", run, self.root, smartctl="")
            self.assertEqual(report["disks"], [])
            self.assertTrue(report["drive_scan_error"])

    def test_successful_scan_has_no_drive_scan_error(self):
        run = fake_runner({"lsblk": (0, LSBLK)})
        report = diag.collect("linux", run, self.root, smartctl="")
        self.assertIsNone(report["drive_scan_error"])

    def test_a_structured_smart_error_is_reported_per_drive(self):
        reply = json.dumps(
            {
                "smartctl": {
                    "exit_status": 2,
                    "messages": [
                        {"string": "Smartctl open device: failed", "severity": "error"}
                    ],
                }
            }
        )
        run = fake_runner({"lsblk": (0, LSBLK), "smartctl": (2, reply)})
        report = diag.collect("linux", run, self.root, smartctl="/usr/sbin/smartctl")
        for disk in report["disks"]:
            self.assertIn("open device", disk["smart_error"])
            self.assertIn("detailed SMART check failed", disk["verdict_reasons"][0])

    def test_a_failed_smart_check_is_reported_per_drive(self):
        run = fake_runner(
            {
                "lsblk": (0, LSBLK),
                "smartctl": (127, "Command timed out after 60 seconds"),
            }
        )
        report = diag.collect("linux", run, self.root, smartctl="/usr/sbin/smartctl")
        self.assertTrue(report["disks"])
        for disk in report["disks"]:
            self.assertIn("timed out", disk["smart_error"])
            self.assertIn("detailed SMART check failed", disk["verdict_reasons"][0])


class MacTests(unittest.TestCase):
    def test_macos_report(self):
        listing = plistlib.dumps({"WholeDisks": ["disk0", "disk4"]}).decode()
        info0 = plistlib.dumps(
            {
                "MediaName": "APPLE SSD AP0512Q",
                "TotalSize": 500277790720,
                "BusProtocol": "Apple Fabric",
                "SolidState": True,
                "Removable": False,
                "SMARTStatus": "Verified",
            }
        ).decode()
        info4 = plistlib.dumps(
            {
                "MediaName": "SanDisk Ultra",
                "TotalSize": 32010928128,
                "BusProtocol": "USB",
                "SolidState": True,
                "RemovableMedia": True,
                "SMARTStatus": "Not Supported",
            }
        ).decode()
        run = fake_runner(
            {
                "sw_vers": (0, "15.2\n"),
                "machdep.cpu.brand_string": (0, "Apple M2\n"),
                "hw.memsize": (0, "17179869184\n"),
                "hw.model": (0, "Mac14,2\n"),
                "list -plist physical": (0, listing),
                "info -plist disk0": (0, info0),
                "info -plist disk4": (0, info4),
            }
        )
        report = diag.collect("macos", run, smartctl="")
        self.assertEqual(report["host"]["model"], "Mac14,2")
        self.assertEqual(report["host"]["memory_bytes"], 17179869184)
        disks = {d["device"]: d for d in report["disks"]}
        self.assertEqual(disks["/dev/disk0"]["verdict"], "healthy")
        self.assertEqual(disks["/dev/disk4"]["verdict"], "unknown")

    def test_a_listed_drive_that_cannot_be_read_marks_the_scan_failed(self):
        listing = plistlib.dumps({"WholeDisks": ["disk0"]}).decode()
        run = fake_runner({"list -plist physical": (0, listing)})
        report = diag.collect("macos", run, smartctl="")
        self.assertEqual(report["disks"], [])
        self.assertIn("disk0", report["drive_scan_error"])


class WindowsTests(unittest.TestCase):
    def test_windows_report(self):
        disks = [
            {
                "DeviceId": "0",
                "FriendlyName": "NVMe KXG60ZNV512G",
                "SerialNumber": "Y9A0A01KTE",
                "Size": 512110190592,
                "BusType": "NVMe",
                "MediaType": "SSD",
                "HealthStatus": "Healthy",
                "Wear": 12,
                "Temperature": 36,
                "PowerOnHours": 9000,
                "ReadErrorsUncorrected": 0,
            },
            {
                "DeviceId": "1",
                "FriendlyName": "ST1000LM035",
                "SerialNumber": "WL1234",
                "Size": 1000204886016,
                "BusType": "SATA",
                "MediaType": "HDD",
                "HealthStatus": "Warning",
                "Wear": None,
                "Temperature": 44,
                "PowerOnHours": 30000,
                "ReadErrorsUncorrected": 17,
            },
        ]
        run = fake_runner(
            {
                "Win32_ComputerSystem": (
                    0,
                    json.dumps(
                        {
                            "Manufacturer": "LENOVO",
                            "Model": "20L7001UUS",
                            "TotalPhysicalMemory": 17045651456,
                        }
                    ),
                ),
                "Win32_Processor": (
                    0,
                    json.dumps({"Name": "Intel(R) Core(TM) i5-8350U"}),
                ),
                "Win32_OperatingSystem": (
                    0,
                    json.dumps(
                        {"Caption": "Microsoft Windows 11 Pro", "Version": "10.0.26100"}
                    ),
                ),
                "Win32_BIOS": (0, json.dumps({"SMBIOSBIOSVersion": "N22ET80W"})),
                "Get-PhysicalDisk": (0, json.dumps(disks)),
            }
        )
        report = diag.collect("windows", run, smartctl="")
        self.assertEqual(report["host"]["model"], "20L7001UUS")
        by_model = {d["model"]: d for d in report["disks"]}
        self.assertEqual(by_model["NVMe KXG60ZNV512G"]["verdict"], "healthy")
        self.assertEqual(by_model["ST1000LM035"]["verdict"], "attention")
        self.assertTrue(by_model["ST1000LM035"]["rotational"])


if __name__ == "__main__":
    unittest.main()
