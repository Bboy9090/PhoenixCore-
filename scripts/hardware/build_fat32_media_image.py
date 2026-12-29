#!/usr/bin/env python3
"""Build a GPT + FAT32 disk image file from a staged installer tree.

ARCWYRE Drive creates Windows (or any UEFI) installation media in two steps:
this script lays the verified, staged files out as a disk *image file*, and
the existing guarded writer copies that image to the USB drive with its
fresh-scan, typed-authorization and full read-back checks. This script never
opens a device: the output must be a new regular file.

Layout: protective MBR + GPT (backup GPT at the end), one "Microsoft basic
data" partition at 1 MiB holding a FAT32 volume. UEFI firmware starts
\\EFI\\BOOT\\BOOTX64.EFI from it. Legacy BIOS boot is not provided.

After writing, the image is read back through an independent FAT32 reader
and every file's size and SHA-256 is compared with the source tree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import struct
import sys
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "bws.fat32-media-image/v1"
SECTOR = 512
PART_START_LBA = 2048
GPT_ENTRIES = 128
GPT_ENTRY_SIZE = 128
GPT_ENTRY_SECTORS = GPT_ENTRIES * GPT_ENTRY_SIZE // SECTOR
BASIC_DATA_GUID = uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7")
FAT32_MAX_FILE = 0xFFFFFFFF
RESERVED_SECTORS = 32
NUM_FATS = 2
EOC = 0x0FFFFFFF
MIN_CLUSTERS = 65525
CHUNK = 4 * 1024 * 1024
SHORT_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'()-@^_`{}~")
FIXED_TIME = (2026, 1, 1, 0, 0, 0)


class BuildError(RuntimeError):
    pass


# ─── Source tree ─────────────────────────────────────────────────────────────


@dataclass
class Node:
    name: str
    path: Path | None
    is_dir: bool
    size: int = 0
    children: list["Node"] = field(default_factory=list)
    first_cluster: int = 0
    clusters: int = 0
    short: bytes = b""
    sha256: str = ""


def scan_tree(root: Path) -> Node:
    if not root.is_dir() or root.is_symlink():
        raise BuildError("staged root must be a real directory")

    def walk(directory: Path, name: str) -> Node:
        node = Node(name=name, path=directory, is_dir=True)
        for entry in sorted(os.scandir(directory), key=lambda e: e.name.lower()):
            if entry.is_symlink():
                raise BuildError(
                    f"symbolic links are not allowed in staged media: {entry.path}"
                )
            if (
                len(entry.name) > 255
                or entry.name in {".", ".."}
                or any(c in entry.name for c in '"*/:<>?\\|')
                or any(ord(c) < 32 for c in entry.name)
            ):
                raise BuildError(f"name not allowed on FAT32: {entry.name!r}")
            if entry.is_dir(follow_symlinks=False):
                node.children.append(walk(Path(entry.path), entry.name))
            elif entry.is_file(follow_symlinks=False):
                size = entry.stat(follow_symlinks=False).st_size
                if size > FAT32_MAX_FILE:
                    raise BuildError(
                        f"{entry.name} is {size} bytes; FAT32 files must be under 4 GiB (split install.wim first)"
                    )
                node.children.append(
                    Node(
                        name=entry.name, path=Path(entry.path), is_dir=False, size=size
                    )
                )
            else:
                raise BuildError(f"unsupported file type in staged media: {entry.path}")
        lowered = [c.name.lower() for c in node.children]
        if len(set(lowered)) != len(lowered):
            raise BuildError(
                f"names differ only by case in {directory}; FAT32 cannot hold both"
            )
        return node

    return walk(root, "")


# ─── Directory entries ───────────────────────────────────────────────────────


def _short_candidate(name: str) -> tuple[str, str, bool]:
    """Return (base, ext, exact): exact means the name is already a valid 8.3 name."""
    upper = name.upper()
    if "." in upper[1:]:
        base, ext = upper.rsplit(".", 1)
    else:
        base, ext = upper, ""

    def clean(text: str) -> str:
        return "".join(
            c if c in SHORT_OK else "_" for c in text.replace(" ", "").replace(".", "")
        )

    cbase, cext = clean(base), clean(ext)
    exact = (
        name == upper
        and cbase == base
        and cext == ext
        and 1 <= len(base) <= 8
        and len(ext) <= 3
    )
    return (cbase or "_")[:8] if exact else (cbase or "_"), cext[:3], exact


def assign_short_names(directory: Node) -> None:
    # Names that are already valid 8.3 names keep them, so reserve all of them
    # first: a generated alias such as FOOBAR~1.TXT must never take a real
    # file's name.
    used: set[bytes] = set()
    candidates = [
        (child, *_short_candidate(child.name)) for child in directory.children
    ]
    for child, base, ext, exact in candidates:
        if not exact:
            continue
        short = base.ljust(8).encode("ascii") + ext.ljust(3).encode("ascii")
        if short in used:
            raise BuildError(
                f"cannot create a unique short name in {directory.name or '/'}"
            )
        used.add(short)
        child.short = short
    for child, base, ext, exact in candidates:
        if exact:
            continue
        short = b""
        for n in range(1, 1_000_000):
            tail = f"~{n}"
            candidate = (base[: 8 - len(tail)] + tail).ljust(8).encode(
                "ascii"
            ) + ext.ljust(3).encode("ascii")
            if candidate not in used:
                short = candidate
                break
        if not short:
            raise BuildError(
                f"cannot create a unique short name in {directory.name or '/'}"
            )
        used.add(short)
        child.short = short
    for child in directory.children:
        if child.short[0] == 0xE5:
            child.short = b"\x05" + child.short[1:]


def needs_lfn(node: Node) -> bool:
    base, ext, exact = _short_candidate(node.name)
    return not exact


def lfn_checksum(short: bytes) -> int:
    total = 0
    for byte in short:
        total = (((total & 1) << 7) + (total >> 1) + byte) & 0xFF
    return total


def lfn_entries(name: str, short: bytes) -> list[bytes]:
    units = list(name.encode("utf-16-le"))
    chars = [units[i] | (units[i + 1] << 8) for i in range(0, len(units), 2)]
    if len(chars) % 13:
        chars.append(0x0000)
        while len(chars) % 13:
            chars.append(0xFFFF)
    checksum = lfn_checksum(short)
    count = len(chars) // 13
    out = []
    for index in range(count, 0, -1):
        part = chars[(index - 1) * 13 : index * 13]
        order = index | (0x40 if index == count else 0)
        entry = bytearray(32)
        entry[0] = order
        for i, c in enumerate(part[0:5]):
            struct.pack_into("<H", entry, 1 + i * 2, c)
        entry[11] = 0x0F
        entry[13] = checksum
        for i, c in enumerate(part[5:11]):
            struct.pack_into("<H", entry, 14 + i * 2, c)
        for i, c in enumerate(part[11:13]):
            struct.pack_into("<H", entry, 28 + i * 2, c)
        out.append(bytes(entry))
    return out


def _dos_datetime() -> tuple[int, int]:
    y, mo, d, h, mi, s = FIXED_TIME
    return ((y - 1980) << 9) | (mo << 5) | d, (h << 11) | (mi << 5) | (s // 2)


def short_entry(short: bytes, attr: int, cluster: int, size: int) -> bytes:
    date, time_ = _dos_datetime()
    return struct.pack(
        "<11sBBBHHHHHHHI",
        short,
        attr,
        0,
        0,
        time_,
        date,
        date,
        (cluster >> 16) & 0xFFFF,
        time_,
        date,
        cluster & 0xFFFF,
        size,
    )


def lfn_count(name: str) -> int:
    return math.ceil(len(name.encode("utf-16-le")) // 2 / 13)


def dir_entry_count(directory: Node, is_root: bool) -> int:
    count = 1 if is_root else 2  # volume label, or "." and ".."
    for child in directory.children:
        count += 1 + (lfn_count(child.name) if needs_lfn(child) else 0)
    return count


def directory_bytes(
    directory: Node, parent_cluster: int, is_root: bool, label: bytes
) -> bytes:
    out = bytearray()
    if is_root:
        out += short_entry(label, 0x08, 0, 0)
    else:
        out += short_entry(b".          ", 0x10, directory.first_cluster, 0)
        out += short_entry(
            b"..         ", 0x10, 0 if parent_cluster == 2 else parent_cluster, 0
        )
    for child in directory.children:
        if needs_lfn(child):
            for entry in lfn_entries(child.name, child.short):
                out += entry
        attr = 0x10 if child.is_dir else 0x20
        out += short_entry(
            child.short, attr, child.first_cluster, 0 if child.is_dir else child.size
        )
    return bytes(out)


# ─── Geometry ────────────────────────────────────────────────────────────────


def cluster_size_for(volume_bytes: int) -> int:
    if volume_bytes <= 8 * 1024**3:
        return 4096
    if volume_bytes <= 16 * 1024**3:
        return 8192
    if volume_bytes <= 32 * 1024**3:
        return 16384
    return 32768


def fat_sectors(total_sectors: int, spc: int) -> int:
    tmp1 = total_sectors - RESERVED_SECTORS
    tmp2 = (256 * spc + NUM_FATS) // 2
    return (tmp1 + tmp2 - 1) // tmp2


def plan_geometry(tree: Node, slack_bytes: int) -> dict[str, int]:
    def need(node: Node, cs: int, is_root: bool) -> int:
        if not node.is_dir:
            return max(1, math.ceil(node.size / cs)) if node.size else 0
        assign_short_names(node)
        total = max(1, math.ceil(dir_entry_count(node, is_root) * 32 / cs))
        return total + sum(need(child, cs, False) for child in node.children)

    volume = 512 * 1024**2
    for _ in range(8):
        cs = cluster_size_for(volume)
        data_clusters = need(tree, cs, True)
        spc = cs // SECTOR
        wanted = data_clusters * cs + slack_bytes
        volume = max(volume, wanted + wanted // 50 + 8 * 1024**2)
        volume = math.ceil(volume / 1024**2) * 1024**2
        total_sectors = volume // SECTOR
        fsz = fat_sectors(total_sectors, spc)
        clusters = (total_sectors - RESERVED_SECTORS - NUM_FATS * fsz) // spc
        if (
            clusters >= data_clusters + 1
            and clusters >= MIN_CLUSTERS
            and cluster_size_for(volume) == cs
        ):
            return {
                "cluster_bytes": cs,
                "spc": spc,
                "total_sectors": total_sectors,
                "fat_sectors": fsz,
                "clusters": clusters,
                "data_clusters": data_clusters,
            }
    raise BuildError("could not size the FAT32 volume")


# ─── Writing ─────────────────────────────────────────────────────────────────


def allocate(tree: Node, cs: int) -> int:
    """Assign contiguous clusters (directories and files) breadth first."""
    next_cluster = 2
    queue = [(tree, True)]
    order: list[tuple[Node, bool]] = []
    while queue:
        node, is_root = queue.pop(0)
        node.clusters = max(1, math.ceil(dir_entry_count(node, is_root) * 32 / cs))
        node.first_cluster = next_cluster
        next_cluster += node.clusters
        order.append((node, is_root))
        for child in node.children:
            if child.is_dir:
                queue.append((child, False))
            else:
                child.clusters = math.ceil(child.size / cs) if child.size else 0
                child.first_cluster = next_cluster if child.clusters else 0
                next_cluster += child.clusters
    return next_cluster


def crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def gpt_structures(
    disk_sectors: int,
    part_first: int,
    part_last: int,
    disk_guid: uuid.UUID,
    part_guid: uuid.UUID,
) -> dict[int, bytes]:
    last_lba = disk_sectors - 1
    entries = bytearray(GPT_ENTRIES * GPT_ENTRY_SIZE)
    name = "ARCWYRE".encode("utf-16-le")
    struct.pack_into(
        "<16s16sQQQ",
        entries,
        0,
        BASIC_DATA_GUID.bytes_le,
        part_guid.bytes_le,
        part_first,
        part_last,
        0,
    )
    entries[56 : 56 + len(name)] = name
    entries_crc = crc32(bytes(entries))

    def header(current: int, backup: int, entries_lba: int) -> bytes:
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
            disk_guid.bytes_le,
            entries_lba,
            GPT_ENTRIES,
            GPT_ENTRY_SIZE,
            entries_crc,
        )
        struct.pack_into("<I", h, 16, crc32(bytes(h[:92])))
        return bytes(h)

    mbr = bytearray(SECTOR)
    struct.pack_into(
        "<B3sB3sII",
        mbr,
        446,
        0x00,
        b"\x00\x02\x00",
        0xEE,
        b"\xff\xff\xff",
        1,
        min(last_lba, 0xFFFFFFFF),
    )
    mbr[510:512] = b"\x55\xaa"
    return {
        0: bytes(mbr),
        1: header(1, last_lba, 2),
        2: bytes(entries),
        last_lba - 32: bytes(entries),
        last_lba: header(last_lba, 1, last_lba - 32),
    }


def boot_sector(geo: dict[str, int], label: bytes, volume_id: int) -> bytes:
    bs = bytearray(SECTOR)
    bs[0:3] = b"\xeb\x58\x90"
    bs[3:11] = b"MSWIN4.1"
    struct.pack_into(
        "<HBHBHHBHHHII",
        bs,
        11,
        SECTOR,
        geo["spc"],
        RESERVED_SECTORS,
        NUM_FATS,
        0,
        0,
        0xF8,
        0,
        63,
        255,
        PART_START_LBA,
        geo["total_sectors"],
    )
    struct.pack_into(
        "<IHHIHH12sBBBI11s8s",
        bs,
        36,
        geo["fat_sectors"],
        0,
        0,
        2,
        1,
        6,
        b"\x00" * 12,
        0x80,
        0,
        0x29,
        volume_id,
        label,
        b"FAT32   ",
    )
    # Minimal boot code: print nothing, halt. Firmware never runs it on UEFI.
    bs[90:93] = b"\xf4\xeb\xfd"
    bs[510:512] = b"\x55\xaa"
    return bytes(bs)


def fsinfo_sector(free: int, next_free: int) -> bytes:
    fs = bytearray(SECTOR)
    struct.pack_into("<I", fs, 0, 0x41615252)
    struct.pack_into("<III", fs, 484, 0x61417272, free, next_free)
    struct.pack_into("<I", fs, 508, 0xAA550000)
    return bytes(fs)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _load_manifest_checker():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_media_plan", Path(__file__).with_name("plan_fat32_windows_media.py")
    )
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def build_image(
    staged: Path,
    output: Path,
    label_text: str = "ARCWYRE",
    slack_mb: int = 64,
    expected_manifest: dict[str, Any] | None = None,
    volume_id: int | None = None,
) -> dict[str, Any]:
    if output.exists() or output.is_symlink():
        raise BuildError("output already exists; choose a new file name")
    if str(output).startswith(("/dev/", "\\\\.\\", "\\\\?\\")):
        raise BuildError("output must be a regular file, never a device")
    label_clean = re.sub(r"[^A-Z0-9_\-]", "", label_text.upper())[:11] or "ARCWYRE"
    label = label_clean.ljust(11).encode("ascii")

    manifest_files: dict[str, tuple[int, str]] | None = None
    if expected_manifest is not None:
        checker = _load_manifest_checker()
        try:
            checker.verify_media_manifest(staged, expected_manifest)
        except checker.MediaPlanError as error:
            raise BuildError(
                f"staged files do not match the prepared manifest: {error}"
            ) from error
        manifest_files = {
            "/"
            + str(entry["path"])
            .replace("\\", "/")
            .lstrip("/"): (int(entry["size_bytes"]), str(entry["sha256"]))
            for entry in expected_manifest.get("files", [])
        }

    tree = scan_tree(staged)
    geo = plan_geometry(tree, slack_mb * 1024**2)
    cs, spc = geo["cluster_bytes"], geo["spc"]
    end_cluster = allocate(tree, cs)
    if end_cluster - 2 > geo["clusters"]:
        raise BuildError("files do not fit in the planned volume")

    part_first = PART_START_LBA
    part_last = part_first + geo["total_sectors"] - 1
    disk_sectors = part_last + 1 + 33
    disk_sectors = math.ceil(disk_sectors / 2048) * 2048
    part_off = part_first * SECTOR
    fat_off = part_off + RESERVED_SECTORS * SECTOR
    data_off = fat_off + NUM_FATS * geo["fat_sectors"] * SECTOR
    cluster_off = lambda c: data_off + (c - 2) * cs

    fat = bytearray(geo["fat_sectors"] * SECTOR)
    struct.pack_into("<II", fat, 0, 0x0FFFFFF8, EOC)

    def chain(first: int, count: int) -> None:
        for i in range(count):
            nxt = EOC if i == count - 1 else first + i + 1
            struct.pack_into("<I", fat, (first + i) * 4, nxt)

    if volume_id is None:
        volume_id = int.from_bytes(
            hashlib.sha256(str(staged.resolve()).encode() + os.urandom(8)).digest()[:4],
            "little",
        )
    files: list[dict[str, Any]] = []
    output.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(
        output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644
    )
    try:
        with os.fdopen(fd, "r+b") as img:
            img.truncate(disk_sectors * SECTOR)
            for lba, data in gpt_structures(
                disk_sectors, part_first, part_last, uuid.uuid4(), uuid.uuid4()
            ).items():
                img.seek(lba * SECTOR)
                img.write(data)

            def write_dir(
                node: Node, parent_cluster: int, is_root: bool, rel: str
            ) -> None:
                raw = directory_bytes(node, parent_cluster, is_root, label)
                if len(raw) > node.clusters * cs:
                    raise BuildError("internal error: directory larger than allocated")
                img.seek(cluster_off(node.first_cluster))
                img.write(raw)
                chain(node.first_cluster, node.clusters)
                for child in node.children:
                    child_rel = f"{rel}/{child.name}"
                    if child.is_dir:
                        write_dir(child, node.first_cluster, False, child_rel)
                        continue
                    h = hashlib.sha256()
                    if child.clusters:
                        chain(child.first_cluster, child.clusters)
                        img.seek(cluster_off(child.first_cluster))
                        remaining = child.size
                        with child.path.open("rb") as src:  # type: ignore[union-attr]
                            while remaining:
                                block = src.read(min(CHUNK, remaining))
                                if not block:
                                    raise BuildError(
                                        f"{child_rel} shrank while being copied"
                                    )
                                img.write(block)
                                h.update(block)
                                remaining -= len(block)
                            if src.read(1):
                                raise BuildError(f"{child_rel} grew while being copied")
                    child.sha256 = h.hexdigest()
                    files.append(
                        {"path": child_rel, "size": child.size, "sha256": child.sha256}
                    )

            write_dir(tree, 0, True, "")
            free = geo["clusters"] - (end_cluster - 2)
            bs = boot_sector(geo, label, volume_id)
            fsi = fsinfo_sector(free, end_cluster)
            for sector, data in ((0, bs), (1, fsi), (6, bs), (7, fsi)):
                img.seek(part_off + sector * SECTOR)
                img.write(data)
            for copy in range(NUM_FATS):
                img.seek(fat_off + copy * len(fat))
                img.write(fat)
            img.flush()
            os.fsync(img.fileno())
    except BaseException:
        output.unlink(missing_ok=True)
        raise

    readback = read_fat32_files(output, part_off)
    expected = {f["path"]: (f["size"], f["sha256"]) for f in files}
    if readback != expected:
        missing = sorted(set(expected) - set(readback))
        wrong = sorted(
            p for p in expected if p in readback and readback[p] != expected[p]
        )
        output.unlink(missing_ok=True)
        raise BuildError(
            f"read-back mismatch (missing {missing[:3]}, different {wrong[:3]})"
        )

    if manifest_files is not None and readback != manifest_files:
        output.unlink(missing_ok=True)
        raise BuildError("image contents do not match the prepared manifest")

    lower = {p.lower() for p in expected}
    receipt = {
        "schema": SCHEMA,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source_root": str(staged.resolve()),
        "image_path": str(output.resolve()),
        "image_size_bytes": disk_sectors * SECTOR,
        "image_sha256": sha256_file(output),
        "partition_table": "GPT",
        "partition_type": "Microsoft basic data",
        "partition_start_bytes": part_off,
        "filesystem": "FAT32",
        "cluster_bytes": cs,
        "volume_label": label_clean,
        "volume_serial": f"{volume_id >> 16:04X}-{volume_id & 0xFFFF:04X}",
        "file_count": len(files),
        "data_bytes": sum(f["size"] for f in files),
        "uefi_x64_loader": "/efi/boot/bootx64.efi" in lower,
        "uefi_arm64_loader": "/efi/boot/bootaa64.efi" in lower,
        "legacy_bios_boot": False,
        "readback_verified": True,
        "manifest_bound": manifest_files is not None,
        "manifest_sha256": (
            expected_manifest.get("manifest_sha256") if expected_manifest else None
        ),
        "files_sha256": hashlib.sha256(
            json.dumps(sorted(files, key=lambda f: f["path"]), sort_keys=True).encode()
        ).hexdigest(),
        "bootability_claim": "none",
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True).encode()
    ).hexdigest()
    return receipt


# ─── Independent read-back ───────────────────────────────────────────────────


def read_fat32_files(image: Path, part_off: int) -> dict[str, tuple[int, str]]:
    """Walk the FAT32 volume from its own on-disk structures (not the build plan)."""
    with image.open("rb") as f:
        f.seek(part_off)
        bs = f.read(SECTOR)
        if bs[510:512] != b"\x55\xaa" or bs[82:90] != b"FAT32   ":
            raise BuildError("read-back: not a FAT32 boot sector")
        bps, spc, reserved, nfats = struct.unpack_from("<HBHB", bs, 11)
        (fatsz,) = struct.unpack_from("<I", bs, 36)
        (root_cluster,) = struct.unpack_from("<I", bs, 44)
        cs = bps * spc
        fat_off = part_off + reserved * bps
        data_off = fat_off + nfats * fatsz * bps
        f.seek(fat_off)
        fat = f.read(fatsz * bps)

        def chain(start: int) -> list[int]:
            out, c, seen = [], start, set()
            while 2 <= c < 0x0FFFFFF8:
                if c in seen:
                    raise BuildError("read-back: FAT loop")
                seen.add(c)
                out.append(c)
                c = struct.unpack_from("<I", fat, c * 4)[0] & 0x0FFFFFFF
            return out

        def read_clusters(start: int) -> bytes:
            data = bytearray()
            for c in chain(start):
                f.seek(data_off + (c - 2) * cs)
                data += f.read(cs)
            return bytes(data)

        result: dict[str, tuple[int, str]] = {}

        def walk(cluster: int, rel: str) -> None:
            raw = read_clusters(cluster)
            # Raw UTF-16 code units per entry, decoded only once the whole name
            # is assembled: a surrogate pair can straddle two entries.
            lfn: dict[int, bytes] = {}
            for i in range(0, len(raw), 32):
                e = raw[i : i + 32]
                if e[0] == 0x00:
                    break
                if e[0] == 0xE5:
                    lfn = {}
                    continue
                attr = e[11]
                if attr == 0x0F:
                    order = e[0] & 0x3F
                    lfn[order] = e[1:11] + e[14:26] + e[28:32]
                    continue
                if attr & 0x08:
                    lfn = {}
                    continue
                short = e[:11]
                if short.rstrip() in {b".", b".."}:
                    lfn = {}
                    continue
                if lfn:
                    units = b"".join(lfn[k] for k in sorted(lfn))
                    name = units.decode("utf-16-le", errors="replace")
                    name = name.split("\x00")[0].replace("\uffff", "")
                else:
                    base, ext = (
                        short[:8].decode("ascii").rstrip(),
                        short[8:].decode("ascii").rstrip(),
                    )
                    name = f"{base}.{ext}" if ext else base
                lfn = {}
                first = (struct.unpack_from("<H", e, 20)[0] << 16) | struct.unpack_from(
                    "<H", e, 26
                )[0]
                size = struct.unpack_from("<I", e, 28)[0]
                path = f"{rel}/{name}"
                if attr & 0x10:
                    walk(first, path)
                else:
                    h = hashlib.sha256()
                    remaining = size
                    for c in (chain(first) if size else []):
                        f.seek(data_off + (c - 2) * cs)
                        block = f.read(min(cs, remaining))
                        h.update(block)
                        remaining -= len(block)
                    if remaining:
                        raise BuildError(f"read-back: {path} is truncated")
                    result[path] = (size, h.hexdigest())

        walk(root_cluster, "")
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--staged-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--label", default="ARCWYRE")
    parser.add_argument("--slack-mb", type=int, default=64)
    parser.add_argument(
        "--expected-manifest",
        type=Path,
        help="prepared media manifest JSON the staged tree must match",
    )
    args = parser.parse_args(argv)
    try:
        manifest = (
            json.loads(args.expected_manifest.read_text(encoding="utf-8"))
            if args.expected_manifest
            else None
        )
        receipt = build_image(
            args.staged_root, args.output, args.label, args.slack_mb, manifest
        )
    except (BuildError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
