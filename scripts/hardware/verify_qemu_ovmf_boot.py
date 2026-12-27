#!/usr/bin/env python3
"""Disposable copy-on-write QEMU/OVMF UEFI boot verifier (ARCWYRE Drive Wave 21).

Verifies whether a regular-file image boots under sandboxed QEMU x86_64 + OVMF
using strictly read-only firmware flash and copy-on-write `-snapshot` storage.
Host block devices are unconditionally rejected, and VM boot success never
implies physical hardware compatibility.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "bws.qemu-ovmf-boot-verification/v1"
BOOT_MARKER = "PHOENIX_KEY_UEFI_BOOT_OK"
OVMF_CANDIDATE_PATTERNS = (
    "/usr/local/Cellar/qemu/*/share/qemu/edk2-x86_64-code.fd",
    "/opt/homebrew/Cellar/qemu/*/share/qemu/edk2-x86_64-code.fd",
    "/usr/local/share/qemu/edk2-x86_64-code.fd",
    "/opt/homebrew/share/qemu/edk2-x86_64-code.fd",
    "/usr/share/OVMF/OVMF_CODE.fd",
    "/usr/share/OVMF/OVMF_CODE_4M.fd",
    "/usr/share/edk2/x64/OVMF_CODE.fd",
    "/usr/share/qemu/OVMF.fd",
)

UEFI_MARKER_C = r"""/* Standalone copy-on-write QEMU/OVMF UEFI boot verification probe. */
typedef unsigned long long UINTN;
typedef unsigned long long EFI_STATUS;
typedef void *EFI_HANDLE;
typedef unsigned short CHAR16;
#define EFIAPI __attribute__((ms_abi))

typedef EFI_STATUS (EFIAPI *EFI_TEXT_STRING)(void *, const CHAR16 *);
typedef void (EFIAPI *EFI_RESET_SYSTEM)(int, EFI_STATUS, UINTN, void *);

typedef struct {
  void *Reset;
  EFI_TEXT_STRING OutputString;
} EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL;

typedef struct {
  char hdr[24];
  void *GetTime;
  void *SetTime;
  void *GetWakeupTime;
  void *SetWakeupTime;
  void *SetVirtualAddressMap;
  void *ConvertPointer;
  void *GetVariable;
  void *GetNextVariableName;
  void *SetVariable;
  void *GetNextHighMonotonicCount;
  EFI_RESET_SYSTEM ResetSystem;
} EFI_RUNTIME_SERVICES;

typedef struct {
  char hdr[24];
  void *FirmwareVendor;
  UINTN FirmwareRevision;
  EFI_HANDLE ConsoleInHandle;
  void *ConIn;
  EFI_HANDLE ConsoleOutHandle;
  EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *ConOut;
  EFI_HANDLE StandardErrorHandle;
  void *StdErr;
  EFI_RUNTIME_SERVICES *RuntimeServices;
} EFI_SYSTEM_TABLE;

static void write_port_string(unsigned short port, const char *msg) {
  for (const char *c = msg; *c; ++c) {
    __asm__ volatile("outb %0, %1" : : "a"(*c), "Nd"(port));
  }
}

EFI_STATUS EFIAPI efi_main(EFI_HANDLE image, EFI_SYSTEM_TABLE *system) {
  (void)image;
  static const CHAR16 marker16[] = {
    'P','H','O','E','N','I','X','_','K','E','Y','_','U','E','F','I','_',
    'B','O','O','T','_','O','K','\r','\n',0
  };
  const char *marker8 = "PHOENIX_KEY_UEFI_BOOT_OK\n";
  write_port_string(0x00e9, marker8);
  write_port_string(0x03f8, marker8);
  if (system && system->ConOut && system->ConOut->OutputString) {
    system->ConOut->OutputString(system->ConOut, marker16);
  }
  if (system && system->RuntimeServices && system->RuntimeServices->ResetSystem) {
    system->RuntimeServices->ResetSystem(2, 0, 0, (void *)0);
  }
  __asm__ volatile("outw %0, %1" : : "a"((unsigned short)0x2000), "Nd"((unsigned short)0x0604));
  for (;;) {
    __asm__ volatile("hlt");
  }
  return 0;
}
"""


class BootVerificationError(ValueError):
    """Raised when image validation or execution setup violates safety bounds."""


def canonicalize_json_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize receipt dictionary deterministically excluding receipt_sha256."""
    unsigned = {k: v for k, v in payload.items() if k != "receipt_sha256"}
    return json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_receipt_sha256(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 checksum for a verification receipt."""
    return hashlib.sha256(canonicalize_json_bytes(payload)).hexdigest()


def verify_receipt_sha256(payload: dict[str, Any]) -> bool:
    """Return True if payload contains a valid matching canonical receipt_sha256."""
    expected = payload.get("receipt_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        return False
    return compute_receipt_sha256(payload) == expected


def sha256_file(path: Path) -> str:
    """Compute streaming SHA-256 of a regular non-symlink file."""
    validate_regular_image_path(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def validate_regular_image_path(image_path: Path) -> Path:
    """Refuse block devices, device nodes, symlinks, directories, and empty files."""
    raw = str(image_path)
    lower = raw.lower()
    if (
        lower.startswith("/dev/")
        or raw.startswith("\\\\.\\")
        or raw.startswith("\\\\?\\")
    ):
        raise BootVerificationError(
            f"Refusing device path; disposable regular image required: {raw}"
        )
    if image_path.is_symlink():
        raise BootVerificationError(f"Refusing symlink image path: {raw}")
    try:
        st = image_path.lstat()
    except OSError as exc:
        raise BootVerificationError(f"Cannot inspect image path {raw}: {exc}") from exc
    if stat.S_ISBLK(st.st_mode) or stat.S_ISCHR(st.st_mode):
        raise BootVerificationError(f"Refusing block/character device node: {raw}")
    if not stat.S_ISREG(st.st_mode):
        raise BootVerificationError(f"Image path is not a regular file: {raw}")
    if st.st_size <= 0:
        raise BootVerificationError(f"Image file is empty: {raw}")
    return image_path.resolve()


def find_qemu_binary(explicit: Path | None = None) -> Path | None:
    """Locate qemu-system-x86_64 binary without mutating system state."""
    if explicit is not None:
        return explicit if explicit.is_file() else None
    located = shutil.which("qemu-system-x86_64")
    return Path(located) if located else None


def find_ovmf_firmware(explicit: Path | None = None) -> Path | None:
    """Locate read-only x86_64 OVMF/EDK2 code firmware image."""
    if explicit is not None:
        return explicit if explicit.is_file() else None
    for pattern in OVMF_CANDIDATE_PATTERNS:
        matches = sorted(glob.glob(pattern))
        for match in matches:
            candidate = Path(match)
            if candidate.is_file():
                return candidate
    return None


def find_self_test_toolchain() -> tuple[dict[str, Path], list[str]]:
    """Discover tools needed to compile a synthetic FAT32 + BOOTX64.EFI image."""
    tools: dict[str, Path] = {}
    missing: list[str] = []
    for name in ("clang", "lld-link", "mkfs.fat", "mmd", "mcopy"):
        path = shutil.which(name)
        if not path and name == "lld-link":
            for fallback in (
                "/usr/local/bin/lld-link",
                "/opt/homebrew/opt/llvm/bin/lld-link",
            ):
                if Path(fallback).is_file():
                    path = fallback
                    break
        if path:
            tools[name] = Path(path)
        else:
            missing.append(name)
    return tools, missing


def build_qemu_command(
    qemu_bin: Path,
    firmware_path: Path,
    image_path: Path,
    serial_log: Path,
    debugcon_log: Path,
    memory_mb: int = 256,
) -> list[str]:
    """Construct strict copy-on-write, network-disabled QEMU OVMF command."""
    return [
        str(qemu_bin),
        "-machine",
        "q35",
        "-m",
        str(memory_mb),
        "-display",
        "none",
        "-monitor",
        "none",
        "-net",
        "none",
        "-no-reboot",
        "-serial",
        f"file:{serial_log}",
        "-debugcon",
        f"file:{debugcon_log}",
        "-global",
        "isa-debugcon.iobase=0xe9",
        "-drive",
        f"if=pflash,format=raw,readonly=on,file={firmware_path}",
        "-drive",
        f"if=ide,format=raw,file={image_path},snapshot=on",
        "-boot",
        "order=c",
    ]


def _read_combined_logs(serial_log: Path, debugcon_log: Path) -> str:
    chunks: list[str] = []
    for path in (debugcon_log, serial_log):
        if path.is_file():
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


def run_qemu_snapshot_boot(
    image_path: Path,
    qemu_bin: Path,
    firmware_path: Path,
    expected_marker: str = BOOT_MARKER,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """Boot image under QEMU -snapshot + read-only OVMF and verify image stays unmodified."""
    resolved = validate_regular_image_path(image_path)
    pre_sha = sha256_file(resolved)
    stderr_text = ""
    combined = ""
    exit_code: int | None = None
    timed_out = False
    marker_found = False
    with tempfile.TemporaryDirectory(prefix="phoenix-qemu-boot-") as tmp:
        tmp_dir = Path(tmp)
        serial_log = tmp_dir / "serial.log"
        debugcon_log = tmp_dir / "debugcon.log"
        cmd = build_qemu_command(
            qemu_bin=qemu_bin,
            firmware_path=firmware_path,
            image_path=resolved,
            serial_log=serial_log,
            debugcon_log=debugcon_log,
        )
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + timeout_seconds
        try:
            while time.monotonic() < deadline:
                combined = _read_combined_logs(serial_log, debugcon_log)
                if expected_marker and expected_marker in combined:
                    marker_found = True
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        proc.wait(timeout=3.0)
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.2)
            else:
                timed_out = True
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3.0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
            exit_code = proc.returncode
            if proc.stderr is not None:
                stderr_text = proc.stderr.read()
                proc.stderr.close()

        combined = _read_combined_logs(serial_log, debugcon_log)
        if expected_marker and expected_marker in combined:
            marker_found = True

    post_sha = sha256_file(resolved)
    image_unmodified = pre_sha == post_sha
    serial_bytes = combined.encode("utf-8", errors="replace")
    return {
        "image_path": str(resolved),
        "image_size_bytes": resolved.stat().st_size,
        "pre_boot_sha256": pre_sha,
        "post_boot_sha256": post_sha,
        "image_unmodified": image_unmodified,
        "snapshot_copy_on_write": True,
        "host_disk_writes": 0,
        "marker_expected": expected_marker,
        "marker_observed": marker_found,
        "boot_verified": bool(marker_found and image_unmodified),
        "timed_out": timed_out,
        "qemu_exit_code": exit_code,
        "qemu_stderr": stderr_text.strip()[:500],
        "serial_output_sha256": hashlib.sha256(serial_bytes).hexdigest(),
        "serial_excerpt": combined.strip()[:1000],
    }


def build_synthetic_uefi_fat32_image(
    output_image: Path, tools: dict[str, Path], valid_efi: bool = True
) -> None:
    """Create a disposable 36 MiB FAT32 raw disk image containing BOOTX64.EFI."""
    with tempfile.TemporaryDirectory(prefix="phoenix-efi-build-") as tmp:
        tmp_dir = Path(tmp)
        efi_path = tmp_dir / "BOOTX64.EFI"
        if valid_efi:
            c_src = tmp_dir / "boot.c"
            obj_path = tmp_dir / "boot.obj"
            c_src.write_text(UEFI_MARKER_C, encoding="utf-8")
            subprocess.run(
                [
                    str(tools["clang"]),
                    "-target",
                    "x86_64-windows-msvc",
                    "-ffreestanding",
                    "-fno-stack-protector",
                    "-fno-builtin",
                    "-fshort-wchar",
                    "-c",
                    str(c_src),
                    "-o",
                    str(obj_path),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            subprocess.run(
                [
                    str(tools["lld-link"]),
                    "/subsystem:efi_application",
                    "/entry:efi_main",
                    "/nodefaultlib",
                    "/machine:x64",
                    f"/out:{efi_path}",
                    str(obj_path),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        else:
            efi_path.write_bytes(b"PHOENIX_CORRUPT_NOT_A_PE_BINARY" * 16)

        with output_image.open("wb") as handle:
            handle.truncate(36 * 1024 * 1024)
        subprocess.run(
            [str(tools["mkfs.fat"]), "-F", "32", "-n", "PHOENIXEFI", str(output_image)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        subprocess.run(
            [str(tools["mmd"]), "-i", str(output_image), "::/EFI", "::/EFI/BOOT"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        subprocess.run(
            [
                str(tools["mcopy"]),
                "-i",
                str(output_image),
                str(efi_path),
                "::/EFI/BOOT/BOOTX64.EFI",
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )


def _qemu_version(qemu_bin: Path) -> str:
    res = subprocess.run(
        [str(qemu_bin), "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    first_line = (res.stdout or "").splitlines()
    return first_line[0].strip() if first_line else "unknown"


def _finalize_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    receipt["receipt_sha256"] = compute_receipt_sha256(receipt)
    return receipt


def run_self_test(
    qemu_bin: Path | None,
    firmware_path: Path | None,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """Run positive valid-EFI and negative corrupt-EFI QEMU/OVMF snapshot checks."""
    missing: list[str] = []
    if qemu_bin is None:
        missing.append("qemu-system-x86_64")
    if firmware_path is None:
        missing.append("ovmf-edk2-x86_64-code.fd")
    tools, missing_build_tools = find_self_test_toolchain()
    missing.extend(missing_build_tools)

    now = datetime.now(timezone.utc).isoformat()
    if missing:
        return _finalize_receipt(
            {
                "schema_version": SCHEMA_VERSION,
                "mode": "self_test",
                "status": "skipped_tool_unavailable",
                "evidence_class": "PARTIAL / BLOCKED (TOOL_UNAVAILABLE)",
                "boot_verified": False,
                "snapshot_copy_on_write": True,
                "host_disk_writes": 0,
                "physical_hardware_compatibility_proven": False,
                "missing_tools": missing,
                "generated_at": now,
            }
        )

    assert qemu_bin is not None and firmware_path is not None
    with tempfile.TemporaryDirectory(prefix="phoenix-ovmf-selftest-") as tmp:
        tmp_dir = Path(tmp)
        valid_img = tmp_dir / "valid_uefi_fat32.img"
        corrupt_img = tmp_dir / "corrupt_uefi_fat32.img"
        build_synthetic_uefi_fat32_image(valid_img, tools, valid_efi=True)
        build_synthetic_uefi_fat32_image(corrupt_img, tools, valid_efi=False)

        positive = run_qemu_snapshot_boot(
            valid_img, qemu_bin, firmware_path, BOOT_MARKER, timeout_seconds
        )
        negative = run_qemu_snapshot_boot(
            corrupt_img,
            qemu_bin,
            firmware_path,
            BOOT_MARKER,
            min(timeout_seconds, 6.0),
        )

    negative_rejected = (not negative["marker_observed"]) and negative[
        "image_unmodified"
    ]
    overall_ok = bool(positive["boot_verified"] and negative_rejected)
    return _finalize_receipt(
        {
            "schema_version": SCHEMA_VERSION,
            "mode": "self_test",
            "status": "passed" if overall_ok else "failed",
            "evidence_class": (
                "REAL — AUTOMATED TESTED (VM_SNAPSHOT_ONLY)"
                if overall_ok
                else "FAILED (VM_SNAPSHOT_ONLY)"
            ),
            "boot_verified": overall_ok,
            "negative_corrupt_image_rejected": negative_rejected,
            "snapshot_copy_on_write": True,
            "host_disk_writes": 0,
            "physical_hardware_compatibility_proven": False,
            "qemu_version": _qemu_version(qemu_bin),
            "firmware_path": str(firmware_path),
            "firmware_sha256": sha256_file(firmware_path),
            "positive_case": positive,
            "negative_case": negative,
            "generated_at": now,
        }
    )


def verify_single_image(
    image_path: Path,
    qemu_bin: Path | None,
    firmware_path: Path | None,
    expected_marker: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    """Verify a caller-supplied image file under QEMU/OVMF with snapshot=on."""
    resolved = validate_regular_image_path(image_path)
    missing: list[str] = []
    if qemu_bin is None:
        missing.append("qemu-system-x86_64")
    if firmware_path is None:
        missing.append("ovmf-edk2-x86_64-code.fd")

    now = datetime.now(timezone.utc).isoformat()
    if missing:
        return _finalize_receipt(
            {
                "schema_version": SCHEMA_VERSION,
                "mode": "image_verification",
                "status": "skipped_tool_unavailable",
                "evidence_class": "PARTIAL / BLOCKED (TOOL_UNAVAILABLE)",
                "image_path": str(resolved),
                "pre_boot_sha256": sha256_file(resolved),
                "boot_verified": False,
                "snapshot_copy_on_write": True,
                "host_disk_writes": 0,
                "physical_hardware_compatibility_proven": False,
                "missing_tools": missing,
                "generated_at": now,
            }
        )

    assert qemu_bin is not None and firmware_path is not None
    run = run_qemu_snapshot_boot(
        resolved, qemu_bin, firmware_path, expected_marker, timeout_seconds
    )
    return _finalize_receipt(
        {
            "schema_version": SCHEMA_VERSION,
            "mode": "image_verification",
            "status": "passed" if run["boot_verified"] else "failed",
            "evidence_class": (
                "REAL — AUTOMATED TESTED (VM_SNAPSHOT_ONLY)"
                if run["boot_verified"]
                else "FAILED (VM_SNAPSHOT_ONLY)"
            ),
            "boot_verified": run["boot_verified"],
            "snapshot_copy_on_write": True,
            "host_disk_writes": 0,
            "physical_hardware_compatibility_proven": False,
            "qemu_version": _qemu_version(qemu_bin),
            "firmware_path": str(firmware_path),
            "firmware_sha256": sha256_file(firmware_path),
            "verification": run,
            "generated_at": now,
        }
    )


def write_receipt_atomic(output_path: Path, receipt: dict[str, Any]) -> None:
    """Write JSON receipt atomically using a temporary sibling file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f".{output_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(output_path)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Disposable QEMU/OVMF copy-on-write UEFI boot verifier."
    )
    parser.add_argument("--image", type=Path, help="Regular image file to boot")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Build disposable synthetic UEFI FAT32 images and run positive/negative boot checks",
    )
    parser.add_argument("--qemu", type=Path, help="Explicit path to qemu-system-x86_64")
    parser.add_argument("--firmware", type=Path, help="Explicit path to OVMF CODE fd")
    parser.add_argument("--marker", default=BOOT_MARKER, help="Expected serial marker")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--output", type=Path, help="Write JSON receipt atomically")
    parser.add_argument(
        "--allow-skip",
        action="store_true",
        help="Exit 0 with skipped_tool_unavailable receipt when QEMU/OVMF is absent",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.self_test and args.image is None:
        print(json.dumps({"error": "Specify either --self-test or --image"}))
        return 2

    qemu_bin = find_qemu_binary(args.qemu)
    firmware_path = find_ovmf_firmware(args.firmware)
    try:
        if args.self_test:
            receipt = run_self_test(qemu_bin, firmware_path, args.timeout)
        else:
            receipt = verify_single_image(
                args.image, qemu_bin, firmware_path, args.marker, args.timeout
            )
    except BootVerificationError as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}))
        return 2

    if args.output is not None:
        write_receipt_atomic(args.output, receipt)
    print(json.dumps(receipt, indent=2))

    if receipt["status"] == "skipped_tool_unavailable":
        return 0 if args.allow_skip else 2
    return 0 if receipt.get("boot_verified") else 1


if __name__ == "__main__":
    sys.exit(main())
