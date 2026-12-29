#!/usr/bin/env python3
"""Build a UEFI USB image by copying an ISO's files onto GPT + FAT32.

For ISOs that are not hybrid (cannot be written raw to a USB drive): the ISO
9660 / Rock Ridge file tree is copied into a new FAT32 partition, the way
"ISO mode" works in other USB tools. The result is an image file for the
guarded writer; nothing is written to a drive here.

Refused: ISOs without a UEFI loader in their file tree (EFI/BOOT/BOOTX64.EFI or
BOOTAA64.EFI), files of 4 GiB or more (multi-extent ISO files; FAT32 cannot
hold them) and names FAT32 cannot store. Rock Ridge symbolic links are skipped
and listed. Boot configurations that find their root filesystem by volume
label (CDLABEL=, archisolabel=, ...) are reported: a FAT32 label is at most 11
characters and usually cannot match, so such ISOs may not finish booting.
With --legacy-bios the image also gets GRUB for PCs booting in legacy BIOS
mode (boot code in the MBR, core in a GPT BIOS boot partition, as for
multiboot media). That GRUB finds the USB by a marker file and opens the
ISO's own GRUB configuration (/boot/grub/grub.cfg or /boot/grub2/grub.cfg);
ISOs without one (syslinux-only) are refused for legacy BIOS. Its modules
are built in and the ISO's own GRUB modules are never loaded (they may be
another GRUB version).
No bootability is claimed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import struct
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_fat32_media_image as fat  # noqa: E402
import build_multiboot_image as mb  # noqa: E402
from build_multiboot_image import Iso, MultibootError  # noqa: E402

SCHEMA = "arcwyre-drive.iso-filecopy-image.v1"
LOADERS = ("efi/boot/bootx64.efi", "efi/boot/bootaa64.efi", "efi/boot/bootia32.efi")
CONFIG_NAMES = (
    "grub.cfg",
    "loopback.cfg",
    "isolinux.cfg",
    "syslinux.cfg",
    "txt.cfg",
    "systemd-boot.conf",
)
LABEL_PATTERNS = [
    re.compile(r"(?:CD)?LABEL=([^\s'\"]+)"),
    re.compile(r"archisolabel=([^\s'\"]+)"),
    re.compile(r"inst\.stage2=hd:LABEL=([^\s'\"]+)"),
    re.compile(r"search\s+[^\n]*--label\s+['\"]?([^\s'\"]+)"),
]
MAX_FILES = 200_000
BIOS_GRUB_CONFIGS = ("boot/grub/grub.cfg", "boot/grub2/grub.cfg")
MARKER_PREFIX = "arcwyre-usb-"  # + a fresh UUID + ".id", unique to each image
WINDOWS_FORBIDDEN = set('<>:"|?*')
WINDOWS_DEVICE_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{n}" for n in range(1, 10)),
    *(f"LPT{n}" for n in range(1, 10)),
}


class FileCopyError(RuntimeError):
    pass


def _directory_size(iso: Iso, lba: int) -> int:
    """Extent size of the directory at `lba`, from its own "." record."""
    iso.f.seek(lba * 2048)
    rec = iso.f.read(34)
    if len(rec) != 34 or rec[0] < 34 or rec[32] != 1 or rec[33] != 0:
        raise FileCopyError("an ISO Rock Ridge relocated directory is damaged")
    return struct.unpack_from("<I", rec, 10)[0]


def _entries(iso: Iso, extent: tuple[int, int]) -> list[dict[str, Any]]:
    """Directory records with Rock Ridge names, symlink flag and multi-extent detection."""
    lba, length = extent
    if length > 16 * 1024 * 1024:
        # Never read part of a directory and carry on with the rest missing.
        raise FileCopyError(
            "an ISO directory is larger than 16 MiB; it is not supported"
        )
    iso.f.seek(lba * 2048)
    data = iso.f.read(length)
    if len(data) != length:
        raise FileCopyError("an ISO directory is truncated")
    out: list[dict[str, Any]] = []
    i = 0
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
            su = rec[33 + name_len + (1 - name_len % 2) :]
            rr_name, symlink = None, False
            parts: list[bytes] = []
            child_link: int | None = None
            relocated = False
            # SUSP entries can continue in a separate area (CE); follow those
            # so long Rock Ridge names are never cut short.
            areas, followed = [su], 0
            while areas:
                area = areas.pop(0)
                j = 0
                while j + 4 <= len(area):
                    sig, ln = area[j : j + 2], area[j + 2]
                    if ln < 4 or j + ln > len(area):
                        break
                    if sig == b"NM" and ln >= 5:
                        # Keep raw bytes: one UTF-8 character can be split
                        # across two NM fragments.
                        parts.append(area[j + 5 : j + ln])
                    elif sig == b"CL" and ln >= 12:
                        # Rock Ridge deep-directory relocation: this entry is a
                        # placeholder for a directory stored elsewhere.
                        child_link = struct.unpack_from("<I", area, j + 4)[0]
                    elif sig == b"RE":
                        # The relocated directory itself; it is reached through
                        # its CL placeholder, not where it is stored.
                        relocated = True
                    elif sig == b"SL":
                        symlink = True
                    elif sig == b"CE" and ln >= 28:
                        followed += 1
                        if followed > 16:
                            raise FileCopyError(
                                "ISO Rock Ridge continuation chain is too long"
                            )
                        block, offset, length = struct.unpack_from(
                            "<I4xI4xI", area, j + 4
                        )
                        if length > 64 * 1024 or offset >= 2048:
                            raise FileCopyError(
                                "ISO Rock Ridge continuation area is invalid"
                            )
                        iso.f.seek(block * 2048 + offset)
                        cont = iso.f.read(length)
                        if len(cont) != length:
                            raise FileCopyError(
                                "ISO Rock Ridge continuation area is truncated"
                            )
                        areas.append(cont)
                    elif sig == b"ST":
                        break
                    j += ln
            try:
                rr_name = b"".join(parts).decode("utf-8") or None
            except UnicodeDecodeError as error:
                raise FileCopyError(
                    "an ISO Rock Ridge file name is not valid UTF-8"
                ) from error
            if relocated:
                i += size
                continue
            is_dir = bool(rec[25] & 0x02)
            lba = struct.unpack_from("<I", rec, 2)[0]
            length = struct.unpack_from("<I", rec, 10)[0]
            if child_link is not None:
                is_dir, lba, length = True, child_link, _directory_size(iso, child_link)
            out.append(
                {
                    "name": rr_name or name.lower(),
                    "dir": is_dir,
                    "multi_extent": bool(rec[25] & 0x80),
                    "symlink": symlink,
                    "lba": lba,
                    "size": length,
                }
            )
        i += size
    return out


def extract(iso_path: Path, dest: Path) -> dict[str, Any]:
    try:
        iso = Iso(iso_path)
    except MultibootError as error:
        raise FileCopyError(str(error)) from error
    files: list[str] = []
    skipped_links: list[str] = []
    configs: dict[str, str] = {}
    try:

        def walk(extent: tuple[int, int], rel: str, depth: int) -> None:
            if depth > 32:
                raise FileCopyError("ISO directory tree is deeper than 32 levels")
            seen: set[str] = set()
            seen_exact: set[str] = set()
            for entry in _entries(iso, extent):
                name = entry["name"]
                # A name comes from the ISO, so it must be one plain path
                # component: nothing it says may reach outside the staging folder.
                if (
                    not name
                    or name in (".", "..")
                    or "/" in name
                    or "\\" in name
                    or "\x00" in name
                    or (len(name) > 1 and name[1] == ":")
                ):
                    raise FileCopyError(
                        f"the ISO contains an unsafe file name: {name!r}"
                    )
                path = f"{rel}/{name}" if rel else name
                # Names Windows rewrites or refuses (and FAT32 cannot store) would
                # alias another file or fail part-way through on a Windows host.
                stem = name.split(".")[0].upper()
                if (
                    name[-1] in ". "
                    or any(c in WINDOWS_FORBIDDEN or ord(c) < 32 for c in name)
                    or stem in WINDOWS_DEVICE_NAMES
                ):
                    raise FileCopyError(
                        f'{path} is not a name FAT32 and Windows can store (trailing dot or space, a reserved device name, or one of <>:"|?*)'
                    )
                if entry["multi_extent"] or (name in seen_exact and not entry["dir"]):
                    # A file stored in several extents repeats its record.
                    raise FileCopyError(
                        f"{path} is 4 GiB or larger (stored in several ISO extents); FAT32 cannot hold it"
                    )
                if name.lower() in seen:
                    # FAT32 (and Windows and default macOS volumes) treat these
                    # as one name: merging them would lose files, so refuse
                    # before anything inside is extracted.
                    raise FileCopyError(
                        f"{path} differs from another name in the same folder only by letter case; FAT32 cannot hold both"
                    )
                seen.add(name.lower())
                seen_exact.add(name)
                if entry["symlink"]:
                    skipped_links.append(path)
                    continue
                target = dest / path
                if not target.resolve().is_relative_to(dest.resolve()):
                    raise FileCopyError(
                        f"{path} would be written outside the staging folder"
                    )
                if entry["dir"]:
                    target.mkdir(parents=True, exist_ok=True)
                    walk((entry["lba"], entry["size"]), path, depth + 1)
                    continue
                if len(files) >= MAX_FILES:
                    raise FileCopyError(f"more than {MAX_FILES} files")
                target.parent.mkdir(parents=True, exist_ok=True)
                iso.f.seek(entry["lba"] * 2048)
                remaining = entry["size"]
                with target.open("wb") as out:
                    while remaining:
                        block = iso.f.read(min(8 * 1024 * 1024, remaining))
                        if not block:
                            raise FileCopyError(f"{path} is truncated in the ISO")
                        out.write(block)
                        remaining -= len(block)
                files.append(path)
                if (
                    entry["name"].lower() in CONFIG_NAMES
                    and entry["size"] <= 512 * 1024
                ):
                    configs[path] = target.read_text(encoding="utf-8", errors="replace")

        walk(iso.root, "", 0)
        volume_label = iso.volume_label
    finally:
        iso.close()
    return {
        "files": files,
        "skipped_symlinks": skipped_links,
        "configs": configs,
        "volume_label": volume_label,
    }


def label_dependencies(configs: dict[str, str]) -> list[dict[str, str]]:
    found = []
    for path, text in configs.items():
        for pattern in LABEL_PATTERNS:
            for match in pattern.finditer(text):
                found.append({"config": path, "label": match.group(1)})
    unique = {(f["config"], f["label"]): f for f in found}
    return sorted(unique.values(), key=lambda f: (f["config"], f["label"]))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def bios_stub(config: str, marker_name: str) -> str:
    # The marker's name is unique to this image, so with several ARCWYRE USB
    # drives attached GRUB still finds its own. The prefix points at a folder
    # that does not exist, so `insmod` in the ISO's configuration uses only the
    # modules built into this core (or fails harmlessly).
    return (
        f"search --no-floppy --file --set=root /{marker_name}\n"
        "set prefix=($root)/arcwyre-builtin-modules-only\n"
        f"configfile ($root)/{config}\n"
    )


def build(
    iso_path: Path, output: Path, label: str | None = None, legacy_bios: bool = False
) -> dict[str, Any]:
    if legacy_bios and not (
        shutil.which("grub-mkimage") and (mb.GRUB_PC_DIR / "boot.img").is_file()
    ):
        raise FileCopyError(
            "legacy BIOS boot needs grub-mkimage and the i386-pc modules (install grub-pc-bin)"
        )
    if output.exists():
        raise FileCopyError("output already exists; choose a new file name")
    if not iso_path.is_file():
        raise FileCopyError("ISO not found")
    with tempfile.TemporaryDirectory(
        prefix="arcwyre-isocopy-",
        dir=str(output.parent) if output.parent.exists() else None,
    ) as raw:
        staged = Path(raw) / "tree"
        staged.mkdir()
        tree = extract(iso_path, staged)
        lowered = {f.lower() for f in tree["files"]}
        loaders = [l for l in LOADERS if l in lowered]
        if not loaders:
            raise FileCopyError(
                "this ISO has no UEFI loader in its file tree (EFI/BOOT/BOOTX64.EFI); it cannot boot from a file-copied USB. Write it raw if it is a hybrid ISO, or use a CD"
            )
        fat_label = (
            re.sub(
                r"[^A-Z0-9_\-]",
                "",
                (label or tree["volume_label"] or "ARCWYRE").upper(),
            )[:11]
            or "ARCWYRE"
        )
        bios = None
        if legacy_bios:
            by_lower = {f.lower(): f for f in tree["files"]}
            config = next(
                (by_lower[c] for c in BIOS_GRUB_CONFIGS if c in by_lower), None
            )
            if config is None:
                raise FileCopyError(
                    "this ISO has no GRUB configuration (/boot/grub/grub.cfg or /boot/grub2/grub.cfg) for legacy BIOS boot; build it for UEFI only"
                )
            marker = str(uuid.uuid4())
            marker_name = f"{MARKER_PREFIX}{marker}.id"
            if marker_name.lower() in lowered:
                raise FileCopyError(f"the ISO already contains /{marker_name}")
            (staged / marker_name).write_text(marker + "\n", encoding="ascii")
            core = Path(raw) / "core.img"
            try:
                core_sha = mb.build_grub_bios(core, bios_stub(config, marker_name))
            except MultibootError as error:
                raise FileCopyError(str(error)) from error
            bios = {
                "iso_grub_config": "/" + config,
                "marker_file": "/" + marker_name,
                "marker": marker,
                "grub_core_sha256": core_sha,
            }
        try:
            image = fat.build_image(staged, output, label_text=fat_label)
        except fat.BuildError as error:
            raise FileCopyError(str(error)) from error
        if bios is not None:
            try:
                fat_before = fat.read_fat32_files(output, fat.PART_START_LBA * 512)
                bios.update(mb.install_bios_boot(output, core))
                if fat.read_fat32_files(output, fat.PART_START_LBA * 512) != fat_before:
                    raise FileCopyError(
                        "the FAT32 partition changed while adding BIOS boot code"
                    )
            except BaseException:
                output.unlink(missing_ok=True)
                raise
    deps = label_dependencies(tree["configs"])
    mismatched = [
        d for d in deps if d["label"].replace("\\x20", " ").strip("'\"") != fat_label
    ]
    receipt = {
        "schema": SCHEMA,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "iso_path": str(iso_path.resolve()),
        "iso_sha256": sha256_file(iso_path),
        "iso_volume_label": tree["volume_label"],
        "fat_label": fat_label,
        "image_path": str(output.resolve()),
        "image_sha256": sha256_file(output),
        "image_size_bytes": output.stat().st_size,
        "files_copied": len(tree["files"]),
        "uefi_loaders": loaders,
        "skipped_symlinks": tree["skipped_symlinks"],
        "label_dependencies": deps,
        "warnings": (
            [
                f"boot configuration looks for volume label '{d['label']}' ({d['config']}); the USB is labelled '{fat_label}', so the system may not find its files"
                for d in mismatched
            ]
            + (
                [
                    f"{len(tree['skipped_symlinks'])} symbolic link(s) skipped: FAT32 cannot store links"
                ]
                if tree["skipped_symlinks"]
                else []
            )
        ),
        "fat32": {
            k: image.get(k) for k in ("volume_serial", "cluster_bytes") if k in image
        },
        "legacy_bios_boot": bios,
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
    parser.add_argument("--iso", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--label",
        help="FAT32 volume label (defaults to the ISO's, cut to 11 characters)",
    )
    parser.add_argument(
        "--legacy-bios",
        action="store_true",
        help="also install GRUB for PCs booting in legacy BIOS mode",
    )
    args = parser.parse_args(argv)
    try:
        receipt = build(args.iso, args.output, args.label, args.legacy_bios)
    except (FileCopyError, MultibootError, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
