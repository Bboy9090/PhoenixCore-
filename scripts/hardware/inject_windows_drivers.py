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
        # A section header may carry a trailing ";" comment.
        r"^\s*\[Version\]\s*(?:;[^\n]*)?$(.*?)(?=^\s*\[|\Z)",
        text,
        re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    section = version.group(1) if version else ""
    return sorted({m.strip().strip('"') for m in CATALOG_RE.findall(section)})


CATALOG_MEMBERS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
# Windows' own catalog API (wintrust.dll), as driver installation uses it.
# Members are matched by hash tag, so the attribute a catalog stores file
# names under (File for driver catalogs, FilePath for PowerShell ones) does
# not matter. PE files get their Authenticode hash, other files a flat hash,
# exactly as catalogs tag them.
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class ArcwyreCatalog {
  [DllImport("wintrust.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern IntPtr CryptCATOpen(string path, uint openFlags, IntPtr prov, uint publicVersion, uint encodingType);
  [DllImport("wintrust.dll")] static extern bool CryptCATClose(IntPtr cat);
  [DllImport("wintrust.dll")] static extern IntPtr CryptCATEnumerateMember(IntPtr cat, IntPtr previous);
  [DllImport("wintrust.dll")] static extern IntPtr CryptCATEnumerateAttr(IntPtr cat, IntPtr member, IntPtr previous);
  [DllImport("wintrust.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool CryptCATAdminAcquireContext2(out IntPtr admin, IntPtr subsystem, string hashAlgorithm, IntPtr policy, uint flags);
  [DllImport("wintrust.dll")] static extern bool CryptCATAdminReleaseContext(IntPtr admin, uint flags);
  [DllImport("wintrust.dll", SetLastError = true)]
  static extern bool CryptCATAdminCalcHashFromFileHandle2(IntPtr admin, SafeFileHandle file, ref uint size, byte[] hash, uint flags);

  // Each member as "TAG|file name"; the name comes from the member's File
  // (driver catalogs) or FilePath (PowerShell catalogs) attribute, if any.
  public static List<string> Members(string catalog) {
    // CRYPTCAT_OPEN_EXISTING, PKCS_7_ASN_ENCODING | X509_ASN_ENCODING
    IntPtr cat = CryptCATOpen(catalog, 2, IntPtr.Zero, 0, 0x10001);
    if (cat == IntPtr.Zero || cat == new IntPtr(-1)) throw new IOException("cannot open catalog (error " + Marshal.GetLastWin32Error() + ")");
    var members = new List<string>();
    try {
      IntPtr member = IntPtr.Zero;
      while ((member = CryptCATEnumerateMember(cat, member)) != IntPtr.Zero) {
        // CRYPTCATMEMBER: DWORD cbStruct, then LPWSTR pwszReferenceTag.
        IntPtr tag = Marshal.ReadIntPtr(member, IntPtr.Size);
        if (tag == IntPtr.Zero) continue;
        string name = "";
        IntPtr attr = IntPtr.Zero;
        while ((attr = CryptCATEnumerateAttr(cat, member, attr)) != IntPtr.Zero) {
          // CRYPTCATATTRIBUTE: DWORD cbStruct, LPWSTR pwszReferenceTag,
          // DWORD dwAttrTypeAndAction, DWORD cbValue, BYTE* pbValue.
          string attrName = Marshal.PtrToStringUni(Marshal.ReadIntPtr(attr, IntPtr.Size)) ?? "";
          if (!attrName.Equals("File", StringComparison.OrdinalIgnoreCase) && !attrName.Equals("FilePath", StringComparison.OrdinalIgnoreCase)) continue;
          int size = Marshal.ReadInt32(attr, 2 * IntPtr.Size + 4);
          IntPtr value = Marshal.ReadIntPtr(attr, 2 * IntPtr.Size + 8);
          if (value != IntPtr.Zero && size > 0) name = Marshal.PtrToStringUni(value, size / 2).TrimEnd('\0');
        }
        members.Add(Marshal.PtrToStringUni(tag).ToUpperInvariant() + "|" + name);
      }
    } finally { CryptCATClose(cat); }
    return members;
  }

  public static string Tag(string path, string algorithm) {
    IntPtr admin;
    if (!CryptCATAdminAcquireContext2(out admin, IntPtr.Zero, algorithm, IntPtr.Zero, 0)) throw new IOException("no " + algorithm + " catalog context");
    try {
      using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read)) {
        uint size = 0;
        CryptCATAdminCalcHashFromFileHandle2(admin, stream.SafeFileHandle, ref size, null, 0);
        if (size == 0) throw new IOException("cannot hash " + path);
        var hash = new byte[size];
        stream.Position = 0;
        if (!CryptCATAdminCalcHashFromFileHandle2(admin, stream.SafeFileHandle, ref size, hash, 0)) throw new IOException("cannot hash " + path);
        return BitConverter.ToString(hash, 0, (int)size).Replace("-", "");
      }
    } finally { CryptCATAdminReleaseContext(admin, 0); }
  }
}
'@
$package = (Resolve-Path -LiteralPath $env:ARCWYRE_PACKAGE).Path.TrimEnd('\') + '\'
$files = @{}
Get-ChildItem -LiteralPath $package -Recurse -File | Where-Object { $_.Extension -ne '.cat' } | ForEach-Object {
  $rel = $_.FullName.Substring($package.Length).Replace('\', '/').ToLowerInvariant()
  $files[$rel] = @([ArcwyreCatalog]::Tag($_.FullName, 'SHA1'), [ArcwyreCatalog]::Tag($_.FullName, 'SHA256'))
}
[pscustomobject]@{ Members = @([ArcwyreCatalog]::Members($env:ARCWYRE_CATALOG)); Files = $files } | ConvertTo-Json -Compress -Depth 4
"""


def catalog_member_hashes(cat: Path, package: Path) -> dict[str, Any]:
    """The hash tags a signed catalog lists and the catalog hashes of the
    package's files, from Windows' own catalog API. checked is False off
    Windows or when the catalog cannot be read."""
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
    if not isinstance(data, dict) or not isinstance(data.get("Members"), list):
        return {"checked": False, "error": (proc.stderr or proc.stdout)[-300:].strip()}
    files = data.get("Files") or {}
    members = []
    for raw in data["Members"]:
        tag, _, name = str(raw).partition("|")
        members.append({"tag": tag.upper(), "name": name.replace("\\", "/").lower()})
    return {
        "checked": True,
        "members": members,
        "files": {
            str(name)
            .replace("\\", "/")
            .lower(): [
                str(t).upper() for t in (tags if isinstance(tags, list) else [tags])
            ]
            for name, tags in files.items()
        },
    }


def catalog_problems(members: dict[str, Any], inf_name: str, cat_rel: str) -> list[str]:
    """Every file the catalog lists must be present with the listed hash, and
    the INF must be one of them: a valid catalog signature alone says nothing
    about files that changed after signing."""
    if not members.get("checked"):
        detail = f": {members['error']}" if members.get("error") else ""
        return [f"{cat_rel}: package files not checked against the catalog{detail}"]
    files = members["files"]
    listed = members["members"]
    problems = []
    if not listed:
        problems.append(f"{cat_rel}: lists no files")
    tags = {m["tag"] for m in listed}
    if not tags.intersection(files.get(inf_name.lower(), [])):
        problems.append(
            f"{cat_rel}: {inf_name} is missing from or differs from the signed catalog"
        )
    present = {tag for file_tags in files.values() for tag in file_tags}
    unmatched, misnamed = 0, []
    for member in listed:
        name = member["name"]
        if name:
            # The catalog names this file: a file of that name must carry the
            # signed contents, so a renamed or swapped payload is caught.
            holders = [
                rel
                for rel, file_tags in files.items()
                if (rel == name or rel.rsplit("/", 1)[-1] == name.rsplit("/", 1)[-1])
                and member["tag"] in file_tags
            ]
            if not holders:
                misnamed.append(name)
        elif member["tag"] not in present:
            unmatched += 1
    for name in sorted(set(misnamed)):
        problems.append(
            f"{cat_rel}: {name} is missing or differs from the signed catalog"
        )
    if unmatched:
        problems.append(
            f"{cat_rel}: {unmatched} file(s) it lists are missing or differ from the signed catalog"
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
    if part.exists():
        # It may be the backing file of a mount an earlier failed discard
        # left in place; deleting it would destroy that image.
        raise DriverError(
            f"a working file from an earlier attempt exists at {part}; if DISM still "
            "has it mounted, run 'dism /Cleanup-Mountpoints' as administrator, then "
            "delete it or choose another output name"
        )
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
