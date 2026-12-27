#!/usr/bin/env python3
"""Verify driver packages and add approved ones to a copy of a Windows image.

Only image files are touched, never a disk. The source WIM is copied first and
DISM works on the copy:

    dism /Mount-Image  (copy, index, empty temp folder)
    dism /Image:<mount> /Add-Driver /Driver:<folder> /Recurse   (never /ForceUnsigned)
    dism /Image:<mount> /Get-Drivers                           (confirm what was added)
    dism /Unmount-Image /Commit    (or /Discard on any failure)

A driver package is approved only when every .inf names a CatalogFile, that
.cat sits next to it and Windows reports its Authenticode signature Valid, and
(with --manifest) every file's SHA-256 matches the approved manifest. Inspection
works anywhere; signature checks and injection need Windows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inspect_bootcamp_driver_package import inspect_authenticode  # noqa: E402

SCHEMA = "arcwyre-drive.windows-driver-injection.v1"
CATALOG_RE = re.compile(
    r"^\s*CatalogFile(?:\.[A-Za-z0-9]+)?\s*=\s*([^;\r\n]+?)\s*(?:;.*)?$",
    re.IGNORECASE | re.MULTILINE,
)
MAX_FILES = 5000
Runner = Callable[[list[str]], subprocess.CompletedProcess]


class DriverError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_inf(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig", errors="replace")


def inf_catalogs(path: Path) -> list[str]:
    """Catalog file names an INF declares in its [Version] section."""
    text = read_inf(path)
    version = re.search(
        r"^\s*\[Version\]\s*$(.*?)(?=^\s*\[|\Z)",
        text,
        re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    section = version.group(1) if version else ""
    return sorted({m.strip().strip('"') for m in CATALOG_RE.findall(section)})


CATALOG_MEMBERS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/Modules/Microsoft.PowerShell.Security/Microsoft.PowerShell.Security.psd1')
$r = Test-FileCatalog -CatalogFilePath $env:ARCWYRE_CATALOG -Path $env:ARCWYRE_PACKAGE -Detailed
[pscustomobject]@{ Catalog = $r.CatalogItems; Path = $r.PathItems } | ConvertTo-Json -Compress -Depth 3
"""


def catalog_member_hashes(cat: Path, package: Path) -> dict[str, Any]:
    """The hashes a signed catalog lists and the hashes of the package's files,
    from Windows' own Test-FileCatalog. checked is False off Windows or when
    the catalog cannot be read."""
    if sys.platform != "win32":
        return {"checked": False}
    environment = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    environment.update(
        {
            "ARCWYRE_CATALOG": str(cat.resolve()),
            "ARCWYRE_PACKAGE": str(package.resolve()),
        }
    )
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            CATALOG_MEMBERS_SCRIPT,
        ],
        capture_output=True,
        text=True,
        env=environment,
        timeout=300,
        check=False,
    )
    try:
        data = json.loads(proc.stdout) if proc.returncode == 0 else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"checked": False, "error": (proc.stderr or proc.stdout)[-300:].strip()}
    lower = lambda d: {  # noqa: E731
        str(k).replace("\\", "/").lower(): str(v).lower() for k, v in (d or {}).items()
    }
    return {
        "checked": True,
        "catalog": lower(data.get("Catalog")),
        "files": lower(data.get("Path")),
    }


def catalog_problems(members: dict[str, Any], inf_name: str, cat_rel: str) -> list[str]:
    """Every file the catalog lists must be present with the listed hash, and
    the INF must be one of them: a valid catalog signature alone says nothing
    about files that changed after signing."""
    if not members.get("checked"):
        detail = f": {members['error']}" if members.get("error") else ""
        return [f"{cat_rel}: package files not checked against the catalog{detail}"]
    listed, actual = members["catalog"], members["files"]
    problems = []
    if inf_name.lower() not in listed:
        problems.append(f"{cat_rel}: does not list {inf_name}")
    for name, digest in sorted(listed.items()):
        if actual.get(name) != digest:
            problems.append(
                f"{cat_rel}: {name} is missing or differs from the signed catalog"
            )
    return problems


def inspect_drivers(
    root: Path,
    *,
    authenticode: Callable[[Path], dict[str, Any]] = inspect_authenticode,
    catalog_members: Callable[[Path, Path], dict[str, Any]] = catalog_member_hashes,
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not root.is_dir():
        raise DriverError(f"driver folder not found: {root}")
    files = sorted(p for p in root.rglob("*") if p.is_file())
    if len(files) > MAX_FILES:
        raise DriverError(
            f"more than {MAX_FILES} files; point at a single driver package folder"
        )
    inventory = {
        str(p.relative_to(root)).replace("\\", "/"): {
            "sha256": sha256(p),
            "size_bytes": p.stat().st_size,
        }
        for p in files
    }
    approved = None
    if manifest is not None:
        approved = {
            f.get("relative_path", "").replace("\\", "/"): f.get("sha256", "").lower()
            for f in manifest.get("files", [])
            if isinstance(f, dict)
        }

    packages, problems = [], []
    for inf in (p for p in files if p.suffix.lower() == ".inf"):
        rel = str(inf.relative_to(root)).replace("\\", "/")
        catalogs = inf_catalogs(inf)
        entry: dict[str, Any] = {"inf": rel, "catalogs": [], "approved": False}
        if not catalogs:
            problems.append(
                f"{rel}: declares no CatalogFile, so Windows cannot verify it"
            )
        for name in catalogs:
            cat = inf.parent / name
            cat_rel = (
                str(cat.relative_to(root)).replace("\\", "/") if cat.exists() else name
            )
            if not cat.is_file():
                problems.append(f"{rel}: catalog {name} is missing")
                entry["catalogs"].append(
                    {"file": cat_rel, "status": "missing", "signer": None}
                )
                continue
            sig = authenticode(cat)
            entry["catalogs"].append(
                {
                    "file": cat_rel,
                    "status": sig.get("status"),
                    "signer": sig.get("signer_subject"),
                    "checked": sig.get("checked"),
                }
            )
            if not sig.get("checked"):
                problems.append(f"{cat_rel}: signature not checked (needs Windows)")
            elif sig.get("status") != "Valid":
                problems.append(
                    f"{cat_rel}: signature status is {sig.get('status')}, not Valid"
                )
            else:
                member_problems = catalog_problems(
                    catalog_members(cat, inf.parent), inf.name, cat_rel
                )
                entry["catalogs"][-1]["members_verified"] = not member_problems
                problems.extend(member_problems)
        entry["approved"] = bool(catalogs) and all(
            c.get("status") == "Valid" and c.get("members_verified")
            for c in entry["catalogs"]
        )
        packages.append(entry)
    if not packages:
        problems.append("no .inf driver packages found")
    if approved is not None:
        for rel, info in inventory.items():
            if approved.get(rel) != info["sha256"]:
                problems.append(
                    f"{rel}: not in the approved manifest or its SHA-256 differs"
                )
    return {
        "schema": SCHEMA + "-inspection",
        "root": str(root.resolve()),
        "packages": packages,
        "files": inventory,
        "manifest_checked": approved is not None,
        "approved": not problems,
        "problems": problems,
    }


def default_runner(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=3600)


def _dism(run: Runner, *args: str) -> str:
    proc = run(["dism.exe", "/English", *args])
    if proc.returncode != 0:
        verb = next((a for a in args if not a.startswith("/Image:")), args[0])
        raise DriverError(
            f"DISM {verb} failed: {(proc.stdout or '')[-600:]} {(proc.stderr or '')[-300:]}".strip()
        )
    return proc.stdout or ""


def published_drivers(text: str) -> list[str]:
    return sorted(set(re.findall(r"\boem\d+\.inf\b", text, re.IGNORECASE)))


def inject(
    wim: Path,
    index: int,
    drivers: Path,
    output: Path,
    *,
    run: Runner = default_runner,
    authenticode: Callable[[Path], dict[str, Any]] = inspect_authenticode,
    catalog_members: Callable[[Path, Path], dict[str, Any]] = catalog_member_hashes,
    manifest: dict[str, Any] | None = None,
    platform: str = sys.platform,
    mount_root: Path | None = None,
) -> dict[str, Any]:
    if platform != "win32":
        raise DriverError("adding drivers to a Windows image needs Windows (DISM)")
    if not wim.is_file() or wim.suffix.lower() != ".wim":
        raise DriverError("choose a .wim image file (install.wim or boot.wim)")
    if not 1 <= index <= 99:
        raise DriverError("image index must be between 1 and 99")
    if output.exists():
        raise DriverError("output already exists; choose a new file name")
    if output.resolve() == wim.resolve():
        raise DriverError(
            "the output must be a new file; the source image is never changed"
        )
    inspection = inspect_drivers(
        drivers,
        authenticode=authenticode,
        catalog_members=catalog_members,
        manifest=manifest,
    )
    if not inspection["approved"]:
        raise DriverError(
            "drivers are not approved: " + "; ".join(inspection["problems"][:5])
        )

    source_sha = sha256(wim)
    part = output.with_name(output.name + ".part")
    part.unlink(missing_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(wim, part)
    mount = Path(
        tempfile.mkdtemp(
            prefix="arcwyre-wim-", dir=str(mount_root) if mount_root else None
        )
    )
    mounted = committed = False
    steps: list[str] = []
    try:
        _dism(
            run,
            "/Mount-Image",
            f"/ImageFile:{part}",
            f"/Index:{index}",
            f"/MountDir:{mount}",
        )
        mounted = True
        steps.append("mount")
        before = published_drivers(_dism(run, f"/Image:{mount}", "/Get-Drivers"))
        _dism(run, f"/Image:{mount}", "/Add-Driver", f"/Driver:{drivers}", "/Recurse")
        steps.append("add-driver")
        after = published_drivers(_dism(run, f"/Image:{mount}", "/Get-Drivers"))
        added = sorted(set(after) - set(before))
        if not added:
            raise DriverError(
                "DISM reported success but no new driver appears in the image"
            )
        steps.append("get-drivers")
        _dism(run, "/Unmount-Image", f"/MountDir:{mount}", "/Commit")
        mounted, committed = False, True
        steps.append("unmount-commit")
    finally:
        discard_failed = None
        if mounted:
            proc = run(
                [
                    "dism.exe",
                    "/English",
                    "/Unmount-Image",
                    f"/MountDir:{mount}",
                    "/Discard",
                ]
            )
            steps.append("unmount-discard")
            if proc.returncode != 0:
                discard_failed = (proc.stdout or "")[-300:].strip()
        if discard_failed is not None:
            # The image is still registered as mounted. Deleting its folder or
            # backing file now would leave a damaged mount; keep both and say
            # where they are.
            raise DriverError(
                f"DISM could not discard the mounted image at {mount} (backing file {part}); "
                f"run 'dism /Cleanup-Mountpoints' as administrator. {discard_failed}".strip()
            )
        shutil.rmtree(mount, ignore_errors=True)
        if not committed:
            part.unlink(missing_ok=True)
    if sha256(wim) != source_sha:
        raise DriverError(
            "the source image changed during injection; the result was not kept"
        )
    os.replace(part, output)
    receipt = {
        "schema": SCHEMA,
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source_wim": str(wim.resolve()),
        "source_sha256": source_sha,
        "index": index,
        "output_wim": str(output.resolve()),
        "output_sha256": sha256(output),
        "drivers": inspection,
        "published_drivers_added": added,
        "steps": steps,
        "force_unsigned": False,
        "disk_written": False,
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True).encode()
    ).hexdigest()
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--drivers", type=Path, required=True, help="driver package folder"
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help="approved driver manifest (files with relative_path and sha256)",
    )
    parser.add_argument("--inspect-only", action="store_true")
    parser.add_argument("--wim", type=Path)
    parser.add_argument("--index", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        manifest = (
            json.loads(args.manifest.read_text(encoding="utf-8"))
            if args.manifest
            else None
        )
        if args.inspect_only:
            result = inspect_drivers(args.drivers, manifest=manifest)
        else:
            if not args.wim or not args.output:
                raise DriverError("--wim and --output are required to add drivers")
            result = inject(
                args.wim, args.index, args.drivers, args.output, manifest=manifest
            )
    except (DriverError, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "result": result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
