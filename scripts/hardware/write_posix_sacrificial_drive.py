#!/usr/bin/env python3
"""Write one verified image to one explicitly authorized Linux or macOS drive.

This is the POSIX counterpart of ``write_windows_sacrificial_drive.py`` and keeps
the same fail-closed contract:

* it consumes a live read-only drive-evidence receipt from
  ``capture_linux_drive_evidence.py`` or ``capture_macos_drive_evidence.py``;
* it immediately rescans the target and requires an exact identity, stable
  identity and capacity match, and rescans again right before raw access;
* the typed authorization phrase binds target, identity, size and source SHA-256;
* the process must be root and the environment unlock must be present;
* the source image must provably live on a different physical disk;
* it writes no more than the verified image size and validates every written
  byte by SHA-256 read-back, retaining a receipt for success and for failure.

It never formats, partitions, unmounts or selects a target automatically. A
mounted target is blocked by the evidence collectors; the operator must unmount
it first. CLI-only; desktop wiring is a separate, gated step.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, BinaryIO, Callable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from write_windows_sacrificial_drive import (  # noqa: E402
    SOURCE_COMMIT_RE,
    sha256_payload,
    UNLOCK_ENV,
    UNLOCK_VALUE,
    WriteGateError,
    WriteInterruptedError,
    build_failure_result,
    build_result,
    expected_authorization,
    file_sha256,
    utc_now_iso,
    write_and_verify,
    write_json_atomic,
)

import capture_linux_drive_evidence as linux_evidence  # noqa: E402
import capture_macos_drive_evidence as macos_evidence  # noqa: E402

LINUX_SCHEMA = linux_evidence.SCHEMA_VERSION
MACOS_SCHEMA = macos_evidence.SCHEMA_VERSION


# ---------------------------------------------------------------------------
# Live identity per platform
# ---------------------------------------------------------------------------


def linux_fresh_disk(target: str) -> dict[str, Any]:
    canonical = linux_evidence.parse_target(target)
    node = linux_evidence.find_node(linux_evidence.query_lsblk(canonical), canonical)
    return linux_evidence.normalize(node, canonical)


def macos_fresh_disk(target: str) -> dict[str, Any]:
    canonical = macos_evidence.parse_target(target)
    info, all_disks, serial = macos_evidence.query_macos_disk(canonical)
    return macos_evidence.normalize(
        info, canonical, all_disks_data=all_disks, hardware_serial=serial
    )


PLATFORMS: dict[str, dict[str, Any]] = {
    LINUX_SCHEMA: {
        "name": "linux",
        "module": linux_evidence,
        "fresh_disk": linux_fresh_disk,
        "sys_platform_prefix": "linux",
    },
    MACOS_SCHEMA: {
        "name": "macos",
        "module": macos_evidence,
        "fresh_disk": macos_fresh_disk,
        "sys_platform_prefix": "darwin",
    },
}


def load_drive_evidence(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WriteGateError(f"Drive evidence could not be read: {exc}") from exc

    platform = PLATFORMS.get(str(receipt.get("schema_version")))
    if platform is None:
        raise WriteGateError("Unsupported Linux/macOS physical-drive evidence schema.")

    expected = receipt.get("receipt_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise WriteGateError("receipt_sha256 is missing or invalid.")
    body = dict(receipt)
    body.pop("receipt_sha256", None)
    if platform["module"].sha256_payload(body) != expected:
        raise WriteGateError("receipt_sha256 does not match the receipt contents.")

    if receipt.get("evidence_source") != "live":
        raise WriteGateError("Fixture evidence cannot authorize a physical write.")
    if receipt.get("hardware_observed") is not True:
        raise WriteGateError(
            "Drive evidence does not contain a live hardware observation."
        )
    if receipt.get("physical_write_attempted") is not False:
        raise WriteGateError("Drive evidence is not a clean pre-write receipt.")
    if receipt.get("bytes_written") != 0:
        raise WriteGateError("Drive evidence reports nonzero prior writes.")

    disk = receipt.get("disk")
    if not isinstance(disk, dict):
        raise WriteGateError("Drive evidence is missing the disk record.")
    if disk.get("write_candidate") is not True:
        reasons = disk.get("write_block_reasons") or ["unspecified"]
        raise WriteGateError(f"Drive evidence blocks writing: {reasons}")
    if disk.get("is_system") or disk.get("is_internal"):
        raise WriteGateError("System and internal disks are never valid targets.")
    if not re.fullmatch(r"[0-9a-f]{64}", str(disk.get("identity_sha256") or "")):
        raise WriteGateError("Drive evidence is missing its identity SHA-256.")
    if not re.fullmatch(r"[0-9a-f]{64}", str(disk.get("stable_identity_sha256") or "")):
        raise WriteGateError("Drive evidence is missing its stable identity SHA-256.")
    return receipt, platform


def verify_live_identity(
    *, evidence: dict[str, Any], fresh_disk: Callable[[str], dict[str, Any]]
) -> dict[str, Any]:
    disk = evidence["disk"]
    fresh = fresh_disk(str(disk["target"]))
    if fresh["identity_sha256"] != disk["identity_sha256"]:
        raise WriteGateError("Fresh target identity does not match the evidence lock.")
    if fresh.get("stable_identity_sha256") != disk.get("stable_identity_sha256"):
        raise WriteGateError(
            "Fresh target stable identity does not match the evidence lock."
        )
    if int(fresh["size_bytes"]) != int(disk["size_bytes"]):
        raise WriteGateError("Fresh target capacity does not match the evidence lock.")
    if fresh.get("is_system") or fresh.get("is_internal"):
        raise WriteGateError("Fresh scan identifies a system or internal disk.")
    if fresh.get("write_candidate") is not True:
        raise WriteGateError(
            f"Fresh scan blocks writing: {fresh.get('write_block_reasons')}"
        )
    return fresh


# ---------------------------------------------------------------------------
# Source image location (must not be on the target disk)
# ---------------------------------------------------------------------------


def linux_whole_disk_for_dev(st_dev: int, sys_root: Path = Path("/sys")) -> str:
    major, minor = os.major(st_dev), os.minor(st_dev)
    if major == 0:
        raise WriteGateError(
            "Source image is on a virtual filesystem whose backing disk cannot be proven; "
            "copy the image to a local disk first."
        )
    link = sys_root / "dev" / "block" / f"{major}:{minor}"
    try:
        resolved = link.resolve(strict=True)
    except OSError as exc:
        raise WriteGateError(
            f"Cannot resolve the source image's block device: {exc}"
        ) from exc
    name = resolved.name
    if (resolved / "partition").exists():
        name = resolved.parent.name
    if name.startswith(("dm-", "md", "loop")):
        raise WriteGateError(
            f"Source image is on {name}; its physical backing disk is not proven. "
            "Copy the image to a plain local disk first."
        )
    return f"/dev/{name}"


def linux_source_disks(image_path: Path) -> set[str]:
    return {linux_whole_disk_for_dev(image_path.stat().st_dev)}


def _run_plist(cmd: list[str]) -> dict[str, Any]:
    proc = subprocess.run(cmd, check=False, capture_output=True, timeout=15)
    if proc.returncode != 0:
        raise WriteGateError(
            f"{' '.join(cmd)} failed: {proc.stderr.decode(errors='ignore').strip()}"
        )
    try:
        return plistlib.loads(proc.stdout)
    except Exception as exc:
        raise WriteGateError(f"{' '.join(cmd)} returned a malformed plist.") from exc


def macos_source_disks(
    image_path: Path, diskutil_info: Callable[[str], dict[str, Any]] | None = None
) -> set[str]:
    info_of = diskutil_info or (
        lambda ref: _run_plist(["diskutil", "info", "-plist", ref])
    )
    proc = subprocess.run(
        ["df", "-P", str(image_path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or len(lines) < 2:
        raise WriteGateError("Cannot determine which disk holds the source image.")
    device = lines[-1].split()[0]
    return macos_whole_disks_for_device(device, info_of)


def macos_whole_disks_for_device(
    device: str, info_of: Callable[[str], dict[str, Any]]
) -> set[str]:
    if not device.startswith("/dev/disk"):
        raise WriteGateError(
            f"Source image is on {device}, not a local disk; its location is not proven."
        )
    info = info_of(device)
    disks: set[str] = set()
    stores = info.get("APFSPhysicalStores") or []
    for store in stores:
        ident = store.get("APFSPhysicalStore") if isinstance(store, dict) else None
        if ident:
            parent = info_of(ident).get("ParentWholeDisk")
            if parent:
                disks.add(f"/dev/{parent}")
    if not stores and info.get("ParentWholeDisk"):
        disks.add(f"/dev/{info['ParentWholeDisk']}")
    if not disks:
        raise WriteGateError("Cannot prove which physical disk holds the source image.")
    return disks


def assert_source_target_distinct(source_disks: set[str], target: str) -> None:
    if not source_disks:
        raise WriteGateError("Source/target physical-device distinction is not proven.")
    raw_twin = (
        target.replace("/dev/disk", "/dev/rdisk")
        if target.startswith("/dev/disk")
        else target
    )
    if target in source_disks or raw_twin in source_disks:
        raise WriteGateError(
            "Source image and destructive target resolve to the same physical device."
        )


# ---------------------------------------------------------------------------
# Request validation
# ---------------------------------------------------------------------------


def logical_block_size(
    platform_name: str, disk: dict[str, Any], sys_root: Path = Path("/sys")
) -> int:
    if platform_name == "macos":
        size = int(disk.get("device_block_size") or 0)
    else:
        path = (
            sys_root
            / "class"
            / "block"
            / Path(str(disk["target"])).name
            / "queue"
            / "logical_block_size"
        )
        try:
            size = int(path.read_text().strip())
        except (OSError, ValueError):
            size = 0
    if size <= 0:
        raise WriteGateError("Target logical block size is unknown; refusing to write.")
    return size


def validate_write_request(
    *,
    evidence: dict[str, Any],
    platform: dict[str, Any],
    image_path: Path,
    target: str,
    authorization: str,
    source_commit: str,
    execute: bool,
    environment: dict[str, str] | None = None,
    is_root: bool | None = None,
    fresh_disk: Callable[[str], dict[str, Any]] | None = None,
    source_disks: Callable[[Path], set[str]] | None = None,
    block_size: Callable[[dict[str, Any]], int] | None = None,
) -> dict[str, Any]:
    environment = environment if environment is not None else os.environ
    disk = evidence["disk"]
    locked_target = str(disk["target"])
    platform["module"].parse_target(target)
    if target != locked_target:
        raise WriteGateError("Requested target does not match the evidence receipt.")
    if environment.get(UNLOCK_ENV) != UNLOCK_VALUE:
        raise WriteGateError(f"Required environment unlock {UNLOCK_ENV} is absent.")
    if not SOURCE_COMMIT_RE.fullmatch(source_commit):
        raise WriteGateError("Writer source commit must be a 40-character SHA.")
    if not image_path.is_file():
        raise WriteGateError("Source image does not exist or is not a regular file.")

    image_size = image_path.stat().st_size
    if image_size <= 0:
        raise WriteGateError("Source image is empty.")
    if image_size > int(disk["size_bytes"]):
        raise WriteGateError("Source image is larger than the target drive.")
    bs = (block_size or (lambda d: logical_block_size(platform["name"], d)))(disk)
    if image_size % bs != 0:
        raise WriteGateError(
            f"Source image size {image_size} is not a multiple of the target block size {bs}."
        )

    image_hash = file_sha256(image_path)
    resolve = source_disks or (
        linux_source_disks if platform["name"] == "linux" else macos_source_disks
    )
    sources = resolve(image_path)
    assert_source_target_distinct(sources, target)

    required = expected_authorization(
        target, str(disk["identity_sha256"]), int(disk["size_bytes"]), image_hash
    )
    if authorization != required:
        raise WriteGateError("Sacrificial-drive authorization phrase does not match.")
    if execute is not True:
        raise WriteGateError("Physical write requires the explicit --execute flag.")
    if is_root is None:
        is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    if not is_root:
        raise WriteGateError("Physical write requires a root (sudo) process.")

    fresh = verify_live_identity(
        evidence=evidence, fresh_disk=fresh_disk or platform["fresh_disk"]
    )
    return {
        "platform": platform["name"],
        "target": target,
        "identity_sha256": fresh["identity_sha256"],
        "target_stable_identity_sha256": fresh["stable_identity_sha256"],
        "target_size_bytes": int(fresh["size_bytes"]),
        "target_block_size": bs,
        "image_path": str(image_path.resolve()),
        "image_size_bytes": image_size,
        "image_sha256": image_hash,
        "source_physical_target": ",".join(sorted(sources)),
        "source_target_distinct": True,
        "byte_cap": image_size,
        "source_commit": source_commit,
        "authorization": required,
        "fresh_scan": fresh,
    }


def revalidate_source_before_raw_open(
    *, plan: dict[str, Any], image_path: Path, source_disks: Callable[[Path], set[str]]
) -> dict[str, Any]:
    sources = source_disks(image_path)
    if ",".join(sorted(sources)) != plan["source_physical_target"]:
        raise WriteGateError(
            "Source image physical device changed after authorization."
        )
    assert_source_target_distinct(sources, plan["target"])
    # Hash last, as close to the raw open as possible.
    if image_path.stat().st_size != int(plan["image_size_bytes"]):
        raise WriteGateError("Source image size changed after authorization.")
    observed = file_sha256(image_path)
    if observed != plan["image_sha256"]:
        raise WriteGateError("Source image SHA-256 changed after authorization.")
    return {
        "source_sha256": observed,
        "source_size_bytes": int(plan["image_size_bytes"]),
        "source_physical_target": plan["source_physical_target"],
        "source_target_distinct": True,
    }


def open_posix_raw_device(target: str, platform_name: str) -> BinaryIO:
    if platform_name == "linux":
        if not sys.platform.startswith("linux"):
            raise WriteGateError("Linux physical writing requires Linux.")
        flags = os.O_RDWR | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        path = target
    elif platform_name == "macos":
        if sys.platform != "darwin":
            raise WriteGateError("macOS physical writing requires macOS.")
        flags = os.O_RDWR | getattr(os, "O_EXLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        path = target
    else:
        raise WriteGateError(f"Unsupported platform {platform_name}.")
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise WriteGateError(
            f"Could not open {path} exclusively (is a partition still mounted or in use?): {exc}"
        ) from exc
    return os.fdopen(descriptor, "r+b", buffering=0)


def run_write(
    *,
    evidence: dict[str, Any],
    platform: dict[str, Any],
    image_path: Path,
    target: str,
    authorization: str,
    source_commit: str,
    output: Path,
    execute: bool,
    environment: dict[str, str] | None = None,
    is_root: bool | None = None,
    fresh_disk: Callable[[str], dict[str, Any]] | None = None,
    source_disks: Callable[[Path], set[str]] | None = None,
    block_size: Callable[[dict[str, Any]], int] | None = None,
    open_device: Callable[[str, str], BinaryIO] = open_posix_raw_device,
) -> dict[str, Any]:
    fresh_fn = fresh_disk or platform["fresh_disk"]
    source_fn = source_disks or (
        linux_source_disks if platform["name"] == "linux" else macos_source_disks
    )
    plan = validate_write_request(
        evidence=evidence,
        platform=platform,
        image_path=image_path,
        target=target,
        authorization=authorization,
        source_commit=source_commit,
        execute=execute,
        environment=environment,
        is_root=is_root,
        fresh_disk=fresh_fn,
        source_disks=source_fn,
        block_size=block_size,
    )
    plan["prewrite_source_recheck"] = revalidate_source_before_raw_open(
        plan=plan, image_path=image_path, source_disks=source_fn
    )
    plan["prewrite_target_recheck"] = verify_live_identity(
        evidence=evidence, fresh_disk=fresh_fn
    )

    started_at = utc_now_iso()
    try:
        with open_device(plan["target"], platform["name"]) as stream:
            write_result = write_and_verify(
                image_path=image_path, target_stream=stream, byte_cap=plan["byte_cap"]
            )
        # The bytes actually streamed must be the image that was authorized, not
        # a file swapped in after the last pre-write check.
        if write_result["source_sha256"] != plan["image_sha256"]:
            raise WriteInterruptedError(
                "Written bytes do not match the authorized source SHA-256 "
                "(the image changed during the write); the target is not valid.",
                stage="authorized-source-mismatch",
                bytes_written=write_result["bytes_written"],
                bytes_read_back=write_result["bytes_read_back"],
            )
    except (WriteInterruptedError, OSError, WriteGateError) as exc:
        failure = with_platform(
            build_failure_result(
                plan=plan, error=exc, started_at=started_at, failed_at=utc_now_iso()
            ),
            platform["name"],
        )
        write_json_atomic(failure, output)
        raise
    receipt = with_platform(
        build_result(
            plan=plan,
            write_result=write_result,
            started_at=started_at,
            completed_at=utc_now_iso(),
        ),
        platform["name"],
    )
    write_json_atomic(receipt, output)
    return receipt


def with_platform(receipt: dict[str, Any], platform_name: str) -> dict[str, Any]:
    """Add the platform, then recompute receipt_sha256 over the final contents."""
    receipt = dict(receipt)
    receipt.pop("receipt_sha256", None)
    receipt["platform"] = platform_name
    receipt["receipt_sha256"] = sha256_payload(receipt)
    return receipt


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drive-receipt", type=Path, required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--authorization", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    evidence, platform = load_drive_evidence(args.drive_receipt)
    if not sys.platform.startswith(platform["sys_platform_prefix"]):
        raise WriteGateError(
            f"{platform['name']} drive evidence can only be written on {platform['name']}."
        )
    receipt = run_write(
        evidence=evidence,
        platform=platform,
        image_path=args.image,
        target=args.target,
        authorization=args.authorization,
        source_commit=args.source_commit,
        output=args.output,
        execute=args.execute,
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (
        linux_evidence.EvidenceError,
        macos_evidence.EvidenceError,
        WriteGateError,
        OSError,
        json.JSONDecodeError,
    ) as exc:
        print(f"SACRIFICIAL_WRITE_BLOCKED: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
