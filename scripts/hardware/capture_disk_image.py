#!/usr/bin/env python3
"""Capture a whole drive to an image file, read-only, resumable and verified.

The source is opened read-only and exclusively (Linux O_EXCL, macOS shared
lock plus a mounted-volume check), so a mounted or busy drive is refused and
nothing can write to it during the capture. The image is written in chunks;
each chunk's SHA-256 is recorded in a sidecar so an interrupted capture
resumes after re-checking what is already on disk. A final pass re-reads the
image (and, with --verify-source, the drive again) and compares every chunk.

Restoring is not done here: an image is written back only through ARCWYRE
Drive's guarded writer, with its fresh scan and typed authorization.
Windows capture is not implemented yet.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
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


def open_source(path: str, allow_file: bool) -> tuple[int, int]:
    """Open the source read-only and exclusively; return (fd, size_bytes)."""
    if allow_file and Path(path).is_file():
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        return fd, os.fstat(fd).st_size
    if not path.startswith("/dev/"):
        raise CaptureError(
            "source must be a whole-drive device path such as /dev/sdb or /dev/disk4"
        )
    if sys.platform.startswith("linux"):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_EXCL | getattr(os, "O_CLOEXEC", 0))
        except OSError as error:
            raise CaptureError(
                f"cannot open {path} exclusively; unmount every partition on it first ({error})"
            ) from error
        size = os.lseek(fd, 0, os.SEEK_END)
        os.lseek(fd, 0, os.SEEK_SET)
    elif sys.platform == "darwin":
        mounted = subprocess.run(["mount"], capture_output=True, text=True).stdout
        base = path.replace("/dev/rdisk", "/dev/disk")
        if any(
            line.startswith((base + " ", base + "s")) for line in mounted.splitlines()
        ):
            raise CaptureError(
                f"{base} has mounted volumes; unmount them first (diskutil unmountDisk {base})"
            )
        fd = os.open(
            path, os.O_RDONLY | getattr(os, "O_SHLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        )
        size_buf = bytearray(4)
        fcntl.ioctl(fd, DKIOCGETBLOCKSIZE, size_buf, True)
        block = struct.unpack("<I", bytes(size_buf))[0]
        count_buf = bytearray(8)
        fcntl.ioctl(fd, DKIOCGETBLOCKCOUNT, count_buf, True)
        size = block * struct.unpack("<Q", bytes(count_buf))[0]
    else:
        raise CaptureError("drive capture is implemented for Linux and macOS")
    if size <= 0:
        os.close(fd)
        raise CaptureError("source size is unknown")
    return fd, size


def source_whole_disk(path: str) -> str:
    return path.replace("/dev/rdisk", "/dev/disk")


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

    def info_of(ident: str) -> dict[str, Any]:
        import plistlib

        out = subprocess.run(
            ["diskutil", "info", "-plist", ident], capture_output=True
        ).stdout
        return plistlib.loads(out) if out else {}

    return writer.macos_whole_disks_for_device(device, info_of)


def assert_output_not_on_source(
    output: Path, source: str, disks_of: Callable[[Path], set[str]] | None = None
) -> set[str]:
    folder = output.parent.resolve()
    if disks_of is None:
        disks_of = (
            macos_disks_for_path
            if sys.platform == "darwin"
            else (lambda p: linux_disks_for_dev(os.stat(p).st_dev))
        )
    disks = disks_of(folder)
    whole = source_whole_disk(source)
    if whole in disks or whole.replace("/dev/disk", "/dev/rdisk") in disks:
        raise CaptureError(
            "the output folder is on the drive being captured; choose a folder on another drive"
        )
    return disks


# ─── Capture ─────────────────────────────────────────────────────────────────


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


def _read_exact(fd: int, offset: int, length: int) -> bytes:
    out = bytearray()
    while len(out) < length:
        block = os.pread(fd, length - len(out), offset + len(out))
        if not block:
            raise CaptureError(f"read stopped early at byte {offset + len(out)}")
        out += block
    return bytes(out)


def capture(
    source: str,
    output: Path,
    *,
    identity_sha256: str | None = None,
    chunk_bytes: int = DEFAULT_CHUNK,
    verify_source: bool = False,
    allow_file_source: bool = False,
    stop_after_chunks: int | None = None,
    disks_of: Callable[[Path], set[str]] | None = None,
    progress: Callable[[int, int], None] = lambda done, total: None,
) -> dict[str, Any]:
    if output.exists():
        raise CaptureError("output already exists; choose a new file name")
    if str(output).startswith("/dev/"):
        raise CaptureError("output must be a regular file")
    output.parent.mkdir(parents=True, exist_ok=True)
    output_disks = (
        set()
        if (allow_file_source and Path(source).is_file())
        else assert_output_not_on_source(output, source, disks_of)
    )
    part = output.with_name(output.name + ".part")
    sidecar = output.with_name(output.name + ".capture.json")

    fd, size = open_source(source, allow_file_source)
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
        with part.open("r+b" if part.exists() else "w+b") as out:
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
                live = _read_exact(fd, offset, length)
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
                data = _read_exact(fd, offset, length)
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
                    and hashlib.sha256(_read_exact(fd, offset, length)).hexdigest()
                    != recorded
                ):
                    raise CaptureError(
                        f"the drive changed during capture (chunk {index} differs on re-read)"
                    )
        if part.stat().st_size != size:
            raise CaptureError("image size does not match the drive")
    finally:
        os.close(fd)

    os.replace(part, output)
    sidecar.unlink(missing_ok=True)
    receipt = {
        "schema": SCHEMA,
        "captured_at": now_iso(),
        "source": source,
        "source_identity_sha256": identity_sha256,
        "source_size_bytes": size,
        "image_path": str(output.resolve()),
        "image_sha256": total.hexdigest(),
        "chunk_bytes": chunk_bytes,
        "chunk_sha256": state["chunks"],
        "resumed_from_chunk": resumed_from,
        "source_reverified": verify_source,
        "source_opened_read_only": True,
        "output_disks": sorted(output_disks),
        "restore_policy": "write back only through the guarded writer (fresh scan + typed authorization)",
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True).encode()
    ).hexdigest()
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", type=Path, required=True)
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
        )
        if args.chown and hasattr(os, "geteuid") and os.geteuid() == 0:
            uid, gid = (int(x) for x in args.chown.split(":", 1))
            os.chown(args.output, uid, gid)
    except (CaptureError, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
