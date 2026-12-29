"""Linux persistence images: partition-table edits, ext4 and boot integrity.

Builds small hybrid ISOs with xorriso (MBR isohybrid and GPT with xorriso's
248-entry table), appends persistence, and checks the result with sfdisk,
sgdisk, e2fsck/debugfs and, when available, an OVMF boot. Regular files only.
"""

from __future__ import annotations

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
import add_linux_persistence as persist  # noqa: E402

ISOHDPFX = next(
    (
        p
        for p in (
            "/usr/lib/ISOLINUX/isohdpfx.bin",
            "/usr/lib/syslinux/isohdpfx.bin",
            "/usr/share/syslinux/isohdpfx.bin",
        )
        if Path(p).is_file()
    ),
    None,
)
HAVE_TOOLS = all(
    shutil.which(t) for t in ("xorriso", "mkfs.ext4", "mkfs.vfat", "mcopy", "mmd")
)


def run(*cmd: str) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


@unittest.skipUnless(HAVE_TOOLS, "xorriso, e2fsprogs, dosfstools and mtools required")
class PersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["ARCWYRE_PERSISTENCE_TEST_SMALL"] = "1"
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.base = base
        efi = base / "efi.img"
        with efi.open("wb") as handle:
            handle.truncate(4 * 1024 * 1024)
        run("mkfs.vfat", str(efi))
        run("mmd", "-i", str(efi), "::/EFI", "::/EFI/BOOT")
        (base / "BOOTX64.EFI").write_bytes(b"placeholder")
        run(
            "mcopy",
            "-i",
            str(efi),
            str(base / "BOOTX64.EFI"),
            "::/EFI/BOOT/BOOTX64.EFI",
        )
        for flavor in ("casper", "live"):
            tree = base / flavor
            (tree / flavor).mkdir(parents=True)
            (tree / flavor / "vmlinuz").write_text("k")
        cls.isos = {}
        cls.isos["casper-gpt"] = base / "casper-gpt.iso"
        run(
            "xorriso",
            "-as",
            "mkisofs",
            "-quiet",
            "-o",
            str(cls.isos["casper-gpt"]),
            "-append_partition",
            "2",
            "0xef",
            str(efi),
            "-appended_part_as_gpt",
            str(base / "casper"),
        )
        if ISOHDPFX:
            for flavor in ("casper", "live"):
                tree = base / flavor
                (tree / "isolinux").mkdir(exist_ok=True)
                shutil.copy(
                    Path(ISOHDPFX).with_name("isolinux.bin"),
                    tree / "isolinux" / "isolinux.bin",
                )
                iso = base / f"{flavor}-mbr.iso"
                run(
                    "xorriso",
                    "-as",
                    "mkisofs",
                    "-quiet",
                    "-o",
                    str(iso),
                    "-isohybrid-mbr",
                    ISOHDPFX,
                    "-b",
                    "isolinux/isolinux.bin",
                    "-c",
                    "isolinux/boot.cat",
                    "-no-emul-boot",
                    "-boot-load-size",
                    "4",
                    "-boot-info-table",
                    str(tree),
                )
                cls.isos[f"{flavor}-mbr"] = iso
        plain = base / "plain.iso"
        run(
            "xorriso",
            "-as",
            "mkisofs",
            "-quiet",
            "-o",
            str(plain),
            str(base / "casper"),
        )
        cls.plain = plain
        other = base / "other"
        (other / "boot").mkdir(parents=True)
        cls.other = base / "other-gpt.iso"
        run(
            "xorriso",
            "-as",
            "mkisofs",
            "-quiet",
            "-o",
            str(cls.other),
            "-append_partition",
            "2",
            "0xef",
            str(efi),
            "-appended_part_as_gpt",
            str(other),
        )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()
        os.environ.pop("ARCWYRE_PERSISTENCE_TEST_SMALL", None)

    def build(self, key: str, **kwargs):
        out = self.base / f"{key}-{self._testMethodName}.img"
        return out, persist.build(self.isos[key], out, 64, **kwargs)

    def partition_bytes(self, image: Path, receipt: dict) -> Path:
        part = image.with_suffix(".part")
        with image.open("rb") as src, part.open("wb") as dst:
            src.seek(receipt["persistence_partition_start_bytes"])
            remaining = receipt["persistence_partition_bytes"]
            while remaining:
                block = src.read(min(1 << 20, remaining))
                dst.write(block)
                remaining -= len(block)
        return part

    def check_ext4(self, image: Path, receipt: dict, label: str) -> Path:
        part = self.partition_bytes(image, receipt)
        fsck = subprocess.run(
            ["e2fsck", "-fn", str(part)], capture_output=True, text=True
        )
        self.assertEqual(fsck.returncode, 0, fsck.stdout + fsck.stderr)
        self.assertIn(
            f"Filesystem volume name:   {label}", run("dumpe2fs", "-h", str(part))
        )
        return part

    def test_gpt_iso_with_248_entries_gets_valid_tables(self):
        image, receipt = self.build("casper-gpt")
        self.assertEqual(receipt["flavor"], "casper")
        self.assertEqual(receipt["partition_table"], "GPT")
        self.assertTrue(receipt["iso_region_unchanged_except_partition_table"])
        persist.validate_gpt_pair(image)
        if shutil.which("sgdisk"):
            self.assertIn("No problems found", run("sgdisk", "-v", str(image)))
        if shutil.which("sfdisk"):
            parts = json.loads(run("sfdisk", "-J", str(image)))["partitiontable"][
                "partitions"
            ]
            last = parts[-1]
            self.assertEqual(last["type"].upper(), str(persist.LINUX_FS_GUID).upper())
            self.assertEqual(
                last["start"] * 512, receipt["persistence_partition_start_bytes"]
            )
        self.check_ext4(image, receipt, "casper-rw").unlink()

    def test_dual_table_hybrid_lists_persistence_in_the_dos_table_too(self):
        # GPT headers plus a real DOS table without a protective 0xEE entry:
        # Linux reads the DOS table, so persistence must appear there as well.
        import struct

        src = self.isos["casper-gpt"]
        dual = src.with_name("casper-dual.iso")
        shutil.copyfile(src, dual)
        with dual.open("r+b") as f:
            f.seek(0)
            mbr = bytearray(f.read(512))
            mbr[446:510] = b"\0" * 64
            sectors = dual.stat().st_size // 512
            struct.pack_into(
                "<B3sB3sII",
                mbr,
                446,
                0x80,
                b"\0\x01\0",
                0x00,
                b"\xfe\xff\xff",
                0,
                sectors,
            )
            mbr[510:512] = b"\x55\xaa"
            f.seek(0)
            f.write(mbr)
        self.isos["casper-dual"] = dual
        image, receipt = self.build("casper-dual")
        self.assertEqual(receipt["partition_table"], "GPT+MBR")
        self.assertEqual(receipt["persistence_mbr_partition_number"], 2)
        with image.open("rb") as f:
            mbr = f.read(512)
        entry = mbr[446 + 16 : 446 + 32]
        self.assertEqual(entry[4], 0x83)
        self.assertEqual(
            struct.unpack_from("<I", entry, 8)[0] * 512,
            receipt["persistence_partition_start_bytes"],
        )
        persist.validate_gpt_pair(image)
        if shutil.which("sfdisk"):
            table = json.loads(run("sfdisk", "-J", str(image)))["partitiontable"]
            self.assertEqual(
                table["label"], "dos"
            )  # what Linux sees without a protective MBR
            self.assertEqual(table["partitions"][-1]["type"], "83")
        self.check_ext4(image, receipt, "casper-rw").unlink()

    @unittest.skipUnless(ISOHDPFX, "syslinux isohdpfx.bin not installed")
    def test_mbr_isohybrid_casper_and_live_boot(self):
        image, receipt = self.build("casper-mbr")
        self.assertEqual(
            (receipt["partition_table"], receipt["persistence_partition_number"]),
            ("MBR", 2),
        )
        self.check_ext4(image, receipt, "casper-rw").unlink()
        image, receipt = self.build("live-mbr")
        self.assertEqual(receipt["flavor"], "live-boot")
        self.assertEqual(receipt["boot_option_required"], "persistence")
        part = self.check_ext4(image, receipt, "persistence")
        self.assertEqual(
            run("debugfs", "-R", "cat persistence.conf", str(part)), "/ union\n"
        )
        part.unlink()
        if shutil.which("sfdisk"):
            parts = json.loads(run("sfdisk", "-J", str(image)))["partitiontable"][
                "partitions"
            ]
            self.assertEqual(parts[-1]["type"], "83")

    def test_refusals(self):
        with self.assertRaisesRegex(persist.PersistenceError, "not a hybrid ISO"):
            persist.build(self.plain, self.base / "plain.img", 64)
        with self.assertRaisesRegex(persist.PersistenceError, "casper .* or live-boot"):
            persist.build(self.other, self.base / "other.img", 64)
        existing = self.base / "exists.img"
        existing.write_bytes(b"keep")
        with self.assertRaisesRegex(persist.PersistenceError, "already exists"):
            persist.build(self.isos["casper-gpt"], existing, 64)
        self.assertEqual(existing.read_bytes(), b"keep")
        with self.assertRaisesRegex(persist.PersistenceError, "device"):
            persist.build(self.isos["casper-gpt"], Path("/dev/sdz"), 64)
        os.environ.pop("ARCWYRE_PERSISTENCE_TEST_SMALL")
        try:
            with self.assertRaisesRegex(persist.PersistenceError, "between"):
                persist.build(self.isos["casper-gpt"], self.base / "small.img", 64)
        finally:
            os.environ["ARCWYRE_PERSISTENCE_TEST_SMALL"] = "1"
        with self.assertRaisesRegex(persist.PersistenceError, "mkfs.ext4 failed"):
            persist.build(
                self.isos["casper-gpt"], self.base / "nomkfs.img", 64, mkfs="/bin/false"
            )
        self.assertFalse((self.base / "nomkfs.img").exists())


def _ovmf_ready() -> bool:
    import verify_qemu_ovmf_boot as q

    tools, missing = q.find_self_test_toolchain()
    return (
        HAVE_TOOLS
        and not missing
        and q.find_qemu_binary() is not None
        and q.find_ovmf_firmware() is not None
    )


@unittest.skipUnless(
    _ovmf_ready(), "clang, lld-link, QEMU, OVMF and image tools required"
)
class PersistenceBootTest(unittest.TestCase):
    def test_ovmf_still_boots_after_persistence_is_added(self):
        import verify_qemu_ovmf_boot as q

        os.environ["ARCWYRE_PERSISTENCE_TEST_SMALL"] = "1"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                (base / "boot.c").write_text(q.UEFI_MARKER_C)
                tools, _ = q.find_self_test_toolchain()
                run(
                    "clang",
                    "-target",
                    "x86_64-windows-msvc",
                    "-ffreestanding",
                    "-fno-stack-protector",
                    "-fno-builtin",
                    "-fshort-wchar",
                    "-c",
                    str(base / "boot.c"),
                    "-o",
                    str(base / "boot.obj"),
                )
                run(
                    str(tools["lld-link"]),
                    "/subsystem:efi_application",
                    "/entry:efi_main",
                    "/nodefaultlib",
                    "/machine:x64",
                    f"/out:{base / 'BOOTX64.EFI'}",
                    str(base / "boot.obj"),
                )
                efi = base / "efi.img"
                with efi.open("wb") as handle:
                    handle.truncate(4 * 1024 * 1024)
                run("mkfs.vfat", str(efi))
                run("mmd", "-i", str(efi), "::/EFI", "::/EFI/BOOT")
                run(
                    "mcopy",
                    "-i",
                    str(efi),
                    str(base / "BOOTX64.EFI"),
                    "::/EFI/BOOT/BOOTX64.EFI",
                )
                (base / "tree" / "casper").mkdir(parents=True)
                (base / "tree" / "casper" / "vmlinuz").write_text("k")
                iso = base / "marker.iso"
                run(
                    "xorriso",
                    "-as",
                    "mkisofs",
                    "-quiet",
                    "-o",
                    str(iso),
                    "-append_partition",
                    "2",
                    "0xef",
                    str(efi),
                    "-appended_part_as_gpt",
                    str(base / "tree"),
                )
                image = base / "marker-persist.img"
                persist.build(iso, image, 64)
                receipt = base / "receipt.json"
                subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts" / "hardware" / "verify_qemu_ovmf_boot.py"),
                        "--image",
                        str(image),
                        "--timeout",
                        "90",
                        "--output",
                        str(receipt),
                    ],
                    check=True,
                    capture_output=True,
                )
                data = json.loads(receipt.read_text())
                self.assertEqual(data["status"], "passed")
                self.assertTrue(data["boot_verified"])
        finally:
            os.environ.pop("ARCWYRE_PERSISTENCE_TEST_SMALL", None)


if __name__ == "__main__":
    unittest.main()
