#!/usr/bin/env python3
"""Capture read-only macOS whole-disk evidence for ARCWYRE Drive.

This collector never opens a raw device for writing and never mounts, unmounts,
formats, partitions, or otherwise mutates storage. It qualifies whether a macOS
whole-disk path has enough stable evidence to be considered by a future writer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "bws.macos-physical-drive-evidence/v1"
WHOLE_DISK = re.compile(r"^/dev/disk([0-9]+)$")
EXTERNAL_BUS_PROTOCOLS = {"USB", "SD", "MMC", "SECURE DIGITAL"}


class EvidenceError(RuntimeError):
    """Raised when trustworthy macOS drive evidence cannot be collected."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_payload(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def parse_target(target: str) -> str:
    normalized = target.strip()
    if not WHOLE_DISK.fullmatch(normalized):
        raise EvidenceError(
            "Target must be an exact macOS whole-disk path such as /dev/disk2."
        )
    return normalized


def _has_system_mount(mounts: list[str]) -> bool:
    for mp in mounts:
        norm = str(mp or "").strip()
        if norm == "/" or norm.startswith("/System/Volumes/"):
            return True
    return False


def _collect_mounts_for_disk(
    all_disks_data: dict[str, Any] | None, disk_id: str
) -> list[str]:
    if not isinstance(all_disks_data, dict):
        return []
    entries = all_disks_data.get("AllDisksAndPartitions") or []
    mounts: list[str] = []
    part_to_whole: dict[str, str] = {}
    container_to_whole: dict[str, str] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        whole_id = str(entry.get("DeviceIdentifier") or "")
        if not whole_id:
            continue
        if whole_id == disk_id and entry.get("MountPoint"):
            mounts.append(str(entry["MountPoint"]))
        for part in entry.get("Partitions") or []:
            if not isinstance(part, dict):
                continue
            part_id = str(part.get("DeviceIdentifier") or "")
            if part_id:
                part_to_whole[part_id] = whole_id
            if whole_id == disk_id and part.get("MountPoint"):
                mounts.append(str(part["MountPoint"]))
        for store in entry.get("APFSPhysicalStores") or []:
            if not isinstance(store, dict):
                continue
            store_id = str(store.get("DeviceIdentifier") or "")
            if store_id and store_id in part_to_whole:
                container_to_whole[whole_id] = part_to_whole[store_id]

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        whole_id = str(entry.get("DeviceIdentifier") or "")
        if not whole_id:
            continue
        if container_to_whole.get(whole_id) != disk_id:
            continue
        for vol in entry.get("APFSVolumes") or []:
            if not isinstance(vol, dict):
                continue
            if vol.get("MountPoint"):
                mounts.append(str(vol["MountPoint"]))
            for snap in vol.get("MountedSnapshots") or []:
                if isinstance(snap, dict) and snap.get("SnapshotMountPoint"):
                    mounts.append(str(snap["SnapshotMountPoint"]))

    return sorted(set(m.strip() for m in mounts if m and str(m).strip()))


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize(
    info: dict[str, Any],
    target: str,
    *,
    all_disks_data: dict[str, Any] | None = None,
    hardware_serial: str | None = None,
) -> dict[str, Any]:
    if not isinstance(info, dict) or not info:
        raise EvidenceError("diskutil info payload is empty.")
    if info.get("WholeDisk") is False:
        raise EvidenceError("Target is not reported as a whole disk.")

    size_bytes = int(info.get("TotalSize") or info.get("Size") or 0)
    if size_bytes <= 0:
        raise EvidenceError("Target size is missing or invalid.")

    disk_id = Path(target).name
    is_internal = bool(info.get("Internal", False))
    is_external = bool(info.get("External", False))
    is_removable = bool(
        info.get("Removable", False) or info.get("RemovableMedia", False)
    )
    virtual_or_physical = _clean_text(info.get("VirtualOrPhysical"))
    is_virtual = (virtual_or_physical or "").lower() == "virtual"
    writable_media = info.get("WritableMedia")
    writable = info.get("Writable")
    is_read_only = (writable_media is False) or (writable is False)

    mounts = _collect_mounts_for_disk(all_disks_data, disk_id)
    direct_mount = _clean_text(info.get("MountPoint"))
    if direct_mount and direct_mount not in mounts:
        mounts = sorted(set(mounts + [direct_mount]))

    is_system = bool(info.get("SystemImage", False) or _has_system_mount(mounts))
    bus_protocol = _clean_text(info.get("BusProtocol") or info.get("Protocol"))
    bus_upper = (bus_protocol or "").upper()
    media_name = _clean_text(info.get("MediaName"))
    serial_number = _clean_text(hardware_serial) or _clean_text(
        info.get("SerialNumber")
    )
    disk_uuid = _clean_text(info.get("DiskUUID") or info.get("MediaUUID"))
    block_size = int(info.get("DeviceBlockSize") or 0)

    stable_material = {
        "serial_number": serial_number,
        "disk_uuid": disk_uuid,
        "bus_protocol": bus_protocol,
        "size_bytes": size_bytes,
    }
    stable_identity = (
        sha256_payload(stable_material) if (serial_number or disk_uuid) else None
    )
    identity_material = {
        "target": target,
        "media_name": media_name,
        **stable_material,
    }

    block_reasons: list[str] = []
    if is_virtual:
        block_reasons.append("target-is-virtual-disk")
    if is_internal:
        block_reasons.append("target-is-internal-disk")
    if is_system:
        block_reasons.append("target-is-system-disk")
    if is_read_only:
        block_reasons.append("target-is-read-only")
    if not (is_external or is_removable) or bus_upper not in EXTERNAL_BUS_PROTOCOLS:
        block_reasons.append("target-not-proven-external-removable")
    if mounts:
        block_reasons.append("target-or-child-partition-is-mounted")
    if not stable_identity:
        block_reasons.append("stable-device-identity-missing")

    return {
        "target": target,
        "disk_identifier": _clean_text(info.get("DeviceIdentifier")) or disk_id,
        "media_name": media_name,
        "serial_number": serial_number,
        "disk_uuid": disk_uuid,
        "bus_protocol": bus_protocol,
        "virtual_or_physical": virtual_or_physical,
        "size_bytes": size_bytes,
        "device_block_size": block_size,
        "is_internal": is_internal,
        "is_external": is_external,
        "is_removable": is_removable,
        "is_system": is_system,
        "is_read_only": is_read_only,
        "mountpoints": mounts,
        "identity_sha256": sha256_payload(identity_material),
        "stable_identity_sha256": stable_identity,
        "write_candidate": not block_reasons,
        "write_block_reasons": block_reasons,
    }


def _extract_usb_serial_map(
    node: Any, inherited_serial: str | None = None
) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if isinstance(node, list):
        for item in node:
            mapping.update(_extract_usb_serial_map(item, inherited_serial))
        return mapping
    if not isinstance(node, dict):
        return mapping

    raw_serial = str(node.get("serial_num") or "").strip()
    if raw_serial and set(raw_serial) == {"0"}:
        raw_serial = ""
    current_serial = raw_serial or inherited_serial

    bsd_name = str(node.get("bsd_name") or "").strip()
    if bsd_name and current_serial:
        mapping[bsd_name] = current_serial

    for media in node.get("Media") or []:
        if isinstance(media, dict):
            media_bsd = str(media.get("bsd_name") or "").strip()
            if media_bsd and current_serial:
                mapping[media_bsd] = current_serial

    for value in node.values():
        if isinstance(value, (dict, list)):
            mapping.update(_extract_usb_serial_map(value, current_serial))
    return mapping


def query_macos_disk(
    target: str,
) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
    if sys.platform != "darwin":
        raise EvidenceError("Live macOS physical-drive collection requires macOS.")

    info_proc = subprocess.run(
        ["diskutil", "info", "-plist", target],
        check=False,
        capture_output=True,
        timeout=10,
    )
    if info_proc.returncode != 0:
        err = info_proc.stderr.decode("utf-8", errors="ignore").strip()
        raise EvidenceError(err or f"diskutil info failed for {target}.")
    try:
        info = plistlib.loads(info_proc.stdout)
    except Exception as exc:
        raise EvidenceError("diskutil info returned malformed plist.") from exc

    all_disks_data: dict[str, Any] | None = None
    list_proc = subprocess.run(
        ["diskutil", "list", "-plist"],
        check=False,
        capture_output=True,
        timeout=10,
    )
    if list_proc.returncode == 0:
        try:
            all_disks_data = plistlib.loads(list_proc.stdout)
        except Exception:
            all_disks_data = None

    hardware_serial: str | None = None
    sp_proc = subprocess.run(
        ["system_profiler", "SPUSBDataType", "-json"],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if sp_proc.returncode == 0 and sp_proc.stdout.strip():
        try:
            serial_map = _extract_usb_serial_map(json.loads(sp_proc.stdout))
            hardware_serial = serial_map.get(Path(target).name)
        except (json.JSONDecodeError, ValueError):
            hardware_serial = None

    return info, all_disks_data, hardware_serial


def build_receipt(
    *,
    target: str,
    disk_info: dict[str, Any],
    all_disks_data: dict[str, Any] | None = None,
    hardware_serial: str | None = None,
    source_commit: str,
    evidence_source: str,
) -> dict[str, Any]:
    canonical_target = parse_target(target)
    disk = normalize(
        disk_info,
        canonical_target,
        all_disks_data=all_disks_data,
        hardware_serial=hardware_serial,
    )
    receipt: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "captured_at": utc_now_iso(),
        "evidence_source": evidence_source,
        "source_commit": source_commit,
        "platform": "darwin" if evidence_source == "live" else "fixture",
        "operation": "read-only-macos-physical-drive-evidence",
        "disk": disk,
        "bytes_read_from_raw_device": 0,
        "bytes_written": 0,
        "physical_write_attempted": False,
        "hardware_observed": evidence_source == "live",
        "classification": (
            "hardware-evidence-captured"
            if evidence_source == "live"
            else "fixture-validated"
        ),
        "next_required_action": (
            "macos-writer-remains-locked-pending-separate-executor-qualification"
            if disk["write_candidate"]
            else "resolve-write-block-reasons"
        ),
    }
    receipt["receipt_sha256"] = sha256_payload(receipt)
    return receipt


def write_atomic(receipt: dict[str, Any], output: Path) -> None:
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=output.parent, delete=False
    ) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        temporary = Path(tmp.name)
    os.replace(temporary, output)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--source-commit", default=os.environ.get("GITHUB_SHA", "unknown")
    )
    parser.add_argument("--fixture-json", type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    target = parse_target(args.target)
    if args.fixture_json:
        raw_fixture = json.loads(args.fixture_json.read_text(encoding="utf-8"))
        if isinstance(raw_fixture, dict) and "disk_info" in raw_fixture:
            disk_info = raw_fixture["disk_info"]
            all_disks_data = raw_fixture.get("all_disks")
            hardware_serial = raw_fixture.get("hardware_serial")
        else:
            disk_info = raw_fixture
            all_disks_data = None
            hardware_serial = None
        source = "fixture"
    else:
        disk_info, all_disks_data, hardware_serial = query_macos_disk(target)
        source = "live"

    receipt = build_receipt(
        target=target,
        disk_info=disk_info,
        all_disks_data=all_disks_data,
        hardware_serial=hardware_serial,
        source_commit=args.source_commit,
        evidence_source=source,
    )
    write_atomic(receipt, args.output)
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (
        EvidenceError,
        OSError,
        json.JSONDecodeError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"MACOS_DRIVE_EVIDENCE_FAILED: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
