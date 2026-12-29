#!/usr/bin/env python3
"""Static macOS release-config check for ARCWYRE Drive (runs on any OS).

Confirms tauri.conf.json signs with hardened runtime and the Developer ID
entitlements file, that the entitlements carry no risky exceptions, and that
the bundle declares no extra binaries or resources. Prints JSON; exit 1 on
any problem.
"""

from __future__ import annotations

import argparse
import json
import plistlib
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2]

# Exceptions that weaken the hardened runtime or sandbox the direct build out of
# Gatekeeper's protections. Each would need an explicit, reviewed reason.
FORBIDDEN_TRUE = {
    "com.apple.security.cs.allow-jit",
    "com.apple.security.cs.allow-unsigned-executable-memory",
    "com.apple.security.cs.disable-library-validation",
    "com.apple.security.cs.allow-dyld-environment-variables",
    "com.apple.security.cs.disable-executable-page-protection",
    "com.apple.security.get-task-allow",
}


def check(conf_path: Path) -> dict:
    problems: list[str] = []
    conf = json.loads(conf_path.read_text(encoding="utf-8"))
    tauri = conf.get("tauri", {})
    bundle = tauri.get("bundle", {})
    macos = bundle.get("macOS") or {}

    if bundle.get("externalBin"):
        problems.append(f"bundle declares external binaries: {bundle['externalBin']!r}")
    if bundle.get("resources"):
        problems.append(f"bundle declares resources: {bundle['resources']!r}")
    if macos.get("hardenedRuntime") is False:
        problems.append(
            "macOS.hardenedRuntime is false; notarization requires the hardened runtime"
        )
    if macos.get("signingIdentity"):
        problems.append(
            "macOS.signingIdentity is committed; pass the identity at release time instead"
        )

    entitlements_rel = macos.get("entitlements")
    entitlements: dict = {}
    if not entitlements_rel:
        problems.append("macOS.entitlements is not set")
    else:
        path = (conf_path.parent / entitlements_rel).resolve()
        if not path.is_file():
            problems.append(f"entitlements file not found: {entitlements_rel}")
        else:
            try:
                entitlements = plistlib.loads(path.read_bytes())
            except Exception as error:  # noqa: BLE001 - report any parse failure
                problems.append(f"entitlements file does not parse: {error}")
            if not isinstance(entitlements, dict):
                problems.append("entitlements root is not a dictionary")
                entitlements = {}
    for key in sorted(FORBIDDEN_TRUE):
        if entitlements.get(key) is True:
            problems.append(f"entitlement {key} weakens the hardened runtime")
    if entitlements.get("com.apple.security.app-sandbox") is True:
        problems.append(
            "the Developer ID build must not be sandboxed: its elevated disk helpers cannot run in the App Sandbox"
        )

    return {
        "ok": not problems,
        "identifier": bundle.get("identifier"),
        "version": conf.get("package", {}).get("version"),
        "product_name": conf.get("package", {}).get("productName"),
        "entitlements": entitlements_rel,
        "entitlement_keys": sorted(entitlements),
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=APP_DIR / "src-tauri" / "tauri.conf.json"
    )
    args = parser.parse_args(argv)
    result = check(args.config)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
