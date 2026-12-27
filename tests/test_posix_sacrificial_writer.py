"""Tests for the Linux/macOS sacrificial-drive writer (write_posix_sacrificial_drive.py).

Unit tests inject the live-scan, source-location and device functions. The
loop-device test (root + Linux + losetup only) exercises the real exclusive
block-device open, raw write and full read-back against a disposable loop
device; it never touches a physical disk.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))

import capture_linux_drive_evidence as linux_evidence  # noqa: E402
import capture_macos_drive_evidence as macos_evidence  # noqa: E402
import write_posix_sacrificial_drive as writer  # noqa: E402
from write_windows_sacrificial_drive import (  # noqa: E402
    UNLOCK_ENV,
    UNLOCK_VALUE,
    WriteGateError,
    WriteInterruptedError,
    expected_authorization,
)

COMMIT = "a" * 39 + "b"
TARGET = "/dev/sdb"
UNLOCKED = {UNLOCK_ENV: UNLOCK_VALUE}


def lsblk_payload(*, serial="USB123", size=16 * 1024**2, mounts=None, rm=1):
    return {
        "blockdevices": [
            {
                "name": "sdb",
                "kname": "sdb",
                "path": TARGET,
                "type": "disk",
                "size": size,
                "rm": rm,
                "ro": 0,
                "tran": "usb",
                "serial": serial,
                "wwn": None,
                "model": "Sacrificial USB",
                "mountpoint": None,
                "mountpoints": mounts or [],
                "children": [],
            }
        ]
    }


def linux_receipt(**kwargs):
    return linux_evidence.build_receipt(
        target=TARGET,
        lsblk_payload=lsblk_payload(**kwargs),
        source_commit=COMMIT,
        evidence_source="live",
    )


def fresh_from(payload):
    return lambda target: linux_evidence.normalize(
        linux_evidence.find_node(payload, target), target
    )


class MemoryDevice(io.BytesIO):
    """A seekable in-memory stand-in for a raw device of fixed size."""

    def __init__(self, size, corrupt_at=None, fail_after=None):
        super().__init__(b"\0" * size)
        self.size, self.corrupt_at, self.fail_after = size, corrupt_at, fail_after
        self.written = 0

    def write(self, data):
        if self.fail_after is not None and self.written + len(data) > self.fail_after:
            raise OSError(5, "simulated I/O error")
        if self.tell() + len(data) > self.size:
            raise OSError(28, "no space left on device")
        n = super().write(data)
        self.written += n
        if self.corrupt_at is not None and self.written > self.corrupt_at:
            pos = self.tell()
            # Flip the byte, so the corruption is real whatever was written there.
            with self.getbuffer() as view:
                original = view[self.corrupt_at]
            self.seek(self.corrupt_at)
            super().write(bytes([original ^ 0xFF]))
            self.seek(pos)
            self.corrupt_at = None
        return n

    def fileno(self):
        raise io.UnsupportedOperation


class PosixWriterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.image = self.tmp / "arcwyre.iso"
        self.image.write_bytes(
            os.urandom(512 * 1000 + 512 * 7)
        )  # 2 chunks, block aligned
        self.sha = hashlib.sha256(self.image.read_bytes()).hexdigest()
        self.receipt = linux_receipt()
        self.platform = writer.PLATFORMS[linux_evidence.SCHEMA_VERSION]
        disk = self.receipt["disk"]
        self.auth = expected_authorization(
            TARGET, disk["identity_sha256"], disk["size_bytes"], self.sha
        )
        self.output = self.tmp / "receipt.json"

    def run_write(self, **overrides):
        device = overrides.pop("device", None) or MemoryDevice(16 * 1024**2)
        self.device = device

        class Ctx:
            def __enter__(s):
                return device

            def __exit__(s, *a):
                return False

        args = dict(
            evidence=self.receipt,
            platform=self.platform,
            image_path=self.image,
            target=TARGET,
            authorization=self.auth,
            source_commit=COMMIT,
            output=self.output,
            execute=True,
            environment=UNLOCKED,
            is_root=True,
            fresh_disk=fresh_from(lsblk_payload()),
            source_disks=lambda p: {"/dev/sda"},
            block_size=lambda d: 512,
            open_device=lambda t, n: Ctx(),
        )
        args.update(overrides)
        return writer.run_write(**args)

    # --- positive -------------------------------------------------------------

    def test_verified_write_produces_readback_receipt(self):
        receipt = self.run_write()
        self.assertTrue(receipt["verification_passed"])
        self.assertEqual(receipt["bytes_written"], self.image.stat().st_size)
        self.assertEqual(receipt["readback_sha256"], self.sha)
        self.assertEqual(receipt["platform"], "linux")
        self.assertFalse(receipt["hardware_validated"])
        self.assertEqual(
            json.loads(self.output.read_text())["receipt_sha256"],
            receipt["receipt_sha256"],
        )
        self.assertDigestCoversWholeReceipt(json.loads(self.output.read_text()))
        self.assertEqual(
            self.device.getvalue()[: len(self.image.read_bytes())],
            self.image.read_bytes(),
        )
        # Never writes past the byte cap.
        self.assertEqual(self.device.written, self.image.stat().st_size)

    def test_load_accepts_clean_live_linux_receipt(self):
        path = self.tmp / "ev.json"
        path.write_text(json.dumps(self.receipt))
        evidence, platform = writer.load_drive_evidence(path)
        self.assertEqual(platform["name"], "linux")

    # --- evidence gates ---------------------------------------------------------

    def load_mutated(self, mutate):
        r = json.loads(json.dumps(self.receipt))
        mutate(r)
        path = self.tmp / "ev.json"
        path.write_text(json.dumps(r))
        return path

    def test_rejects_tampered_fixture_blocked_and_windows_receipts(self):
        cases = {
            "tampered digest": lambda r: r["disk"].update(size_bytes=1),
            "fixture": lambda r: r.update(evidence_source="fixture"),
            "unknown schema": lambda r: r.update(
                schema_version="bws.physical-drive-evidence/v1"
            ),
        }
        for name, mutate in cases.items():
            with self.subTest(name), self.assertRaises(WriteGateError):
                writer.load_drive_evidence(self.load_mutated(mutate))
        blocked = linux_receipt(mounts=["/media/usb"])
        path = self.tmp / "blocked.json"
        path.write_text(json.dumps(blocked))
        with self.assertRaisesRegex(WriteGateError, "blocks writing"):
            writer.load_drive_evidence(path)

    def test_fixture_receipt_with_valid_digest_is_rejected(self):
        fixture = linux_evidence.build_receipt(
            target=TARGET,
            lsblk_payload=lsblk_payload(),
            source_commit=COMMIT,
            evidence_source="fixture",
        )
        path = self.tmp / "fixture.json"
        path.write_text(json.dumps(fixture))
        with self.assertRaisesRegex(WriteGateError, "Fixture"):
            writer.load_drive_evidence(path)

    # --- request gates ------------------------------------------------------------

    def assert_blocked(self, pattern, **overrides):
        with self.assertRaisesRegex(WriteGateError, pattern):
            self.run_write(**overrides)
        self.assertFalse(
            self.output.exists(), "no write receipt may exist for a refused request"
        )

    def test_request_gates(self):
        self.assert_blocked("does not match the evidence", target="/dev/sdc")
        self.assert_blocked("unlock", environment={})
        self.assert_blocked("40-character", source_commit="abc")
        self.assert_blocked("authorization phrase", authorization="I AUTHORIZE")
        self.assert_blocked("--execute", execute=False)
        self.assert_blocked("root", is_root=False)
        self.assert_blocked("block size", block_size=lambda d: 4096 * 1024)

    def test_identity_capacity_and_mount_changes_on_rescan_block(self):
        self.assert_blocked(
            "identity does not match",
            fresh_disk=fresh_from(lsblk_payload(serial="OTHER")),
        )
        self.assert_blocked(
            "identity", fresh_disk=fresh_from(lsblk_payload(size=32 * 1024**2))
        )
        self.assert_blocked(
            "blocks writing", fresh_disk=fresh_from(lsblk_payload(mounts=["/mnt"]))
        )

    def test_source_on_target_or_unproven_blocks(self):
        self.assert_blocked("same physical device", source_disks=lambda p: {TARGET})
        self.assert_blocked("not proven", source_disks=lambda p: set())

        def unknown(p):
            raise WriteGateError(
                "Cannot prove which physical disk holds the source image."
            )

        self.assert_blocked("Cannot prove", source_disks=unknown)

    def test_image_larger_than_target_blocks(self):
        big = linux_receipt(size=1024)
        self.receipt = big
        disk = big["disk"]
        self.auth = expected_authorization(
            TARGET, disk["identity_sha256"], disk["size_bytes"], self.sha
        )
        self.assert_blocked(
            "larger than the target", fresh_disk=fresh_from(lsblk_payload(size=1024))
        )

    def test_image_changed_after_authorization_blocks_before_raw_open(self):
        opened = []
        calls = {"n": 0}

        def swapping_sources(p):
            calls["n"] += 1
            if calls["n"] == 2:  # right before raw open
                self.image.write_bytes(os.urandom(self.image.stat().st_size))
            return {"/dev/sda"}

        with self.assertRaisesRegex(WriteGateError, "changed after authorization"):
            self.run_write(
                source_disks=swapping_sources, open_device=lambda t, n: opened.append(t)
            )
        self.assertEqual(opened, [])

    def test_image_swapped_during_write_is_not_reported_verified(self):
        original = self.image.read_bytes()
        swapped = os.urandom(len(original))

        class SwapOnOpen:
            def __init__(s, image):
                s.image = image

            def __enter__(s):
                s.image.write_bytes(swapped)  # after every pre-write check passed
                return MemoryDevice(16 * 1024**2)

            def __exit__(s, *a):
                return False

        with self.assertRaisesRegex(WriteInterruptedError, "authorized source"):
            self.run_write(open_device=lambda t, n: SwapOnOpen(self.image))
        failure = json.loads(self.output.read_text())
        self.assertEqual(failure["failure_stage"], "authorized-source-mismatch")
        self.assertFalse(failure["verification_passed"])

    # --- interrupted / corrupted writes ------------------------------------------

    def test_interrupted_write_retains_failure_receipt(self):
        with self.assertRaises(WriteInterruptedError):
            self.run_write(device=MemoryDevice(16 * 1024**2, fail_after=100_000))
        failure = json.loads(self.output.read_text())
        self.assertEqual(failure["classification"], "hardware-write-interrupted")
        self.assertFalse(failure["verification_passed"])
        self.assertFalse(failure["resume_allowed"])
        self.assertEqual(failure["platform"], "linux")
        self.assertDigestCoversWholeReceipt(failure)

    def assertDigestCoversWholeReceipt(self, receipt):
        # receipt_sha256 must be computed after every field (including platform) is set.
        body = dict(receipt)
        digest = body.pop("receipt_sha256")
        self.assertEqual(writer.sha256_payload(body), digest)

    def test_corrupted_readback_fails_verification(self):
        with self.assertRaisesRegex(WriteInterruptedError, "read-back SHA-256"):
            self.run_write(device=MemoryDevice(16 * 1024**2, corrupt_at=1000))
        self.assertEqual(
            json.loads(self.output.read_text())["failure_stage"], "readback-verify"
        )


class SourceLocationTests(unittest.TestCase):
    def test_linux_partition_resolves_to_whole_disk(self):
        with tempfile.TemporaryDirectory() as root:
            sys_root = Path(root)
            part = sys_root / "devices" / "pci0" / "block" / "sdb" / "sdb1"
            part.mkdir(parents=True)
            (part / "partition").write_text("1\n")
            (sys_root / "dev" / "block").mkdir(parents=True)
            os.symlink(part, sys_root / "dev" / "block" / "8:17")
            self.assertEqual(
                writer.linux_whole_disk_for_dev(os.makedev(8, 17), sys_root), "/dev/sdb"
            )
            whole = sys_root / "devices" / "pci0" / "block" / "sdc"
            whole.mkdir(parents=True)
            os.symlink(whole, sys_root / "dev" / "block" / "8:32")
            self.assertEqual(
                writer.linux_whole_disk_for_dev(os.makedev(8, 32), sys_root), "/dev/sdc"
            )

    def test_linux_virtual_and_stacked_sources_fail_closed(self):
        with self.assertRaisesRegex(WriteGateError, "virtual filesystem"):
            writer.linux_whole_disk_for_dev(os.makedev(0, 40))
        with tempfile.TemporaryDirectory() as root:
            sys_root = Path(root)
            dm = sys_root / "devices" / "virtual" / "block" / "dm-0"
            dm.mkdir(parents=True)
            (sys_root / "dev" / "block").mkdir(parents=True)
            os.symlink(dm, sys_root / "dev" / "block" / "253:0")
            with self.assertRaisesRegex(WriteGateError, "not proven"):
                writer.linux_whole_disk_for_dev(os.makedev(253, 0), sys_root)

    def test_macos_apfs_volume_resolves_to_physical_store_disks(self):
        infos = {
            "/dev/disk3s5": {
                "APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}],
                "ParentWholeDisk": "disk3",
            },
            "disk0s2": {"ParentWholeDisk": "disk0"},
            "/dev/disk4s1": {"ParentWholeDisk": "disk4"},
        }
        self.assertEqual(
            writer.macos_whole_disks_for_device("/dev/disk3s5", infos.__getitem__),
            {"/dev/disk0"},
        )
        self.assertEqual(
            writer.macos_whole_disks_for_device("/dev/disk4s1", infos.__getitem__),
            {"/dev/disk4"},
        )
        with self.assertRaises(WriteGateError):
            writer.macos_whole_disks_for_device("map auto_home", infos.__getitem__)
        with self.assertRaises(WriteGateError):
            writer.assert_source_target_distinct({"/dev/disk4"}, "/dev/disk4")

    def test_macos_receipt_schema_is_supported(self):
        self.assertIn(macos_evidence.SCHEMA_VERSION, writer.PLATFORMS)


@unittest.skipUnless(
    sys.platform.startswith("linux")
    and hasattr(os, "geteuid")
    and os.geteuid() == 0
    and shutil.which("losetup"),
    "needs root and losetup on Linux",
)
class LoopDeviceTests(unittest.TestCase):
    """Real block-device I/O against a disposable loop device (never a physical disk)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        backing = self.tmp / "disk.img"
        backing.write_bytes(b"\0" * (8 * 1024**2))
        proc = subprocess.run(
            ["losetup", "-f", "--show", str(backing)], capture_output=True, text=True
        )
        if proc.returncode != 0:
            self.skipTest(f"losetup unavailable: {proc.stderr.strip()}")
        self.loop = proc.stdout.strip()
        self.addCleanup(subprocess.run, ["losetup", "-d", self.loop])

    def test_exclusive_open_write_and_full_readback(self):
        image = self.tmp / "img.bin"
        image.write_bytes(os.urandom(512 * 5000))
        with writer.open_posix_raw_device(self.loop, "linux") as stream:
            result = writer.write_and_verify(
                image_path=image, target_stream=stream, byte_cap=image.stat().st_size
            )
        self.assertTrue(result["verification_passed"])
        with open(self.loop, "rb") as raw:
            self.assertEqual(raw.read(image.stat().st_size), image.read_bytes())

    def test_exclusive_open_refuses_mounted_device(self):
        if not shutil.which("mkfs.vfat") and not shutil.which("mkfs.ext4"):
            self.skipTest("no mkfs available")
        mkfs = ["mkfs.ext4", "-q", "-F"] if shutil.which("mkfs.ext4") else ["mkfs.vfat"]
        subprocess.run(mkfs + [self.loop], check=True, capture_output=True)
        mnt = self.tmp / "mnt"
        mnt.mkdir()
        if (
            subprocess.run(
                ["mount", self.loop, str(mnt)], capture_output=True
            ).returncode
            != 0
        ):
            self.skipTest("mount not permitted here")
        self.addCleanup(subprocess.run, ["umount", str(mnt)])
        with self.assertRaisesRegex(WriteGateError, "exclusively"):
            writer.open_posix_raw_device(self.loop, "linux")


if __name__ == "__main__":
    unittest.main()
