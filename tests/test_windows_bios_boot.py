"""Legacy BIOS boot added to a built Windows installation USB image.

The image holds a stand-in \\bootmgr: 63 bytes of 16-bit code that print a
marker on the serial port and leave QEMU through its isa-debug-exit device.
It proves GRUB found the FAT32 partition and started bootmgr in real mode;
a real Windows bootmgr is not tested here. Regular files only.

Source of the stand-in (GNU as, .code16, linked at 0, GRUB's ntldr jumps to
0x2000:0):
    cli; mov %cs,%ax; mov %ax,%ds; lea msg,%si
  1: lodsb; test %al,%al; jz 2f; mov $0x3f8,%dx; outb %al,%dx; jmp 1b
  2: mov $0xf4,%dx; mov $0x10,%al; outb %al,%dx   # QEMU exits with (0x10<<1)|1 = 33
  3: hlt; jmp 3b
  msg: .asciz "ARCWYRE_STANDIN_BOOTMGR_STARTED\\r\\n"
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
import add_windows_bios_boot as wb  # noqa: E402
import build_fat32_media_image as fat  # noqa: E402

STANDIN_BOOTMGR = bytes.fromhex(
    "fa8cc88ed88d361d00ac84c07406baf803eeebf5baf400b010eef4ebfd"
    "415243575952455f5354414e44494e5f424f4f544d47525f535441525445440d0a00"
)
HAVE_GRUB_PC = (
    shutil.which("grub-mkimage") is not None
    and Path("/usr/lib/grub/i386-pc/boot.img").is_file()
)


def windows_tree(base: Path, with_bootmgr: bool = True) -> Path:
    tree = base / "tree"
    (tree / "boot").mkdir(parents=True)
    (tree / "efi" / "boot").mkdir(parents=True)
    (tree / "sources").mkdir()
    if with_bootmgr:
        (tree / "bootmgr").write_bytes(STANDIN_BOOTMGR)
    (tree / "boot" / "bcd").write_bytes(os.urandom(4096))
    (tree / "efi" / "boot" / "bootx64.efi").write_bytes(b"MZ" + os.urandom(4000))
    (tree / "sources" / "boot.wim").write_bytes(os.urandom(100_000))
    return tree


@unittest.skipUnless(HAVE_GRUB_PC, "grub-pc-bin required")
class WindowsBiosBootTests(unittest.TestCase):
    def test_adds_bios_boot_without_touching_the_windows_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            image = base / "win.img"
            built = fat.build_image(windows_tree(base), image, "ARCWYRE")
            files = fat.read_fat32_files(image, fat.PART_START_LBA * 512)
            receipt = wb.add(image)
            self.assertEqual(receipt["fat_volume_serial"], built["volume_serial"])
            self.assertEqual(receipt["starts"], "/bootmgr")
            self.assertEqual(receipt["image_sha256"], fat.sha256_file(image))
            self.assertEqual(
                fat.read_fat32_files(image, fat.PART_START_LBA * 512), files
            )
            if shutil.which("sgdisk"):
                self.assertIn(
                    "No problems found",
                    subprocess.run(
                        ["sgdisk", "-v", str(image)], capture_output=True, text=True
                    ).stdout,
                )
            with self.assertRaisesRegex(
                wb.WindowsBiosError, "already has a BIOS boot partition"
            ):
                wb.add(image)

    def test_cli_returns_a_rehashed_media_receipt(self):
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            image = base / "win.img"
            built = fat.build_image(windows_tree(base), image, "ARCWYRE")
            media = base / "media.json"
            media.write_text(json.dumps(built))
            run = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "hardware" / "add_windows_bios_boot.py"),
                    "--image",
                    str(image),
                    "--media-receipt",
                    str(media),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            combined = json.loads(run.stdout.strip().splitlines()[-1])["media_receipt"]
            self.assertEqual(combined["image_sha256"], fat.sha256_file(image))
            self.assertEqual(combined["fat32_image_sha256"], built["image_sha256"])
            self.assertEqual(combined["fat32_receipt_sha256"], built["receipt_sha256"])
            body = {k: v for k, v in combined.items() if k != "receipt_sha256"}
            self.assertEqual(
                combined["receipt_sha256"],
                hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(),
            )

    def test_refuses_media_without_bootmgr_and_leaves_it_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            image = base / "nobootmgr.img"
            fat.build_image(windows_tree(base, with_bootmgr=False), image, "ARCWYRE")
            before = fat.sha256_file(image)
            with self.assertRaisesRegex(wb.WindowsBiosError, "/bootmgr missing"):
                wb.add(image)
            self.assertEqual(fat.sha256_file(image), before)

    def test_cli_reports_errors_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            junk = Path(tmp) / "junk.img"
            junk.write_bytes(b"\0" * (4 * 1024 * 1024))
            run = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "hardware" / "add_windows_bios_boot.py"),
                    "--image",
                    str(junk),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(run.returncode, 2)
            self.assertFalse(json.loads(run.stdout.strip().splitlines()[-1])["ok"])

    @unittest.skipUnless(shutil.which("qemu-system-x86_64"), "QEMU required")
    def test_seabios_grub_starts_the_media_bootmgr(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            image = base / "win.img"
            fat.build_image(windows_tree(base), image, "ARCWYRE")
            wb.add(image)
            before = fat.sha256_file(image)
            log = base / "serial.log"
            run = subprocess.run(
                [
                    "qemu-system-x86_64",
                    "-m",
                    "512",
                    "-display",
                    "none",
                    "-no-reboot",
                    "-nodefaults",
                    "-device",
                    "isa-debug-exit,iobase=0xf4,iosize=0x04",
                    "-drive",
                    f"file={image},format=raw,snapshot=on",
                    "-serial",
                    f"file:{log}",
                ],
                capture_output=True,
                timeout=120,
            )
            self.assertEqual(run.returncode, 33)  # the stand-in bootmgr's exit code
            self.assertIn(
                "ARCWYRE_STANDIN_BOOTMGR_STARTED", log.read_text(errors="replace")
            )
            self.assertEqual(fat.sha256_file(image), before)


if __name__ == "__main__":
    unittest.main()
