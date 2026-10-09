"""Plan an isolated VM boot test from a verified ARCWYRE VHD boot receipt."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

EXECUTION_SCHEMA = "arcwyre.windows_workspace_boot_execution.v1"
PLAN_SCHEMA = "arcwyre.windows_workspace_vm_boot_plan.v1"


class VmBootPlanError(RuntimeError):
    pass


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(payload)).hexdigest()


def verify_execution_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(receipt, dict) or receipt.get("schema") != EXECUTION_SCHEMA:
        raise VmBootPlanError("A supported boot execution receipt is required")
    expected = receipt.get("receipt_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise VmBootPlanError("Execution receipt SHA-256 is missing or invalid")
    body = dict(receipt)
    body.pop("receipt_sha256", None)
    if _digest(body) != expected:
        raise VmBootPlanError("Execution receipt contents do not match its SHA-256")
    if receipt.get("boot_files_configured") is not True:
        raise VmBootPlanError("Boot files were not verified as configured")
    if receipt.get("boot_proven") is not False:
        raise VmBootPlanError("Receipt must not pre-claim a successful boot")
    if receipt.get("physical_disk_write_performed") is not False:
        raise VmBootPlanError("Physical disk writes are outside the VM-test lane")
    if receipt.get("host_nvram_updates") is not False:
        raise VmBootPlanError("Host NVRAM updates are forbidden")
    return body


def plan_vm_boot(receipt: dict[str, Any], vhd_path: Path) -> dict[str, Any]:
    verified = verify_execution_receipt(receipt)
    vhd_path = vhd_path.absolute()
    if vhd_path.suffix.lower() != ".vhdx" or not vhd_path.is_file():
        raise VmBootPlanError("A local VHDX is required for isolated VM testing")
    with vhd_path.open("rb") as stream:
        observed = hashlib.sha256(stream.read()).hexdigest()
    if observed != receipt.get("vhdx_sha256"):
        raise VmBootPlanError("VHDX bytes no longer match the boot execution receipt")
    binding = {
        "boot_execution_receipt_sha256": receipt["receipt_sha256"],
        "vhdx_sha256": observed,
        "disk_unique_id": receipt.get("disk_unique_id"),
        "firmware": "UEFI",
        "secure_boot": "unresolved",
        "network_enabled": False,
        "host_disk_passthrough": False,
        "snapshot_required": True,
    }
    return {
        "schema": PLAN_SCHEMA,
        "binding": binding,
        "plan_sha256": _digest(binding),
        "execution_authorized": False,
        "boot_proven": False,
        "success_criteria": [
            "firmware-loads-vhdx",
            "windows-boot-manager-loads",
            "windows-kernel-handoff-observed",
        ],
        "failure_capture": [
            "vm-console-output",
            "firmware-error-state",
            "boot-manager-error-state",
        ],
        "next_required_action": "run-isolated-vm-under-explicit-test-harness",
    }
