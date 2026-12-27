#!/usr/bin/env python3
"""Let a built Windows installation USB image also start on legacy BIOS PCs.

Works on an image made by build_fat32_media_image.py (GPT + one FAT32
partition holding the prepared Windows files). The FAT32 files are not
touched, so the image stays bound to the prepared manifest. Added outside
the file system:
  - GRUB i386-pc boot code in the MBR boot area (partition table kept)
  - GRUB's core image in a new GPT BIOS boot partition before the FAT32 one
The core finds the FAT32 partition by its volume serial and starts the
media's own \\bootmgr with GRUB's ntldr loader; bootmgr then reads
\\boot\\bcd as it does from a Windows DVD. Needs grub-pc-bin (i386-pc
modules). Nothing is written to a drive; the image goes to the guarded writer.
No bootability is claimed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_fat32_media_image as fat  # noqa: E402
import build_multiboot_image as mb  # noqa: E402

SCHEMA = "arcwyre-drive.windows-bios-boot.v1"
REQUIRED = ("/bootmgr", "/boot/bcd")


class WindowsBiosError(RuntimeError):
    pass


def fat_serial(image: Path) -> str:
    with image.open("rb") as f:
        f.seek(fat.PART_START_LBA * fat.SECTOR)
        bs = f.read(fat.SECTOR)
    if bs[510:512] != b"\x55\xaa" or bs[82:90] != b"FAT32   ":
        raise WindowsBiosError(
            "the first partition is not FAT32 at the expected place; use an image built by ARCWYRE Drive"
        )
    vol = struct.unpack_from("<I", bs, 67)[0]
    return f"{vol >> 16:04X}-{vol & 0xFFFF:04X}"


def add(image: Path) -> dict[str, Any]:
    if not image.is_file() or image.is_symlink():
        raise WindowsBiosError("image must be a regular file, never a device or link")
    if not (
        mb.shutil.which("grub-mkimage") and (mb.GRUB_PC_DIR / "boot.img").is_file()
    ):
        raise WindowsBiosError(
            "legacy BIOS boot needs grub-mkimage and the i386-pc modules (install grub-pc-bin)"
        )
    serial = fat_serial(image)
    files_before = fat.read_fat32_files(image, fat.PART_START_LBA * fat.SECTOR)
    lower = {path.lower(): path for path in files_before}
    missing = [r for r in REQUIRED if r not in lower]
    if missing:
        raise WindowsBiosError(
            f"not Windows installation media for BIOS: {', '.join(missing)} missing"
        )
    bootmgr = lower["/bootmgr"]
    stub = (
        f"search --no-floppy --fs-uuid --set=root {serial}\n"
        f"ntldr ($root){bootmgr}\n"
        "boot\n"
    )
    with tempfile.TemporaryDirectory(prefix="arcwyre-winbios-") as tmp:
        core = Path(tmp) / "core.img"
        try:
            core_sha = mb.build_grub_bios(core, stub, extra_modules=("ntldr",))
            placed = mb.install_bios_boot(image, core)
        except mb.MultibootError as error:
            raise WindowsBiosError(str(error)) from error
    if fat.read_fat32_files(image, fat.PART_START_LBA * fat.SECTOR) != files_before:
        raise WindowsBiosError(
            "the FAT32 files changed while adding BIOS boot code; discard this image"
        )
    receipt = {
        "schema": SCHEMA,
        "added_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "image_path": str(image.resolve()),
        "image_sha256": fat.sha256_file(image),
        "fat_volume_serial": serial,
        "starts": bootmgr,
        "loader": "GRUB i386-pc ntldr",
        "grub_core_sha256": core_sha,
        "fat32_files_unchanged": True,
        **placed,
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
    parser.add_argument("--image", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        receipt = add(args.image)
    except (WindowsBiosError, fat.BuildError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
