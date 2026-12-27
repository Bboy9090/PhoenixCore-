"""Multiboot image builder: ISO detection, GRUB menu, manifest and OVMF probe.

Small ISOs are built with xorriso; GRUB comes from grub-mkstandalone. The
OVMF test boots the image's GRUB, which loop-mounts every ISO and reports
whether its kernel and initrd are present. Regular files only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
import build_fat32_media_image as fat  # noqa: E402
import build_multiboot_image as mb  # noqa: E402

HAVE_XORRISO = shutil.which("xorriso") is not None
HAVE_GRUB = (
    shutil.which("grub-mkstandalone") is not None
    and Path("/usr/lib/grub/x86_64-efi").is_dir()
)

LAYOUTS = {
    "ubuntu-24.04-test.iso": ("Ubuntu", ["casper/vmlinuz", "casper/initrd"]),
    "debian-live-test.iso": (
        "d-live",
        ["live/vmlinuz-6.1.0-18-amd64", "live/initrd.img-6.1.0-18-amd64"],
    ),
    "archlinux-test.iso": (
        "ARCH_202612",
        ["arch/boot/x86_64/vmlinuz-linux", "arch/boot/x86_64/initramfs-linux.img"],
    ),
    "fedora-test.iso": (
        "Fedora-WS-Live-41",
        ["images/pxeboot/vmlinuz", "images/pxeboot/initrd.img"],
    ),
    "other.iso": ("OTHER", ["boot/kernel"]),
}


def make_isos(base: Path) -> dict[str, Path]:
    out = {}
    for name, (label, files) in LAYOUTS.items():
        tree = base / f"tree-{name}"
        for rel in files:
            path = tree / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(os.urandom(3000))
        iso = base / name
        subprocess.run(
            [
                "xorriso",
                "-as",
                "mkisofs",
                "-quiet",
                "-V",
                label,
                "-o",
                str(iso),
                str(tree),
            ],
            check=True,
            capture_output=True,
        )
        out[name] = iso
    return out


@unittest.skipUnless(HAVE_XORRISO, "xorriso required")
class PlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.isos = make_isos(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_each_flavor_reads_real_kernel_paths(self):
        expected = {
            "ubuntu-24.04-test.iso": (
                "casper",
                "/casper/vmlinuz",
                "/casper/initrd",
                "iso-scan/filename=/iso/ubuntu-24.04-test.iso",
            ),
            "debian-live-test.iso": (
                "live-boot",
                "/live/vmlinuz-6.1.0-18-amd64",
                "/live/initrd.img-6.1.0-18-amd64",
                "findiso=/iso/debian-live-test.iso",
            ),
            "archlinux-test.iso": (
                "archiso",
                "/arch/boot/x86_64/vmlinuz-linux",
                "/arch/boot/x86_64/initramfs-linux.img",
                "img_loop=/iso/archlinux-test.iso",
            ),
            "fedora-test.iso": (
                "dracut",
                "/images/pxeboot/vmlinuz",
                "/images/pxeboot/initrd.img",
                "root=live:CDLABEL=Fedora-WS-Live-41",
            ),
        }
        for name, (flavor, kernel, initrd, param) in expected.items():
            entry = mb.plan_entry(self.isos[name], name, name)
            self.assertEqual(
                (entry["flavor"], entry["kernel"], entry["initrd"]),
                (flavor, kernel, initrd),
                name,
            )
            self.assertIn(param, entry["kernel_params"])

    def test_menu_substitutes_fat_serial_and_rejects_unsafe_values(self):
        entry = mb.plan_entry(
            self.isos["archlinux-test.iso"], "archlinux-test.iso", "Arch"
        )
        menu = mb.render_menu([entry], "ABCD-1234", probe=False)
        self.assertIn("img_dev=/dev/disk/by-uuid/ABCD-1234", menu)
        self.assertIn(
            "search --no-floppy --file --set=root /arcwyre-multiboot.json", menu
        )
        self.assertNotIn("ARCWYRE self-check", menu)
        bad = dict(entry, kernel="/arch/x;reboot")
        with self.assertRaises(mb.MultibootError):
            mb.render_menu([bad], "ABCD-1234", probe=False)

    def test_refusals(self):
        base = Path(self.tmp.name)
        with self.assertRaisesRegex(mb.MultibootError, "does not support"):
            mb.plan_entry(self.isos["other.iso"], "other.iso", "x")
        spaced = base / "with space.iso"
        shutil.copy(self.isos["ubuntu-24.04-test.iso"], spaced)
        with self.assertRaisesRegex(mb.MultibootError, "rename"):
            mb.build([(spaced, "x")], base / "a.img")
        with self.assertRaisesRegex(mb.MultibootError, "twice"):
            mb.build(
                [
                    (self.isos["fedora-test.iso"], "a"),
                    (self.isos["fedora-test.iso"], "b"),
                ],
                base / "b.img",
            )
        big = base / "huge.iso"
        with big.open("wb") as handle:
            handle.truncate(fat.FAT32_MAX_FILE + 1)
        with self.assertRaisesRegex(mb.MultibootError, "4 GiB"):
            mb.build([(big, "x")], base / "c.img")
        with self.assertRaisesRegex(mb.MultibootError, "at least one"):
            mb.build([], base / "d.img")


@unittest.skipUnless(
    HAVE_XORRISO and HAVE_GRUB, "xorriso and grub-efi-amd64-bin required"
)
class BuildTests(unittest.TestCase):
    def test_image_contents_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            isos = make_isos(base)
            chosen = [
                (isos[n], t)
                for n, t in (
                    ("ubuntu-24.04-test.iso", "Ubuntu"),
                    ("debian-live-test.iso", "Debian"),
                )
            ]
            out = base / "mb.img"
            receipt = mb.build(chosen, out)
            entries = receipt["manifest"]["entries"]
            self.assertEqual(
                [e["title"] for e in entries], ["Debian", "Ubuntu"]
            )  # sorted
            files = fat.read_fat32_files(out, fat.PART_START_LBA * 512)
            for e in entries:
                self.assertEqual(files[f"/iso/{e['file_name']}"][1], e["iso_sha256"])
                self.assertEqual(e["iso_sha256"], fat.sha256_file(isos[e["file_name"]]))
            self.assertIn("/EFI/BOOT/BOOTX64.EFI", files)
            self.assertIn("/boot/grub/arcwyre-multiboot.cfg", files)
            self.assertIn("/arcwyre-multiboot.json", files)
            self.assertEqual(receipt["bootability_claim"], "none")


def _ovmf_ready() -> bool:
    import verify_qemu_ovmf_boot as q

    return (
        HAVE_XORRISO
        and HAVE_GRUB
        and q.find_qemu_binary() is not None
        and q.find_ovmf_firmware() is not None
    )


@unittest.skipUnless(_ovmf_ready(), "xorriso, GRUB, QEMU and OVMF required")
class OvmfGrubProbeTest(unittest.TestCase):
    def test_grub_under_ovmf_loop_mounts_every_iso(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            isos = make_isos(base)
            names = [
                "ubuntu-24.04-test.iso",
                "debian-live-test.iso",
                "archlinux-test.iso",
                "fedora-test.iso",
            ]
            out = base / "probe.img"
            mb.build([(isos[n], n) for n in names], out, probe=True)
            receipt_path = base / "receipt.json"
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "hardware" / "verify_qemu_ovmf_boot.py"),
                    "--image",
                    str(out),
                    "--timeout",
                    "120",
                    "--output",
                    str(receipt_path),
                ],
                check=True,
                capture_output=True,
            )
            text = receipt_path.read_text()
            data = json.loads(text)
            self.assertEqual(data["status"], "passed")
            found = set(re.findall(r"ARCWYRE_PROBE_OK ([A-Za-z0-9._-]+\.iso)", text))
            self.assertEqual(found, set(names))


if __name__ == "__main__":
    unittest.main()
