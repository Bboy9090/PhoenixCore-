#!/usr/bin/env python3
"""Build a GPT/UEFI multiboot USB image that starts several Linux ISOs from files.

Layout (via build_fat32_media_image.py): GPT + one FAT32 partition holding
  /EFI/BOOT/BOOTX64.EFI          GRUB, built here with grub-mkstandalone
  /boot/grub/arcwyre-multiboot.cfg  generated menu
  /iso/<name>.iso                the verified ISOs, unchanged
  /arcwyre-multiboot.json        deterministic manifest (sorted, hashed)
ISOs of 4 GiB or more (FAT32's file limit), or every ISO with --iso-store ext4,
go on a second GPT partition formatted ext4 (label ARCWYREISO) under /iso.
GRUB finds it by its filesystem UUID; each live system's own ISO scan reads
ext4. Creating it needs mkfs.ext4 and debugfs (e2fsprogs, Linux host); every
ISO is read back from the ext4 filesystem and must hash to the source.

Each menu entry uses the live system's own boot-from-ISO-file support, with
kernel and initrd paths read from the ISO's directory tree (never guessed):
  casper (Ubuntu)      iso-scan/filename=
  live-boot (Debian)   findiso=
  dracut (Fedora)      iso-scan/filename= + root=live:CDLABEL=<volume label>
  archiso (Arch)       img_dev=/dev/disk/by-uuid/<FAT serial> img_loop=
Other ISOs are refused.
With --legacy-bios the image also starts on PCs booting in legacy BIOS (CSM)
mode: GRUB's i386-pc boot code goes in the MBR boot area (partition table
kept) and its core image in a small GPT "BIOS boot" partition before the
first data partition, laid out as grub-bios-setup would for a hard disk.
Needs grub-pc-bin (i386-pc modules); both boot sectors are read back.
Without --secure-boot, GRUB built here is unsigned and PCs with Secure Boot
enabled refuse it. With --secure-boot the UEFI loader is the distribution's
Microsoft-signed shim (BOOTX64.EFI) starting its vendor-signed GRUB
(grubx64.efi), both copied unchanged from the host's shim-signed and
grub-efi-amd64-signed packages, which must carry Authenticode signatures.
Only systems whose kernels that shim trusts (for Ubuntu's shim: Ubuntu)
then start with Secure Boot on; the others still need it off.
The image is written to a USB drive only by ARCWYRE Drive's guarded writer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_fat32_media_image as fat  # noqa: E402

SCHEMA = "bws.multiboot-image/v1"
GRUB_MODULES = "part_gpt part_msdos fat ext2 iso9660 loopback linux normal configfile echo test search search_fs_file regexp all_video gfxterm halt reboot"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,120}\.iso$")
CFG_SAFE = re.compile(r"^[A-Za-z0-9._+/=:-]*$")
PROBE_MARKER = "PHOENIX_KEY_UEFI_BOOT_OK"
SECTOR = 512
MIB = 1024 * 1024
LINUX_FS_GUID = uuid.UUID("0FC63DAF-8483-4772-8E79-3D69D8477DE4")
ISO_FS_LABEL = "ARCWYREISO"
ISO_FS_PLACEHOLDER = "@ISO_FS_ID@"
SIGNED_SHIM = (
    Path("/usr/lib/shim/shimx64.efi.signed"),
    Path("/usr/lib/shim/shimx64.efi.signed.latest"),
)
SIGNED_GRUB = (Path("/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed"),)
SIGNED_MOK_MANAGER = (
    Path("/usr/lib/shim/mmx64.efi.signed"),
    Path("/usr/lib/shim/mmx64.efi"),
)
STUB_CFG = "search --no-floppy --file --set=root /boot/grub/arcwyre-multiboot.cfg\nconfigfile ($root)/boot/grub/arcwyre-multiboot.cfg\n"
BIOS_BOOT_GUID = uuid.UUID("21686148-6449-6E6F-744E-656564454649")
GRUB_PC_DIR = Path("/usr/lib/grub/i386-pc")
GRUB_PC_MODULES = "biosdisk part_gpt part_msdos fat ext2 iso9660 loopback linux linux16 normal configfile echo test search search_fs_file search_fs_uuid search_label regexp all_video gfxterm font gzio ls cat sleep true halt reboot serial terminal"


class MultibootError(RuntimeError):
    pass


# ─── ISO-9660 directory reading (Rock Ridge names when present) ─────────────


class Iso:
    def __init__(self, path: Path):
        self.path = path
        self.f = path.open("rb")
        self.f.seek(16 * 2048)
        pvd = self.f.read(2048)
        if pvd[0] != 1 or pvd[1:6] != b"CD001":
            raise MultibootError(f"{path.name} is not an ISO-9660 image")
        self.volume_label = pvd[40:72].decode("ascii", errors="ignore").strip()
        self.root = self._record_extent(pvd[156:190])

    def close(self) -> None:
        self.f.close()

    @staticmethod
    def _record_extent(record: bytes) -> tuple[int, int]:
        return (
            struct.unpack_from("<I", record, 2)[0],
            struct.unpack_from("<I", record, 10)[0],
        )

    def _entries(
        self, extent: tuple[int, int]
    ) -> list[tuple[str, bool, tuple[int, int]]]:
        lba, length = extent
        self.f.seek(lba * 2048)
        data = self.f.read(min(length, 4 * 1024 * 1024))
        out, i = [], 0
        while i < len(data):
            size = data[i]
            if size == 0:
                i = (i // 2048 + 1) * 2048
                continue
            rec = data[i : i + size]
            name_len = rec[32]
            raw = rec[33 : 33 + name_len]
            if raw not in (b"\x00", b"\x01"):
                name = raw.decode("ascii", errors="ignore").split(";")[0].rstrip(".")
                su_start = 33 + name_len + (1 - name_len % 2)
                rr = self._rock_ridge_name(rec[su_start:])
                out.append(
                    (rr or name.lower(), bool(rec[25] & 0x02), self._record_extent(rec))
                )
            i += size
        return out

    @staticmethod
    def _rock_ridge_name(su: bytes) -> str | None:
        j, parts = 0, []
        while j + 4 <= len(su):
            sig, length = su[j : j + 2], su[j + 2]
            if length < 4:
                break
            if sig == b"NM" and j + 5 <= len(su):
                parts.append(su[j + 5 : j + length].decode("utf-8", errors="ignore"))
            j += length
        return "".join(parts) or None

    def listdir(self, path: str) -> list[str]:
        extent = self.root
        for part in [p for p in path.strip("/").split("/") if p]:
            match = [e for e in self._entries(extent) if e[0] == part and e[1]]
            if not match:
                return []
            extent = match[0][2]
        return [name for name, _, _ in self._entries(extent)]


# ─── Menu entries ────────────────────────────────────────────────────────────


def _pick(names: list[str], *patterns: str) -> str | None:
    for pattern in patterns:
        hits = sorted(n for n in names if re.fullmatch(pattern, n))
        if hits:
            return hits[-1]
    return None


def plan_entry(iso_path: Path, file_name: str, title: str) -> dict[str, Any]:
    iso = Iso(iso_path)
    try:
        top = set(iso.listdir("/"))
        loop_path = f"/iso/{file_name}"
        if "casper" in top:
            names = iso.listdir("/casper")
            kernel, initrd = _pick(names, r"vmlinuz", r"vmlinuz\.efi"), _pick(
                names, r"initrd", r"initrd\.lz", r"initrd\.gz"
            )
            flavor, base = "casper", "/casper"
            params = f"boot=casper iso-scan/filename={loop_path} quiet splash ---"
        elif "live" in top:
            names = iso.listdir("/live")
            kernel, initrd = _pick(names, r"vmlinuz", r"vmlinuz-.*"), _pick(
                names, r"initrd\.img", r"initrd\.img-.*"
            )
            flavor, base = "live-boot", "/live"
            params = f"boot=live components findiso={loop_path} quiet splash"
        elif "arch" in top:
            names = iso.listdir("/arch/boot/x86_64")
            kernel, initrd = _pick(names, r"vmlinuz-linux"), _pick(
                names, r"initramfs-linux\.img"
            )
            flavor, base = "archiso", "/arch/boot/x86_64"
            params = f"img_dev=/dev/disk/by-uuid/{ISO_FS_PLACEHOLDER} img_loop={loop_path} archisobasedir=arch"
        elif "images" in top and "pxeboot" in iso.listdir("/images"):
            names = iso.listdir("/images/pxeboot")
            kernel, initrd = _pick(names, r"vmlinuz"), _pick(names, r"initrd\.img")
            flavor, base = "dracut", "/images/pxeboot"
            label = iso.volume_label
            if not label or not CFG_SAFE.match(label):
                raise MultibootError(
                    f"{file_name}: volume label {label!r} cannot be passed safely on the kernel command line"
                )
            params = f"iso-scan/filename={loop_path} root=live:CDLABEL={label} rd.live.image quiet"
        else:
            raise MultibootError(
                f"{file_name}: not a casper, live-boot, archiso or Fedora live ISO; multiboot does not support it"
            )
        if not kernel or not initrd:
            raise MultibootError(
                f"{file_name}: kernel or initrd not found under {base}"
            )
        return {
            "file_name": file_name,
            "title": title,
            "flavor": flavor,
            "kernel": f"{base}/{kernel}",
            "initrd": f"{base}/{initrd}",
            "kernel_params": params,
            "iso_volume_label": iso.volume_label,
        }
    finally:
        iso.close()


def render_menu(
    entries: list[dict[str, Any]],
    fat_serial: str,
    probe: bool,
    iso_fs_uuid: str | None = None,
    signed: bool = False,
) -> str:
    on_ext4 = [e for e in entries if e.get("store") == "ext4"]
    if on_ext4 and not (
        iso_fs_uuid
        and re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", iso_fs_uuid
        )
    ):
        raise MultibootError("internal error: ISO partition UUID missing or malformed")
    lines = [
        "# Generated by ARCWYRE Drive. Each entry starts an unchanged ISO file from /iso.",
        "set timeout=10",
        "set default=0",
        "insmod part_gpt",
        "insmod fat",
        "insmod iso9660",
        "insmod loopback",
        "insmod linux",
        "search --no-floppy --file --set=root /arcwyre-multiboot.json",
    ]
    if signed:
        # Signed GRUB has its modules built in and refuses insmod under Secure Boot lockdown.
        lines = [line for line in lines if not line.startswith("insmod ")]
        lines.insert(
            1,
            "# Secure Boot: started by the signed shim; kernels must be signed with a key that shim trusts.",
        )
    if on_ext4:
        lines += ([] if signed else ["insmod ext2"]) + [
            f"search --no-floppy --fs-uuid --set=isoroot {iso_fs_uuid}"
        ]
    lines.append("")

    def device(e: dict[str, Any]) -> str:
        return "($isoroot)" if e.get("store") == "ext4" else "($root)"

    if probe:
        lines[lines.index("set timeout=10")] = "set timeout=0"
        # BIOS GRUB draws on the VGA screen only; copy it to the serial port for the test.
        lines += [
            'if [ "$grub_platform" = "pc" ]; then serial --unit=0 --speed=115200; terminal_output --append serial; fi',
            "",
        ]
        lines += ['menuentry "ARCWYRE self-check" {']
        for e in entries:
            lines += [
                f'  if loopback loop {device(e)}/iso/{e["file_name"]}; then',
                f'    if test -f (loop){e["kernel"]}; then if test -f (loop){e["initrd"]}; then echo "ARCWYRE_PROBE_OK {e["file_name"]}"; fi; fi',
                "    loopback -d loop",
                "  fi",
            ]
        lines += [f'  echo "{PROBE_MARKER}"', "  halt", "}", ""]
    for e in entries:
        fs_id = iso_fs_uuid if e.get("store") == "ext4" else fat_serial
        params = (
            e["kernel_params"]
            .replace(ISO_FS_PLACEHOLDER, fs_id)
            .replace("@FAT_SERIAL@", fat_serial)
        )
        for value in (e["file_name"], e["kernel"], e["initrd"]):
            if not CFG_SAFE.match(value):
                raise MultibootError(f"unsafe character in {value!r}")
        title = re.sub(r"[^A-Za-z0-9 ._()+-]", "", e["title"])[:60] or e["file_name"]
        lines += [
            f'menuentry "{title}" {{',
            f'  loopback loop {device(e)}/iso/{e["file_name"]}',
            f'  linux (loop){e["kernel"]} {params}',
            f'  initrd (loop){e["initrd"]}',
            "}",
            "",
        ]
    lines += ['menuentry "Reboot" { reboot }', 'menuentry "Power off" { halt }', ""]
    return "\n".join(lines)


# ─── Secure Boot: the distribution's signed shim + GRUB ─────────────────────


def has_authenticode_signature(path: Path) -> bool:
    """True if the PE32+ file has a non-empty certificate table (IMAGE_DIRECTORY_ENTRY_SECURITY)."""
    data = path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        return False
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe : pe + 4] != b"PE\0\0":
        return False
    opt = pe + 24
    if struct.unpack_from("<H", data, opt)[0] != 0x20B:  # PE32+ only (x86_64 UEFI)
        return False
    if struct.unpack_from("<I", data, opt + 108)[0] <= 4:  # NumberOfRvaAndSizes
        return False
    offset, size = struct.unpack_from("<II", data, opt + 112 + 4 * 8)
    return size > 8 and offset + size <= len(data)


def _first_file(candidates: tuple[Path, ...]) -> Path | None:
    return next((c.resolve() for c in candidates if c.is_file()), None)


def signed_chain() -> dict[str, Any]:
    shim, grub = _first_file(SIGNED_SHIM), _first_file(SIGNED_GRUB)
    if not shim or not grub:
        raise MultibootError(
            "Secure Boot media needs the signed shim and GRUB from the host (install shim-signed and grub-efi-amd64-signed)"
        )
    for path in (shim, grub):
        if not has_authenticode_signature(path):
            raise MultibootError(
                f"{path} carries no Authenticode signature; refusing to use it for Secure Boot media"
            )
    mok = _first_file(SIGNED_MOK_MANAGER)
    versions = {}
    if shutil.which("dpkg-query"):
        query = subprocess.run(
            [
                "dpkg-query",
                "-W",
                "-f=${Package} ${Version}\n",
                "shim-signed",
                "grub-efi-amd64-signed",
            ],
            capture_output=True,
            text=True,
        )
        versions = dict(
            line.split(" ", 1) for line in query.stdout.splitlines() if " " in line
        )
    return {
        "shim": shim,
        "grub": grub,
        "mok_manager": mok if mok and has_authenticode_signature(mok) else None,
        "package_versions": versions,
    }


def place_signed_chain(tree: Path, chain: dict[str, Any]) -> dict[str, Any]:
    boot = tree / "EFI" / "BOOT"
    shutil.copyfile(chain["shim"], boot / "BOOTX64.EFI")
    shutil.copyfile(chain["grub"], boot / "grubx64.efi")
    if chain["mok_manager"]:
        shutil.copyfile(chain["mok_manager"], boot / "mmx64.efi")
    # Signed GRUB reads grub.cfg from its built-in prefix (/EFI/ubuntu or /EFI/debian) or from its own folder.
    for folder in (boot, tree / "EFI" / "ubuntu", tree / "EFI" / "debian"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "grub.cfg").write_text(STUB_CFG, encoding="ascii")
    return {
        "shim_sha256": fat.sha256_file(boot / "BOOTX64.EFI"),
        "grub_sha256": fat.sha256_file(boot / "grubx64.efi"),
        "mok_manager_sha256": (
            fat.sha256_file(boot / "mmx64.efi") if chain["mok_manager"] else None
        ),
        "package_versions": chain["package_versions"],
        "source": "copied unchanged from the host's signed packages; corresponding source is published by the distribution",
    }


# ─── Legacy BIOS boot (GRUB i386-pc) ────────────────────────────────────────


feat/arcwyre-drive-windows-media-legacy-bios-20261226
def build_grub_bios(
    out: Path, stub_cfg: str = STUB_CFG, extra_modules: tuple[str, ...] = ()
) -> str:

def build_grub_bios(out: Path, stub_cfg: str = STUB_CFG) -> str:
main
    mkimage = shutil.which("grub-mkimage")
    if not mkimage or not (GRUB_PC_DIR / "boot.img").is_file():
        raise MultibootError(
            "legacy BIOS boot needs grub-mkimage and the i386-pc modules (install grub-pc-bin)"
        )
    with tempfile.TemporaryDirectory(prefix="arcwyre-grub-pc-") as tmp:
        stub = Path(tmp) / "stub.cfg"
        stub.write_text(stub_cfg, encoding="ascii")
        result = subprocess.run(
            [
                mkimage,
                "-O",
                "i386-pc",
                "-d",
                str(GRUB_PC_DIR),
                "-o",
                str(out),
                "-p",
                "/boot/grub",
                "-c",
                str(stub),
                *GRUB_PC_MODULES.split(),
                *extra_modules,
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise MultibootError(
                f"grub-mkimage (i386-pc) failed: {result.stderr.strip()}"
            )
    return fat.sha256_file(out)


def _rewrite_gpt_entries(f, mutate) -> None:
    """Apply mutate(entries) to the GPT entry array and rewrite both copies."""
    f.seek(SECTOR)
    hdr = bytearray(f.read(SECTOR))
    fields = struct.unpack_from("<8sIIIIQQQQ16sQIII", hdr)
    if fields[0] != b"EFI PART":
        raise MultibootError("internal error: image has no GPT")
    backup_lba, entries_lba, count, entry_size = (
        fields[6],
        fields[10],
        fields[11],
        fields[12],
    )
    f.seek(entries_lba * SECTOR)
    entries = bytearray(f.read(count * entry_size))
    mutate(entries, count, entry_size)
    entries_crc = fat.crc32(bytes(entries))
    backup_entries = backup_lba - (count * entry_size + SECTOR - 1) // SECTOR

    def header(current: int, other: int, at: int) -> bytes:
        h = bytearray(hdr[:SECTOR])
        struct.pack_into("<QQ", h, 24, current, other)
        struct.pack_into("<Q", h, 72, at)
        struct.pack_into("<I", h, 88, entries_crc)
        struct.pack_into("<I", h, 16, 0)
        struct.pack_into("<I", h, 16, fat.crc32(bytes(h[:92])))
        return bytes(h)

    for lba, data in (
        (1, header(1, backup_lba, entries_lba)),
        (entries_lba, bytes(entries)),
        (backup_entries, bytes(entries)),
        (backup_lba, header(backup_lba, 1, backup_entries)),
    ):
        f.seek(lba * SECTOR)
        f.write(data)


def install_bios_boot(image: Path, core_path: Path) -> dict[str, Any]:
    """MBR boot code + core image in a GPT BIOS boot partition, as grub-bios-setup does for a hard disk."""
    core = bytearray(core_path.read_bytes())
    boot = (GRUB_PC_DIR / "boot.img").read_bytes()
    if len(boot) != SECTOR or boot[510:512] != b"\x55\xaa":
        raise MultibootError("unexpected GRUB boot.img")
    sectors = -(-len(core) // SECTOR)
    start = 34  # first LBA after the primary GPT entry array (128 x 128 bytes)
    placed: dict[str, int] = {}

    def add_entry(entries: bytearray, count: int, size: int) -> None:
        used = [
            i for i in range(count) if entries[i * size : i * size + 16] != b"\0" * 16
        ]
        if any(
            entries[i * size : i * size + 16] == BIOS_BOOT_GUID.bytes_le for i in used
        ):
            raise MultibootError("this image already has a BIOS boot partition")
        first = min(struct.unpack_from("<Q", entries, i * size + 32)[0] for i in used)
        if start + sectors > first:
            raise MultibootError(
                f"GRUB core image ({sectors} sectors) does not fit before the first partition"
            )
        free = next((i for i in range(count) if i not in used), None)
        if free is None:
            raise MultibootError("no free GPT entry for the BIOS boot partition")
        entry = bytearray(size)
        struct.pack_into(
            "<16s16sQQQ",
            entry,
            0,
            BIOS_BOOT_GUID.bytes_le,
            uuid.uuid4().bytes_le,
            start,
            first - 1,
            0,
        )
        name = "BIOS boot".encode("utf-16-le")
        entry[56 : 56 + len(name)] = name
        entries[free * size : (free + 1) * size] = entry
        placed.update(number=free + 1, last=first - 1)

    # diskboot.img's blocklist (end of the core's first sector) names the rest of the core.
    struct.pack_into("<QH", core, SECTOR - 12, start + 1, sectors - 1)
    core += b"\0" * (sectors * SECTOR - len(core))
    with image.open("r+b") as f:
        _rewrite_gpt_entries(f, add_entry)
        f.seek(start * SECTOR)
        f.write(core)
        f.seek(0)
        mbr = f.read(SECTOR)
        new = (
            bytearray(boot[:0x1B8]) + mbr[0x1B8:0x1FE] + b"\x55\xaa"
        )  # keep disk signature and partition table
        struct.pack_into("<Q", new, 0x5C, start)  # where boot.img loads the core from
        new[0x66:0x68] = (
            b"\x90\x90"  # hard-disk install: skip the floppy drive-number check, as grub-bios-setup does
        )
        f.seek(0)
        f.write(new)
        f.flush()
        os.fsync(f.fileno())
    with image.open("rb") as f:
        mbr_back = f.read(SECTOR)
        f.seek(start * SECTOR)
        core_back = f.read(sectors * SECTOR)
    if mbr_back != bytes(new) or core_back != bytes(core):
        raise MultibootError("BIOS boot code did not read back as written")
    return {
        "bios_boot_partition_number": placed["number"],
        "core_start_lba": start,
        "core_sectors": sectors,
        "mbr_boot_code_sha256": hashlib.sha256(bytes(new[:0x1B8])).hexdigest(),
        "core_image_sha256": hashlib.sha256(bytes(core)).hexdigest(),
    }


# ─── Second partition (ext4) for ISOs FAT32 cannot hold ─────────────────────


def e2fs_tools() -> tuple[str, str, str]:
    tools = tuple(shutil.which(t) for t in ("mkfs.ext4", "debugfs", "e2fsck"))
    if not all(tools):
        raise MultibootError(
            "ISOs of 4 GiB or more go on an ext4 partition, which needs mkfs.ext4, debugfs and e2fsck (e2fsprogs); build on Linux"
        )
    return tools  # type: ignore[return-value]


def iso_partition_bytes(sizes: list[int]) -> int:
    # Room for the files, ext4 metadata (one inode per MiB, journal) and 64 MiB spare.
    need = sum(-(-size // 4096) * 4096 for size in sizes)
    total = need + need // 32 + 192 * MIB
    return -(-total // (4 * MIB)) * 4 * MIB


def add_iso_partition(
    image: Path, files_dir: Path, fs_uuid: str, part_bytes: int
) -> dict[str, Any]:
    """Append an ext4 partition holding files_dir to a single-partition GPT image."""
    mkfs, _, _ = e2fs_tools()
    with image.open("r+b") as f:
        f.seek(SECTOR)
        hdr = f.read(92)
        if hdr[:8] != b"EFI PART":
            raise MultibootError("internal error: FAT image has no GPT")
        fields = struct.unpack_from("<8sIIIIQQQQ16sQIII", hdr)
        disk_guid, entries_lba, count, entry_size = (
            fields[9],
            fields[10],
            fields[11],
            fields[12],
        )
        if (entries_lba, count, entry_size) != (2, fat.GPT_ENTRIES, fat.GPT_ENTRY_SIZE):
            raise MultibootError("internal error: unexpected GPT layout")
        f.seek(entries_lba * SECTOR)
        entries = bytearray(f.read(count * entry_size))
        if entries[entry_size : entry_size + 16] != b"\0" * 16:
            raise MultibootError(
                "internal error: FAT image already has a second partition"
            )
        old_sectors = image.stat().st_size // SECTOR
        f.seek((old_sectors - 33) * SECTOR)
        f.write(b"\0" * 33 * SECTOR)  # old backup GPT: now inside unused space
        start = -(-old_sectors // 2048) * 2048
        part_sectors = part_bytes // SECTOR
        total = -(-(start + part_sectors + 33) // 2048) * 2048
        last_lba = total - 1
        part_last = last_lba - 33
        part_sectors = (part_last - start + 1) // 8 * 8
        part_last = start + part_sectors - 1
        f.truncate(total * SECTOR)
        entry = bytearray(entry_size)
        struct.pack_into(
            "<16s16sQQQ",
            entry,
            0,
            LINUX_FS_GUID.bytes_le,
            uuid.uuid4().bytes_le,
            start,
            part_last,
            0,
        )
        name = "ARCWYRE ISOS".encode("utf-16-le")
        entry[56 : 56 + len(name)] = name
        entries[entry_size : 2 * entry_size] = entry
        entries_crc = fat.crc32(bytes(entries))

        def header(current: int, backup: int, at: int) -> bytes:
            h = bytearray(SECTOR)
            struct.pack_into(
                "<8sIIIIQQQQ16sQIII",
                h,
                0,
                b"EFI PART",
                0x00010000,
                92,
                0,
                0,
                current,
                backup,
                34,
                last_lba - 33,
                disk_guid,
                at,
                count,
                entry_size,
                entries_crc,
            )
            struct.pack_into("<I", h, 16, fat.crc32(bytes(h[:92])))
            return bytes(h)

        for lba, data in (
            (1, header(1, last_lba, 2)),
            (2, bytes(entries)),
            (last_lba - 32, bytes(entries)),
            (last_lba, header(last_lba, 1, last_lba - 32)),
        ):
            f.seek(lba * SECTOR)
            f.write(data)
        f.seek(446 + 12)
        f.write(struct.pack("<I", min(last_lba, 0xFFFFFFFF)))
    cmd = [
        mkfs,
        "-q",
        "-F",
        "-t",
        "ext4",
        "-b",
        "4096",
        "-T",
        "largefile",
        "-m",
        "0",
        "-O",
        "^metadata_csum_seed",
        "-L",
        ISO_FS_LABEL,
        "-U",
        fs_uuid,
        "-E",
        f"offset={start * SECTOR}",
        "-d",
        str(files_dir),
        str(image),
        str(part_sectors * SECTOR // 4096),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise MultibootError(
            f"mkfs.ext4 failed: {result.stderr.strip() or result.stdout.strip()}"
        )
    return {
        "start_bytes": start * SECTOR,
        "size_bytes": part_sectors * SECTOR,
        "partition_number": 2,
    }


def check_iso_partition(image: Path, offset: int, expected: dict[str, str]) -> None:
    """fsck the ext4 partition, then hash every ISO read back through debugfs."""
    _, debugfs, e2fsck = e2fs_tools()
    spec = f"{image}?offset={offset}"
    fsck = subprocess.run([e2fsck, "-f", "-n", spec], capture_output=True, text=True)
    if fsck.returncode != 0:
        raise MultibootError(
            f"e2fsck reported problems on the ISO partition: {(fsck.stdout + fsck.stderr).strip()[-400:]}"
        )
    listing = subprocess.run(
        [debugfs, "-R", "ls -p /iso", spec], capture_output=True, text=True
    )
    present = {
        line.split("/")[5]
        for line in listing.stdout.splitlines()
        if line.count("/") >= 6 and line.split("/")[5] not in (".", "..")
    }
    if present != set(expected):
        raise MultibootError(
            f"ISO partition holds {sorted(present)}, expected {sorted(expected)}"
        )
    for name, sha in expected.items():
        digest = hashlib.sha256()
        with subprocess.Popen(
            [debugfs, "-R", f"cat /iso/{name}", spec],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            assert proc.stdout is not None
            for block in iter(lambda: proc.stdout.read(4 * MIB), b""):
                digest.update(block)
        if proc.returncode != 0 or digest.hexdigest() != sha:
            raise MultibootError(
                f"{name} read back from the ISO partition does not match the source"
            )


def build_grub_efi(out: Path) -> str:
    tool = shutil.which("grub-mkstandalone")
    if not tool or not Path("/usr/lib/grub/x86_64-efi").is_dir():
        raise MultibootError(
            "grub-mkstandalone with x86_64-efi modules is required (install grub-efi-amd64-bin)"
        )
    with tempfile.TemporaryDirectory(prefix="arcwyre-grub-") as tmp:
        stub = Path(tmp) / "grub.cfg"
        stub.write_text(
            "search --no-floppy --file --set=root /boot/grub/arcwyre-multiboot.cfg\nconfigfile ($root)/boot/grub/arcwyre-multiboot.cfg\n",
            encoding="ascii",
        )
        result = subprocess.run(
            [
                tool,
                "-O",
                "x86_64-efi",
                f"--modules={GRUB_MODULES}",
                "--locales=",
                "--fonts=",
                "--themes=",
                "-o",
                str(out),
                f"boot/grub/grub.cfg={stub}",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise MultibootError(f"grub-mkstandalone failed: {result.stderr.strip()}")
    version = subprocess.run(
        [tool, "--version"], capture_output=True, text=True
    ).stdout.strip()
    return version


def build(
    isos: list[tuple[Path, str]],
    output: Path,
    probe: bool = False,
    iso_store: str = "auto",
    legacy_bios: bool = False,
    secure_boot: bool = False,
) -> dict[str, Any]:
    if not isos:
        raise MultibootError("choose at least one ISO")
    if iso_store not in ("auto", "ext4"):
        raise MultibootError("iso store must be auto or ext4")
    if output.exists() or output.is_symlink():
        raise MultibootError("output already exists; choose a new file name")
    if str(output).startswith(("/dev/", "\\\\.\\", "\\\\?\\")):
        raise MultibootError("output must be a regular file, never a device")
    seen: set[str] = set()
    planned = []
    for path, title in isos:
        if not path.is_file():
            raise MultibootError(f"{path} not found")
        name = path.name
        if not NAME_RE.match(name):
            raise MultibootError(
                f"{name}: rename the file to letters, digits, dots, dashes or underscores ending in .iso"
            )
        if name.lower() in seen:
            raise MultibootError(f"{name} is listed twice")
        seen.add(name.lower())
        entry = plan_entry(path, name, title)
        entry["store"] = (
            "ext4"
            if iso_store == "ext4" or path.stat().st_size > fat.FAT32_MAX_FILE
            else "fat32"
        )
        planned.append((path, entry))
    planned.sort(key=lambda item: item[1]["title"].lower())
    on_ext4 = [item for item in planned if item[1]["store"] == "ext4"]
    if on_ext4:
        e2fs_tools()  # fail before any copying
    chain = signed_chain() if secure_boot else None  # fail before any copying
    if legacy_bios and not (
        shutil.which("grub-mkimage") and (GRUB_PC_DIR / "boot.img").is_file()
    ):
        raise MultibootError(
            "legacy BIOS boot needs grub-mkimage and the i386-pc modules (install grub-pc-bin)"
        )
    iso_fs_uuid = str(uuid.uuid4()) if on_ext4 else None

    volume_id = int.from_bytes(os.urandom(4), "little")
    fat_serial = f"{volume_id >> 16:04X}-{volume_id & 0xFFFF:04X}"
    with tempfile.TemporaryDirectory(
        prefix="arcwyre-multiboot-",
        dir=output.parent if output.parent.is_dir() else None,
    ) as tmp:
        tree = Path(tmp) / "tree"
        ext4_root = Path(tmp) / "ext4"
        (tree / "EFI" / "BOOT").mkdir(parents=True)
        (tree / "boot" / "grub").mkdir(parents=True)
        (tree / "iso").mkdir()
        (ext4_root / "iso").mkdir(parents=True)
        signed = None
        if chain:
            signed = place_signed_chain(tree, chain)
            grub_version = "signed GRUB " + chain["package_versions"].get(
                "grub-efi-amd64-signed", "(version unknown)"
            )
        else:
            grub_version = build_grub_efi(tree / "EFI" / "BOOT" / "BOOTX64.EFI")
        bios_core = Path(tmp) / "core.img"
        bios_core_sha = build_grub_bios(bios_core) if legacy_bios else None
        entries = []
        for path, entry in planned:
            dest = (
                (ext4_root if entry["store"] == "ext4" else tree)
                / "iso"
                / entry["file_name"]
            )
            try:
                os.link(path, dest)
            except OSError:
                shutil.copyfile(path, dest)
            entry["iso_sha256"] = fat.sha256_file(dest)
            entry["iso_size_bytes"] = dest.stat().st_size
            entries.append(entry)
        menu = render_menu(entries, fat_serial, probe, iso_fs_uuid, signed=bool(chain))
        (tree / "boot" / "grub" / "arcwyre-multiboot.cfg").write_text(
            menu, encoding="ascii"
        )
        manifest = {
            "schema": SCHEMA + "-manifest",
            "grub": grub_version,
            "grub_efi_sha256": fat.sha256_file(tree / "EFI" / "BOOT" / "BOOTX64.EFI"),
            "menu_sha256": hashlib.sha256(menu.encode()).hexdigest(),
            "fat_serial": fat_serial,
            "iso_partition_uuid": iso_fs_uuid,
            "legacy_bios": legacy_bios,
            "secure_boot_chain": signed,
            "grub_bios_core_sha256": bios_core_sha,
            "entries": [
                {
                    k: e[k]
                    for k in (
                        "title",
                        "file_name",
                        "flavor",
                        "store",
                        "kernel",
                        "initrd",
                        "kernel_params",
                        "iso_sha256",
                        "iso_size_bytes",
                    )
                }
                for e in entries
            ],
        }
        (tree / "arcwyre-multiboot.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )
        image = fat.build_image(tree, output, "ARCWYREMB", volume_id=volume_id)
        if image["volume_serial"] != fat_serial:
            output.unlink(missing_ok=True)
            raise MultibootError("internal error: FAT serial mismatch")
        iso_partition = None
        if on_ext4:
            try:
                fat_before = fat.read_fat32_files(output, fat.PART_START_LBA * SECTOR)
                sizes = [e["iso_size_bytes"] for e in entries if e["store"] == "ext4"]
                iso_partition = add_iso_partition(
                    output, ext4_root, iso_fs_uuid, iso_partition_bytes(sizes)
                )
                check_iso_partition(
                    output,
                    iso_partition["start_bytes"],
                    {
                        e["file_name"]: e["iso_sha256"]
                        for e in entries
                        if e["store"] == "ext4"
                    },
                )
                if (
                    fat.read_fat32_files(output, fat.PART_START_LBA * SECTOR)
                    != fat_before
                ):
                    raise MultibootError(
                        "the FAT32 partition changed while adding the ISO partition"
                    )
            except BaseException:
                output.unlink(missing_ok=True)
                raise
            iso_partition.update(
                {
                    "filesystem": "ext4",
                    "label": ISO_FS_LABEL,
                    "uuid": iso_fs_uuid,
                    "readback_verified": True,
                }
            )
        bios_boot = None
        if legacy_bios:
            try:
                fat_before = fat.read_fat32_files(output, fat.PART_START_LBA * SECTOR)
                bios_boot = install_bios_boot(output, bios_core)
                if (
                    fat.read_fat32_files(output, fat.PART_START_LBA * SECTOR)
                    != fat_before
                ):
                    raise MultibootError(
                        "the FAT32 partition changed while adding BIOS boot code"
                    )
            except BaseException:
                output.unlink(missing_ok=True)
                raise
    receipt = {
        "schema": SCHEMA,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "image_path": image["image_path"],
        "image_size_bytes": output.stat().st_size,
        "image_sha256": (
            fat.sha256_file(output)
            if (iso_partition or bios_boot)
            else image["image_sha256"]
        ),
        "manifest": manifest,
        "manifest_sha256": hashlib.sha256(
            json.dumps(manifest, sort_keys=True).encode()
        ).hexdigest(),
        "iso_partition": iso_partition,
        "legacy_bios_boot": bios_boot,
        "self_check_entry": probe,
        "secure_boot": (
            "signed shim and GRUB: Secure Boot can stay on for systems whose kernels this shim trusts (for Ubuntu's shim, Ubuntu); turn it off for the others"
            if chain
            else "unsigned GRUB: disable Secure Boot to start this media"
        ),
        "bootability_claim": "none",
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True).encode()
    ).hexdigest()
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--iso", action="append", default=[], help="PATH or PATH=Menu title (repeat)"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="test only: default entry opens every ISO and powers off",
    )
    parser.add_argument(
        "--secure-boot",
        action="store_true",
        help="use the host's signed shim + GRUB as the UEFI loader",
    )
    parser.add_argument(
        "--legacy-bios",
        action="store_true",
        help="also install GRUB for PCs booting in legacy BIOS mode",
    )
    parser.add_argument(
        "--iso-store",
        choices=("auto", "ext4"),
        default="auto",
        help="auto: only ISOs of 4 GiB or more go on the ext4 partition; ext4: all ISOs do",
    )
    args = parser.parse_args(argv)
    isos = []
    for item in args.iso:
        path, _, title = item.partition("=")
        isos.append((Path(path), title or Path(path).stem))
    try:
        receipt = build(
            isos,
            args.output,
            args.self_check,
            args.iso_store,
            args.legacy_bios,
            args.secure_boot,
        )
    except (MultibootError, fat.BuildError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
