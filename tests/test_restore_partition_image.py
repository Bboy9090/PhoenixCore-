"""Partition restore: guarded, partition-only, verified by read-back.

Everywhere: a fake partition that is a window inside a fake disk file, so the
tests prove bytes outside the partition never change, and every refusal.
Linux root: a loop device with two partitions. Windows administrator: a fixed
VHD with two partitions mounted without drive letters. No physical disk.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
sys.path.insert(0, str(ROOT / "tests"))
import restore_partition_image as rp  # noqa: E402

UNLOCK = {rp.UNLOCK_ENV: rp.UNLOCK_VALUE}
ID = "ab" * 32
MIB = 1024 * 1024


class WindowWriter(rp.TargetWriter):
    """A partition [base, base+size) inside a disk file."""

    def __init__(self, disk: Path, base: int, size: int, corrupt: bool = False):
        super().__init__(
            os.open(disk, os.O_RDWR | getattr(os, "O_BINARY", 0)), size, os.name == "nt"
        )
        self.base, self.corrupt = base, corrupt

    def write_at(self, offset, data):
        if offset + len(data) > self.size:
            raise AssertionError("wrote past the end of the partition")
        super().write_at(
            self.base + offset, data if not self.corrupt else bytes(len(data))
        )

    def read_at(self, offset, length):
        os.lseek(self.fd, self.base + offset, os.SEEK_SET)
        return os.read(self.fd, length)


def two_partition_mbr(
    p1_start: int, p1_sectors: int, p2_start: int, p2_sectors: int
) -> bytes:
    mbr = bytearray(512)
    mbr[440:444] = os.urandom(3) + b"\xa5"
    for slot, (start, count) in enumerate(
        ((p1_start, p1_sectors), (p2_start, p2_sectors))
    ):
        mbr[446 + 16 * slot : 462 + 16 * slot] = bytes(
            [0, 0xFE, 0xFF, 0xFF, 0xDA, 0xFE, 0xFF, 0xFF]
        ) + struct.pack("<II", start, count)
    mbr[510:512] = b"\x55\xaa"
    return bytes(mbr)


def FRESH(disk):  # a fresh scan that still matches the authorized drive
    return {"identity_sha256": ID, "write_candidate": True}


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.disk = self.tmp / "disk.raw"
        self.disk_bytes = os.urandom(12 * MIB)
        self.disk.write_bytes(self.disk_bytes)
        self.image = self.tmp / "part.img"
        self.payload = os.urandom(3 * MIB + 512)
        self.image.write_bytes(self.payload)
        self.sha = hashlib.sha256(self.payload).hexdigest()
        self.target, self.parent = "/dev/disk9s2", "/dev/disk9"
        self.phrase = rp.authorization_phrase(self.target, ID, self.sha)

    def go(self, **kw):
        args = dict(
            image=self.image,
            target=self.target,
            parent_disk=self.parent,
            identity_sha256=ID,
            authorization=self.phrase,
            environ=UNLOCK,
            open_target_fn=lambda t: WindowWriter(self.disk, 4 * MIB, 5 * MIB),
            fresh_disk_fn=FRESH,
        )
        args.update(kw)
        return rp.restore(**args)

    def test_writes_only_the_partition_and_verifies(self):
        receipt = self.go()
        after = self.disk.read_bytes()
        self.assertEqual(after[4 * MIB : 4 * MIB + len(self.payload)], self.payload)
        self.assertEqual(
            after[: 4 * MIB],
            self.disk_bytes[: 4 * MIB],
            "bytes before the partition changed",
        )
        self.assertEqual(
            after[4 * MIB + len(self.payload) :],
            self.disk_bytes[4 * MIB + len(self.payload) :],
            "bytes after the image changed",
        )
        self.assertTrue(receipt["readback_verified"])
        self.assertFalse(receipt["whole_disk_written"])
        self.assertEqual(receipt["bytes_written"], len(self.payload))

    def test_refusals_write_nothing(self):
        cases = [
            (dict(environ={}), "locked"),
            (dict(target="/dev/disk9"), "never a whole drive"),
            (
                dict(
                    target="/dev/disk8s1",
                    authorization=rp.authorization_phrase("/dev/disk8s1", ID, self.sha),
                ),
                "not a partition of",
            ),
            (
                dict(authorization=self.phrase.replace("I AUTHORIZE", "I authorize")),
                "does not match",
            ),
            (dict(identity_sha256="AB" * 32), "lowercase SHA-256"),
            (
                dict(
                    open_target_fn=lambda t: WindowWriter(self.disk, 4 * MIB, 2 * MIB)
                ),
                "larger than the partition",
            ),
        ]
        for kwargs, needle in cases:
            with self.subTest(needle), self.assertRaisesRegex(rp.RestoreError, needle):
                self.go(**kwargs)
            self.assertEqual(self.disk.read_bytes(), self.disk_bytes)
        odd = self.tmp / "odd.img"
        odd.write_bytes(b"x" * 1000)
        with self.assertRaisesRegex(rp.RestoreError, "512-byte"):
            self.go(image=odd)
        packed = self.tmp / "part.img.gz"
        packed.write_bytes(b"\x1f\x8b" + b"\x00" * 510)
        with self.assertRaisesRegex(rp.RestoreError, "expand"):
            self.go(image=packed)
        self.assertEqual(self.disk.read_bytes(), self.disk_bytes)

    def test_a_changed_or_blocked_drive_is_never_opened(self):
        opened = []

        def opener(t):
            opened.append(t)
            return WindowWriter(self.disk, 4 * MIB, 5 * MIB)

        for fresh, needle in (
            (
                {"identity_sha256": "c" * 64, "write_candidate": True},
                "no longer the drive",
            ),
            ({"identity_sha256": ID, "write_candidate": False}, "blocks writing"),
            (
                {"identity_sha256": ID, "write_candidate": True, "is_system": True},
                "system",
            ),
        ):
            with self.subTest(needle), self.assertRaisesRegex(rp.RestoreError, needle):
                self.go(open_target_fn=opener, fresh_disk_fn=lambda d, f=fresh: f)
        self.assertEqual(opened, [])
        self.assertEqual(self.disk.read_bytes(), self.disk_bytes)

    def test_bytes_appended_after_the_check_are_never_written(self):
        def opener(t):
            with self.image.open("ab") as handle:
                handle.write(b"\xee" * 512)
            return WindowWriter(self.disk, 4 * MIB, 5 * MIB)

        with self.assertRaisesRegex(rp.RestoreError, "changed size"):
            self.go(open_target_fn=opener)
        self.assertEqual(self.disk.read_bytes(), self.disk_bytes)

    def test_readback_mismatch_is_reported(self):
        with self.assertRaisesRegex(rp.RestoreError, "read-back does not match"):
            self.go(
                open_target_fn=lambda t: WindowWriter(
                    self.disk, 4 * MIB, 5 * MIB, corrupt=True
                )
            )

    def test_cli_phrase_and_lock(self):
        script = ROOT / "scripts" / "hardware" / "restore_partition_image.py"
        env = {k: v for k, v in os.environ.items() if k != rp.UNLOCK_ENV}
        phrase = subprocess.run(
            [
                sys.executable,
                str(script),
                "--image",
                str(self.image),
                "--target",
                self.target,
                "--parent-disk",
                self.parent,
                "--identity-sha256",
                ID,
                "--authorization",
                "x",
                "--phrase-only",
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertIn(self.phrase, phrase.stdout)
        locked = subprocess.run(
            [
                sys.executable,
                str(script),
                "--image",
                str(self.image),
                "--target",
                self.target,
                "--parent-disk",
                self.parent,
                "--identity-sha256",
                ID,
                "--authorization",
                self.phrase,
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertIn("locked", locked.stdout)


@unittest.skipUnless(
    sys.platform.startswith("linux")
    and hasattr(os, "geteuid")
    and os.geteuid() == 0
    and shutil.which("losetup"),
    "needs root and losetup",
)
class LoopRestoreTests(unittest.TestCase):
    def test_restore_into_loop_partition_leaves_the_rest_untouched(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        disk = tmp / "disk.img"
        p1, p2 = (2048, 8192), (12288, 8192)  # sectors: 4 MiB each
        content = bytearray(os.urandom(12 * MIB))
        content[:512] = two_partition_mbr(p1[0], p1[1], p2[0], p2[1])
        disk.write_bytes(bytes(content))
        proc = subprocess.run(
            ["losetup", "-f", "-P", "--show", str(disk)], capture_output=True, text=True
        )
        if proc.returncode != 0:
            self.skipTest(proc.stderr.strip())
        loop = proc.stdout.strip()
        self.addCleanup(subprocess.run, ["losetup", "-d", loop])
        part = loop + "p1"
        for _ in range(50):
            if Path(part).exists():
                break
            time.sleep(0.1)
        if not Path(part).exists():
            self.skipTest("no loop partition nodes")
        image = tmp / "p1.img"
        payload = os.urandom(3 * MIB)
        image.write_bytes(payload)
        phrase = rp.authorization_phrase(part, ID, hashlib.sha256(payload).hexdigest())

        holder = os.open(part, os.O_RDONLY | os.O_EXCL)
        try:
            with self.assertRaisesRegex(rp.RestoreError, "exclusively"):
                rp.restore(
                    image, part, loop, ID, phrase, environ=UNLOCK, fresh_disk_fn=FRESH
                )
        finally:
            os.close(holder)

        receipt = rp.restore(
            image, part, loop, ID, phrase, environ=UNLOCK, fresh_disk_fn=FRESH
        )
        self.assertTrue(receipt["readback_verified"])
        subprocess.run(["losetup", "-d", loop])
        after = disk.read_bytes()
        start = p1[0] * 512
        self.assertEqual(after[start : start + len(payload)], payload)
        self.assertEqual(after[:start], bytes(content[:start]), "MBR or gap changed")
        self.assertEqual(
            after[start + len(payload) :],
            bytes(content[start + len(payload) :]),
            "partition 2 or the rest changed",
        )


def _windows_admin() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


@unittest.skipUnless(_windows_admin(), "needs Windows as administrator")
class WindowsVhdRestoreTests(unittest.TestCase):
    def ps(self, script):
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_restore_into_vhd_partition_1(self):
        from test_capture_disk_image import vhd_exact_size, vhd_fixed_footer

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        size = vhd_exact_size(12 * MIB)
        p1, p2 = (2048, 6144), (10240, (size // 512) - 10240)
        content = bytearray(os.urandom(size))
        content[:512] = two_partition_mbr(p1[0], p1[1], p2[0], p2[1])
        vhd = tmp / "restore-test.vhd"
        vhd.write_bytes(bytes(content) + vhd_fixed_footer(size))
        quoted = str(vhd).replace("'", "''")
        self.ps(
            f"Mount-DiskImage -ImagePath '{quoted}' -StorageType VHD -NoDriveLetter | Out-Null"
        )
        mounted = True
        try:
            number = int(
                self.ps(f"(Get-DiskImage -ImagePath '{quoted}' | Get-Disk).Number")
            )
            self.assertEqual(
                int(self.ps(f"(Get-Disk -Number {number}).Size")),
                size,
                "not the test VHD",
            )
            part = rf"\\?\GLOBALROOT\Device\Harddisk{number}\Partition1"
            disk = rf"\\.\PHYSICALDRIVE{number}"
            image = tmp / "p1.img"
            payload = os.urandom(2 * MIB)
            image.write_bytes(payload)
            phrase = rp.authorization_phrase(
                part, ID, hashlib.sha256(payload).hexdigest()
            )
            receipt = rp.restore(
                image, part, disk, ID, phrase, environ=UNLOCK, fresh_disk_fn=FRESH
            )
            self.assertTrue(receipt["readback_verified"])
            self.ps(f"Dismount-DiskImage -ImagePath '{quoted}' | Out-Null")
            mounted = False
            after = vhd.read_bytes()[:size]
            start = p1[0] * 512
            self.assertEqual(after[start : start + len(payload)], payload)
            self.assertEqual(after[:start], bytes(content[:start]))
            self.assertEqual(
                after[start + len(payload) :], bytes(content[start + len(payload) :])
            )
        finally:
            if mounted:
                self.ps(f"Dismount-DiskImage -ImagePath '{quoted}' | Out-Null")


if __name__ == "__main__":
    unittest.main()
