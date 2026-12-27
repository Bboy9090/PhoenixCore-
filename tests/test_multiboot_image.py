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
from unittest import mock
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
HAVE_GRUB_PC = (
    shutil.which("grub-mkimage") is not None
    and Path("/usr/lib/grub/i386-pc/boot.img").is_file()
)
HAVE_SIGNED = (
    Path("/usr/lib/shim/shimx64.efi.signed").exists()
    and Path("/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed").is_file()
)
OVMF_SB_CODE = Path("/usr/share/OVMF/OVMF_CODE_4M.secboot.fd")
OVMF_MS_VARS = Path("/usr/share/OVMF/OVMF_VARS_4M.ms.fd")
HAVE_E2FS = all(shutil.which(t) for t in ("mkfs.ext4", "debugfs", "e2fsck"))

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
        with self.assertRaisesRegex(mb.MultibootError, "at least one"):
            mb.build([], base / "d.img")
        with self.assertRaisesRegex(mb.MultibootError, "auto or ext4"):
            mb.build(
                [(self.isos["fedora-test.iso"], "a")], base / "e.img", iso_store="ntfs"
            )

    def test_ext4_store_needs_e2fsprogs_and_fails_before_copying(self):
        base = Path(self.tmp.name)
        real_which = shutil.which
        with mock.patch.object(
            mb.shutil,
            "which",
            lambda name: (
                None if name in ("mkfs.ext4", "debugfs", "e2fsck") else real_which(name)
            ),
        ):
            with self.assertRaisesRegex(mb.MultibootError, "e2fsprogs"):
                mb.build(
                    [(self.isos["ubuntu-24.04-test.iso"], "u")],
                    base / "f.img",
                    iso_store="ext4",
                )
        self.assertFalse((base / "f.img").exists())

    def test_menu_uses_iso_partition_uuid_for_ext4_entries(self):
        arch = dict(
            mb.plan_entry(
                self.isos["archlinux-test.iso"], "archlinux-test.iso", "Arch"
            ),
            store="ext4",
        )
        ubuntu = dict(
            mb.plan_entry(
                self.isos["ubuntu-24.04-test.iso"], "ubuntu-24.04-test.iso", "Ubuntu"
            ),
            store="fat32",
        )
        fs_uuid = "0b9c8f1e-1111-4222-8333-944455556666"
        menu = mb.render_menu(
            [arch, ubuntu], "ABCD-1234", probe=False, iso_fs_uuid=fs_uuid
        )
        self.assertIn(f"search --no-floppy --fs-uuid --set=isoroot {fs_uuid}", menu)
        self.assertIn("loopback loop ($isoroot)/iso/archlinux-test.iso", menu)
        self.assertIn(f"img_dev=/dev/disk/by-uuid/{fs_uuid}", menu)
        self.assertIn("loopback loop ($root)/iso/ubuntu-24.04-test.iso", menu)
        with self.assertRaisesRegex(mb.MultibootError, "UUID"):
            mb.render_menu([arch], "ABCD-1234", probe=False, iso_fs_uuid="x; reboot")
        plain = mb.render_menu([ubuntu], "ABCD-1234", probe=False)
        self.assertNotIn("isoroot", plain)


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
            self.assertIsNone(receipt["iso_partition"])
            self.assertTrue(all(e["store"] == "fat32" for e in entries))

    @unittest.skipUnless(HAVE_E2FS, "e2fsprogs required")
    def test_ext4_iso_partition_holds_unchanged_isos(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            isos = make_isos(base)
            names = ["ubuntu-24.04-test.iso", "archlinux-test.iso"]
            out = base / "mb4.img"
            receipt = mb.build([(isos[n], n) for n in names], out, iso_store="ext4")
            part = receipt["iso_partition"]
            self.assertEqual(
                (part["filesystem"], part["label"], part["partition_number"]),
                ("ext4", "ARCWYREISO", 2),
            )
            self.assertTrue(part["readback_verified"])
            self.assertEqual(receipt["image_sha256"], fat.sha256_file(out))
            files = fat.read_fat32_files(out, fat.PART_START_LBA * 512)
            self.assertFalse(any(p.startswith("/iso/") for p in files))  # all on ext4
            spec = f"{out}?offset={part['start_bytes']}"
            for name in names:
                data = subprocess.run(
                    ["debugfs", "-R", f"cat /iso/{name}", spec],
                    capture_output=True,
                    check=True,
                ).stdout
                self.assertEqual(data, isos[name].read_bytes())
            subprocess.run(
                ["e2fsck", "-f", "-n", spec], check=True, capture_output=True
            )
            if shutil.which("sgdisk"):
                check = subprocess.run(
                    ["sgdisk", "-v", str(out)], capture_output=True, text=True
                )
                self.assertIn("No problems found", check.stdout)
            self.assertEqual(receipt["manifest"]["iso_partition_uuid"], part["uuid"])


@unittest.skipUnless(
    HAVE_XORRISO and HAVE_GRUB and HAVE_GRUB_PC,
    "xorriso, grub-efi-amd64-bin and grub-pc-bin required",
)
class LegacyBiosLayoutTests(unittest.TestCase):
    def test_mbr_and_core_are_laid_out_like_grub_bios_setup(self):
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            isos = make_isos(base)
            out = base / "bios.img"
            receipt = mb.build(
                [(isos["debian-live-test.iso"], "Debian")], out, legacy_bios=True
            )
            info = receipt["legacy_bios_boot"]
            self.assertTrue(receipt["manifest"]["legacy_bios"])
            self.assertEqual(receipt["image_sha256"], fat.sha256_file(out))
            data = out.read_bytes()
            mbr = data[:512]
            boot = Path("/usr/lib/grub/i386-pc/boot.img").read_bytes()
            self.assertEqual(mbr[0x66:0x68], b"\x90\x90")
            self.assertEqual(
                struct.unpack_from("<Q", mbr, 0x5C)[0], info["core_start_lba"]
            )
            # boot.img outside the patched fields, partition table untouched (protective 0xEE entry)
            self.assertEqual(mbr[:0x5C], boot[:0x5C])
            self.assertEqual(mbr[0x68:0x1B8], boot[0x68:0x1B8])
            self.assertEqual(mbr[446 + 4], 0xEE)
            self.assertEqual(mbr[510:], b"\x55\xaa")
            core = data[34 * 512 : (34 + info["core_sectors"]) * 512]
            start, length = struct.unpack_from("<QH", core, 512 - 12)
            self.assertEqual((start, length), (35, info["core_sectors"] - 1))
            # FAT32 files still intact and the GPT valid with a BIOS boot partition
            files = fat.read_fat32_files(out, fat.PART_START_LBA * 512)
            self.assertIn("/EFI/BOOT/BOOTX64.EFI", files)
            if shutil.which("sgdisk"):
                self.assertIn(
                    "No problems found",
                    subprocess.run(
                        ["sgdisk", "-v", str(out)], capture_output=True, text=True
                    ).stdout,
                )
                listing = subprocess.run(
                    ["sgdisk", "-p", str(out)], capture_output=True, text=True
                ).stdout
                self.assertIn("EF02", listing)

    def test_missing_grub_pc_is_refused_before_building(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            isos = make_isos(base)
            with mock.patch.object(mb, "GRUB_PC_DIR", base / "nowhere"):
                with self.assertRaisesRegex(mb.MultibootError, "grub-pc-bin"):
                    mb.build(
                        [(isos["debian-live-test.iso"], "Debian")],
                        base / "x.img",
                        legacy_bios=True,
                    )
            self.assertFalse((base / "x.img").exists())


def _seabios_boot(image: Path, timeout: int = 120) -> str:
    """Boot a snapshot of the image with QEMU's default BIOS (SeaBIOS); return serial output."""
    log = image.with_suffix(".serial.log")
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
            f"file={image},format=raw,snapshot=on",
            "-serial",
            f"file:{log}",
        ],
        check=True,
        capture_output=True,
        timeout=timeout,
    )
    return log.read_text(errors="replace")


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

    @unittest.skipUnless(HAVE_E2FS, "e2fsprogs required")
    def test_iso_of_4_gib_goes_to_ext4_and_grub_opens_it(self):
        # The ISO is padded past FAT32's file limit as a sparse file, so the
        # test needs little real disk. The small ISO stays on FAT32.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            isos = make_isos(base)
            big = base / "archlinux-big.iso"
            shutil.copyfile(isos["archlinux-test.iso"], big)
            with big.open("r+b") as handle:
                handle.truncate(fat.FAT32_MAX_FILE + 1)
            out = base / "probe-big.img"
            receipt = mb.build(
                [(big, "Arch"), (isos["ubuntu-24.04-test.iso"], "Ubuntu")],
                out,
                probe=True,
            )
            stores = {
                e["file_name"]: e["store"] for e in receipt["manifest"]["entries"]
            }
            self.assertEqual(
                stores, {"archlinux-big.iso": "ext4", "ubuntu-24.04-test.iso": "fat32"}
            )
            receipt_path = base / "receipt-big.json"
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "hardware" / "verify_qemu_ovmf_boot.py"),
                    "--image",
                    str(out),
                    "--timeout",
                    "180",
                    "--output",
                    str(receipt_path),
                ],
                check=True,
                capture_output=True,
            )
            text = receipt_path.read_text()
            self.assertEqual(json.loads(text)["status"], "passed")
            found = set(re.findall(r"ARCWYRE_PROBE_OK ([A-Za-z0-9._-]+\.iso)", text))
            self.assertEqual(found, {"archlinux-big.iso", "ubuntu-24.04-test.iso"})


@unittest.skipUnless(
    HAVE_XORRISO
    and HAVE_GRUB
    and HAVE_GRUB_PC
    and HAVE_E2FS
    and shutil.which("qemu-system-x86_64"),
    "xorriso, GRUB (EFI and PC), e2fsprogs and QEMU required",
)
class SeaBiosGrubProbeTest(unittest.TestCase):
    def test_legacy_bios_grub_opens_isos_on_fat32_and_ext4(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            isos = make_isos(base)
            out = base / "bios-probe.img"
            names = ["ubuntu-24.04-test.iso", "fedora-test.iso"]
            # One ISO forced onto ext4 is enough to prove BIOS GRUB reads the second partition.
            receipt = mb.build(
                [(isos[n], n) for n in names],
                out,
                probe=True,
                iso_store="ext4",
                legacy_bios=True,
            )
            before = fat.sha256_file(out)
            text = _seabios_boot(out)
            self.assertEqual(
                fat.sha256_file(out), before
            )  # snapshot: image never modified
            self.assertIn(mb.PROBE_MARKER, text)
            self.assertEqual(
                set(re.findall(r"ARCWYRE_PROBE_OK ([A-Za-z0-9._-]+\.iso)", text)),
                set(names),
            )
            self.assertTrue(
                all(e["store"] == "ext4" for e in receipt["manifest"]["entries"])
            )
            if _ovmf_ready():  # the same image must still start under UEFI
                receipt_path = base / "uefi.json"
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
                uefi = receipt_path.read_text()
                self.assertEqual(json.loads(uefi)["status"], "passed")
                self.assertEqual(
                    set(re.findall(r"ARCWYRE_PROBE_OK ([A-Za-z0-9._-]+\.iso)", uefi)),
                    set(names),
                )


class SignatureCheckTests(unittest.TestCase):
    def test_unsigned_and_non_pe_files_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            junk = Path(tmp) / "junk.efi"
            junk.write_bytes(b"MZ" + b"\0" * 200)
            self.assertFalse(mb.has_authenticode_signature(junk))
            if HAVE_GRUB:
                unsigned = Path(tmp) / "grub.efi"
                mb.build_grub_efi(unsigned)
                self.assertFalse(mb.has_authenticode_signature(unsigned))

    @unittest.skipUnless(HAVE_SIGNED, "shim-signed and grub-efi-amd64-signed required")
    def test_host_signed_binaries_have_signatures(self):
        chain = mb.signed_chain()
        self.assertTrue(mb.has_authenticode_signature(chain["shim"]))
        self.assertTrue(mb.has_authenticode_signature(chain["grub"]))

    def test_missing_signed_packages_are_refused_before_building(self):
        with tempfile.TemporaryDirectory() as tmp:
            nowhere = (Path(tmp) / "none.efi",)
            with mock.patch.object(mb, "SIGNED_SHIM", nowhere), mock.patch.object(
                mb, "SIGNED_GRUB", nowhere
            ):
                with self.assertRaisesRegex(mb.MultibootError, "shim-signed"):
                    mb.signed_chain()


def _secure_boot_boot(image: Path, timeout: int = 150) -> str:
    """Boot a snapshot with OVMF Secure Boot firmware and Microsoft keys enrolled (copy of the vars file)."""
    vars_copy = image.with_suffix(".vars.fd")
    shutil.copyfile(OVMF_MS_VARS, vars_copy)
    log = image.with_suffix(".sb.log")
    try:
        subprocess.run(
            [
                "qemu-system-x86_64",
                "-machine",
                "q35,smm=on",
                "-global",
                "driver=cfi.pflash01,property=secure,value=on",
                "-m",
                "1024",
                "-display",
                "none",
                "-no-reboot",
                "-nodefaults",
                "-drive",
                f"if=pflash,format=raw,readonly=on,file={OVMF_SB_CODE}",
                "-drive",
                f"if=pflash,format=raw,file={vars_copy}",
                "-drive",
                f"file={image},format=raw,snapshot=on,if=none,id=d0",
                "-device",
                "ide-hd,drive=d0,bus=ide.0",
                "-serial",
                f"file:{log}",
            ],
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        pass  # a refused loader leaves the firmware waiting; the log tells
    return log.read_text(errors="replace") if log.exists() else ""


@unittest.skipUnless(
    HAVE_XORRISO
    and HAVE_GRUB
    and HAVE_SIGNED
    and HAVE_E2FS
    and OVMF_SB_CODE.is_file()
    and OVMF_MS_VARS.is_file()
    and shutil.which("qemu-system-x86_64"),
    "xorriso, GRUB, signed shim/GRUB, e2fsprogs, QEMU and OVMF Secure Boot firmware required",
)
class SecureBootProbeTest(unittest.TestCase):
    def test_signed_chain_boots_with_secure_boot_on_and_unsigned_grub_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            isos = make_isos(base)
            names = ["ubuntu-24.04-test.iso", "archlinux-test.iso"]
            signed = base / "signed.img"
            receipt = mb.build(
                [(isos[n], n) for n in names],
                signed,
                probe=True,
                iso_store="ext4",
                secure_boot=True,
            )
            chain = receipt["manifest"]["secure_boot_chain"]
            files = fat.read_fat32_files(signed, fat.PART_START_LBA * 512)
            self.assertEqual(files["/EFI/BOOT/BOOTX64.EFI"][1], chain["shim_sha256"])
            self.assertEqual(files["/EFI/BOOT/grubx64.efi"][1], chain["grub_sha256"])
            self.assertIn("/EFI/ubuntu/grub.cfg", files)
            before = fat.sha256_file(signed)
            text = _secure_boot_boot(signed)
            self.assertEqual(fat.sha256_file(signed), before)
            self.assertIn(mb.PROBE_MARKER, text)
            self.assertEqual(
                set(re.findall(r"ARCWYRE_PROBE_OK ([A-Za-z0-9._-]+\.iso)", text)),
                set(names),
            )

            # Control: the same firmware refuses the unsigned GRUB, so the pass above is Secure Boot, not luck.
            unsigned = base / "unsigned.img"
            mb.build([(isos["ubuntu-24.04-test.iso"], "u")], unsigned, probe=True)
            refused = _secure_boot_boot(unsigned, timeout=60)
            self.assertNotIn(mb.PROBE_MARKER, refused)
            self.assertNotIn("ARCWYRE_PROBE_OK", refused)


class GrubModuleTests(unittest.TestCase):
    def test_every_menu_command_is_built_into_both_core_images(self):
        # External modules are not copied onto the image, so a command the
        # menu uses must be inside the core image itself.
        menu = mb.render_menu([], "ABCD-1234", probe=False)
        for command, module in (("reboot", "reboot"), ("halt", "halt")):
            self.assertIn(f"{{ {command} }}", menu)
            self.assertIn(module, mb.GRUB_MODULES.split())
            self.assertIn(module, mb.GRUB_PC_MODULES.split())


if __name__ == "__main__":
    unittest.main()
