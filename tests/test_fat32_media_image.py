"""FAT32 media image builder: layout, read-back and independent validation.

Independent checks run when their tools exist: dosfstools fsck.fat, mtools,
the Linux kernel (read-only loop mount, root only) and QEMU + OVMF booting a
generated image. All work happens on regular files; no disk is touched.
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


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_tree(root: Path) -> dict[str, str]:
    files = {
        "efi/boot/bootx64.efi": os.urandom(100_000),
        "sources/install.swm": os.urandom(7_000_000),
        "sources/install2.swm": os.urandom(7_000_001),
        "sources/exact4k.bin": os.urandom(4096),
        "sources/empty.txt": b"",
        "SETUP.EXE": b"hi\n",
        "autorun.inf": b"[autorun]\n",
        "support/Long Folder Name With Spaces/Ünïcödé file.txt": "ä\n".encode(),
    }
    for i in range(300):
        files[f"boot/fonts/font_file_number_{i}.ttf"] = str(i).encode()
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return {"/" + rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}


class Fat32ImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.src = base / "src"
        cls.expected = make_tree(cls.src)
        cls.image = base / "media.img"
        cls.receipt = fat.build_image(cls.src, cls.image)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_receipt_and_independent_reader(self):
        r = self.receipt
        self.assertTrue(r["readback_verified"])
        self.assertTrue(r["uefi_x64_loader"])
        self.assertFalse(r["legacy_bios_boot"])
        self.assertEqual(r["bootability_claim"], "none")
        self.assertEqual(r["file_count"], len(self.expected))
        self.assertEqual(r["image_sha256"], sha(self.image))
        self.assertEqual(self.image.stat().st_size % (1024 * 1024), 0)
        files = fat.read_fat32_files(self.image, r["partition_start_bytes"])
        self.assertEqual({p: h for p, (_, h) in files.items()}, self.expected)

    def test_gpt_headers_and_backup_are_consistent(self):
        data = self.image.read_bytes()
        self.assertEqual(data[510:512], b"\x55\xaa")
        self.assertEqual(data[450], 0xEE)
        primary = data[512:1024]
        backup = data[-512:]
        for header in (primary, backup):
            self.assertEqual(header[:8], b"EFI PART")
            stored = int.from_bytes(header[16:20], "little")
            zeroed = header[:16] + b"\0\0\0\0" + header[20:92]
            self.assertEqual(stored, fat.crc32(zeroed))
        entries = data[1024 : 1024 + 128 * 128]
        self.assertEqual(int.from_bytes(primary[88:92], "little"), fat.crc32(entries))
        self.assertEqual(entries[:16], fat.BASIC_DATA_GUID.bytes_le)
        self.assertEqual(int.from_bytes(entries[32:40], "little"), fat.PART_START_LBA)

    @unittest.skipUnless(shutil.which("fsck.fat"), "dosfstools not installed")
    def test_fsck_fat_reports_clean_volume(self):
        part = Path(self.tmp.name) / "part.img"
        with self.image.open("rb") as src, part.open("wb") as dst:
            src.seek(self.receipt["partition_start_bytes"])
            shutil.copyfileobj(src, dst)
        result = subprocess.run(
            ["fsck.fat", "-n", "-v", str(part)], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        part.unlink()

    @unittest.skipUnless(shutil.which("mcopy"), "mtools not installed")
    def test_mtools_reads_every_file(self):
        env = {**os.environ, "LC_ALL": "C.UTF-8", "MTOOLS_SKIP_CHECK": "1"}
        target = f"{self.image}@@{self.receipt['partition_start_bytes']}"
        for rel, digest in self.expected.items():
            out = subprocess.run(
                ["mcopy", "-i", target, f"::{rel}", "-"], capture_output=True, env=env
            )
            self.assertEqual(out.returncode, 0, (rel, out.stderr))
            self.assertEqual(hashlib.sha256(out.stdout).hexdigest(), digest, rel)

    @unittest.skipUnless(
        sys.platform.startswith("linux")
        and hasattr(os, "geteuid")
        and os.geteuid() == 0
        and shutil.which("losetup")
        and "vfat" in Path("/proc/filesystems").read_text(),
        "needs root, losetup and a kernel with vfat",
    )
    def test_linux_kernel_parses_gpt_and_mounts_read_only(self):
        loop = subprocess.run(
            [
                "losetup",
                "--find",
                "--show",
                "--partscan",
                "--read-only",
                str(self.image),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if not Path(f"{loop}p1").exists():
            subprocess.run(["losetup", "-d", loop], check=True)
            self.skipTest("kernel did not create loop partition devices")
        mount = Path(self.tmp.name) / "mnt"
        mount.mkdir(exist_ok=True)
        try:
            if shutil.which("udevadm"):
                subprocess.run(["udevadm", "settle"], capture_output=True)
            subprocess.run(
                ["mount", "-o", "ro,utf8", "-t", "vfat", f"{loop}p1", str(mount)],
                check=True,
                capture_output=True,
            )
            try:
                for rel, digest in self.expected.items():
                    self.assertEqual(sha(mount / rel.lstrip("/")), digest, rel)
            finally:
                subprocess.run(["umount", str(mount)], check=True)
        finally:
            subprocess.run(["losetup", "-d", loop], check=True)


class RefusalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.src = self.base / "src"
        self.src.mkdir()
        (self.src / "a.txt").write_text("a")

    def tearDown(self):
        self.tmp.cleanup()

    def test_real_8_3_name_is_kept_beside_a_long_name_that_would_alias_to_it(self):
        (self.src / "foobarbaz.txt").write_text("long")
        (self.src / "FOOBAR~1.TXT").write_text("short")
        out = self.base / "alias.img"
        receipt = fat.build_image(self.src, out)
        files = fat.read_fat32_files(out, receipt["partition_start_bytes"])
        self.assertIn("/foobarbaz.txt", files)
        self.assertIn("/FOOBAR~1.TXT", files)

    def test_surrogate_pair_across_long_name_entries_reads_back(self):
        # 12 ASCII characters put the emoji's two UTF-16 halves in different
        # 13-unit long-name entries.
        name = "aaaaaaaaaaaa\U0001f600.txt"
        (self.src / name).write_text("emoji")
        out = self.base / "emoji.img"
        receipt = fat.build_image(self.src, out)
        files = fat.read_fat32_files(out, receipt["partition_start_bytes"])
        self.assertIn("/" + name, files)

    def test_refuses_existing_output_and_devices(self):
        out = self.base / "exists.img"
        out.write_bytes(b"keep")
        with self.assertRaises(fat.BuildError):
            fat.build_image(self.src, out)
        self.assertEqual(out.read_bytes(), b"keep")
        with self.assertRaises(fat.BuildError):
            fat.build_image(self.src, Path("/dev/sdz"))

    def test_refuses_oversized_files_symlinks_and_case_collisions(self):
        big = self.src / "install.wim"
        with big.open("wb") as handle:
            handle.truncate(fat.FAT32_MAX_FILE + 1)
        with self.assertRaisesRegex(fat.BuildError, "under 4 GiB"):
            fat.build_image(self.src, self.base / "a.img")
        big.unlink()
        (self.src / "link").symlink_to(self.src / "a.txt")
        with self.assertRaisesRegex(fat.BuildError, "symbolic links"):
            fat.build_image(self.src, self.base / "b.img")
        (self.src / "link").unlink()
        (self.src / "A.TXT").write_text("b")
        if len(list(self.src.iterdir())) == 2:  # case-sensitive host filesystem
            with self.assertRaisesRegex(fat.BuildError, "only by case"):
                fat.build_image(self.src, self.base / "c.img")
        self.assertFalse((self.base / "c.img").exists())


class ManifestBindingTests(unittest.TestCase):
    def test_build_is_bound_to_prepared_manifest(self):
        checker = fat._load_manifest_checker()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "src"
            (src / "efi" / "boot").mkdir(parents=True)
            (src / "efi" / "boot" / "bootx64.efi").write_bytes(os.urandom(5000))
            (src / "setup.exe").write_bytes(b"setup")
            manifest = checker.capture_media_manifest(src)
            receipt = fat.build_image(src, base / "ok.img", expected_manifest=manifest)
            self.assertTrue(receipt["manifest_bound"])
            self.assertEqual(receipt["manifest_sha256"], manifest["manifest_sha256"])
            (src / "setup.exe").write_bytes(b"changed")
            with self.assertRaisesRegex(fat.BuildError, "prepared manifest"):
                fat.build_image(src, base / "tampered.img", expected_manifest=manifest)
            self.assertFalse((base / "tampered.img").exists())


def _qemu_ready() -> bool:
    sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
    import verify_qemu_ovmf_boot as q

    tools, missing = q.find_self_test_toolchain()
    return (
        not missing
        and q.find_qemu_binary() is not None
        and q.find_ovmf_firmware() is not None
    )


@unittest.skipUnless(_qemu_ready(), "clang, lld-link, QEMU and OVMF required")
class OvmfBootTest(unittest.TestCase):
    def test_ovmf_boots_bootx64_from_generated_image(self):
        import verify_qemu_ovmf_boot as q

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            efi_dir = base / "src" / "efi" / "boot"
            efi_dir.mkdir(parents=True)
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
                    f"/out:{efi_dir / 'bootx64.efi'}",
                    str(base / "boot.obj"),
                ],
                check=True,
            )
            (base / "src" / "sources").mkdir()
            (base / "src" / "sources" / "install.swm").write_bytes(
                os.urandom(2_000_000)
            )
            image = base / "boot.img"
            fat.build_image(base / "src", image)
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
            self.assertFalse(receipt["physical_hardware_compatibility_proven"])


if __name__ == "__main__":
    unittest.main()
