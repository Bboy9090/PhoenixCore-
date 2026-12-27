#!/usr/bin/env python3
r"""Capture a whole drive or one partition to an image file, read-only,
resumable and verified.

Sources: Linux /dev/sdb or /dev/sdb1, macOS /dev/disk4 or /dev/disk4s1,
Windows \\.\PHYSICALDRIVE2 or \\?\GLOBALROOT\Device\Harddisk2\Partition1.
The source is opened read-only. Mounted or busy sources are refused: Linux
opens exclusively (O_EXCL); macOS checks every mounted volume, APFS volumes
resolved to their physical store; Windows refuses the boot/system disk and any
volume with a drive letter or folder mount (and needs an administrator). The image is written in chunks;
each chunk's SHA-256 is recorded in a sidecar so an interrupted capture
resumes after re-checking what is already on disk. A final pass re-reads the
image (and, with --verify-source, the drive again) and compares every chunk.

Restoring is not done here: an image is written back only through ARCWYRE
Drive's guarded writer, with its fresh scan and typed authorization. A
partition image has no partition table, so the guarded writer will not write
it to a whole drive; the receipt says so.

Space: all-zero runs are left as holes (sparse file; on Windows the file is
marked sparse first). With --compress gz|xz the verified raw image is then
compressed, the compressed file is decompressed and checked against the raw
image's SHA-256, and only then is the raw image removed. `--expand` turns a
compressed capture back into a verified (sparse) raw image for the writer.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import lzma
import os
import re
import struct
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA = "bws.disk-image-capture/v1"
DEFAULT_CHUNK = 64 * 1024 * 1024
DKIOCGETBLOCKSIZE = 0x40046418
DKIOCGETBLOCKCOUNT = 0x40086419


class CaptureError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ─── Source ──────────────────────────────────────────────────────────────────

WIN_DISK = re.compile(r"^\\\\\.\\PHYSICALDRIVE(\d{1,3})$", re.IGNORECASE)
WIN_PART = re.compile(
    r"^\\\\\?\\GLOBALROOT\\Device\\Harddisk(\d{1,3})\\Partition([1-9]\d{0,2})$",
    re.IGNORECASE,
)
MAC_DEV = re.compile(r"^/dev/r?disk(\d+)(s\d+)?$")
IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
READ_BLOCK = 8 * 1024 * 1024
SPARSE_BLOCK = 1024 * 1024
FSCTL_SET_SPARSE = 0x000900C4
COMPRESSORS = {
    "gz": (
        ".gz",
        lambda path, mode: gzip.GzipFile(path, mode, compresslevel=6, mtime=0),
    ),
    "xz": (
        ".xz",
        lambda path, mode: (
            lzma.open(path, mode, preset=6) if "w" in mode else lzma.open(path, mode)
        ),
    ),
}


class DriveReader:
    """Read-only access to a capture source; offsets and lengths stay sector aligned."""

    def __init__(self, fd: int, size: int, windows: bool = False):
        self.fd, self.size, self.windows = fd, size, windows

    def read_exact(self, offset: int, length: int) -> bytes:
        out = bytearray()
        while len(out) < length:
            want = min(READ_BLOCK, length - len(out))
            if self.windows:
                os.lseek(self.fd, offset + len(out), os.SEEK_SET)
                block = os.read(self.fd, want)
            else:
                block = os.pread(self.fd, want, offset + len(out))
            if not block:
                raise CaptureError(f"read stopped early at byte {offset + len(out)}")
            out += block
        return bytes(out)

    def close(self) -> None:
        os.close(self.fd)


def source_kind(path: str) -> str:
    if WIN_PART.match(path):
        return "partition"
    if WIN_DISK.match(path):
        return "disk"
    m = MAC_DEV.match(path)
    if m:
        return "partition" if m.group(2) else "disk"
    if path.startswith("/dev/"):
        return "partition" if linux_is_partition(path) else "disk"
    return "file"


def linux_is_partition(path: str, sys_root: Path = Path("/sys")) -> bool:
    return (sys_root / "class" / "block" / Path(path).name / "partition").exists()


def source_whole_disk(path: str, sys_root: Path = Path("/sys")) -> str:
    """The whole disk that holds `path` (itself for a whole disk)."""
    m = WIN_PART.match(path)
    if m:
        return f"\\\\.\\PHYSICALDRIVE{int(m.group(1))}"
    m = WIN_DISK.match(path)
    if m:
        return f"\\\\.\\PHYSICALDRIVE{int(m.group(1))}"
    m = MAC_DEV.match(path)
    if m:
        return f"/dev/disk{m.group(1)}"
    if path.startswith("/dev/") and linux_is_partition(path, sys_root):
        node = (sys_root / "class" / "block" / Path(path).name).resolve()
        return f"/dev/{node.parent.name}"
    return path


def _powershell_json(script: str, run: Callable[..., Any] = subprocess.run) -> Any:
    proc = run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise CaptureError(
            f"Windows storage query failed: {(proc.stderr or proc.stdout).strip()[:300]}"
        )
    text = (proc.stdout or "").strip()
    return json.loads(text) if text else None


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def windows_mount_points(partition: dict[str, Any]) -> list[str]:
    points = []
    letter = partition.get("DriveLetter")
    if isinstance(letter, str) and len(letter) == 1 and letter.isalpha():
        points.append(f"{letter.upper()}:\\")
    for access in _as_list(partition.get("AccessPaths")):
        if (
            isinstance(access, str)
            and not access.startswith("\\\\?\\Volume{")
            and f"{access[:3].upper()}" not in points
        ):
            points.append(access)
    return points


def windows_source_check(
    path: str, query: Callable[[str], Any] | None = None
) -> dict[str, Any]:
    """Refuse the boot/system disk and anything mounted. Returns the disk facts."""
    query = query or _powershell_json
    m = WIN_PART.match(path) or WIN_DISK.match(path)
    if not m:
        raise CaptureError(
            "source must be a drive or partition such as \\\\.\\PHYSICALDRIVE2 or \\\\?\\GLOBALROOT\\Device\\Harddisk2\\Partition1"
        )
    disk = int(m.group(1))
    partition_number = int(m.group(2)) if WIN_PART.match(path) else None
    facts = query(
        f"$d = Get-Disk -Number {disk} -ErrorAction Stop; "
        f"$p = @(Get-Partition -DiskNumber {disk} -ErrorAction SilentlyContinue | Select-Object PartitionNumber,DriveLetter,AccessPaths,Offset,Size); "
        "[pscustomobject]@{ IsBoot = $d.IsBoot; IsSystem = $d.IsSystem; Size = $d.Size; Partitions = $p } | ConvertTo-Json -Depth 4 -Compress"
    )
    if not isinstance(facts, dict):
        raise CaptureError(f"disk {disk} was not found")
    if facts.get("IsBoot") or facts.get("IsSystem"):
        raise CaptureError(
            f"disk {disk} is the Windows boot or system disk; it cannot be captured while Windows runs from it"
        )
    partitions = [p for p in _as_list(facts.get("Partitions")) if isinstance(p, dict)]
    if partition_number is not None:
        chosen = [p for p in partitions if p.get("PartitionNumber") == partition_number]
        if not chosen:
            raise CaptureError(f"disk {disk} has no partition {partition_number}")
        partitions = chosen
    mounted = [point for p in partitions for point in windows_mount_points(p)]
    if mounted:
        raise CaptureError(
            f"remove the drive letter or mount point first ({', '.join(mounted)}); a mounted volume can change during capture"
        )
    return facts


def _windows_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _windows_length(fd: int) -> int:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    handle = wintypes.HANDLE(msvcrt.get_osfhandle(fd))
    length = ctypes.c_longlong(0)
    returned = wintypes.DWORD(0)
    ok = ctypes.windll.kernel32.DeviceIoControl(
        handle,
        IOCTL_DISK_GET_LENGTH_INFO,
        None,
        0,
        ctypes.byref(length),
        8,
        ctypes.byref(returned),
        None,
    )
    if not ok:
        raise CaptureError(
            f"cannot read the source size (Windows error {ctypes.GetLastError()})"
        )
    return int(length.value)


def mac_mounted_on_source(
    source: str, mount_output: str, info_of: Callable[[str], dict[str, Any]]
) -> list[str]:
    """Mounted devices that live on `source` (a whole disk or a partition), APFS volumes included."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import write_posix_sacrificial_drive as writer

    src = source.replace("/dev/rdisk", "/dev/disk")
    whole = source_whole_disk(src)
    is_partition = src != whole
    hits = []
    for line in mount_output.splitlines():
        device = line.split(" ", 1)[0]
        if not device.startswith("/dev/disk"):
            continue
        if device == src or device.startswith(src + "s"):
            hits.append(device)
            continue
        info = info_of(device)
        stores = [
            s.get("APFSPhysicalStore")
            for s in (info.get("APFSPhysicalStores") or [])
            if isinstance(s, dict)
        ]
        if is_partition:
            if any(f"/dev/{store}" == src for store in stores if store):
                hits.append(device)
        else:
            try:
                if whole in writer.macos_whole_disks_for_device(device, info_of):
                    hits.append(device)
            except writer.WriteGateError:
                continue
    return hits


def _mac_info(ident: str) -> dict[str, Any]:
    import plistlib

    out = subprocess.run(
        ["diskutil", "info", "-plist", ident], capture_output=True
    ).stdout
    return plistlib.loads(out) if out else {}


def open_source(path: str, allow_file: bool) -> DriveReader:
    """Open the source read-only (refusing mounted/busy sources)."""
    if allow_file and Path(path).is_file():
        fd = os.open(
            path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
        )
        return DriveReader(fd, os.fstat(fd).st_size, windows=os.name == "nt")
    if sys.platform == "win32":
        if not _windows_admin():
            raise CaptureError(
                "Windows drive capture needs ARCWYRE Drive to run as administrator"
            )
        windows_source_check(path)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_BINARY)
        except OSError as error:
            raise CaptureError(f"cannot open {path} for reading ({error})") from error
        try:
            size = _windows_length(fd)
        except CaptureError:
            os.close(fd)
            raise
        reader = DriveReader(fd, size, windows=True)
    elif sys.platform.startswith("linux"):
        if not path.startswith("/dev/"):
            raise CaptureError(
                "source must be a drive or partition such as /dev/sdb or /dev/sdb1"
            )
        try:
            fd = os.open(path, os.O_RDONLY | os.O_EXCL | getattr(os, "O_CLOEXEC", 0))
        except OSError as error:
            raise CaptureError(
                f"cannot open {path} exclusively; unmount it (and every partition on it) first ({error})"
            ) from error
        size = os.lseek(fd, 0, os.SEEK_END)
        os.lseek(fd, 0, os.SEEK_SET)
        reader = DriveReader(fd, size)
    elif sys.platform == "darwin":
        if not MAC_DEV.match(path):
            raise CaptureError(
                "source must be a drive or partition such as /dev/disk4 or /dev/disk4s1"
            )
        import fcntl

        mounted = mac_mounted_on_source(
            path,
            subprocess.run(["mount"], capture_output=True, text=True).stdout,
            _mac_info,
        )
        if mounted:
            raise CaptureError(
                f"{path} has mounted volumes ({', '.join(mounted)}); unmount them first (diskutil unmountDisk {source_whole_disk(path)})"
            )
        fd = os.open(
            path, os.O_RDONLY | getattr(os, "O_SHLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        )
        size_buf = bytearray(4)
        fcntl.ioctl(fd, DKIOCGETBLOCKSIZE, size_buf, True)
        block = struct.unpack("<I", bytes(size_buf))[0]
        count_buf = bytearray(8)
        fcntl.ioctl(fd, DKIOCGETBLOCKCOUNT, count_buf, True)
        reader = DriveReader(fd, block * struct.unpack("<Q", bytes(count_buf))[0])
    else:
        raise CaptureError("drive capture is implemented for Windows, Linux and macOS")
    if reader.size <= 0:
        reader.close()
        raise CaptureError("source size is unknown")
    return reader


def linux_disks_for_dev(
    st_dev: int, sys_root: Path = Path("/sys"), depth: int = 0
) -> set[str]:
    """Physical disks under a filesystem's device: partitions, dm/md members and loop backing files."""
    if depth > 8:
        raise CaptureError("block device stack too deep to resolve")
    major, minor = os.major(st_dev), os.minor(st_dev)
    if major == 0:
        return set()  # virtual filesystem (tmpfs, overlay): not stored on any drive
    try:
        node = (sys_root / "dev" / "block" / f"{major}:{minor}").resolve(strict=True)
    except OSError as error:
        raise CaptureError(
            f"cannot resolve the output folder's block device: {error}"
        ) from error
    if (node / "partition").exists():
        node = node.parent
    name = node.name
    slaves = node / "slaves"
    if slaves.is_dir() and any(slaves.iterdir()):
        disks: set[str] = set()
        for slave in slaves.iterdir():
            dev_numbers = (slave / "dev").read_text().strip().split(":")
            disks |= linux_disks_for_dev(
                os.makedev(int(dev_numbers[0]), int(dev_numbers[1])),
                sys_root,
                depth + 1,
            )
        return disks
    backing = node / "loop" / "backing_file"
    if backing.exists():
        target = backing.read_text().strip()
        return linux_disks_for_dev(os.stat(target).st_dev, sys_root, depth + 1) | {
            f"/dev/{name}"
        }
    return {f"/dev/{name}"}


def macos_disks_for_path(path: Path) -> set[str]:
    device = (
        subprocess.run(["df", str(path)], capture_output=True, text=True)
        .stdout.splitlines()[-1]
        .split()[0]
    )
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import write_posix_sacrificial_drive as writer

    return writer.macos_whole_disks_for_device(device, _mac_info)


def windows_disks_for_path(
    path: Path, query: Callable[[str], Any] | None = None
) -> set[str]:
    """PHYSICALDRIVE numbers that hold the folder (empty for a network share)."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetVolumePathNameW(str(path), buffer, 1024):
        raise CaptureError("cannot resolve the output folder's volume")
    mount = buffer.value
    if mount.startswith("\\\\") and not mount.startswith("\\\\?\\"):
        return set()
    escaped = mount.replace("'", "''")
    numbers = (query or _powershell_json)(
        f"@(Get-Partition | Where-Object {{ $_.AccessPaths -contains '{escaped}' }} | Select-Object -ExpandProperty DiskNumber) | ConvertTo-Json -Compress"
    )
    disks = {f"\\\\.\\PHYSICALDRIVE{int(n)}" for n in _as_list(numbers)}
    if not disks:
        raise CaptureError(
            f"cannot prove which disk holds {mount}; choose a folder on a local drive"
        )
    return disks


def assert_output_not_on_source(
    output: Path, source: str, disks_of: Callable[[Path], set[str]] | None = None
) -> set[str]:
    folder = output.parent.resolve()
    if disks_of is None:
        if sys.platform == "win32":
            disks_of = windows_disks_for_path
        elif sys.platform == "darwin":
            disks_of = macos_disks_for_path
        else:
            disks_of = lambda p: linux_disks_for_dev(os.stat(p).st_dev)  # noqa: E731
    disks = {d.upper() if d.startswith("\\\\") else d for d in disks_of(folder)}
    whole = source_whole_disk(source)
    whole = whole.upper() if whole.startswith("\\\\") else whole
    if whole in disks or whole.replace("/dev/disk", "/dev/rdisk") in disks:
        raise CaptureError(
            "the output folder is on the drive being captured; choose a folder on another drive"
        )
    return disks


# ─── Partition listing (read-only) ──────────────────────────────────────────


def list_partitions(
    disk: str, run: Callable[..., Any] = subprocess.run, platform: str | None = None
) -> list[dict[str, Any]]:
    """Partitions on `disk` with the path to capture each, size, description and mount state."""
    platform = platform or sys.platform
    if platform == "win32":
        m = WIN_DISK.match(disk)
        if not m:
            raise CaptureError("list partitions of a \\\\.\\PHYSICALDRIVEn disk")
        number = int(m.group(1))
        rows = _as_list(
            _powershell_json(
                f"@(Get-Partition -DiskNumber {number} -ErrorAction Stop | Select-Object PartitionNumber,Size,Offset,Type,DriveLetter,AccessPaths) | ConvertTo-Json -Depth 3 -Compress",
                run,
            )
        )
        out = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("PartitionNumber"):
                continue
            points = windows_mount_points(row)
            out.append(
                {
                    "path": f"\\\\?\\GLOBALROOT\\Device\\Harddisk{number}\\Partition{int(row['PartitionNumber'])}",
                    "number": int(row["PartitionNumber"]),
                    "size_bytes": int(row.get("Size") or 0),
                    "description": str(row.get("Type") or "partition"),
                    "mounted": bool(points),
                    "mount_points": points,
                }
            )
        return out
    if platform == "darwin":
        import plistlib

        if not MAC_DEV.match(disk) or MAC_DEV.match(disk).group(2):
            raise CaptureError("list partitions of a whole disk such as /dev/disk4")
        proc = run(
            ["diskutil", "list", "-plist", disk.replace("/dev/rdisk", "/dev/disk")],
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr or b""
            detail = (
                err.decode("utf-8", "replace") if isinstance(err, bytes) else err
            ).strip()
            raise CaptureError(
                f"cannot list the partitions of {disk}: diskutil exited {proc.returncode}"
                + (f" ({detail[-300:]})" if detail else "")
            )
        try:
            data = plistlib.loads(proc.stdout)
        except (plistlib.InvalidFileException, ValueError) as error:
            raise CaptureError(
                f"diskutil returned an unreadable partition list: {error}"
            ) from error
        entries = (data.get("AllDisksAndPartitions") or [{}])[0].get("Partitions") or []
        out = []
        for index, part in enumerate(entries, start=1):
            ident = part.get("DeviceIdentifier")
            if not ident:
                continue
            mount = part.get("MountPoint")
            content = part.get("Content") or "partition"
            label = part.get("VolumeName")
            out.append(
                {
                    "path": f"/dev/{ident}",
                    "number": index,
                    "size_bytes": int(part.get("Size") or 0),
                    "description": f"{content}{' · ' + label if label else ''}"
                    + (
                        " · APFS volumes are checked at capture time"
                        if content == "Apple_APFS"
                        else ""
                    ),
                    "mounted": bool(mount),
                    "mount_points": [mount] if mount else [],
                }
            )
        return out
    proc = run(
        [
            "lsblk",
            "-J",
            "-b",
            "-o",
            "NAME,PATH,SIZE,FSTYPE,LABEL,MOUNTPOINT,TYPE",
            disk,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise CaptureError(f"lsblk failed: {(proc.stderr or '').strip()[:200]}")
    devices = json.loads(proc.stdout or "{}").get("blockdevices") or []
    out = []

    def mounts_below(node: dict[str, Any]) -> list[str]:
        found = [node["mountpoint"]] if node.get("mountpoint") else []
        for child in node.get("children") or []:
            found += mounts_below(child)
        return found

    for device in devices:
        for index, child in enumerate(
            [c for c in device.get("children") or [] if c.get("type") == "part"],
            start=1,
        ):
            points = mounts_below(child)
            desc = (
                " · ".join(x for x in (child.get("fstype"), child.get("label")) if x)
                or "partition"
            )
            out.append(
                {
                    "path": child.get("path") or f"/dev/{child['name']}",
                    "number": index,
                    "size_bytes": int(child.get("size") or 0),
                    "description": desc,
                    "mounted": bool(points),
                    "mount_points": points,
                }
            )
    return out


# ─── Capture ─────────────────────────────────────────────────────────────────


def mark_sparse(handle) -> bool:
    """Allow holes in `handle`'s file. POSIX filesystems do this implicitly; NTFS needs FSCTL_SET_SPARSE."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        returned = wintypes.DWORD(0)
        return bool(
            ctypes.windll.kernel32.DeviceIoControl(
                wintypes.HANDLE(msvcrt.get_osfhandle(handle.fileno())),
                FSCTL_SET_SPARSE,
                None,
                0,
                None,
                0,
                ctypes.byref(returned),
                None,
            )
        )
    except Exception:  # noqa: BLE001
        return False


def write_sparse(out, offset: int, data: bytes) -> int:
    """Write `data` at `offset`, leaving 1 MiB all-zero blocks as holes. Returns bytes skipped."""
    skipped = 0
    view = memoryview(data)
    for start in range(0, len(data), SPARSE_BLOCK):
        block = view[start : start + SPARSE_BLOCK]
        if block.tobytes().count(0) == len(block):
            skipped += len(block)
            continue
        out.seek(offset + start)
        out.write(block)
    out.truncate(max(offset + len(data), out.seek(0, os.SEEK_END)))
    return skipped


def allocated_bytes(path: Path) -> int | None:
    st = os.stat(path)
    return st.st_blocks * 512 if hasattr(st, "st_blocks") else None


def _sha256_stream(handle) -> str:
    h = hashlib.sha256()
    for block in iter(lambda: handle.read(READ_BLOCK), b""):
        h.update(block)
    return h.hexdigest()


def _fsync_path(path: Path) -> None:
    # Windows flushes a file only through a handle opened for writing.
    fd = os.open(path, os.O_RDWR if os.name == "nt" else os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    """Make a rename in this folder durable (no-op where folders cannot be opened)."""
    if os.name == "nt":
        return
    _fsync_path(path)


def compress_image(raw: Path, fmt: str, expected_sha256: str) -> dict[str, Any]:
    """Compress a verified raw image, prove the result decompresses to it, then remove the raw image."""
    if fmt not in COMPRESSORS:
        raise CaptureError("compression must be gz or xz")
    suffix, opener = COMPRESSORS[fmt]
    final = raw.with_name(raw.name + suffix)
    part = final.with_name(final.name + ".part")
    if final.exists():
        raise CaptureError(f"{final.name} already exists; choose a new file name")
    try:
        with raw.open("rb") as src, opener(str(part), "wb") as dst:
            for block in iter(lambda: src.read(READ_BLOCK), b""):
                dst.write(block)
        # The archive must be on disk, not only in the cache, before the raw
        # image (the only other copy) is removed.
        _fsync_path(part)
        with opener(str(part), "rb") as check:
            if _sha256_stream(check) != expected_sha256:
                raise CaptureError(
                    "the compressed image does not decompress to the captured data; the raw image was kept"
                )
        with part.open("rb") as handle:
            compressed_sha256 = _sha256_stream(handle)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    os.replace(part, final)
    _fsync_dir(final.parent)
    raw.unlink()
    return {
        "format": fmt,
        "path": str(final.resolve()),
        "sha256": compressed_sha256,
        "size_bytes": final.stat().st_size,
    }


def expand_image(source: Path, output: Path, expected_sha256: str) -> dict[str, Any]:
    """Decompress a .gz/.xz capture to a sparse raw image and require the expected SHA-256."""
    fmt = next(
        (k for k, (suffix, _) in COMPRESSORS.items() if source.name.endswith(suffix)),
        None,
    )
    if fmt is None:
        raise CaptureError("expand needs a .gz or .xz capture")
    if len(expected_sha256) != 64 or any(
        c not in "0123456789abcdef" for c in expected_sha256
    ):
        raise CaptureError("expected SHA-256 must be 64 lowercase hex characters")
    if output.exists():
        raise CaptureError("output already exists; choose a new file name")
    part = output.with_name(output.name + ".part")
    digest = hashlib.sha256()
    offset = skipped = 0
    try:
        with COMPRESSORS[fmt][1](str(source), "rb") as src, part.open("w+b") as out:
            sparse = mark_sparse(out)
            for block in iter(lambda: src.read(READ_BLOCK), b""):
                digest.update(block)
                if sparse:
                    skipped += write_sparse(out, offset, block)
                else:
                    out.seek(offset)
                    out.write(block)
                offset += len(block)
            out.flush()
            os.fsync(out.fileno())
        if digest.hexdigest() != expected_sha256:
            raise CaptureError(
                "the expanded image does not match the capture receipt's SHA-256; nothing was produced"
            )
    except BaseException:
        # A truncated or corrupt archive, or a full disk, must not leave a
        # drive-sized partial file behind.
        part.unlink(missing_ok=True)
        raise
    os.replace(part, output)
    return {
        "schema": SCHEMA + "-expand",
        "source": str(source.resolve()),
        "format": fmt,
        "image_path": str(output.resolve()),
        "image_sha256": expected_sha256,
        "image_size_bytes": offset,
        "sparse_bytes_skipped": skipped,
        "image_allocated_bytes": allocated_bytes(output),
    }


def _save_sidecar(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _hash_range(f, offset: int, length: int) -> str:
    f.seek(offset)
    h = hashlib.sha256()
    remaining = length
    while remaining:
        block = f.read(min(8 * 1024 * 1024, remaining))
        if not block:
            raise CaptureError("unexpected end of data")
        h.update(block)
        remaining -= len(block)
    return h.hexdigest()


def capture(
    source: str,
    output: Path,
    *,
    identity_sha256: str | None = None,
    chunk_bytes: int = DEFAULT_CHUNK,
    verify_source: bool = False,
    allow_file_source: bool = False,
    sparse: bool = True,
    compress: str | None = None,
    stop_after_chunks: int | None = None,
    disks_of: Callable[[Path], set[str]] | None = None,
    progress: Callable[[int, int], None] = lambda done, total: None,
) -> dict[str, Any]:
    if output.exists():
        raise CaptureError("output already exists; choose a new file name")
    if compress is not None:
        if compress not in COMPRESSORS:
            raise CaptureError("compression must be gz or xz")
        if output.with_name(output.name + COMPRESSORS[compress][0]).exists():
            raise CaptureError(
                "the compressed output already exists; choose a new file name"
            )
    if (
        str(output).startswith("/dev/")
        or str(output).startswith("\\\\.\\")
        or WIN_PART.match(str(output))
    ):
        raise CaptureError("output must be a regular file")
    output.parent.mkdir(parents=True, exist_ok=True)
    output_disks = (
        set()
        if (allow_file_source and Path(source).is_file())
        else assert_output_not_on_source(output, source, disks_of)
    )
    part = output.with_name(output.name + ".part")
    sidecar = output.with_name(output.name + ".capture.json")

    reader = open_source(source, allow_file_source)
    size = reader.size
    kind = (
        "file"
        if (allow_file_source and Path(source).is_file())
        else source_kind(source)
    )
    try:
        chunks = (size + chunk_bytes - 1) // chunk_bytes
        state: dict[str, Any] = {}
        if part.exists() and sidecar.exists():
            try:
                state = json.loads(sidecar.read_text(encoding="utf-8"))
            except ValueError:
                state = {}
            if (
                state.get("source"),
                state.get("size"),
                state.get("chunk_bytes"),
                state.get("identity_sha256"),
            ) != (source, size, chunk_bytes, identity_sha256):
                state = {}
        if not state:
            part.unlink(missing_ok=True)
            state = {
                "schema": SCHEMA + "-sidecar",
                "source": source,
                "size": size,
                "chunk_bytes": chunk_bytes,
                "identity_sha256": identity_sha256,
                "chunks": [],
                "started_at": now_iso(),
            }
        resumed_from = 0
        sparse_skipped = 0
        with part.open("r+b" if part.exists() else "w+b") as out:
            sparse_active = sparse and mark_sparse(out)
            # Re-check chunks already captured, against both the partial image
            # and the drive as it is now; keep only the prefix where all three
            # agree, so a drive that changed between attempts is captured again
            # from the first difference rather than mixed old and new.
            good: list[str] = []
            for index, recorded in enumerate(state["chunks"]):
                offset = index * chunk_bytes
                length = min(chunk_bytes, size - offset)
                try:
                    if _hash_range(out, offset, length) != recorded:
                        break
                except CaptureError:
                    break
                live = reader.read_exact(offset, length)
                if hashlib.sha256(live).hexdigest() != recorded:
                    break
                good.append(recorded)
            resumed_from = len(good)
            state["chunks"] = good
            # The last chunk can be shorter than chunk_bytes: never grow past the source.
            out.truncate(min(size, resumed_from * chunk_bytes))
            _save_sidecar(sidecar, state)
            for index in range(resumed_from, chunks):
                if (
                    stop_after_chunks is not None
                    and index - resumed_from >= stop_after_chunks
                ):
                    raise CaptureError(
                        f"interrupted after chunk {index} of {chunks}; run again to resume"
                    )
                offset = index * chunk_bytes
                length = min(chunk_bytes, size - offset)
                data = reader.read_exact(offset, length)
                if sparse_active:
                    sparse_skipped += write_sparse(out, offset, data)
                else:
                    out.seek(offset)
                    out.write(data)
                out.flush()
                os.fsync(out.fileno())
                state["chunks"].append(hashlib.sha256(data).hexdigest())
                _save_sidecar(sidecar, state)
                progress(offset + length, size)

        # Final verification: the image file, and optionally the drive again.
        total = hashlib.sha256()
        with part.open("rb") as image:
            for index, recorded in enumerate(state["chunks"]):
                offset = index * chunk_bytes
                length = min(chunk_bytes, size - offset)
                image.seek(offset)
                data = image.read(length)
                if len(data) != length or hashlib.sha256(data).hexdigest() != recorded:
                    raise CaptureError(
                        f"image chunk {index} does not match what was read from the drive"
                    )
                total.update(data)
                if (
                    verify_source
                    and hashlib.sha256(reader.read_exact(offset, length)).hexdigest()
                    != recorded
                ):
                    raise CaptureError(
                        f"the drive changed during capture (chunk {index} differs on re-read)"
                    )
        if part.stat().st_size != size:
            raise CaptureError("image size does not match the drive")
    finally:
        reader.close()

    os.replace(part, output)
    sidecar.unlink(missing_ok=True)
    allocated = allocated_bytes(output)
    compressed = (
        compress_image(output, compress, total.hexdigest()) if compress else None
    )
    receipt = {
        "schema": SCHEMA,
        "captured_at": now_iso(),
        "source": source,
        "source_identity_sha256": identity_sha256,
        "source_kind": kind,
        "source_whole_disk": None if kind == "file" else source_whole_disk(source),
        "source_size_bytes": size,
        "image_path": compressed["path"] if compressed else str(output.resolve()),
        "image_format": f"raw+{compressed['format']}" if compressed else "raw",
        "compressed": compressed,
        "sparse": bool(sparse_active),
        "sparse_bytes_skipped": sparse_skipped,
        "raw_allocated_bytes": allocated,
        "image_sha256": total.hexdigest(),  # of the raw (uncompressed) image
        "chunk_bytes": chunk_bytes,
        "chunk_sha256": state["chunks"],
        "resumed_from_chunk": resumed_from,
        "source_reverified": verify_source,
        "source_opened_read_only": True,
        "output_disks": sorted(output_disks),
        "restore_policy": "write back only through the guarded writer (fresh scan + typed authorization)"
        + (
            "; expand the compressed image first (--expand), which re-checks image_sha256"
            if compressed
            else ""
        )
        + (
            "; a partition image has no partition table, so the guarded writer will not put it on a whole drive"
            if kind == "partition"
            else ""
        ),
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True).encode()
    ).hexdigest()
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--source")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--compress",
        choices=sorted(COMPRESSORS),
        help="compress the verified image (gz or xz)",
    )
    parser.add_argument(
        "--no-sparse",
        action="store_true",
        help="write zero blocks instead of leaving holes",
    )
    parser.add_argument(
        "--expand",
        type=Path,
        help="decompress this .gz/.xz capture to --output instead of capturing",
    )
    parser.add_argument(
        "--expected-sha256", help="with --expand: the receipt's image_sha256"
    )
    parser.add_argument(
        "--list-partitions",
        metavar="DISK",
        help="print the partitions of DISK as JSON and exit",
    )
    parser.add_argument(
        "--parent-disk",
        help="refuse unless --source is on this whole disk (binds a partition to the scanned drive)",
    )
    parser.add_argument(
        "--identity-sha256", help="stable identity from the live drive evidence receipt"
    )
    parser.add_argument("--chunk-mb", type=int, default=64)
    parser.add_argument("--verify-source", action="store_true")
    parser.add_argument(
        "--chown",
        help="UID:GID to own the finished image (when run with administrator rights)",
    )
    args = parser.parse_args(argv)
    if args.list_partitions:
        try:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "disk": args.list_partitions,
                        "partitions": list_partitions(args.list_partitions),
                    }
                )
            )
            return 0
        except (CaptureError, OSError, ValueError) as error:
            print(json.dumps({"ok": False, "error": str(error)}))
            return 2
    if args.output is None:
        print(json.dumps({"ok": False, "error": "--output is required"}))
        return 2
    if args.expand:
        try:
            receipt = expand_image(
                args.expand, args.output, (args.expected_sha256 or "").lower()
            )
        except (
            CaptureError,
            OSError,
            EOFError,
            ValueError,
            lzma.LZMAError,
            gzip.BadGzipFile,
        ) as error:
            print(json.dumps({"ok": False, "error": str(error)}))
            return 2
        print(json.dumps({"ok": True, "receipt": receipt}))
        return 0
    if not args.source:
        print(json.dumps({"ok": False, "error": "--source is required"}))
        return 2
    if args.parent_disk:

        def norm(path: str) -> str:
            return (
                path.upper()
                if path.startswith("\\\\")
                else path.replace("/dev/rdisk", "/dev/disk")
            )

        if norm(source_whole_disk(args.source)) != norm(
            source_whole_disk(args.parent_disk)
        ):
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": f"{args.source} is not on {args.parent_disk}; capture refused",
                    }
                )
            )
            return 2
    if args.identity_sha256 and (
        len(args.identity_sha256) != 64
        or any(c not in "0123456789abcdef" for c in args.identity_sha256)
    ):
        print(
            json.dumps({"ok": False, "error": "identity must be a lowercase SHA-256"})
        )
        return 2
    try:
        receipt = capture(
            args.source,
            args.output,
            identity_sha256=args.identity_sha256,
            chunk_bytes=args.chunk_mb * 1024 * 1024,
            verify_source=args.verify_source,
            sparse=not args.no_sparse,
            compress=args.compress,
        )
        if (
            args.chown
            and hasattr(os, "geteuid")
            and hasattr(os, "chown")
            and os.geteuid() == 0
        ):
            uid, gid = (int(x) for x in args.chown.split(":", 1))
            os.chown(receipt["image_path"], uid, gid)
    except (CaptureError, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
