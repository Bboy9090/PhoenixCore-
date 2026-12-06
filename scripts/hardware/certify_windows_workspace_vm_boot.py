"""Certify an isolated ARCWYRE workspace VM boot from explicit observed evidence."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

PLAN_SCHEMA = "arcwyre.windows_workspace_vm_boot_plan.v1"
RESULT_SCHEMA = "arcwyre.windows_workspace_vm_boot_result.v1"
CERT_SCHEMA = "arcwyre.windows_workspace_boot_certificate.v1"


class VmBootCertificationError(RuntimeError):
    pass


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(payload)).hexdigest()


def verify_plan(plan: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plan, dict) or plan.get("schema") != PLAN_SCHEMA:
        raise VmBootCertificationError("A supported VM boot plan is required")
    binding = plan.get("binding")
    if not isinstance(binding, dict):
        raise VmBootCertificationError("VM boot plan binding is missing")
    expected = plan.get("plan_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise VmBootCertificationError("VM boot plan SHA-256 is missing or invalid")
    if _digest(binding) != expected:
        raise VmBootCertificationError(
            "VM boot plan binding no longer matches its SHA-256"
        )
    if plan.get("execution_authorized") is not False:
        raise VmBootCertificationError("Planner must not pre-authorize execution")
    if plan.get("boot_proven") is not False:
        raise VmBootCertificationError("Planner must not pre-claim boot success")
    if binding.get("network_enabled") is not False:
        raise VmBootCertificationError("Isolated VM plan must keep networking disabled")
    if binding.get("host_disk_passthrough") is not False:
        raise VmBootCertificationError("Host disk passthrough is forbidden")
    if binding.get("snapshot_required") is not True:
        raise VmBootCertificationError("VM boot test requires a snapshot boundary")
    return binding


def certify_vm_boot(
    plan: dict[str, Any], observation: dict[str, Any]
) -> dict[str, Any]:
    binding = verify_plan(plan)
    if not isinstance(observation, dict):
        raise VmBootCertificationError("Observed VM boot evidence is required")
    required_bools = {
        "firmware_loaded_vhdx": True,
        "windows_boot_manager_loaded": True,
        "windows_kernel_handoff_observed": True,
        "network_enabled": False,
        "host_disk_passthrough": False,
        "snapshot_present": True,
    }
    for field, expected in required_bools.items():
        if observation.get(field) is not expected:
            raise VmBootCertificationError(f"Observed VM boot evidence failed: {field}")
    evidence_id = observation.get("evidence_id")
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise VmBootCertificationError(
            "Observed VM boot evidence requires a stable evidence ID"
        )
    harness = observation.get("harness")
    if not isinstance(harness, str) or not harness.strip():
        raise VmBootCertificationError("VM boot harness identity is required")
    result = {
        "schema": RESULT_SCHEMA,
        "plan_sha256": plan["plan_sha256"],
        "vhdx_sha256": binding["vhdx_sha256"],
        "boot_execution_receipt_sha256": binding["boot_execution_receipt_sha256"],
        "evidence_id": evidence_id,
        "harness": harness,
        "firmware_loaded_vhdx": True,
        "windows_boot_manager_loaded": True,
        "windows_kernel_handoff_observed": True,
        "network_enabled": False,
        "host_disk_passthrough": False,
        "snapshot_present": True,
        "boot_proven": True,
    }
    result["result_sha256"] = _digest(result)
    certificate = {
        "schema": CERT_SCHEMA,
        "vm_boot_result_sha256": result["result_sha256"],
        "plan_sha256": plan["plan_sha256"],
        "vhdx_sha256": binding["vhdx_sha256"],
        "boot_execution_receipt_sha256": binding["boot_execution_receipt_sha256"],
        "boot_proven": True,
        "physical_disk_write_performed": False,
        "host_nvram_updates": False,
        "scope": "isolated-vhdx-vm-only",
        "portable_hardware_boot_proven": False,
        "windows_to_go_ready": False,
        "next_required_action": "physical-hardware-boot-certification-if-supported-and-approved",
    }
    certificate["certificate_sha256"] = _digest(certificate)
    return {"result": result, "certificate": certificate}
