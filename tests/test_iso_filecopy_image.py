"""File-copy USB images from non-hybrid ISOs (ISO 9660/Rock Ridge -> GPT + FAT32).

ISOs are built with xorriso. The image is read back with the FAT32 builder's own
reader and checked with fsck.fat; with QEMU/OVMF/clang available, a UEFI marker
loader copied from the ISO is booted from the image.
"""

from __future__ import annotations

import hashlib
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
import build_fat32_media_image as fat  # noqa: E402
import build_iso_filecopy_image as fc  # noqa: E402


def make_iso(tree: Path, out: Path, label: str = "Fedora-WS-Live-41") -> None:
    proc = subprocess.run(
        ["xorriso", "-as", "mkisofs", "-R", "-V", label, "-o", str(out), str(tree)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr[-500:])


@unittest.skipUnless(shutil.which("xorriso"), "xorriso not installed")
class FileCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.tree = self.tmp / "tree"
        (self.tree / "EFI" / "BOOT").mkdir(parents=True)
        (self.tree / "EFI" / "BOOT" / "BOOTX64.EFI").write_bytes(
            b"MZ" + os.urandom(4000)
        )
        (self.tree / "EFI" / "BOOT" / "grub.cfg").write_text(
            "search --no-floppy --set=root --label 'Fedora-WS-Live-41'\nlinux /images/pxeboot/vmlinuz root=live:CDLABEL=Fedora-WS-Live-41 rd.live.image\n"
        )
        (self.tree / "images" / "pxeboot").mkdir(parents=True)
        self.big = os.urandom(3 * 1024 * 1024 + 17)
        (self.tree / "images" / "pxeboot" / "vmlinuz").write_bytes(self.big)
        (self.tree / "LiveOS").mkdir()
        (self.tree / "LiveOS" / "squashfs with a long mixed-Case name.img").write_bytes(
            os.urandom(70_000)
        )
        os.symlink(".", self.tree / "fedora")
        self.iso = self.tmp / "live.iso"
        make_iso(self.tree, self.iso)

    def test_copies_tree_skips_links_and_flags_label_dependencies(self):
        out = self.tmp / "usb.img"
        receipt = fc.build(self.iso, out)
        files = fat.read_fat32_files(out, fat.PART_START_LBA * 512)
        names = {("/" + k.lstrip("/")).lower(): v for k, v in files.items()}
        self.assertEqual(
            names["/images/pxeboot/vmlinuz"],
            (len(self.big), hashlib.sha256(self.big).hexdigest()),
        )
        self.assertIn("/liveos/squashfs with a long mixed-case name.img", names)
        self.assertIn("/efi/boot/bootx64.efi", names)
        self.assertNotIn("/fedora", names)
        self.assertEqual(receipt["skipped_symlinks"], ["fedora"])
        self.assertEqual(receipt["uefi_loaders"], ["efi/boot/bootx64.efi"])
        self.assertEqual(receipt["fat_label"], "FEDORA-WS-L")
        labels = {d["label"] for d in receipt["label_dependencies"]}
        self.assertIn("Fedora-WS-Live-41", labels)
        self.assertTrue(any("volume label" in w for w in receipt["warnings"]))
        self.assertEqual(receipt["bootability_claim"], "none")
        self.assertEqual(
            receipt["image_sha256"], hashlib.sha256(out.read_bytes()).hexdigest()
        )
        if shutil.which("fsck.fat"):
            offset = fat.PART_START_LBA * 512
            part = self.tmp / "part.fat"
            with out.open("rb") as src, part.open("wb") as dst:
                src.seek(offset)
                dst.write(src.read())
            check = subprocess.run(
                ["fsck.fat", "-n", str(part)], capture_output=True, text=True
            )
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_long_rock_ridge_names_in_continuation_areas_are_kept_whole(self):
        # A name this long does not fit in the directory record, so xorriso
        # stores the rest of it in a SUSP continuation area (CE).
        long_name = "n" * 120 + "-" + "m" * 80 + ".txt"
        (self.tree / long_name).write_text("long")
        iso = self.tmp / "long.iso"
        make_iso(self.tree, iso)
        dest = self.tmp / "staged"
        fc.extract(iso, dest)
        self.assertTrue((dest / long_name).is_file())

    def test_relocated_deep_directories_are_copied_to_their_real_place(self):
        deep = self.tree
        for level in range(1, 12):
            deep = deep / f"level{level}"
        deep.mkdir(parents=True)
        (deep / "payload.txt").write_text("deep")
        iso = self.tmp / "deep.iso"
        # Without deep paths allowed, Rock Ridge moves directories below
        # level 8 to rr_moved and leaves CL/RE records to rebuild the tree.
        proc = subprocess.run(
            [
                "xorriso",
                "-outdev",
                str(iso),
                "-compliance",
                "deep_paths_off",
                "-rr_reloc_dir",
                "rr_moved",
                "-map",
                str(self.tree),
                "/",
                "-commit",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        dest = self.tmp / "staged"
        result = fc.extract(iso, dest)
        logical = "/".join(f"level{n}" for n in range(1, 12)) + "/payload.txt"
        self.assertEqual((dest / logical).read_text(), "deep")
        self.assertIn(logical, result["files"])
        self.assertFalse(any(f.startswith("rr_moved/") for f in result["files"]))

    def test_names_split_across_rock_ridge_fragments_keep_every_character(self):
        name = "a" * 55 + "\u00e9" * 97 + ".txt"
        (self.tree / name).write_text("accents")
        iso = self.tmp / "accents.iso"
        make_iso(self.tree, iso)
        dest = self.tmp / "staged"
        fc.extract(iso, dest)
        self.assertTrue((dest / name).is_file())

    def test_folders_differing_only_by_case_are_refused(self):
        (self.tree / "Docs").mkdir()
        (self.tree / "Docs" / "a.txt").write_text("upper")
        (self.tree / "docs").mkdir()
        (self.tree / "docs" / "a.txt").write_text("lower")
        iso = self.tmp / "case.iso"
        make_iso(self.tree, iso)
        with self.assertRaisesRegex(fc.FileCopyError, "only by letter case"):
            fc.extract(iso, self.tmp / "staged")

    def test_names_windows_would_rewrite_are_refused(self):
        for bad in ("payload.", "payload ", "con.txt", "what?.txt"):
            with self.subTest(name=bad):
                tree = self.tmp / f"tree-{len(bad)}-{ord(bad[-1])}"
                shutil.copytree(self.tree, tree, symlinks=True)
                (tree / "payload").write_text("one")
                (tree / bad).write_text("two")
                iso = self.tmp / f"win-{len(bad)}-{ord(bad[-1])}.iso"
                make_iso(tree, iso)
                with self.assertRaisesRegex(fc.FileCopyError, "FAT32 and Windows"):
                    fc.extract(iso, self.tmp / f"staged-{len(bad)}-{ord(bad[-1])}")

    def test_names_that_leave_the_staging_folder_are_refused(self):
        from unittest import mock

        for evil in ("../escaped.txt", "/etc/escaped", "a/../../escaped", ".."):
            entry = {
                "name": evil,
                "dir": False,
                "multi_extent": False,
                "symlink": False,
                "lba": 0,
                "size": 4,
            }
            dest = self.tmp / "staged-evil"
            with self.subTest(evil), mock.patch.object(
                fc, "_entries", return_value=[entry]
            ):
                with self.assertRaisesRegex(
                    fc.FileCopyError, "unsafe file name|outside"
                ):
                    fc.extract(self.iso, dest)
        self.assertFalse((self.tmp / "escaped.txt").exists())

    def test_refuses_iso_without_uefi_loader_and_existing_output(self):
        plain = self.tmp / "plain"
        (plain / "isolinux").mkdir(parents=True)
        (plain / "isolinux" / "isolinux.cfg").write_text("default linux\n")
        iso = self.tmp / "bios-only.iso"
        make_iso(plain, iso, "BIOSONLY")
        with self.assertRaisesRegex(fc.FileCopyError, "no UEFI loader"):
            fc.build(iso, self.tmp / "x.img")
        self.assertFalse((self.tmp / "x.img").exists())
        (self.tmp / "exists.img").write_bytes(b"x")
        with self.assertRaisesRegex(fc.FileCopyError, "already exists"):
            fc.build(self.iso, self.tmp / "exists.img")
        not_iso = self.tmp / "not.iso"
        not_iso.write_bytes(os.urandom(64 * 1024))
        with self.assertRaises(fc.FileCopyError):
            fc.build(not_iso, self.tmp / "y.img")

    def test_cli(self):
        script = ROOT / "scripts" / "hardware" / "build_iso_filecopy_image.py"
        out = self.tmp / "cli.img"
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--iso",
                str(self.iso),
                "--output",
                str(out),
                "--label",
                "ARCWYRE",
            ],
            capture_output=True,
            text=True,
        )
        result = json.loads(proc.stdout)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["receipt"]["fat_label"], "ARCWYRE")


def _qemu_ready() -> bool:
    sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
    import verify_qemu_ovmf_boot as q

    missing = [t for t in ("clang",) if not shutil.which(t)]
    try:
        q.find_self_test_toolchain()
    except Exception:  # noqa: BLE001
        return False
    return (
        not missing
        and shutil.which("xorriso") is not None
        and q.find_qemu_binary() is not None
        and q.find_ovmf_firmware() is not None
    )


@unittest.skipUnless(_qemu_ready(), "xorriso, clang, lld-link, QEMU and OVMF required")
class OvmfFileCopyBootTest(unittest.TestCase):
    def test_ovmf_boots_the_loader_copied_from_the_iso(self):
        import verify_qemu_ovmf_boot as q

        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            tree = base / "tree"
            (tree / "EFI" / "BOOT").mkdir(parents=True)
            (base / "boot.c").write_text(q.UEFI_MARKER_C)
            subprocess.run(
                [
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
                ],
                check=True,
            )
            tools, _ = q.find_self_test_toolchain()
            subprocess.run(
                [
                    str(tools["lld-link"]),
                    "/subsystem:efi_application",
                    "/entry:efi_main",
                    "/nodefaultlib",
                    "/machine:x64",
                    f"/out:{tree / 'EFI' / 'BOOT' / 'BOOTX64.EFI'}",
                    str(base / "boot.obj"),
                ],
                check=True,
            )
            (tree / "casper").mkdir()
            (tree / "casper" / "filesystem.squashfs").write_bytes(os.urandom(1_000_000))
            iso = base / "nonhybrid.iso"
            make_iso(tree, iso, "ARCWYRE_TEST")
            image = base / "usb.img"
            fc.build(iso, image)
            receipt_path = base / "receipt.json"
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "hardware" / "verify_qemu_ovmf_boot.py"),
                    "--image",
                    str(image),
                    "--timeout",
                    "90",
                    "--output",
                    str(receipt_path),
                ],
                check=True,
                capture_output=True,
            )
            receipt = json.loads(receipt_path.read_text())
            self.assertEqual(receipt["status"], "passed")
            self.assertTrue(receipt["boot_verified"])


HAVE_GRUB_PC = (
    shutil.which("grub-mkimage") is not None
    and Path("/usr/lib/grub/i386-pc/boot.img").is_file()
)


@unittest.skipUnless(
    shutil.which("xorriso") and HAVE_GRUB_PC, "xorriso and grub-pc-bin required"
)
class LegacyBiosFileCopyTests(unittest.TestCase):
    def _iso(self, base: Path, with_grub_cfg: bool) -> Path:
        tree = base / "tree"
        (tree / "EFI" / "BOOT").mkdir(parents=True)
        (tree / "EFI" / "BOOT" / "BOOTX64.EFI").write_bytes(b"MZ" + os.urandom(4000))
        (tree / "casper").mkdir()
        (tree / "casper" / "vmlinuz").write_bytes(os.urandom(3000))
        if with_grub_cfg:
            (tree / "boot" / "grub").mkdir(parents=True)
            # Stands in for a distribution's BIOS GRUB menu; prints to serial so the test can read it.
            (tree / "boot" / "grub" / "grub.cfg").write_text(
                "serial --unit=0 --speed=115200\nterminal_output --append serial\ninsmod part_gpt\ninsmod not_a_builtin_module\n"
                'echo "ISO_GRUB_CFG_LOADED"\nif test -f /casper/vmlinuz; then echo "ISO_KERNEL_FOUND"; fi\n'
                'echo "PHOENIX_KEY_UEFI_BOOT_OK"\nhalt\n'
            )
        iso = base / "live.iso"
        make_iso(tree, iso, label="UBUNTU_TEST")
        return iso

    def test_iso_without_grub_config_is_refused_for_legacy_bios(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            iso = self._iso(base, with_grub_cfg=False)
            with self.assertRaisesRegex(fc.FileCopyError, "no GRUB configuration"):
                fc.build(iso, base / "x.img", legacy_bios=True)
            self.assertFalse((base / "x.img").exists())
            self.assertIsNone(
                fc.build(iso, base / "uefi.img")["legacy_bios_boot"]
            )  # UEFI-only still fine

    def test_bios_boot_code_marker_and_iso_config(self):
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            iso = self._iso(base, with_grub_cfg=True)
            out = base / "bios.img"
            receipt = fc.build(iso, out, legacy_bios=True)
            bios = receipt["legacy_bios_boot"]
            self.assertEqual(bios["iso_grub_config"], "/boot/grub/grub.cfg")
            self.assertEqual(receipt["image_sha256"], fc.sha256_file(out))
            files = fat.read_fat32_files(out, fat.PART_START_LBA * 512)
            self.assertIn(bios["marker_file"], files)
            self.assertIn(bios["marker"], bios["marker_file"])
            # A second build gets a different marker, so two drives never collide.
            second = fc.build(iso, base / "bios2.img", legacy_bios=True)
            self.assertNotEqual(
                second["legacy_bios_boot"]["marker_file"], bios["marker_file"]
            )
            self.assertIn("/boot/grub/grub.cfg", files)
            mbr = out.read_bytes()[:512]
            self.assertEqual(
                struct.unpack_from("<Q", mbr, 0x5C)[0], bios["core_start_lba"]
            )
            self.assertEqual(mbr[446 + 4], 0xEE)
            if shutil.which("sgdisk"):
                self.assertIn(
                    "No problems found",
                    subprocess.run(
                        ["sgdisk", "-v", str(out)], capture_output=True, text=True
                    ).stdout,
                )

    @unittest.skipUnless(shutil.which("qemu-system-x86_64"), "QEMU required")
    def test_seabios_starts_grub_which_opens_the_iso_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            iso = self._iso(base, with_grub_cfg=True)
            out = base / "bios.img"
            fc.build(iso, out, legacy_bios=True)
            before = fc.sha256_file(out)
            log = base / "serial.log"
            subprocess.run(
                [
                    "qemu-system-x86_64",
                    "-m",
                    "512",
                    "-display",
                    "none",
                    "-no-reboot",
                    "-nodefaults",
                    "-drive",
                    f"file={out},format=raw,snapshot=on",
                    "-serial",
                    f"file:{log}",
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            text = log.read_text(errors="replace")
            self.assertEqual(fc.sha256_file(out), before)
            for marker in (
                "ISO_GRUB_CFG_LOADED",
                "ISO_KERNEL_FOUND",
                "PHOENIX_KEY_UEFI_BOOT_OK",
            ):
                self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
