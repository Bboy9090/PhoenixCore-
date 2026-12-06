"""Verify native execution evidence for one ARCWYRE disposable VHDX."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

PLAN_SCHEMA = "arcwyre.windows_disposable_vhd_plan.v1"
RECEIPT_SCHEMA = "arcwyre.windows_disposable_vhd_execution.v1"


class DisposableVhdExecutionError(RuntimeError):
    pass


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def verify_execution(plan: dict[str, Any], observed: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plan, dict) or plan.get("schema") != PLAN_SCHEMA:
        raise DisposableVhdExecutionError("Supported disposable VHD plan required")
    binding = plan.get("binding")
    if not isinstance(binding, dict):
        raise DisposableVhdExecutionError("Disposable VHD plan binding missing")
    expected = plan.get("plan_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise DisposableVhdExecutionError("Disposable VHD plan SHA-256 invalid")
    if _digest(binding) != expected:
        raise DisposableVhdExecutionError("Disposable VHD plan binding changed")
    if (
        plan.get("execution_authorized") is not False
        or plan.get("physical_writes_authorized") is not False
    ):
        raise DisposableVhdExecutionError(
            "Planner must not authorize physical execution"
        )
    if not isinstance(observed, dict):
        raise DisposableVhdExecutionError("Native execution observation required")
    required = {
        "bus_type": "File Backed Virtual",
        "is_boot": False,
        "is_system": False,
        "partition_style": "GPT",
        "esp_filesystem": "FAT32",
        "windows_filesystem": "NTFS",
        "physical_disk_write_performed": False,
        "host_disk_passthrough": False,
    }
    for field, value in required.items():
        if observed.get(field) != value:
            raise DisposableVhdExecutionError(f"Observed VHD execution failed: {field}")
    vhd_path = Path(str(observed.get("image_path", ""))).absolute()
    if vhd_path != Path(binding["vhdx_path"]).absolute():
        raise DisposableVhdExecutionError("Observed VHD path does not match the plan")
    if not vhd_path.is_file() or vhd_path.suffix.lower() != ".vhdx":
        raise DisposableVhdExecutionError("Observed VHDX is missing")
    if vhd_path.stat().st_size <= 0:
        raise DisposableVhdExecutionError("Observed VHDX is empty")
    if (
        type(observed.get("esp_partition_number")) is not int
        or observed["esp_partition_number"] <= 0
    ):
        raise DisposableVhdExecutionError("Observed ESP partition index invalid")
    if (
        type(observed.get("windows_partition_number")) is not int
        or observed["windows_partition_number"] <= 0
    ):
        raise DisposableVhdExecutionError("Observed Windows partition index invalid")
    if observed["esp_partition_number"] == observed["windows_partition_number"]:
        raise DisposableVhdExecutionError("Observed partitions must be distinct")
    unique = observed.get("disk_unique_id")
    if not isinstance(unique, str) or not unique.strip():
        raise DisposableVhdExecutionError("Observed VHD disk identity missing")
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "plan_sha256": plan["plan_sha256"],
        "disk_unique_id": unique,
        "bus_type": "File Backed Virtual",
        "is_boot": False,
        "is_system": False,
        "partition_style": "GPT",
        "esp_partition_number": observed["esp_partition_number"],
        "windows_partition_number": observed["windows_partition_number"],
        "esp_filesystem": "FAT32",
        "windows_filesystem": "NTFS",
        "image_path": str(vhd_path),
        "physical_disk_write_performed": False,
        "host_disk_passthrough": False,
        "ready_for_workspace_boot_planning": True,
    }
    receipt["receipt_sha256"] = _digest(receipt)
    return receipt
