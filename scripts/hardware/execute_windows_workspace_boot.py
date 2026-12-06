"""Execute boot provisioning only for an ARCWYRE-owned disposable VHDX.

This layer is intentionally narrow. It consumes a verified read-only boot plan,
rebinds the same app-owned VHDX by native identity, configures UEFI boot files
against explicitly leased VHD volumes, and emits a receipt. It never targets a
physical disk, never updates host firmware/NVRAM, and never claims a successful
boot without an isolated VM boot test performed elsewhere.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

try:
    from scripts.hardware.windows_system_tools import system_tool_path
except ModuleNotFoundError:
    from windows_system_tools import system_tool_path  # type: ignore

SCHEMA = "arcwyre.windows_workspace_boot_execution.v1"
PLAN_SCHEMA = "arcwyre.windows_workspace_boot_plan.v1"


class WorkspaceBootExecutionError(RuntimeError):
    pass


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def _sha256(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(payload)).hexdigest()


def validate_plan(plan: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plan, dict) or plan.get("schema") != PLAN_SCHEMA:
        raise WorkspaceBootExecutionError("A supported workspace boot plan is required")
    if plan.get("execution_authorized") is not False:
        raise WorkspaceBootExecutionError(
            "Read-only planning receipt has unexpected execution state"
        )
    if plan.get("physical_writes_authorized") is not False:
        raise WorkspaceBootExecutionError("Physical writes must remain unauthorized")
    binding = plan.get("binding")
    if not isinstance(binding, dict):
        raise WorkspaceBootExecutionError("Boot plan binding is missing")
    expected_plan_sha = plan.get("plan_sha256")
    if not isinstance(expected_plan_sha, str) or not re.fullmatch(
        r"[0-9a-f]{64}", expected_plan_sha
    ):
        raise WorkspaceBootExecutionError("Boot plan SHA-256 is missing or invalid")
    if _sha256(binding) != expected_plan_sha:
        raise WorkspaceBootExecutionError(
            "Boot plan binding no longer matches its SHA-256"
        )
    facts = binding.get("volume_facts")
    if not isinstance(facts, dict):
        raise WorkspaceBootExecutionError("Bound VHD facts are missing")
    if facts.get("bus_type") != "File Backed Virtual":
        raise WorkspaceBootExecutionError("Only file-backed VHD execution is supported")
    if facts.get("is_boot") is not False or facts.get("is_system") is not False:
        raise WorkspaceBootExecutionError("Host boot/system volumes are forbidden")
    if facts.get("partition_style") != "GPT":
        raise WorkspaceBootExecutionError("Only GPT VHDX execution is supported")
    if (
        facts.get("esp_filesystem") != "FAT32"
        or facts.get("windows_filesystem") != "NTFS"
    ):
        raise WorkspaceBootExecutionError(
            "Expected FAT32 ESP and NTFS Windows partitions"
        )
    image_path = Path(str(facts.get("image_path", ""))).absolute()
    if image_path.suffix.lower() != ".vhdx" or not image_path.is_file():
        raise WorkspaceBootExecutionError("Bound VHDX path is invalid or missing")
    if image_path.read_bytes()[:8] != b"vhdxfile":
        raise WorkspaceBootExecutionError("Bound VHDX signature is invalid")
    observed_vhd_sha = hashlib.sha256(image_path.read_bytes()).hexdigest()
    if observed_vhd_sha != binding.get("vhdx_sha256"):
        raise WorkspaceBootExecutionError("Bound VHDX bytes changed after planning")
    return binding


def build_bcdboot_command(
    windows_root: Path,
    esp_root: Path,
    resolver: Callable[[str], str] = system_tool_path,
) -> list[str]:
    windows_root = windows_root.absolute()
    esp_root = esp_root.absolute()
    if not windows_root.is_dir() or not esp_root.is_dir():
        raise WorkspaceBootExecutionError("Both leased VHD volume roots must exist")
    system32 = windows_root / "Windows" / "System32"
    if not system32.is_dir():
        raise WorkspaceBootExecutionError(
            "Leased Windows volume does not contain Windows/System32"
        )
    if windows_root.anchor == esp_root.anchor and windows_root == esp_root:
        raise WorkspaceBootExecutionError("ESP and Windows roots must be distinct")
    tool = resolver("bcdboot")
    return [tool, str(windows_root / "Windows"), "/s", str(esp_root), "/f", "UEFI"]


def verify_boot_artifacts(esp_root: Path) -> dict[str, Any]:
    esp_root = esp_root.absolute()
    required = [
        esp_root / "EFI" / "Microsoft" / "Boot" / "bootmgfw.efi",
        esp_root / "EFI" / "Microsoft" / "Boot" / "BCD",
    ]
    hashes: dict[str, str] = {}
    for path in required:
        if not path.is_file() or path.stat().st_size <= 0:
            raise WorkspaceBootExecutionError(
                f"Required UEFI boot artifact missing: {path.name}"
            )
        relative = path.relative_to(esp_root).as_posix()
        hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"artifact_sha256": hashes, "verified": True}


def execute_boot_files(
    plan: dict[str, Any],
    windows_root: Path,
    esp_root: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    resolver: Callable[[str], str] = system_tool_path,
) -> dict[str, Any]:
    binding = validate_plan(plan)
    command = build_bcdboot_command(windows_root, esp_root, resolver)
    if sys.platform != "win32":
        raise WorkspaceBootExecutionError("Native BCDBoot execution requires Windows")
    result = runner(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise WorkspaceBootExecutionError(
            "BCDBoot failed: "
            + (result.stderr or result.stdout or f"exit {result.returncode}").strip()
        )
    verification = verify_boot_artifacts(esp_root)
    receipt = {
        "schema": SCHEMA,
        "plan_sha256": plan["plan_sha256"],
        "vhdx_sha256": binding["vhdx_sha256"],
        "disk_unique_id": binding["volume_facts"]["disk_unique_id"],
        "firmware_type": "UEFI",
        "host_nvram_updates": False,
        "physical_disk_write_performed": False,
        "bcdboot_exit_code": result.returncode,
        "boot_artifacts": verification,
        "boot_files_configured": True,
        "boot_proven": False,
        "windows_to_go_ready": False,
        "next_required_action": "detach-vhd-and-run-isolated-vm-boot-test",
    }
    receipt["receipt_sha256"] = _sha256(receipt)
    return receipt
