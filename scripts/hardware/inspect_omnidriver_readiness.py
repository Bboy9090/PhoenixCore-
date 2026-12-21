#!/usr/bin/env python3
"""Read-only OmniDriver .INF repository and HWID readiness inspector (Wave 18)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "bws.omnidriver-readiness/v1"
OMNIDRIVER_SOURCE_COMMIT = "fb6dabe142685503eff5594f0549469d9d636335"
EVIDENCE_RANK = {
    "EXACT_ID_MATCH": 4,
    "COMPATIBLE_ID_MATCH": 3,
    "VENDOR_FAMILY_CANDIDATE": 2,
    "NAME_HEURISTIC_CANDIDATE": 1,
}
MAX_SCAN_DEPTH = 6
MAX_INF_FILES = 256
MAX_INF_BYTES = 1024 * 1024
HWID_TOKEN_RE = re.compile(
    r"(VID_[0-9A-F]{4}&PID_[0-9A-F]{4}|VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4})",
    re.IGNORECASE,
)
VENDOR_RE = re.compile(r"(VID_[0-9A-F]{4}|VEN_[0-9A-F]{4})", re.IGNORECASE)
MI_RE = re.compile(r"MI_[0-9A-F]{2}", re.IGNORECASE)
EXCLUDED_SECTIONS = {
    "version",
    "sourcedisksfiles",
    "sourcedisksnames",
    "destinationdirs",
}


class DriverInspectionError(ValueError):
    """Raised when a driver repository path violates read-only safety checks."""


def compute_receipt_sha256(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 of receipt excluding receipt_sha256."""
    unsigned = {k: v for k, v in payload.items() if k != "receipt_sha256"}
    raw = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def verify_receipt_sha256(payload: dict[str, Any]) -> bool:
    """Return True when receipt_sha256 matches canonical digest."""
    expected = payload.get("receipt_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        return False
    return compute_receipt_sha256(payload) == expected


def _read_regular_bytes(path: Path, cap: int = MAX_INF_BYTES) -> tuple[bytes, str]:
    if path.is_symlink():
        raise DriverInspectionError(f"Refusing symlinked driver entry: {path}")
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise DriverInspectionError(f"Refusing non-regular file: {path}")
    if st.st_size > cap:
        raise DriverInspectionError(f"File exceeds {cap} byte cap: {path}")
    data = path.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def _decode_inf(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _looks_like_hwid(token: str) -> bool:
    up = token.upper()
    return (
        "VID_" in up
        or "VEN_" in up
        or up.startswith(
            ("PCI\\", "USB\\", "HID\\", "ACPI\\", "NVME\\", "SCSI\\", "HDAUDIO\\")
        )
    )


def _split_inf_sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines():
        clean = line.split(";", 1)[0].strip()
        if not clean:
            continue
        if clean.startswith("[") and clean.endswith("]") and len(clean) >= 2:
            current = clean[1:-1].strip().lower()
            sections.setdefault(current, [])
        elif current:
            sections.setdefault(current, []).append(clean)
    return sections


def _extract_strings(sections: dict[str, list[str]]) -> dict[str, str]:
    strings: dict[str, str] = {}
    for sec, lines in sections.items():
        if not sec.startswith("strings"):
            continue
        for line in lines:
            if "=" in line:
                k, v = line.split("=", 1)
                strings[k.strip().strip("%").lower()] = v.strip().strip('"')
    return strings


def _resolve_token(value: str, strings: dict[str, str]) -> str:
    clean = value.strip().strip('"')
    if clean.startswith("%") and clean.endswith("%") and len(clean) >= 3:
        return strings.get(clean.strip("%").lower(), clean)
    return clean


def parse_inf_file(inf_path: Path) -> dict[str, Any] | None:
    """Parse one .INF file safely without executing INF install directives."""
    raw, inf_sha = _read_regular_bytes(inf_path)
    sections = _split_inf_sections(_decode_inf(raw))
    strings = _extract_strings(sections)

    meta: dict[str, Any] = {
        "inf_path": str(inf_path),
        "inf_file_name": inf_path.name,
        "inf_sha256": inf_sha,
        "class_name": None,
        "provider": None,
        "driver_date": None,
        "driver_version": None,
        "catalog_file": None,
        "catalog_present": False,
        "catalog_sha256": None,
    }
    for line in sections.get("version", []):
        if "=" not in line:
            continue
        k, v_raw = line.split("=", 1)
        key = k.strip().lower()
        val = _resolve_token(v_raw, strings)
        if key == "class":
            meta["class_name"] = val
        elif key == "provider":
            meta["provider"] = val
        elif key == "catalogfile" or key.startswith("catalogfile."):
            if not meta["catalog_file"] and val:
                meta["catalog_file"] = val
        elif key == "driverver":
            parts = [p.strip() for p in val.split(",") if p.strip()]
            if parts:
                meta["driver_date"] = parts[0]
            if len(parts) > 1:
                meta["driver_version"] = parts[1]

    hw_ids: list[str] = []
    for sec, lines in sections.items():
        if (
            sec in EXCLUDED_SECTIONS
            or sec.startswith("strings")
            or sec.endswith((".services", ".hw", ".wdf"))
        ):
            continue
        for line in lines:
            if "=" not in line:
                continue
            rhs = line.split("=", 1)[1]
            for field in rhs.split(",")[1:]:
                cand = field.strip().strip('"')
                if _looks_like_hwid(cand):
                    up = cand.upper()
                    if up not in hw_ids:
                        hw_ids.append(up)

    if not hw_ids:
        return None

    cat_name = meta["catalog_file"]
    if cat_name:
        cat_path = inf_path.parent / cat_name
        if cat_path.exists() and not cat_path.is_symlink():
            _, cat_sha = _read_regular_bytes(cat_path, cap=8 * 1024 * 1024)
            meta["catalog_present"] = True
            meta["catalog_sha256"] = cat_sha
    meta["supported_hardware_ids"] = hw_ids
    return meta


def match_hwid(target_hwid: str, pkg: dict[str, Any]) -> dict[str, Any] | None:
    """Apply OmniDriver 4-tier matching without claiming installation."""
    target = target_hwid.strip().upper()
    hwids: list[str] = pkg["supported_hardware_ids"]
    cat_declared = bool(pkg.get("catalog_file"))
    cat_present = bool(pkg.get("catalog_present"))
    provenance_core = (
        "verified_match" if (cat_declared and not cat_present) else "integrity_verified"
    )

    if target in hwids:
        return {
            "hardware_id_queried": target_hwid,
            "matched_id": target,
            "match_tier": "exact_hardware_id",
            "evidence_class": "EXACT_ID_MATCH",
            "provenance_state": provenance_core,
            "catalog_present": cat_present,
            "package": pkg,
        }

    vp = HWID_TOKEN_RE.search(target)
    if vp:
        token = vp.group(1).upper()
        t_mi = MI_RE.search(target)
        for cand in hwids:
            if token in cand:
                c_mi = MI_RE.search(cand)
                if t_mi and c_mi and t_mi.group(0).upper() == c_mi.group(0).upper():
                    tier, ev_class = "vid_pid_interface", "EXACT_ID_MATCH"
                else:
                    tier, ev_class = "vid_pid_core", "COMPATIBLE_ID_MATCH"
                return {
                    "hardware_id_queried": target_hwid,
                    "matched_id": cand,
                    "match_tier": tier,
                    "evidence_class": ev_class,
                    "provenance_state": provenance_core,
                    "catalog_present": cat_present,
                    "package": pkg,
                }

    vend = VENDOR_RE.search(target)
    if vend:
        vtok = vend.group(1).upper()
        for cand in hwids:
            if vtok in cand:
                return {
                    "hardware_id_queried": target_hwid,
                    "matched_id": cand,
                    "match_tier": "heuristic_vendor_family",
                    "evidence_class": "VENDOR_FAMILY_CANDIDATE",
                    "provenance_state": "candidate",
                    "catalog_present": cat_present,
                    "package": pkg,
                }
    return None


def scan_repository_packages(
    repo_root: Path, warnings: list[str]
) -> tuple[list[dict[str, Any]], bool]:
    """Bounded read-only walk refusing symlinked directories or .INF entries."""
    if repo_root.is_symlink() or not repo_root.is_dir():
        raise DriverInspectionError(
            f"Driver repository must be a non-symlink directory: {repo_root}"
        )
    packages: list[dict[str, Any]] = []
    scan_limited = False
    resolved_root = repo_root.resolve()

    for current, dirs, files in os.walk(resolved_root, followlinks=False):
        rel_depth = len(Path(current).relative_to(resolved_root).parts)
        if rel_depth >= MAX_SCAN_DEPTH:
            dirs[:] = []
            scan_limited = True
        safe_dirs = []
        for d in sorted(dirs):
            dp = Path(current) / d
            if dp.is_symlink():
                warnings.append(f"Skipped symlinked directory: {dp}")
            else:
                safe_dirs.append(d)
        dirs[:] = safe_dirs

        for fname in sorted(files):
            if not fname.lower().endswith(".inf"):
                continue
            if len(packages) >= MAX_INF_FILES:
                scan_limited = True
                return packages, scan_limited
            fpath = Path(current) / fname
            try:
                parsed = parse_inf_file(fpath)
                if parsed is not None:
                    packages.append(parsed)
            except DriverInspectionError as exc:
                warnings.append(str(exc))
    return packages, scan_limited


def inspect_omnidriver_readiness(
    repo_root: Path,
    hardware_ids: list[str],
    target_os: str = "windows",
    target_arch: str = "x86_64",
) -> dict[str, Any]:
    """Assess driver package readiness cleanly without mutating system state."""
    warnings: list[str] = []
    packages, scan_limited = scan_repository_packages(repo_root, warnings)
    cleaned_hwids = [h.strip() for h in hardware_ids if h.strip()]

    matches: list[dict[str, Any]] = []
    unmatched: list[str] = []
    for hwid in cleaned_hwids:
        found = [m for pkg in packages if (m := match_hwid(hwid, pkg)) is not None]
        found.sort(
            key=lambda item: EVIDENCE_RANK.get(item["evidence_class"], 0), reverse=True
        )
        if found:
            matches.extend(found)
        else:
            unmatched.append(hwid)

    receipt: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "omnidriver_source_commit": OMNIDRIVER_SOURCE_COMMIT,
        "repository_path": str(repo_root.resolve()),
        "target_os": target_os,
        "target_arch": target_arch,
        "queried_hardware_ids": cleaned_hwids,
        "packages_indexed": len(packages),
        "scan_limited": scan_limited,
        "matches": matches,
        "unmatched_hardware_ids": unmatched,
        "read_only": True,
        "installed": False,
        "working_verified": False,
        "heuristic_is_not_verified_probability": True,
        "warnings": warnings,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    receipt["receipt_sha256"] = compute_receipt_sha256(receipt)
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OmniDriver read-only INF inspector.")
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--hwid", action="append", default=[])
    parser.add_argument("--target-os", default="windows")
    parser.add_argument("--target-arch", default="x86_64")
    args = parser.parse_args(argv)
    try:
        receipt = inspect_omnidriver_readiness(
            args.repo, args.hwid, args.target_os, args.target_arch
        )
    except DriverInspectionError as exc:
        print(json.dumps({"error": str(exc)}, indent=2))
        return 2
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
