#!/usr/bin/env python3
"""Make a persistent copy of a verified hybrid Linux ISO as a new image file.

The ISO is copied byte for byte, a persistence partition is appended after it,
and the *copy's* partition table is extended to describe it. The result is a
regular image file that ARCWYRE Drive's guarded writer then puts on a USB drive
(fresh scan, typed authorization, read-back). Nothing here opens a device and
the source ISO is never modified.

Supported live systems (detected from the ISO tree, never guessed):
  casper     Ubuntu and derivatives: ext4 labelled "casper-rw";
             boot with the "persistent" option.
  live-boot  Debian live: ext4 labelled "persistence" containing
             persistence.conf "/ union"; boot with the "persistence" option.
Creating the ext4 filesystem needs e2fsprogs (mkfs.ext4), present on Linux.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "bws.linux-persistence-image/v1"
SECTOR = 512
MIB = 1024 * 1024
LINUX_FS_GUID = uuid.UUID("0FC63DAF-8483-4772-8E79-3D69D8477DE4")
MIN_MB, MAX_MB = 256, 64 * 1024
CHUNK = 4 * MIB
FLAVORS = {
    "casper": {"label": "casper-rw", "boot_option": "persistent", "conf": None},
    "live-boot": {
        "label": "persistence",
        "boot_option": "persistence",
        "conf": "/ union\n",
    },
}


class PersistenceError(RuntimeError):
    pass


def crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


# ─── ISO inspection ──────────────────────────────────────────────────────────


def iso_root_names(iso: Path) -> set[str]:
    """Top-level directory names from the ISO-9660 primary volume (lowercased)."""
    with iso.open("rb") as f:
        f.seek(16 * 2048)
        pvd = f.read(2048)
        if pvd[1:6] != b"CD001" or pvd[0] != 1:
            raise PersistenceError("not an ISO-9660 image")
        root = pvd[156:190]
        extent, length = (
            struct.unpack_from("<I", root, 2)[0],
            struct.unpack_from("<I", root, 10)[0],
        )
        f.seek(extent * 2048)
        data = f.read(min(length, 64 * 2048))
    names, i = set(), 0
    while i < len(data):
        size = data[i]
        if size == 0:
            i = (i // 2048 + 1) * 2048
            continue
        record = data[i : i + size]
        name_len = record[32]
        name = (
            record[33 : 33 + name_len]
            .decode("ascii", errors="ignore")
            .split(";")[0]
            .rstrip(".")
            .lower()
        )
        if name and record[25] & 0x02:
            names.add(name)
        i += size
    return names


def detect_flavor(iso: Path) -> str:
    names = iso_root_names(iso)
    if "casper" in names:
        return "casper"
    if "live" in names:
        return "live-boot"
    raise PersistenceError(
        "this ISO is not a casper (Ubuntu) or live-boot (Debian) live system; persistence is not supported for it"
    )


# ─── Partition tables ────────────────────────────────────────────────────────


def read_gpt(f, size: int) -> dict[str, Any] | None:
    f.seek(SECTOR)
    header = f.read(92)
    if header[:8] != b"EFI PART":
        return None
    fields = struct.unpack("<8sIIIIQQQQ16sQIII", header)
    hdr_size = fields[2]
    stored = fields[3]
    check = bytearray(header[:hdr_size] if hdr_size <= 92 else header)
    check[16:20] = b"\0\0\0\0"
    if crc32(bytes(check[:hdr_size])) != stored:
        raise PersistenceError("primary GPT header checksum is wrong; refusing to edit")
    entries_lba, count, entry_size, entries_crc = (
        fields[10],
        fields[11],
        fields[12],
        fields[13],
    )
    f.seek(entries_lba * SECTOR)
    entries = f.read(count * entry_size)
    if crc32(entries) != entries_crc:
        raise PersistenceError(
            "GPT partition entries checksum is wrong; refusing to edit"
        )
    return {
        "disk_guid": fields[9],
        "entries_lba": entries_lba,
        "count": count,
        "entry_size": entry_size,
        "entries": bytearray(entries),
        "first_usable": fields[7],
    }


def gpt_last_used(gpt: dict[str, Any]) -> int:
    last = 0
    for i in range(gpt["count"]):
        e = gpt["entries"][i * gpt["entry_size"] : (i + 1) * gpt["entry_size"]]
        if e[:16] != b"\0" * 16:
            last = max(last, struct.unpack_from("<Q", e, 40)[0])
    return last


def write_gpt(f, gpt: dict[str, Any], total_sectors: int) -> None:
    last_lba = total_sectors - 1
    entry_sectors = (gpt["count"] * gpt["entry_size"] + SECTOR - 1) // SECTOR
    entries = bytes(gpt["entries"])
    entries_crc = crc32(entries)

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
            gpt["first_usable"],
            last_lba - entry_sectors - 1,
            gpt["disk_guid"],
            entries_lba,
            gpt["count"],
            gpt["entry_size"],
            entries_crc,
        )
        struct.pack_into("<I", h, 16, crc32(bytes(h[:92])))
        return bytes(h)

    f.seek(gpt["entries_lba"] * SECTOR)
    f.write(entries)
    f.seek(SECTOR)
    f.write(header(1, last_lba, gpt["entries_lba"]))
    f.seek((last_lba - entry_sectors) * SECTOR)
    f.write(entries)
    f.seek(last_lba * SECTOR)
    f.write(header(last_lba, 1, last_lba - entry_sectors))


def validate_gpt_pair(path: Path) -> None:
    """Both GPT copies must have valid CRCs, matching entries and no overlap with partitions."""
    with path.open("rb") as f:
        size = path.stat().st_size
        primary = read_gpt(f, size)
        if primary is None:
            raise PersistenceError("primary GPT missing after build")
        f.seek(SECTOR)
        backup_lba = struct.unpack_from("<Q", f.read(92), 32)[0]
        f.seek(backup_lba * SECTOR)
        header = f.read(92)
        if header[:8] != b"EFI PART":
            raise PersistenceError("backup GPT header missing after build")
        check = bytearray(header)
        stored = struct.unpack_from("<I", check, 16)[0]
        check[16:20] = b"\0\0\0\0"
        if crc32(bytes(check)) != stored:
            raise PersistenceError("backup GPT header checksum is wrong after build")
        entries_lba = struct.unpack_from("<Q", header, 72)[0]
        f.seek(entries_lba * SECTOR)
        entries = f.read(primary["count"] * primary["entry_size"])
        if (
            entries != bytes(primary["entries"])
            or crc32(entries) != struct.unpack_from("<I", header, 88)[0]
        ):
            raise PersistenceError(
                "backup GPT entries differ from the primary after build"
            )
        if gpt_last_used(primary) >= entries_lba:
            raise PersistenceError("a partition overlaps the backup GPT")


def update_protective_mbr(f, total_sectors: int) -> None:
    f.seek(0)
    mbr = bytearray(f.read(SECTOR))
    for slot in range(4):
        base = 446 + slot * 16
        if mbr[base + 4] == 0xEE:
            struct.pack_into(
                "<I",
                mbr,
                base + 12,
                min(total_sectors - 1, 0xFFFFFFFF)
                - struct.unpack_from("<I", mbr, base + 8)[0]
                + 1,
            )
    f.seek(0)
    f.write(mbr)


def has_protective_mbr(f) -> bool:
    f.seek(0)
    mbr = f.read(SECTOR)
    return any(mbr[446 + slot * 16 + 4] == 0xEE for slot in range(4))


def add_mbr_partition(f, start: int, count: int) -> int:
    f.seek(0)
    mbr = bytearray(f.read(SECTOR))
    if mbr[510:512] != b"\x55\xaa":
        raise PersistenceError("the ISO has no partition table (not a hybrid ISO)")
    for slot in range(4):
        base = 446 + slot * 16
        if mbr[base + 4] == 0 and struct.unpack_from("<I", mbr, base + 12)[0] == 0:
            if start + count > 0xFFFFFFFF:
                raise PersistenceError(
                    "persistence partition would end beyond the MBR 2 TiB limit"
                )
            struct.pack_into(
                "<B3sB3sII",
                mbr,
                base,
                0x00,
                b"\xfe\xff\xff",
                0x83,
                b"\xfe\xff\xff",
                start,
                count,
            )
            f.seek(0)
            f.write(mbr)
            return slot + 1
    raise PersistenceError("the ISO's MBR has no free partition slot")


# ─── Build ───────────────────────────────────────────────────────────────────


def sha256_range(path: Path, start: int, end: int, skip: list[tuple[int, int]]) -> str:
    """Hash bytes [start, end) with the ``skip`` ranges zeroed (partition-table sectors)."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        pos = start
        f.seek(start)
        while pos < end:
            block = bytearray(f.read(min(CHUNK, end - pos)))
            if not block:
                break
            for s, e in skip:
                lo, hi = max(s, pos), min(e, pos + len(block))
                if lo < hi:
                    block[lo - pos : hi - pos] = b"\0" * (hi - lo)
            h.update(block)
            pos += len(block)
    return h.hexdigest()


def build(
    iso: Path,
    output: Path,
    size_mb: int,
    flavor: str | None = None,
    mkfs: str | None = None,
) -> dict[str, Any]:
    if output.exists() or output.is_symlink():
        raise PersistenceError("output already exists; choose a new file name")
    if str(output).startswith(("/dev/", "\\\\.\\", "\\\\?\\")):
        raise PersistenceError("output must be a regular file, never a device")
    if not iso.is_file():
        raise PersistenceError("source ISO not found")
    if not MIN_MB <= size_mb <= MAX_MB and not os.environ.get(
        "ARCWYRE_PERSISTENCE_TEST_SMALL"
    ):
        raise PersistenceError(
            f"persistence size must be between {MIN_MB} MiB and {MAX_MB // 1024} GiB"
        )
    mkfs = mkfs or shutil.which("mkfs.ext4")
    if not mkfs:
        raise PersistenceError(
            "mkfs.ext4 (e2fsprogs) is required to create the persistence filesystem; run this on Linux"
        )
    flavor = flavor or detect_flavor(iso)
    if flavor not in FLAVORS:
        raise PersistenceError(f"unknown persistence flavor {flavor!r}")
    spec = FLAVORS[flavor]

    iso_size = iso.stat().st_size
    with iso.open("rb") as src:
        gpt = read_gpt(src, iso_size)
        src.seek(0)
        mbr = src.read(SECTOR)
    if mbr[510:512] != b"\x55\xaa":
        raise PersistenceError(
            "the ISO has no partition table (not a hybrid ISO); a raw copy would not boot from USB"
        )

    start_lba = ((iso_size + MIB - 1) // MIB) * MIB // SECTOR
    if gpt:
        start_lba = max(
            start_lba,
            ((gpt_last_used(gpt) + 1) * SECTOR + MIB - 1) // MIB * MIB // SECTOR,
        )
    part_sectors = size_mb * MIB // SECTOR
    tail = ((gpt["count"] * gpt["entry_size"] + SECTOR - 1) // SECTOR + 1) if gpt else 0
    total_sectors = start_lba + part_sectors + tail
    total_sectors = (total_sectors + 2047) // 2048 * 2048
    part_sectors = total_sectors - tail - start_lba
    part_sectors -= part_sectors % 8  # whole 4 KiB filesystem blocks

    source_sha = hashlib.sha256()
    output.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(
        output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644
    )
    try:
        with os.fdopen(fd, "wb") as out, iso.open("rb") as src:
            for block in iter(lambda: src.read(CHUNK), b""):
                out.write(block)
                source_sha.update(block)
            out.truncate(total_sectors * SECTOR)

        mbr_number = None
        with output.open("r+b") as f:
            if gpt:
                # The old backup GPT inside the ISO area is left as is; it is past no partition.
                old_backup = None
                f.seek(SECTOR)
                old_backup = struct.unpack_from("<Q", f.read(92), 32)[0]
                if old_backup and old_backup * SECTOR < iso_size:
                    f.seek(old_backup * SECTOR)
                    f.write(b"\0" * SECTOR)  # stale backup header would confuse tools
                free = next(
                    (
                        i
                        for i in range(gpt["count"])
                        if gpt["entries"][
                            i * gpt["entry_size"] : i * gpt["entry_size"] + 16
                        ]
                        == b"\0" * 16
                    ),
                    None,
                )
                if free is None:
                    raise PersistenceError("no free GPT entry")
                entry = bytearray(gpt["entry_size"])
                struct.pack_into(
                    "<16s16sQQQ",
                    entry,
                    0,
                    LINUX_FS_GUID.bytes_le,
                    uuid.uuid4().bytes_le,
                    start_lba,
                    start_lba + part_sectors - 1,
                    0,
                )
                name = spec["label"].encode("utf-16-le")
                entry[56 : 56 + len(name)] = name
                gpt["entries"][
                    free * gpt["entry_size"] : (free + 1) * gpt["entry_size"]
                ] = entry
                write_gpt(f, gpt, total_sectors)
                update_protective_mbr(f, total_sectors)
                table = "GPT"
                number = free + 1
                if not has_protective_mbr(f):
                    # Dual-table hybrid: GPT headers but a real DOS table and no
                    # 0xEE entry. Linux then ignores the GPT and reads the DOS
                    # table, so the persistence partition must be listed there too.
                    mbr_number = add_mbr_partition(f, start_lba, part_sectors)
                    table = "GPT+MBR"
            else:
                number = add_mbr_partition(f, start_lba, part_sectors)
                table = "MBR"

        with tempfile.TemporaryDirectory(prefix="arcwyre-persist-") as tmp:
            cmd = [
                mkfs,
                "-q",
                "-F",
                "-t",
                "ext4",
                "-b",
                "4096",
                "-L",
                spec["label"],
                "-E",
                f"offset={start_lba * SECTOR}",
            ]
            if spec["conf"]:
                root = Path(tmp) / "root"
                root.mkdir()
                (root / "persistence.conf").write_text(spec["conf"], encoding="ascii")
                cmd += ["-d", str(root)]
            cmd += [str(output), str(part_sectors * SECTOR // 4096)]
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                raise PersistenceError(
                    f"mkfs.ext4 failed: {result.stderr.strip() or result.stdout.strip()}"
                )
    except BaseException:
        output.unlink(missing_ok=True)
        raise

    try:
        if gpt:
            validate_gpt_pair(output)
    except PersistenceError:
        output.unlink(missing_ok=True)
        raise

    table_sectors = [(0, SECTOR), (SECTOR, 2 * SECTOR)]
    if gpt:
        es = (gpt["count"] * gpt["entry_size"] + SECTOR - 1) // SECTOR
        table_sectors.append(
            (gpt["entries_lba"] * SECTOR, (gpt["entries_lba"] + es) * SECTOR)
        )
        with iso.open("rb") as src:
            src.seek(SECTOR)
            old_backup = struct.unpack_from("<Q", src.read(92), 32)[0]
        if old_backup * SECTOR < iso_size:
            table_sectors.append((old_backup * SECTOR, (old_backup + 1) * SECTOR))
    iso_region_unchanged = sha256_range(
        iso, 0, iso_size, table_sectors
    ) == sha256_range(output, 0, iso_size, table_sectors)
    if not iso_region_unchanged:
        output.unlink(missing_ok=True)
        raise PersistenceError("the ISO content changed while copying")

    receipt = {
        "schema": SCHEMA,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source_iso": str(iso.resolve()),
        "source_iso_sha256": source_sha.hexdigest(),
        "image_path": str(output.resolve()),
        "image_size_bytes": total_sectors * SECTOR,
        "flavor": flavor,
        "partition_table": table,
        "persistence_partition_number": number,
        # Set for dual-table hybrids, where the DOS table also lists the partition.
        "persistence_mbr_partition_number": mbr_number,
        "persistence_partition_start_bytes": start_lba * SECTOR,
        "persistence_partition_bytes": part_sectors * SECTOR,
        "filesystem": "ext4",
        "filesystem_label": spec["label"],
        "persistence_conf": spec["conf"],
        "iso_region_unchanged_except_partition_table": True,
        "boot_option_required": spec["boot_option"],
        "boot_note": f"Add the '{spec['boot_option']}' boot option (at the boot menu press e, add it to the line starting with linux, then boot). Without it the system starts without persistence.",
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
    parser.add_argument("--size-mb", type=int, required=True)
    parser.add_argument("--flavor", choices=sorted(FLAVORS))
    args = parser.parse_args(argv)
    try:
        receipt = build(args.iso, args.output, args.size_mb, args.flavor)
    except (PersistenceError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
