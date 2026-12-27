#!/usr/bin/env python3
"""Build a bootable macOS installer as a raw disk image (macOS host only).

Apple's own `createinstallmedia` is run against a *disk image* created with
hdiutil, never against a USB drive. The image is then converted to a raw
image that ARCWYRE Drive's guarded writer copies to the USB (fresh scan,
typed authorization, read-back). Steps:

1. The "Install macOS …" app must verify as Apple-signed (codesign first-party
   authorities plus Gatekeeper), via verify_os_image.py.
2. Route check: Apple silicon Macs start installers for macOS 11 Big Sur and
   later; older installers are refused for them. Intel Macs: allowed, but
   whether a given Mac model supports that macOS release is not checked here.
3. hdiutil create (sparse, GPT, HFS+ journaled) → attach without Finder →
   createinstallmedia --volume <mount> --nointeraction (needs root) → detach
   → hdiutil convert to a raw image.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_os_image  # noqa: E402

SCHEMA = "bws.macos-installer-image/v1"
Runner = Callable[[list[str]], tuple[int, str]]
RELEASES = {
    "sequoia": ("15", 15),
    "sonoma": ("14", 14),
    "ventura": ("13", 13),
    "monterey": ("12", 12),
    "big sur": ("11", 11),
    "catalina": ("10.15", 10),
    "mojave": ("10.14", 10),
    "high sierra": ("10.13", 10),
}
BOOT_STEPS = {
    "apple-silicon": [
        "Shut the Mac down, plug in the USB drive, then press and hold the power button until startup options appear.",
        "Select the installer volume and click Continue.",
        "Erasing or reinstalling may require the Mac's owner password and Activation Lock credentials.",
    ],
    "intel": [
        "Plug in the USB drive, turn the Mac on and immediately hold the Option (Alt) key until startup disks appear.",
        "Select the installer volume.",
        "Macs with the Apple T2 chip must first allow booting from external media in Startup Security Utility (macOS Recovery).",
    ],
}


class InstallerError(RuntimeError):
    pass


def default_runner(cmd: list[str]) -> tuple[int, str]:
    result = subprocess.run(cmd, capture_output=True, text=True)
    return result.returncode, (result.stdout + result.stderr)


def _plist(out: str) -> dict[str, Any]:
    """The plist hdiutil printed, ignoring any messages around it."""
    start, end = out.find("<?xml"), out.rfind("</plist>")
    if start < 0 or end < 0:
        raise InstallerError("hdiutil did not report the attached image")
    try:
        return plistlib.loads(out[start : end + len("</plist>")].encode())
    except (plistlib.InvalidFileException, ValueError) as error:
        raise InstallerError(
            f"hdiutil returned an unreadable plist: {error}"
        ) from error


def attached_whole_disk(out: str) -> str:
    """The whole-disk device node of the image this attach just created.

    createinstallmedia erases and renames the volume, which remounts it, so the
    original mount point is no longer a reliable detach target. The image's own
    device node is."""
    for entity in _plist(out).get("system-entities", []):
        dev = str(entity.get("dev-entry", ""))
        if re.fullmatch(r"/dev/disk[0-9]+", dev):
            return dev
    raise InstallerError("hdiutil did not report the attached image's device")


def image_still_attached(run: Runner, image: Path) -> bool:
    code, out = run(["hdiutil", "info", "-plist"])
    if code != 0:
        return True
    target = os.path.realpath(image)
    return any(
        os.path.realpath(str(item.get("image-path", ""))) == target
        for item in _plist(out).get("images", [])
    )


def installer_release(app: Path) -> tuple[str, str, int]:
    """Return (marketing name, macOS version, major) from the installer bundle."""
    info_path = app / "Contents" / "Info.plist"
    try:
        info = plistlib.loads(info_path.read_bytes())
    except (OSError, plistlib.InvalidFileException) as error:
        raise InstallerError(f"cannot read {info_path}: {error}") from error
    name = str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or app.stem)
    match = re.match(r"^Install macOS (.+)$", name)
    if not match or match.group(1).lower() not in RELEASES:
        raise InstallerError(
            f"{name!r} is not a recognised macOS installer (High Sierra through Sequoia)"
        )
    version, major = RELEASES[match.group(1).lower()]
    return name, version, major


def du_bytes(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def build(
    app: Path,
    output: Path,
    target: str,
    *,
    run: Runner = default_runner,
    verifier: Callable[[Path], dict[str, Any]] | None = None,
    platform: str = sys.platform,
    catalog: Path | None = None,
) -> dict[str, Any]:
    if platform != "darwin":
        raise InstallerError(
            "macOS installer media can only be built on a Mac (Apple's createinstallmedia and hdiutil)"
        )
    if target not in BOOT_STEPS:
        raise InstallerError("target must be apple-silicon or intel")
    if output.exists():
        raise InstallerError("output already exists; choose a new file name")
    if not app.is_dir() or app.suffix.lower() != ".app":
        raise InstallerError("choose the 'Install macOS …' application")
    tool = app / "Contents" / "Resources" / "createinstallmedia"
    if not tool.is_file():
        raise InstallerError(
            "this installer has no createinstallmedia tool; download the full installer from Apple"
        )
    name, version, major = installer_release(app)
    if target == "apple-silicon" and major < 11:
        raise InstallerError(
            f"{name} (macOS {version}) cannot start Apple silicon Macs; use macOS 11 Big Sur or later"
        )

    if verifier is None:
        entry = verify_os_image.load_entry(
            catalog or verify_os_image.DEFAULT_CATALOG, "macos-installer"
        )
        verifier = lambda path: verify_os_image.verify(
            entry=entry, image=path, platform=platform
        )  # noqa: E731
    receipt_verify = verifier(app)
    if not receipt_verify.get("verified"):
        raise InstallerError(
            "the installer is not verified as Apple-signed; download it again from Apple"
        )

    size_gib = max(16, (du_bytes(app) * 5 // 4) // (1024**3) + 3)
    with tempfile.TemporaryDirectory(prefix="arcwyre-macinst-") as tmp:
        work = Path(tmp)
        sparse = work / "installer.sparseimage"
        mount = work / "mnt"
        mount.mkdir()
        steps: list[dict[str, Any]] = []

        def step(cmd: list[str], what: str) -> str:
            code, out = run(cmd)
            steps.append({"step": what, "exit_code": code})
            if code != 0:
                raise InstallerError(f"{what} failed: {out.strip()[-400:]}")
            return out

        step(
            [
                "hdiutil",
                "create",
                "-size",
                f"{size_gib}g",
                "-type",
                "SPARSE",
                "-fs",
                "HFS+J",
                "-layout",
                "GPTSPUD",
                "-volname",
                "ARCWYREMAC",
                str(sparse),
            ],
            "create disk image",
        )
        attach_out = step(
            [
                "hdiutil",
                "attach",
                str(sparse),
                "-plist",
                "-nobrowse",
                "-noverify",
                "-mountpoint",
                str(mount),
            ],
            "attach disk image",
        )
        # The detach target is the device hdiutil reported for this image (the
        # only device path this tool ever names). If it cannot be read, fall
        # back to the mount point and rely on the check below.
        try:
            device = attached_whole_disk(attach_out)
        except InstallerError:
            device = str(mount)
        try:
            step(
                [str(tool), "--volume", str(mount), "--nointeraction"],
                "createinstallmedia",
            )
        finally:
            code, out = run(["hdiutil", "detach", device, "-force"])
            steps.append({"step": "detach disk image", "exit_code": code})
        # Never convert or delete an image that is still attached.
        if code != 0 or image_still_attached(run, sparse):
            raise InstallerError(
                "the disk image is still attached; eject it in Disk Utility and try again"
            )
        cdr = work / "installer.cdr"
        step(
            [
                "hdiutil",
                "convert",
                str(sparse),
                "-format",
                "UDTO",
                "-o",
                str(work / "installer"),
            ],
            "convert to raw image",
        )
        if not cdr.is_file():
            raise InstallerError("hdiutil did not produce the raw image")
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(cdr), str(output))

    with output.open("rb") as handle:
        handle.seek(512)
        if handle.read(8) != b"EFI PART":
            output.unlink(missing_ok=True)
            raise InstallerError("the raw image has no GPT partition table")
    digest = hashlib.sha256()
    with output.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    receipt = {
        "schema": SCHEMA,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "installer": name,
        "macos_version": version,
        "installer_signature": {
            k: receipt_verify.get(k) for k in ("method", "verified", "trust_note")
        },
        "target_mac": target,
        "model_compatibility_checked": False,
        "image_path": str(output.resolve()),
        "image_size_bytes": output.stat().st_size,
        "image_sha256": digest.hexdigest(),
        "steps": steps,
        "boot_steps": BOOT_STEPS[target],
        "bootability_claim": "none",
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True).encode()
    ).hexdigest()
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--installer", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target-mac", choices=sorted(BOOT_STEPS), required=True)
    parser.add_argument(
        "--catalog",
        type=Path,
        default=None,
        help="OS image catalog (defaults to the repository catalog)",
    )
    parser.add_argument(
        "--chown", help="UID:GID to own the finished image (when run as root)"
    )
    args = parser.parse_args(argv)
    try:
        receipt = build(
            args.installer, args.output, args.target_mac, catalog=args.catalog
        )
        if args.chown and hasattr(os, "geteuid") and os.geteuid() == 0:
            uid, gid = (int(x) for x in args.chown.split(":", 1))
            os.chown(args.output, uid, gid)
    except (
        InstallerError,
        verify_os_image.VerificationError,
        OSError,
        ValueError,
    ) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
