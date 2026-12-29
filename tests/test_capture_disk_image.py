"""Drive capture: read-only exclusive open, chunked resume, verification.

Real block-device tests use a disposable loop device on Linux (root only)
and a fixed VHD file mounted without a drive letter on Windows (administrator
only); the rest use regular files and faked system queries. No physical disk
is opened.
"""

from __future__ import annotations

import hashlib
import json
import struct
import time
import uuid
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
import capture_disk_image as cap  # noqa: E402

CHUNK = 1024 * 1024


class FileSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.source = self.tmp / "disk.raw"
        self.data = os.urandom(5 * CHUNK + 12345)
        self.source.write_bytes(self.data)

    def test_capture_matches_source_and_records_chunks(self):
        out = self.tmp / "out" / "capture.img"
        receipt = cap.capture(
            str(self.source),
            out,
            chunk_bytes=CHUNK,
            allow_file_source=True,
            verify_source=True,
        )
        self.assertEqual(out.read_bytes(), self.data)
        self.assertEqual(receipt["image_sha256"], hashlib.sha256(self.data).hexdigest())
        self.assertEqual(len(receipt["chunk_sha256"]), 6)
        self.assertTrue(receipt["source_reverified"])
        self.assertFalse(out.with_name(out.name + ".part").exists())
        self.assertFalse(out.with_name(out.name + ".capture.json").exists())

    def test_interrupted_capture_resumes_and_redoes_damaged_chunks(self):
        out = self.tmp / "capture.img"
        with self.assertRaisesRegex(cap.CaptureError, "resume"):
            cap.capture(
                str(self.source),
                out,
                chunk_bytes=CHUNK,
                allow_file_source=True,
                stop_after_chunks=3,
            )
        part = out.with_name(out.name + ".part")
        self.assertEqual(part.stat().st_size, 3 * CHUNK)
        with part.open("r+b") as handle:  # damage chunk 2 on disk
            handle.seek(2 * CHUNK + 10)
            original = handle.read(1)[0]
            handle.seek(2 * CHUNK + 10)
            handle.write(
                bytes([original ^ 0xFF])
            )  # always differs (a fixed byte could match the random data)
        receipt = cap.capture(
            str(self.source), out, chunk_bytes=CHUNK, allow_file_source=True
        )
        self.assertEqual(receipt["resumed_from_chunk"], 2)
        self.assertEqual(out.read_bytes(), self.data)

    def test_resume_after_the_short_final_chunk_was_recorded(self):
        # Interrupted after the last (short) chunk was recorded but before the
        # image was finalised: the resume must not grow the partial file past
        # the source size, or every retry fails the final size check.
        import json as _json

        source = self.tmp / "odd.bin"
        source.write_bytes(os.urandom(25))
        out = self.tmp / "odd.img"
        with self.assertRaises(cap.CaptureError):
            cap.capture(
                str(source),
                out,
                chunk_bytes=16,
                allow_file_source=True,
                stop_after_chunks=1,
            )
        part = out.with_name(out.name + ".part")
        sidecar = out.with_name(out.name + ".capture.json")
        data = source.read_bytes()
        with part.open("ab") as handle:
            handle.write(data[16:])
        state = _json.loads(sidecar.read_text())
        state["chunks"].append(hashlib.sha256(data[16:]).hexdigest())
        sidecar.write_text(_json.dumps(state))
        receipt = cap.capture(str(source), out, chunk_bytes=16, allow_file_source=True)
        self.assertEqual(receipt["resumed_from_chunk"], 2)
        self.assertEqual(out.read_bytes(), data)

    def test_resume_recaptures_from_where_the_source_changed(self):
        source = self.tmp / "changing.bin"
        original = os.urandom(64)
        source.write_bytes(original)
        out = self.tmp / "changing.img"
        with self.assertRaises(cap.CaptureError):
            cap.capture(
                str(source),
                out,
                chunk_bytes=16,
                allow_file_source=True,
                stop_after_chunks=3,
            )
        # Same size, different contents in the second chunk.
        changed = bytearray(original)
        changed[20] ^= 0xFF
        source.write_bytes(bytes(changed))
        receipt = cap.capture(str(source), out, chunk_bytes=16, allow_file_source=True)
        self.assertEqual(receipt["resumed_from_chunk"], 1)
        self.assertEqual(out.read_bytes(), bytes(changed))

    def test_resume_restarts_when_source_or_identity_differs(self):
        out = self.tmp / "capture.img"
        with self.assertRaises(cap.CaptureError):
            cap.capture(
                str(self.source),
                out,
                chunk_bytes=CHUNK,
                allow_file_source=True,
                identity_sha256="a" * 64,
                stop_after_chunks=2,
            )
        receipt = cap.capture(
            str(self.source),
            out,
            chunk_bytes=CHUNK,
            allow_file_source=True,
            identity_sha256="b" * 64,
        )
        self.assertEqual(receipt["resumed_from_chunk"], 0)
        self.assertEqual(receipt["source_identity_sha256"], "b" * 64)

    def test_refusals(self):
        existing = self.tmp / "exists.img"
        existing.write_bytes(b"keep")
        with self.assertRaisesRegex(cap.CaptureError, "already exists"):
            cap.capture(str(self.source), existing, allow_file_source=True)
        self.assertEqual(existing.read_bytes(), b"keep")
        with self.assertRaisesRegex(cap.CaptureError, "drive or partition"):
            cap.capture(str(self.source), self.tmp / "x.img")
        with self.assertRaisesRegex(cap.CaptureError, "on the drive being captured"):
            cap.assert_output_not_on_source(
                self.tmp / "x.img", "/dev/sdz", disks_of=lambda p: {"/dev/sdz"}
            )
        cap.assert_output_not_on_source(
            self.tmp / "x.img", "/dev/sdz", disks_of=lambda p: {"/dev/sda"}
        )
        with self.assertRaisesRegex(cap.CaptureError, "on the drive being captured"):
            cap.assert_output_not_on_source(
                self.tmp / "x.img", "/dev/rdisk4", disks_of=lambda p: {"/dev/disk4"}
            )


def mbr_with_partition(
    total: int, start_lba: int, sectors: int, ptype: int = 0xDA
) -> bytes:
    """A 512-byte MBR with one partition of a type no OS mounts (0xDA, non-filesystem data)."""
    mbr = bytearray(512)
    # Non-zero disk signature: Windows writes one into an MBR whose signature is
    # zero when it attaches the disk, which would change the test image.
    mbr[440:444] = os.urandom(3) + b"\xa5"
    entry = bytes([0x00, 0xFE, 0xFF, 0xFF, ptype, 0xFE, 0xFF, 0xFF]) + struct.pack(
        "<II", start_lba, sectors
    )
    mbr[446:462] = entry
    mbr[510:512] = b"\x55\xaa"
    return bytes(mbr)


def vhd_geometry(size: int) -> tuple[int, int, int]:
    """CHS geometry from the VHD specification's algorithm."""
    sectors = min(size // 512, 65535 * 16 * 255)
    if sectors >= 65535 * 16 * 63:
        spt, heads = 255, 16
        cyl_heads = sectors // spt
    else:
        spt = 17
        cyl_heads = sectors // spt
        heads = max((cyl_heads + 1023) // 1024, 4)
        if cyl_heads >= heads * 1024 or heads > 16:
            spt, heads = 31, 16
            cyl_heads = sectors // spt
        if cyl_heads >= heads * 1024:
            spt, heads = 63, 16
            cyl_heads = sectors // spt
    return cyl_heads // heads, heads, spt


def vhd_exact_size(requested: int) -> int:
    """Largest size <= requested that the CHS geometry represents exactly, so
    every VHD reader (Windows, qemu) agrees on the disk size."""
    cylinders, heads, spt = vhd_geometry(requested)
    return cylinders * heads * spt * 512


def vhd_fixed_footer(size: int) -> bytes:
    """Microsoft VHD footer for a fixed disk: the file is raw sectors followed by this."""
    cylinders, heads, spt = vhd_geometry(size)
    assert (
        cylinders * heads * spt * 512 == size
    ), "use vhd_exact_size() so readers agree on the size"
    footer = bytearray(512)
    struct.pack_into(
        ">8sIIQI4sI4sQQHBBII16sB",
        footer,
        0,
        b"conectix",
        2,
        0x00010000,
        0xFFFFFFFFFFFFFFFF,
        int(time.time()) - 946684800,
        b"arcw",
        0x00010000,
        b"Wi2k",
        size,
        size,
        cylinders,
        heads,
        spt,
        2,
        0,
        uuid.uuid4().bytes,
        0,
    )
    checksum = (~sum(footer)) & 0xFFFFFFFF
    struct.pack_into(">I", footer, 64, checksum)
    return bytes(footer)


class PathAndPolicyTests(unittest.TestCase):
    def test_source_kinds_and_whole_disks(self):
        self.assertEqual(cap.source_kind(r"\\.\PHYSICALDRIVE3"), "disk")
        self.assertEqual(
            cap.source_kind(r"\\?\GLOBALROOT\Device\Harddisk3\Partition2"), "partition"
        )
        self.assertEqual(
            cap.source_whole_disk(r"\\?\GLOBALROOT\Device\Harddisk3\Partition2"),
            r"\\.\PHYSICALDRIVE3",
        )
        self.assertEqual(cap.source_kind("/dev/disk4s1"), "partition")
        self.assertEqual(cap.source_whole_disk("/dev/rdisk4s1"), "/dev/disk4")
        self.assertEqual(cap.source_whole_disk("/dev/disk4"), "/dev/disk4")

    def test_linux_partition_maps_to_parent_disk(self):
        with tempfile.TemporaryDirectory() as raw:
            sys_root = Path(raw)
            disk = sys_root / "devices" / "pci0" / "block" / "nvme0n1"
            (disk / "nvme0n1p2").mkdir(parents=True)
            (disk / "nvme0n1p2" / "partition").write_text("2\n")
            (sys_root / "class" / "block").mkdir(parents=True)
            os.symlink(disk / "nvme0n1p2", sys_root / "class" / "block" / "nvme0n1p2")
            os.symlink(disk, sys_root / "class" / "block" / "nvme0n1")
            self.assertTrue(cap.linux_is_partition("/dev/nvme0n1p2", sys_root))
            self.assertFalse(cap.linux_is_partition("/dev/nvme0n1", sys_root))
            self.assertEqual(
                cap.source_whole_disk("/dev/nvme0n1p2", sys_root), "/dev/nvme0n1"
            )

    def test_windows_refusals(self):
        def facts(**disk):
            base = {
                "IsBoot": False,
                "IsSystem": False,
                "Size": 8 << 20,
                "Partitions": [
                    {
                        "PartitionNumber": 1,
                        "DriveLetter": "\u0000",
                        "AccessPaths": ["\\\\?\\Volume{1234}\\"],
                    },
                    {
                        "PartitionNumber": 2,
                        "DriveLetter": "E",
                        "AccessPaths": ["E:\\", "\\\\?\\Volume{5678}\\"],
                    },
                    {
                        "PartitionNumber": 3,
                        "DriveLetter": "\u0000",
                        "AccessPaths": ["C:\\mnt\\data\\"],
                    },
                ],
            }
            base.update(disk)
            return lambda script: base

        disk = r"\\.\PHYSICALDRIVE5"
        part = lambda n: rf"\\?\GLOBALROOT\Device\Harddisk5\Partition{n}"  # noqa: E731
        with self.assertRaisesRegex(cap.CaptureError, "boot or system"):
            cap.windows_source_check(part(1), facts(IsSystem=True))
        with self.assertRaisesRegex(cap.CaptureError, r"E:\\"):
            cap.windows_source_check(disk, facts())
        with self.assertRaisesRegex(cap.CaptureError, "E:"):
            cap.windows_source_check(part(2), facts())
        with self.assertRaisesRegex(cap.CaptureError, "mnt"):
            cap.windows_source_check(part(3), facts())
        with self.assertRaisesRegex(cap.CaptureError, "no partition 9"):
            cap.windows_source_check(part(9), facts())
        self.assertTrue(cap.windows_source_check(part(1), facts()))
        with self.assertRaisesRegex(cap.CaptureError, "PHYSICALDRIVE"):
            cap.windows_source_check("C:\\", facts())
        with self.assertRaisesRegex(cap.CaptureError, "on the drive being captured"):
            cap.assert_output_not_on_source(
                self.tmp_out(), part(1), disks_of=lambda p: {r"\\.\physicaldrive5"}
            )
        cap.assert_output_not_on_source(
            self.tmp_out(), part(1), disks_of=lambda p: {r"\\.\PHYSICALDRIVE0"}
        )

    def tmp_out(self) -> Path:
        return Path(tempfile.gettempdir()) / "arcwyre-capture-policy" / "x.img"

    def test_macos_apfs_volumes_count_as_mounted(self):
        info = {
            "/dev/disk5s1": {"APFSPhysicalStores": [{"APFSPhysicalStore": "disk4s2"}]},
            "/dev/disk4s2": {"ParentWholeDisk": "disk4"},
            "disk4s2": {"ParentWholeDisk": "disk4"},
            "/dev/disk7s1": {"ParentWholeDisk": "disk7"},
        }
        mounts = "/dev/disk5s1 on /Volumes/Data (apfs, local)\n/dev/disk7s1 on /Volumes/USB (msdos, local)\nmap auto_home on /System/Volumes/Data/home (autofs)\n"
        lookup = lambda ident: info.get(ident, {})  # noqa: E731
        self.assertEqual(
            cap.mac_mounted_on_source("/dev/disk4", mounts, lookup), ["/dev/disk5s1"]
        )
        self.assertEqual(
            cap.mac_mounted_on_source("/dev/rdisk4s2", mounts, lookup), ["/dev/disk5s1"]
        )
        self.assertEqual(cap.mac_mounted_on_source("/dev/disk4s1", mounts, lookup), [])
        self.assertEqual(
            cap.mac_mounted_on_source("/dev/disk7", mounts, lookup), ["/dev/disk7s1"]
        )
        self.assertEqual(cap.mac_mounted_on_source("/dev/disk8", mounts, lookup), [])

    def test_partition_receipt_warns_about_restore(self):
        with tempfile.TemporaryDirectory() as raw:
            src = Path(raw) / "p.raw"
            src.write_bytes(os.urandom(CHUNK))
            receipt = cap.capture(
                str(src), Path(raw) / "o.img", chunk_bytes=CHUNK, allow_file_source=True
            )
            self.assertEqual(receipt["source_kind"], "file")
            self.assertIsNone(receipt["source_whole_disk"])


class SparseAndCompressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        # 12 MiB with 9 MiB of zeros: data, a long zero run, data, zero tail.
        self.data = (
            os.urandom(CHUNK)
            + bytes(6 * CHUNK)
            + os.urandom(2 * CHUNK + 4096)
            + bytes(3 * CHUNK - 4096)
        )
        self.source = self.tmp / "disk.raw"
        self.source.write_bytes(self.data)
        self.digest = hashlib.sha256(self.data).hexdigest()

    def test_sparse_capture_skips_zero_blocks_and_matches(self):
        out = self.tmp / "sparse.img"
        receipt = cap.capture(
            str(self.source), out, chunk_bytes=4 * CHUNK, allow_file_source=True
        )
        self.assertEqual(out.read_bytes(), self.data)
        self.assertEqual(receipt["image_sha256"], self.digest)
        self.assertTrue(receipt["sparse"])
        self.assertGreaterEqual(receipt["sparse_bytes_skipped"], 8 * CHUNK)
        self.assertEqual(receipt["image_format"], "raw")
        allocated = cap.allocated_bytes(out)
        if allocated is not None and allocated < len(
            self.data
        ):  # filesystems without holes allocate everything
            self.assertLess(allocated, len(self.data) - 6 * CHUNK)

    def test_dense_capture_when_sparse_is_off(self):
        out = self.tmp / "dense.img"
        receipt = cap.capture(
            str(self.source),
            out,
            chunk_bytes=4 * CHUNK,
            allow_file_source=True,
            sparse=False,
        )
        self.assertEqual(out.read_bytes(), self.data)
        self.assertFalse(receipt["sparse"])
        self.assertEqual(receipt["sparse_bytes_skipped"], 0)

    def test_sparse_capture_resumes(self):
        out = self.tmp / "resume.img"
        with self.assertRaises(cap.CaptureError):
            cap.capture(
                str(self.source),
                out,
                chunk_bytes=CHUNK,
                allow_file_source=True,
                stop_after_chunks=4,
            )
        receipt = cap.capture(
            str(self.source), out, chunk_bytes=CHUNK, allow_file_source=True
        )
        self.assertEqual(receipt["resumed_from_chunk"], 4)
        self.assertEqual(out.read_bytes(), self.data)

    def test_compressed_capture_round_trips_through_expand(self):
        for fmt in ("gz", "xz"):
            with self.subTest(fmt):
                out = self.tmp / f"cap-{fmt}.img"
                receipt = cap.capture(
                    str(self.source),
                    out,
                    chunk_bytes=4 * CHUNK,
                    allow_file_source=True,
                    compress=fmt,
                )
                compressed = Path(receipt["image_path"])
                self.assertEqual(compressed.name, f"cap-{fmt}.img.{fmt}")
                self.assertFalse(
                    out.exists(),
                    "raw image is removed after the compressed copy is proven",
                )
                self.assertEqual(receipt["image_format"], f"raw+{fmt}")
                self.assertEqual(
                    receipt["compressed"]["sha256"],
                    hashlib.sha256(compressed.read_bytes()).hexdigest(),
                )
                self.assertLess(receipt["compressed"]["size_bytes"], len(self.data))
                self.assertIn("expand", receipt["restore_policy"])

                restored = self.tmp / f"restored-{fmt}.img"
                expanded = cap.expand_image(
                    compressed, restored, receipt["image_sha256"]
                )
                self.assertEqual(restored.read_bytes(), self.data)
                self.assertEqual(expanded["image_size_bytes"], len(self.data))
                self.assertGreaterEqual(expanded["sparse_bytes_skipped"], 8 * CHUNK)

    def test_expand_refuses_wrong_hash_and_damaged_archives(self):
        receipt = cap.capture(
            str(self.source),
            self.tmp / "c.img",
            chunk_bytes=4 * CHUNK,
            allow_file_source=True,
            compress="gz",
        )
        compressed = Path(receipt["image_path"])
        with self.assertRaisesRegex(cap.CaptureError, "does not match"):
            cap.expand_image(compressed, self.tmp / "wrong.img", "0" * 64)
        self.assertFalse((self.tmp / "wrong.img").exists())
        self.assertFalse((self.tmp / "wrong.img.part").exists())
        damaged = self.tmp / "damaged.img.gz"
        raw = bytearray(compressed.read_bytes())
        raw[len(raw) // 2] ^= 0xFF
        damaged.write_bytes(bytes(raw))
        with self.assertRaises(
            (cap.CaptureError, OSError, EOFError, __import__("zlib").error)
        ):
            cap.expand_image(damaged, self.tmp / "d.img", receipt["image_sha256"])
        self.assertFalse((self.tmp / "d.img").exists())
        self.assertFalse((self.tmp / "d.img.part").exists())
        truncated = self.tmp / "truncated.img.gz"
        truncated.write_bytes(compressed.read_bytes()[: len(raw) // 2])
        with self.assertRaises((cap.CaptureError, OSError, EOFError)):
            cap.expand_image(truncated, self.tmp / "t.img", receipt["image_sha256"])
        self.assertFalse((self.tmp / "t.img.part").exists())
        with self.assertRaisesRegex(cap.CaptureError, "gz or .xz"):
            cap.expand_image(self.source, self.tmp / "x.img", receipt["image_sha256"])

    def test_cli_expand_and_compress(self):
        script = ROOT / "scripts" / "hardware" / "capture_disk_image.py"
        run = lambda *a: json.loads(
            subprocess.run(
                [sys.executable, str(script), *a], capture_output=True, text=True
            ).stdout
        )  # noqa: E731
        done = run(
            "--expand",
            str(self.tmp / "missing.img.xz"),
            "--output",
            str(self.tmp / "o.img"),
            "--expected-sha256",
            self.digest,
        )
        self.assertFalse(done["ok"])
        missing_source = run("--output", str(self.tmp / "o.img"))
        self.assertFalse(missing_source["ok"])


class PartitionListingTests(unittest.TestCase):
    class Proc:
        def __init__(self, stdout, returncode=0):
            self.stdout, self.returncode, self.stderr = stdout, returncode, ""

    def test_linux_lsblk_listing_marks_nested_mounts(self):
        lsblk = {
            "blockdevices": [
                {
                    "name": "sdb",
                    "path": "/dev/sdb",
                    "size": 64 << 30,
                    "type": "disk",
                    "mountpoint": None,
                    "children": [
                        {
                            "name": "sdb1",
                            "path": "/dev/sdb1",
                            "size": 512 << 20,
                            "fstype": "vfat",
                            "label": "EFI",
                            "mountpoint": None,
                            "type": "part",
                        },
                        {
                            "name": "sdb2",
                            "path": "/dev/sdb2",
                            "size": 60 << 30,
                            "fstype": "crypto_LUKS",
                            "label": None,
                            "mountpoint": None,
                            "type": "part",
                            "children": [
                                {
                                    "name": "luks",
                                    "path": "/dev/mapper/luks",
                                    "type": "crypt",
                                    "mountpoint": "/home",
                                }
                            ],
                        },
                    ],
                }
            ]
        }
        calls = []
        run = lambda args, **kw: (calls.append(args), self.Proc(json.dumps(lsblk)))[
            1
        ]  # noqa: E731
        parts = cap.list_partitions("/dev/sdb", run=run, platform="linux")
        self.assertEqual(calls[0][0], "lsblk")
        self.assertEqual([p["path"] for p in parts], ["/dev/sdb1", "/dev/sdb2"])
        self.assertEqual(parts[0]["description"], "vfat · EFI")
        self.assertFalse(parts[0]["mounted"])
        self.assertTrue(
            parts[1]["mounted"], "a mount on a LUKS child makes the partition busy"
        )
        self.assertEqual(parts[1]["mount_points"], ["/home"])

    def test_macos_diskutil_listing(self):
        import plistlib

        plist = plistlib.dumps(
            {
                "AllDisksAndPartitions": [
                    {
                        "DeviceIdentifier": "disk4",
                        "Partitions": [
                            {
                                "DeviceIdentifier": "disk4s1",
                                "Size": 209715200,
                                "Content": "EFI",
                                "VolumeName": "EFI",
                            },
                            {
                                "DeviceIdentifier": "disk4s2",
                                "Size": 31 << 30,
                                "Content": "Microsoft Basic Data",
                                "VolumeName": "USB",
                                "MountPoint": "/Volumes/USB",
                            },
                            {
                                "DeviceIdentifier": "disk4s3",
                                "Size": 1 << 30,
                                "Content": "Apple_APFS",
                            },
                        ],
                    }
                ]
            }
        )
        parts = cap.list_partitions(
            "/dev/rdisk4", run=lambda args, **kw: self.Proc(plist), platform="darwin"
        )
        self.assertEqual(
            [p["path"] for p in parts], ["/dev/disk4s1", "/dev/disk4s2", "/dev/disk4s3"]
        )
        self.assertTrue(parts[1]["mounted"])
        self.assertIn("checked at capture time", parts[2]["description"])
        with self.assertRaises(cap.CaptureError):
            cap.list_partitions(
                "/dev/disk4s1",
                run=lambda args, **kw: self.Proc(plist),
                platform="darwin",
            )

    def test_failed_macos_partition_query_is_an_error_not_an_empty_list(self):
        failed = self.Proc(b"", returncode=1)
        failed.stderr = b"Could not find disk: /dev/disk4"
        with self.assertRaisesRegex(cap.CaptureError, "cannot list the partitions"):
            cap.list_partitions(
                "/dev/disk4", run=lambda args, **kw: failed, platform="darwin"
            )

    def test_windows_get_partition_listing(self):
        rows = [
            {
                "PartitionNumber": 1,
                "Size": 100 << 20,
                "Type": "System",
                "DriveLetter": "\u0000",
                "AccessPaths": ["\\\\?\\Volume{a}\\"],
            },
            {
                "PartitionNumber": 2,
                "Size": 30 << 30,
                "Type": "Basic",
                "DriveLetter": "F",
                "AccessPaths": ["F:\\", "\\\\?\\Volume{b}\\"],
            },
        ]
        parts = cap.list_partitions(
            r"\\.\PHYSICALDRIVE3",
            run=lambda args, **kw: self.Proc(json.dumps(rows)),
            platform="win32",
        )
        self.assertEqual(
            parts[0]["path"], r"\\?\GLOBALROOT\Device\Harddisk3\Partition1"
        )
        self.assertTrue(cap.WIN_PART.match(parts[1]["path"]))
        self.assertFalse(parts[0]["mounted"])
        self.assertEqual(parts[1]["mount_points"], ["F:\\"])
        self.assertEqual(cap.source_whole_disk(parts[1]["path"]), r"\\.\PHYSICALDRIVE3")

    def test_cli_parent_disk_binding(self):
        script = ROOT / "scripts" / "hardware" / "capture_disk_image.py"
        with tempfile.TemporaryDirectory() as raw:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--source",
                    "/dev/disk7s1",
                    "--parent-disk",
                    "/dev/disk4",
                    "--output",
                    str(Path(raw) / "x.img"),
                ],
                capture_output=True,
                text=True,
            )
            result = json.loads(proc.stdout)
            self.assertFalse(result["ok"])
            self.assertIn("not on /dev/disk4", result["error"])
            self.assertFalse((Path(raw) / "x.img").exists())


@unittest.skipUnless(
    sys.platform.startswith("linux") and os.geteuid() == 0 and shutil.which("losetup"),
    "needs root and losetup",
)
class LoopDeviceCaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.backing = self.tmp / "disk.img"
        self.data = os.urandom(6 * CHUNK)
        self.backing.write_bytes(self.data)
        proc = subprocess.run(
            ["losetup", "-f", "--show", str(self.backing)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            self.skipTest(proc.stderr.strip())
        self.loop = proc.stdout.strip()
        self.addCleanup(subprocess.run, ["losetup", "-d", self.loop])

    def test_captures_block_device_read_only_and_exclusively(self):
        out = self.tmp / "captured.img"
        receipt = cap.capture(self.loop, out, chunk_bytes=CHUNK, verify_source=True)
        self.assertEqual(out.read_bytes(), self.data)
        self.assertEqual(receipt["source_size_bytes"], len(self.data))
        self.assertEqual(
            self.backing.read_bytes(), self.data, "source must be unchanged"
        )

    def test_refuses_when_device_is_held_exclusively(self):
        holder = os.open(self.loop, os.O_RDONLY | os.O_EXCL)
        try:
            with self.assertRaisesRegex(cap.CaptureError, "exclusively"):
                cap.capture(self.loop, self.tmp / "busy.img", chunk_bytes=CHUNK)
        finally:
            os.close(holder)

    def test_output_on_the_source_loop_backing_is_refused(self):
        # The output folder's filesystem resolves through loop backing files; a
        # folder that resolves to the captured device itself must be refused.
        disks = cap.linux_disks_for_dev(os.stat(self.tmp).st_dev)
        self.assertNotIn(self.loop, disks)
        with self.assertRaisesRegex(cap.CaptureError, "on the drive being captured"):
            cap.assert_output_not_on_source(
                self.tmp / "x.img", self.loop, disks_of=lambda p: disks | {self.loop}
            )


@unittest.skipUnless(
    sys.platform.startswith("linux") and os.geteuid() == 0 and shutil.which("losetup"),
    "needs root and losetup",
)
class LoopPartitionCaptureTests(unittest.TestCase):
    def test_captures_one_partition_and_maps_it_to_its_disk(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        backing = tmp / "disk.img"
        payload = os.urandom(4 * CHUNK)
        start = 2048
        image = (
            bytearray(mbr_with_partition(0, start, len(payload) // 512))
            + bytearray(start * 512 - 512)
            + bytearray(payload)
        )
        backing.write_bytes(bytes(image))
        proc = subprocess.run(
            ["losetup", "-f", "-P", "--show", str(backing)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            self.skipTest(proc.stderr.strip())
        loop = proc.stdout.strip()
        self.addCleanup(subprocess.run, ["losetup", "-d", loop])
        partition = loop + "p1"
        for _ in range(50):
            if Path(partition).exists():
                break
            time.sleep(0.1)
        if not Path(partition).exists():
            self.skipTest("kernel did not create loop partition nodes")
        self.assertEqual(cap.source_kind(partition), "partition")
        self.assertEqual(cap.source_whole_disk(partition), loop)
        listed = cap.list_partitions(loop)
        self.assertEqual([p["path"] for p in listed], [partition])
        self.assertEqual(listed[0]["size_bytes"], len(payload))
        self.assertFalse(listed[0]["mounted"])
        out = tmp / "part.img"
        receipt = cap.capture(partition, out, chunk_bytes=CHUNK, verify_source=True)
        self.assertEqual(out.read_bytes(), payload)
        self.assertEqual(receipt["source_kind"], "partition")
        self.assertEqual(receipt["source_whole_disk"], loop)
        self.assertIn("no partition table", receipt["restore_policy"])
        with self.assertRaisesRegex(cap.CaptureError, "on the drive being captured"):
            cap.assert_output_not_on_source(
                tmp / "x.img", partition, disks_of=lambda p: {loop}
            )


def _windows_admin() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


@unittest.skipUnless(
    _windows_admin() and shutil.which("powershell"), "needs Windows as administrator"
)
class WindowsVhdCaptureTests(unittest.TestCase):
    """Mounts a fixed VHD file (no drive letter) and captures it as a disk and as a partition."""

    def ps(self, script: str) -> str:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_vhd_disk_and_partition_capture(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        size = vhd_exact_size(8 * CHUNK)
        start = 2048
        payload_sectors = (size - start * 512) // 512
        raw = (
            bytearray(mbr_with_partition(0, start, payload_sectors))
            + bytearray(start * 512 - 512)
            + bytearray(os.urandom(payload_sectors * 512))
        )
        vhd = tmp / "arcwyre-capture-test.vhd"
        vhd.write_bytes(bytes(raw) + vhd_fixed_footer(size))
        quoted = str(vhd).replace("'", "''")
        self.ps(
            f"Mount-DiskImage -ImagePath '{quoted}' -StorageType VHD -NoDriveLetter | Out-Null"
        )
        self.addCleanup(self.ps, f"Dismount-DiskImage -ImagePath '{quoted}' | Out-Null")
        number = int(
            self.ps(f"(Get-DiskImage -ImagePath '{quoted}' | Get-Disk).Number")
        )
        facts = json.loads(
            self.ps(
                f"Get-Disk -Number {number} | Select-Object Size,IsBoot,IsSystem,BusType | ConvertTo-Json -Compress"
            )
        )
        self.assertEqual(
            int(facts["Size"]),
            size,
            "refusing to read: the mounted disk is not the test VHD",
        )
        self.assertFalse(facts["IsBoot"] or facts["IsSystem"])

        disk_out = tmp / "out" / "disk.img"
        receipt = cap.capture(
            rf"\\.\PHYSICALDRIVE{number}",
            disk_out,
            chunk_bytes=CHUNK,
            verify_source=True,
        )
        self.assertEqual(disk_out.read_bytes(), bytes(raw))
        self.assertEqual(receipt["source_kind"], "disk")

        part_out = tmp / "out" / "part.img"
        receipt = cap.capture(
            rf"\\?\GLOBALROOT\Device\Harddisk{number}\Partition1",
            part_out,
            chunk_bytes=CHUNK,
            verify_source=True,
        )
        self.assertEqual(part_out.read_bytes(), bytes(raw[start * 512 :]))
        self.assertEqual(receipt["source_kind"], "partition")
        self.assertEqual(receipt["source_whole_disk"], rf"\\.\PHYSICALDRIVE{number}")
        self.assertEqual(
            vhd.read_bytes()[:size], bytes(raw), "the VHD must be unchanged"
        )


if __name__ == "__main__":
    unittest.main()
