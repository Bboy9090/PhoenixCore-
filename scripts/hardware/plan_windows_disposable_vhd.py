"""Plan creation and attachment of one ARCWYRE-owned disposable VHDX.

The planner is read-only. It never accepts a physical disk target or caller-
selected drive letter. Native execution must allocate the VHDX in the verified
workspace, create GPT with one FAT32 ESP and one NTFS Windows partition, then
re-discover the file-backed disk identity before any boot action.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

SCHEMA = "arcwyre.windows_disposable_vhd_plan.v1"


class DisposableVhdPlanError(RuntimeError):
    pass


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def plan_disposable_vhd(
    workspace: Path, size_bytes: int, *, esp_size_bytes: int = 260 * 1024 * 1024
) -> dict[str, Any]:
    workspace = workspace.absolute()
    if not workspace.is_dir():
        raise DisposableVhdPlanError("Verified workspace directory is required")
    if any(part in ("..", "") for part in workspace.parts):
        raise DisposableVhdPlanError("Workspace path is invalid")
    if type(size_bytes) is not int or size_bytes < 8 * 1024 * 1024 * 1024:
        raise DisposableVhdPlanError("Disposable VHDX must be at least 8 GiB")
    if (
        type(esp_size_bytes) is not int
        or not 100 * 1024 * 1024 <= esp_size_bytes <= 1024 * 1024 * 1024
    ):
        raise DisposableVhdPlanError("ESP size is outside the supported safety range")
    if esp_size_bytes >= size_bytes:
        raise DisposableVhdPlanError("ESP cannot consume the VHDX")
    vhd_path = workspace / "workspace.vhdx"
    binding = {
        "workspace_directory": str(workspace),
        "vhdx_path": str(vhd_path),
        "size_bytes": size_bytes,
        "partition_style": "GPT",
        "esp_size_bytes": esp_size_bytes,
        "esp_filesystem": "FAT32",
        "windows_filesystem": "NTFS",
        "caller_drive_letters_allowed": False,
        "physical_disk_target_allowed": False,
        "host_disk_passthrough_allowed": False,
    }
    return {
        "schema": SCHEMA,
        "binding": binding,
        "plan_sha256": _digest(binding),
        "execution_authorized": False,
        "steps": [
            "allocate-vhdx-inside-workspace",
            "attach-file-backed-vhdx",
            "initialize-gpt",
            "create-fat32-esp",
            "create-ntfs-windows-partition",
            "requery-file-backed-disk-identity",
            "emit-native-volume-facts",
        ],
        "physical_writes_authorized": False,
    }
