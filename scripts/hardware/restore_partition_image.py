#!/usr/bin/env python3
r"""Write a raw partition image back to one partition, guarded and verified.

Destructive, so every gate of the whole-drive writer applies, plus partition
rules:

- the unlock variable must be set (BWS_ENABLE_SACRIFICIAL_DRIVE_WRITE);
- the target is a partition (never a whole disk) on --parent-disk;
- the target is not mounted or busy: Linux opens it exclusively (O_EXCL),
  macOS checks every mounted volume (APFS resolved to its store), Windows
  refuses drive letters, folder mounts and the boot/system disk;
- the image is a raw image (not .gz/.xz), a whole number of 512-byte sectors,
  no larger than the partition;
- --authorization must equal the phrase bound to the partition, the drive's
  identity and the image SHA-256 (see authorization_phrase);
- after writing, the written range is read back and must hash to the image.

Only the partition's own byte range is opened and written. The desktop app
calls this after a fresh drive scan shows the drive is a safe write candidate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capture_disk_image as cap  # noqa: E402

SCHEMA = "arcwyre-drive.partition-restore.v1"
UNLOCK_ENV = "BWS_ENABLE_SACRIFICIAL_DRIVE_WRITE"
UNLOCK_VALUE = "I_ACCEPT_COMPLETE_DESTRUCTION_OF_NAMED_TEST_DRIVE"
BLOCK = 4 * 1024 * 1024


class RestoreError(RuntimeError):
    pass


def authorization_phrase(
    partition: str, identity_sha256: str, image_sha256: str
) -> str:
    return f"I AUTHORIZE OVERWRITING PARTITION {partition.upper()} ON DRIVE IDENTITY {identity_sha256} WITH IMAGE_SHA256 {image_sha256}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(BLOCK), b""):
            h.update(block)
    return h.hexdigest()


def _norm(path: str) -> str:
    return (
        path.upper()
        if path.startswith("\\\\")
        else path.replace("/dev/rdisk", "/dev/disk")
    )


class TargetWriter:
    """Read/write handle on the target partition with its size."""

    def __init__(self, fd: int, size: int, windows: bool):
        self.fd, self.size, self.windows = fd, size, windows

    def write_at(self, offset: int, data: bytes) -> None:
        view = memoryview(data)
        done = 0
        while done < len(data):
            if self.windows:
                os.lseek(self.fd, offset + done, os.SEEK_SET)
                n = os.write(self.fd, view[done:])
            else:
                n = os.pwrite(self.fd, view[done:], offset + done)
            if n <= 0:
                raise RestoreError(f"write stopped at byte {offset + done}")
            done += n

    def read_at(self, offset: int, length: int) -> bytes:
        return cap.DriveReader(self.fd, self.size, self.windows).read_exact(
            offset, length
        )

    def sync(self) -> None:
        os.fsync(self.fd)

    def close(self) -> None:
        os.close(self.fd)


FSCTL_LOCK_VOLUME = 0x00090018
FSCTL_DISMOUNT_VOLUME = 0x00090020


def _windows_lock_volume(fd: int, path: str) -> None:
    """Lock and dismount the partition's volume for the life of the handle.

    With its drive letters removed a formatted partition can still have a
    mounted filesystem, and Windows refuses raw writes into mounted filesystem
    space. The lock is held until the handle is closed; dismounting makes
    Windows read the restored filesystem afresh afterwards."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    handle = wintypes.HANDLE(msvcrt.get_osfhandle(fd))
    returned = wintypes.DWORD(0)
    for code, what in (
        (FSCTL_LOCK_VOLUME, "lock"),
        (FSCTL_DISMOUNT_VOLUME, "dismount"),
    ):
        ok = ctypes.windll.kernel32.DeviceIoControl(
            handle, code, None, 0, None, 0, ctypes.byref(returned), None
        )
        if not ok:
            raise RestoreError(
                f"cannot {what} the volume on {path} (Windows error {ctypes.GetLastError()}); "
                "close programs and windows that use it, then try again"
            )


def open_target(path: str, platform: str = sys.platform) -> TargetWriter:
    if platform == "win32":
        cap.windows_source_check(path)
        try:
            fd = os.open(path, os.O_RDWR | os.O_BINARY)
        except OSError as error:
            raise RestoreError(f"cannot open {path} for writing ({error})") from error
        try:
            size = cap._windows_length(fd)
            _windows_lock_volume(fd, path)
        except (cap.CaptureError, RestoreError):
            os.close(fd)
            raise
        return TargetWriter(fd, size, True)
    if platform.startswith("linux"):
        try:
            fd = os.open(path, os.O_RDWR | os.O_EXCL | getattr(os, "O_CLOEXEC", 0))
        except OSError as error:
            raise RestoreError(
                f"cannot open {path} exclusively; unmount it first ({error})"
            ) from error
        size = os.lseek(fd, 0, os.SEEK_END)
        os.lseek(fd, 0, os.SEEK_SET)
        return TargetWriter(fd, size, False)
    if platform == "darwin":
        import fcntl

        mounted = cap.mac_mounted_on_source(
            path,
            subprocess.run(["mount"], capture_output=True, text=True).stdout,
            cap._mac_info,
        )
        if mounted:
            raise RestoreError(
                f"{path} has mounted volumes ({', '.join(mounted)}); unmount them first"
            )
        fd = os.open(
            path, os.O_RDWR | getattr(os, "O_EXLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        )
        size_buf, count_buf = bytearray(4), bytearray(8)
        fcntl.ioctl(fd, cap.DKIOCGETBLOCKSIZE, size_buf, True)
        fcntl.ioctl(fd, cap.DKIOCGETBLOCKCOUNT, count_buf, True)
        return TargetWriter(
            fd,
            struct.unpack("<I", bytes(size_buf))[0]
            * struct.unpack("<Q", bytes(count_buf))[0],
            False,
        )
    raise RestoreError("partition restore is implemented for Windows, Linux and macOS")


def fresh_parent_disk(parent_disk: str) -> dict[str, Any]:
    """Scan the parent drive again, the same way the whole-drive writers do."""
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        import write_posix_sacrificial_drive as posix

        scan = (
            posix.linux_fresh_disk
            if sys.platform.startswith("linux")
            else posix.macos_fresh_disk
        )
        return scan(parent_disk)
    if sys.platform == "win32":
        import write_windows_sacrificial_drive as win

        return win.normalize_disk_record(
            win.query_windows_disk(win.parse_raw_target(parent_disk)), parent_disk
        )
    raise RestoreError("partition restore is implemented for Windows, Linux and macOS")


def check_live_parent(
    parent_disk: str,
    identity_sha256: str,
    fresh_disk_fn: Callable[[str], dict[str, Any]],
) -> None:
    """The drive must still be the one that was scanned and authorized, and a
    write candidate, immediately before its partition is opened."""
    try:
        fresh = fresh_disk_fn(parent_disk)
    except Exception as error:  # noqa: BLE001 - any scan failure blocks the write
        raise RestoreError(f"cannot scan {parent_disk} again: {error}") from error
    if fresh.get("identity_sha256") != identity_sha256:
        raise RestoreError(
            f"{parent_disk} is no longer the drive that was scanned and authorized"
        )
    if fresh.get("is_system") or fresh.get("is_boot") or fresh.get("is_internal"):
        raise RestoreError(
            f"a fresh scan identifies {parent_disk} as a system or internal disk"
        )
    if fresh.get("write_candidate") is not True:
        raise RestoreError(
            f"a fresh scan blocks writing to {parent_disk}: {fresh.get('write_block_reasons')}"
        )


def restore(
    image: Path,
    target: str,
    parent_disk: str,
    identity_sha256: str,
    authorization: str,
    *,
    environ: dict[str, str] | None = None,
    open_target_fn: Callable[[str], TargetWriter] = open_target,
    fresh_disk_fn: Callable[[str], dict[str, Any]] = fresh_parent_disk,
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    if env.get(UNLOCK_ENV) != UNLOCK_VALUE:
        raise RestoreError(
            "partition restore is locked; it runs only from ARCWYRE Drive's authorized write flow"
        )
    if len(identity_sha256) != 64 or any(
        c not in "0123456789abcdef" for c in identity_sha256
    ):
        raise RestoreError(
            "drive identity must be a lowercase SHA-256 from the fresh drive scan"
        )
    if cap.source_kind(target) != "partition":
        raise RestoreError("the target must be a partition, never a whole drive")
    if (
        _norm(cap.source_whole_disk(target))
        != _norm(cap.source_whole_disk(parent_disk))
        or cap.source_kind(parent_disk) != "disk"
    ):
        raise RestoreError(f"{target} is not a partition of {parent_disk}")
    if not image.is_file():
        raise RestoreError("the image file does not exist")
    if image.name.endswith((".gz", ".xz")):
        raise RestoreError(
            "expand the compressed capture first; only raw images are written"
        )
    image_size = image.stat().st_size
    if image_size == 0 or image_size % 512:
        raise RestoreError(
            "the image must be a non-empty whole number of 512-byte sectors"
        )
    image_sha = sha256_file(image)
    expected = authorization_phrase(target, identity_sha256, image_sha)
    if authorization != expected:
        raise RestoreError(
            "authorization phrase does not match this partition, drive and image"
        )

    check_live_parent(parent_disk, identity_sha256, fresh_disk_fn)
    writer = open_target_fn(target)
    try:
        if image_size > writer.size:
            raise RestoreError(
                f"the image ({image_size} bytes) is larger than the partition ({writer.size} bytes)"
            )
        with image.open("rb") as src:
            if os.fstat(src.fileno()).st_size != image_size:
                raise RestoreError("the image changed size after it was checked")
            # Never write past the authorized length, and prove the bytes
            # written are the bytes that were authorized.
            streamed = hashlib.sha256()
            offset = 0
            while offset < image_size:
                block = src.read(min(BLOCK, image_size - offset))
                if not block:
                    raise RestoreError(
                        "the image got shorter while it was being written"
                    )
                streamed.update(block)
                writer.write_at(offset, block)
                offset += len(block)
        writer.sync()
        if streamed.hexdigest() != image_sha:
            raise RestoreError(
                "the image changed after it was authorized; the partition contents are not trustworthy"
            )
        readback = hashlib.sha256()
        for offset in range(0, image_size, BLOCK):
            readback.update(writer.read_at(offset, min(BLOCK, image_size - offset)))
        if readback.hexdigest() != image_sha:
            raise RestoreError(
                "read-back does not match the image; the partition contents are not trustworthy"
            )
        partition_size = writer.size
    finally:
        writer.close()
    receipt = {
        "schema": SCHEMA,
        "restored_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "target_partition": target,
        "parent_disk": parent_disk,
        "drive_identity_sha256": identity_sha256,
        "image_path": str(image.resolve()),
        "image_sha256": image_sha,
        "image_size_bytes": image_size,
        "partition_size_bytes": partition_size,
        "bytes_written": image_size,
        "readback_sha256": image_sha,
        "readback_verified": True,
        "whole_disk_written": False,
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
    parser.add_argument("--target", required=True, help="partition to overwrite")
    parser.add_argument("--parent-disk", required=True)
    parser.add_argument("--identity-sha256", required=True)
    parser.add_argument("--authorization", required=True)
    parser.add_argument(
        "--phrase-only",
        action="store_true",
        help="print the authorization phrase for this image and exit",
    )
    args = parser.parse_args(argv)
    try:
        if args.phrase_only:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "authorization_phrase": authorization_phrase(
                            args.target, args.identity_sha256, sha256_file(args.image)
                        ),
                    }
                )
            )
            return 0
        receipt = restore(
            args.image,
            args.target,
            args.parent_disk,
            args.identity_sha256.lower(),
            args.authorization,
        )
    except (RestoreError, cap.CaptureError, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
