#!/usr/bin/env python3
"""Read-only diagnostics for the computer ARCWYRE Drive runs on.

Collects a host profile, the drives and their health, and battery wear where
the operating system reports them. Every value comes from a real tool or
kernel interface on this machine; anything unavailable is reported as such,
never filled in. Nothing is changed.

Sources:
  Linux    /etc/os-release, /proc, /sys (DMI, power_supply), lsblk, smartctl
  macOS    sw_vers, sysctl, diskutil, system_profiler, smartctl if installed
  Windows  PowerShell CIM (Win32_*), Get-PhysicalDisk, storage reliability
Serial numbers are replaced by a short SHA-256 tag unless --include-serials.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import plistlib
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA = "bws.host-diagnostics/v1"
Runner = Callable[[list[str]], tuple[int, str]]


def default_runner(cmd: list[str]) -> tuple[int, str]:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 127, str(error)
    return result.returncode, result.stdout


def tag(serial: str | None, include: bool) -> str | None:
    if not serial:
        return None
    serial = serial.strip()
    return (
        serial
        if include
        else "sha256:" + hashlib.sha256(serial.encode()).hexdigest()[:12]
    )


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


# ─── Health verdicts from raw SMART values ───────────────────────────────────


def smart_summary(data: dict[str, Any]) -> dict[str, Any]:
    """Summarise smartctl --json output without inventing values."""
    messages = [
        m.get("string")
        for m in data.get("smartctl", {}).get("messages", [])
        if m.get("string")
    ]
    status = data.get("smart_status", {})
    out: dict[str, Any] = {
        "source": "smartctl",
        "smart_passed": status.get("passed") if "passed" in status else None,
        "temperature_c": data.get("temperature", {}).get("current"),
        "power_on_hours": data.get("power_on_time", {}).get("hours"),
        "messages": messages,
    }
    nvme = data.get("nvme_smart_health_information_log")
    if nvme:
        out.update(
            {
                "nvme_critical_warning": nvme.get("critical_warning"),
                "nvme_percentage_used": nvme.get("percentage_used"),
                "nvme_media_errors": nvme.get("media_errors"),
                "nvme_available_spare": nvme.get("available_spare"),
            }
        )
    table = {
        a.get("id"): a for a in data.get("ata_smart_attributes", {}).get("table", [])
    }
    for attr_id, key in (
        (5, "reallocated_sectors"),
        (197, "pending_sectors"),
        (198, "uncorrectable_sectors"),
    ):
        if attr_id in table:
            out[key] = table[attr_id].get("raw", {}).get("value")
    return out


def verdict(health: dict[str, Any] | None) -> tuple[str, list[str]]:
    if not health:
        return "unknown", ["no health data is available for this drive"]
    reasons: list[str] = []
    level = "healthy"

    def raise_to(new: str, why: str) -> None:
        nonlocal level
        order = {"healthy": 0, "attention": 1, "failing": 2}
        if order[new] > order[level]:
            level = new
        reasons.append(why)

    known = False
    if health.get("smart_passed") is False:
        raise_to("failing", "the drive's own SMART self-assessment reports failure")
    if health.get("smart_passed") is True:
        known = True
    if health.get("os_health") in ("Unhealthy", "Failing"):
        raise_to("failing", f"the operating system reports {health['os_health']}")
    elif health.get("os_health") in ("Warning",):
        raise_to("attention", "the operating system reports a warning")
    elif health.get("os_health") in ("Healthy", "Verified"):
        known = True
    if health.get("nvme_critical_warning"):
        raise_to(
            "failing", f"NVMe critical warning flags {health['nvme_critical_warning']}"
        )
    if (health.get("nvme_percentage_used") or 0) >= 90:
        raise_to(
            "attention", f"NVMe wear {health['nvme_percentage_used']}% of rated life"
        )
    for key, label in (
        ("reallocated_sectors", "reallocated"),
        ("pending_sectors", "pending"),
        ("uncorrectable_sectors", "uncorrectable"),
    ):
        if (health.get(key) or 0) > 0:
            raise_to("attention", f"{health[key]} {label} sectors")
    if (health.get("nvme_media_errors") or 0) > 0:
        raise_to("attention", f"{health['nvme_media_errors']} NVMe media errors")
    if level == "healthy" and not known:
        return "unknown", ["the drive did not report a health status"]
    return level, reasons or ["no problems reported by the drive"]


# ─── Linux ───────────────────────────────────────────────────────────────────


def linux_host(root: Path) -> dict[str, Any]:
    os_release = {}
    for line in (read_text(root / "etc/os-release") or "").splitlines():
        key, _, value = line.partition("=")
        os_release[key] = value.strip('"')
    cpu = None
    for line in (read_text(root / "proc/cpuinfo") or "").splitlines():
        if line.lower().startswith("model name"):
            cpu = line.split(":", 1)[1].strip()
            break
    mem_kib = None
    for line in (read_text(root / "proc/meminfo") or "").splitlines():
        if line.startswith("MemTotal:"):
            mem_kib = int(line.split()[1])
    dmi = root / "sys/class/dmi/id"
    uptime = read_text(root / "proc/uptime")
    return {
        "os": os_release.get("PRETTY_NAME"),
        "kernel": platform.release() if root == Path("/") else None,
        "cpu": cpu,
        "logical_cpus": os.cpu_count() if root == Path("/") else None,
        "memory_bytes": mem_kib * 1024 if mem_kib else None,
        "manufacturer": read_text(dmi / "sys_vendor"),
        "model": read_text(dmi / "product_name"),
        "firmware_version": read_text(dmi / "bios_version"),
        "uptime_seconds": int(float(uptime.split()[0])) if uptime else None,
    }


class DriveScanError(Exception):
    """The drive list could not be read, so drive health was not checked."""


def linux_disks(run: Runner) -> list[dict[str, Any]]:
    code, out = run(
        ["lsblk", "-J", "-b", "-d", "-o", "NAME,SIZE,TYPE,MODEL,SERIAL,TRAN,ROTA,RM"]
    )
    if code != 0:
        raise DriveScanError(f"lsblk failed (exit {code})")
    try:
        devices = json.loads(out).get("blockdevices", [])
    except (ValueError, AttributeError) as error:
        raise DriveScanError(f"lsblk returned unreadable output: {error}") from error
    disks = []
    for dev in devices:
        if dev.get("type") != "disk" or str(dev.get("name", "")).startswith(
            ("loop", "ram", "zram")
        ):
            continue
        disks.append(
            {
                "device": f"/dev/{dev['name']}",
                "model": (dev.get("model") or "").strip() or None,
                "serial": dev.get("serial"),
                "size_bytes": int(dev["size"]) if dev.get("size") is not None else None,
                "transport": dev.get("tran"),
                "rotational": (
                    bool(int(dev["rota"])) if dev.get("rota") is not None else None
                ),
                "removable": (
                    bool(int(dev["rm"])) if dev.get("rm") is not None else None
                ),
            }
        )
    return disks


def linux_batteries(root: Path) -> list[dict[str, Any]]:
    out = []
    base = root / "sys/class/power_supply"
    if not base.is_dir():
        return out
    for supply in sorted(base.iterdir()):
        if read_text(supply / "type") != "Battery":
            continue

        def num(name: str) -> int | None:
            value = read_text(supply / name)
            return int(value) if value and value.lstrip("-").isdigit() else None

        full = num("energy_full") or num("charge_full")
        design = num("energy_full_design") or num("charge_full_design")
        out.append(
            {
                "name": supply.name,
                "charge_percent": num("capacity"),
                "cycle_count": num("cycle_count"),
                "health_percent": (
                    round(full * 100 / design) if full and design else None
                ),
                "status": read_text(supply / "status"),
            }
        )
    return out


# ─── macOS ───────────────────────────────────────────────────────────────────


def macos_host(run: Runner) -> dict[str, Any]:
    def sysctl(key: str) -> str | None:
        code, out = run(["sysctl", "-n", key])
        return out.strip() if code == 0 and out.strip() else None

    code, vers = run(["sw_vers", "-productVersion"])
    mem = sysctl("hw.memsize")
    return {
        "os": f"macOS {vers.strip()}" if code == 0 else None,
        "kernel": platform.release(),
        "cpu": sysctl("machdep.cpu.brand_string"),
        "logical_cpus": os.cpu_count(),
        "memory_bytes": int(mem) if mem and mem.isdigit() else None,
        "manufacturer": "Apple",
        "model": sysctl("hw.model"),
        "firmware_version": None,
        "uptime_seconds": None,
    }


def macos_disks(run: Runner) -> list[dict[str, Any]]:
    code, out = run(["diskutil", "list", "-plist", "physical"])
    if code != 0:
        raise DriveScanError(f"diskutil list failed (exit {code})")
    try:
        whole_disks = plistlib.loads(out.encode()).get("WholeDisks", [])
    except (plistlib.InvalidFileException, ValueError, AttributeError) as error:
        raise DriveScanError(f"diskutil returned unreadable output: {error}") from error
    disks = []
    for ident in whole_disks:
        code, info_text = run(["diskutil", "info", "-plist", ident])
        # A listed drive that cannot be read makes the scan incomplete; never
        # drop it and report the rest as the whole computer.
        if code != 0:
            raise DriveScanError(f"diskutil info {ident} failed (exit {code})")
        try:
            info = plistlib.loads(info_text.encode())
        except (plistlib.InvalidFileException, ValueError) as error:
            raise DriveScanError(
                f"diskutil info {ident} returned unreadable output: {error}"
            ) from error
        disks.append(
            {
                "device": f"/dev/{ident}",
                "model": info.get("MediaName"),
                "serial": None,
                "size_bytes": info.get("TotalSize") or info.get("Size"),
                "transport": info.get("BusProtocol"),
                "rotational": (
                    None
                    if info.get("SolidState") is None
                    else not info.get("SolidState")
                ),
                "removable": info.get("Removable") or info.get("RemovableMedia"),
                "os_health": {"Verified": "Verified", "Failing": "Failing"}.get(
                    info.get("SMARTStatus")
                ),
            }
        )
    return disks


# ─── Windows ─────────────────────────────────────────────────────────────────


def _ps_json(run: Runner, script: str) -> Any:
    code, out = run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script + " | ConvertTo-Json -Depth 4",
        ]
    )
    if code != 0 or not out.strip():
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def windows_host(run: Runner) -> dict[str, Any]:
    cs = (
        _ps_json(
            run,
            "Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,TotalPhysicalMemory",
        )
        or {}
    )
    cpu = (
        _ps_json(run, "Get-CimInstance Win32_Processor | Select-Object -First 1 Name")
        or {}
    )
    os_info = (
        _ps_json(
            run, "Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version"
        )
        or {}
    )
    bios = (
        _ps_json(run, "Get-CimInstance Win32_BIOS | Select-Object SMBIOSBIOSVersion")
        or {}
    )
    return {
        "os": " ".join(filter(None, [os_info.get("Caption"), os_info.get("Version")]))
        or None,
        "kernel": platform.release(),
        "cpu": cpu.get("Name"),
        "logical_cpus": os.cpu_count(),
        "memory_bytes": cs.get("TotalPhysicalMemory"),
        "manufacturer": cs.get("Manufacturer"),
        "model": cs.get("Model"),
        "firmware_version": bios.get("SMBIOSBIOSVersion"),
        "uptime_seconds": None,
    }


def windows_disks(run: Runner) -> list[dict[str, Any]]:
    rows = _ps_json(
        run,
        "Get-PhysicalDisk | ForEach-Object { $r = $_ | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue; [pscustomobject]@{DeviceId=$_.DeviceId; FriendlyName=$_.FriendlyName; SerialNumber=$_.SerialNumber; Size=$_.Size; BusType=[string]$_.BusType; MediaType=[string]$_.MediaType; HealthStatus=[string]$_.HealthStatus; Wear=$r.Wear; Temperature=$r.Temperature; PowerOnHours=$r.PowerOnHours; ReadErrorsUncorrected=$r.ReadErrorsUncorrected} }",
    )
    if rows is None:
        raise DriveScanError("Get-PhysicalDisk failed")
    if isinstance(rows, dict):
        rows = [rows]
    disks = []
    for row in rows:
        disks.append(
            {
                "device": f"\\\\.\\PhysicalDrive{row.get('DeviceId')}",
                "model": row.get("FriendlyName"),
                "serial": row.get("SerialNumber"),
                "size_bytes": row.get("Size"),
                "transport": row.get("BusType"),
                "rotational": (
                    None
                    if row.get("MediaType") in (None, "Unspecified")
                    else row.get("MediaType") == "HDD"
                ),
                "removable": row.get("BusType") in ("USB", "SD", "MMC"),
                "os_health": row.get("HealthStatus"),
                "windows_reliability": {
                    "wear_percent": row.get("Wear"),
                    "temperature_c": row.get("Temperature"),
                    "power_on_hours": row.get("PowerOnHours"),
                    "read_errors_uncorrected": row.get("ReadErrorsUncorrected"),
                },
            }
        )
    return disks


# ─── Collect ─────────────────────────────────────────────────────────────────


def collect(
    platform_name: str | None = None,
    run: Runner = default_runner,
    root: Path = Path("/"),
    include_serials: bool = False,
    smartctl: str | None = None,
) -> dict[str, Any]:
    platform_name = platform_name or (
        "macos"
        if sys.platform == "darwin"
        else "windows" if os.name == "nt" else "linux"
    )
    tools_missing: list[str] = []
    scan_disks = {"linux": linux_disks, "macos": macos_disks}.get(
        platform_name, windows_disks
    )
    if platform_name == "linux":
        host, batteries = linux_host(root), linux_batteries(root)
    elif platform_name == "macos":
        host, batteries = macos_host(run), []
    else:
        host, batteries = windows_host(run), []
    # A failed scan is reported as such, never as an empty, healthy drive list.
    drive_scan_error = None
    try:
        disks = scan_disks(run)
    except DriveScanError as error:
        disks, drive_scan_error = [], str(error)

    smartctl = smartctl if smartctl is not None else shutil.which("smartctl")
    if not smartctl:
        tools_missing.append(
            "smartctl (smartmontools) — drive SMART details unavailable"
            + (
                "; Windows reliability counters used instead"
                if platform_name == "windows"
                else ""
            )
        )
    for disk in disks:
        health: dict[str, Any] = {}
        if disk.get("os_health"):
            health["os_health"] = disk["os_health"]
        reliability = disk.get("windows_reliability") or {}
        if reliability.get("wear_percent") is not None:
            health["nvme_percentage_used"] = reliability["wear_percent"]
        if (reliability.get("read_errors_uncorrected") or 0) > 0:
            health["uncorrectable_sectors"] = reliability["read_errors_uncorrected"]
        smart_error = None
        if smartctl and platform_name != "windows":
            code, out = run([smartctl, "--json", "-a", disk["device"]])
            try:
                data = json.loads(out) if out.strip() else {}
            except ValueError:
                data = {}
            if not isinstance(data, dict) or not data:
                # smartctl's exit bits also flag health findings, so only an
                # unreadable result counts as a failed check. Keep its text.
                data = {}
                detail = " ".join(out.split())[:200] or "no output"
                smart_error = f"smartctl exit {code}: {detail}"
            else:
                # Readable JSON can still report a failed check: smartctl's
                # error messages, or exit bits 0-2 (bad command line, device
                # could not be opened, a command to the drive failed).
                meta = (
                    data.get("smartctl")
                    if isinstance(data.get("smartctl"), dict)
                    else {}
                )
                errors = [
                    str(m.get("string", "")).strip()
                    for m in meta.get("messages") or []
                    if isinstance(m, dict) and m.get("severity") == "error"
                ]
                status = meta.get("exit_status", code)
                bits = status & 0b111 if isinstance(status, int) else 0
                if errors or bits:
                    detail = "; ".join(e for e in errors if e)[:200] or "check failed"
                    smart_error = f"smartctl exit {status}: {detail}"
            if data:
                summary = smart_summary(data)
                health.update(
                    {k: v for k, v in summary.items() if v is not None and v != []}
                )
                if summary["messages"]:
                    health["messages"] = summary["messages"]
        level, reasons = verdict(
            health if any(k for k in health if k != "messages") else None
        )
        if smart_error:
            # The OS health status above still counts; the failed detailed
            # check is reported beside it, first, so it is never hidden.
            reasons = [f"detailed SMART check failed ({smart_error})"] + reasons
        disk["health"] = health or None
        disk["verdict"] = level
        disk["verdict_reasons"] = reasons
        disk["smart_error"] = smart_error
        disk["serial"] = tag(disk.get("serial"), include_serials)

    report = {
        "schema": SCHEMA,
        "collected_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "platform": platform_name,
        "host": host,
        "disks": disks,
        "drive_scan_error": drive_scan_error,
        "batteries": batteries,
        "tools_missing": tools_missing,
        "serials_included": include_serials,
        "system_changes": "none",
    }
    report["report_sha256"] = hashlib.sha256(
        json.dumps(report, sort_keys=True).encode()
    ).hexdigest()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--include-serials", action="store_true")
    parser.add_argument(
        "--output", type=Path, help="also write the report to this new file"
    )
    args = parser.parse_args(argv)
    report = collect(include_serials=args.include_serials)
    if args.output:
        if args.output.exists():
            print(json.dumps({"ok": False, "error": "output already exists"}))
            return 2
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
        )
    print(json.dumps({"ok": True, "report": report}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
