#!/usr/bin/env python3
"""Validate catalog/os_image_catalog.json under SERAPH-ZERO / ZIES rules."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCHEMA_VERSION = "bws.phoenix-os-image-catalog/v1"
DEFAULT_CATALOG_PATH = (
    Path(__file__).resolve().parent.parent / "catalog" / "os_image_catalog.json"
)
TRUSTED_PUBLISHERS_HOSTS = {
    "www.microsoft.com",
    "support.apple.com",
    "ubuntu.com",
    "fedoraproject.org",
    "www.debian.org",
    "linuxmint.com",
    "archlinux.org",
    "support.google.com",
    "chromeos.google",
    "www.system-rescue.org",
}
ALLOWED_CONTAINERS = {"ISO", "IMG", "DMG", "WIM", "ESD"}
ALLOWED_STATUSES = {"active", "eol_warning"}
PLACEHOLDER_HASHES = {
    "0" * 64,
    "f" * 64,
    "a" * 64,
    "1" * 64,
    "deadbeef" * 8,
}


class CatalogValidationError(ValueError):
    """Raised when the OS image catalog fails integrity or provenance checks."""


def _require_https_trusted(url: Any, field: str, entry_id: str) -> None:
    if not isinstance(url, str) or not url.strip():
        raise CatalogValidationError(f"{entry_id}: missing {field}")
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise CatalogValidationError(f"{entry_id}: {field} must use https ({url})")
    if parsed.netloc not in TRUSTED_PUBLISHERS_HOSTS:
        raise CatalogValidationError(
            f"{entry_id}: {field} host {parsed.netloc!r} is not on the official publisher allowlist"
        )


def _validate_sha256(value: Any, entry_id: str) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise CatalogValidationError(f"{entry_id}: invalid published_sha256 format")
    if value in PLACEHOLDER_HASHES:
        raise CatalogValidationError(
            f"{entry_id}: placeholder published_sha256 prohibited"
        )


def _validate_entry(entry: Any) -> None:
    if not isinstance(entry, dict):
        raise CatalogValidationError("catalog entry must be an object")
    entry_id = str(entry.get("id") or "<unknown>")
    for required in (
        "id",
        "name",
        "family",
        "version",
        "publisher",
        "licensing_requirements",
        "hardware_compatibility",
        "boot_requirements",
        "last_verified_utc",
        "checksum_verification_mode",
        "image_type",
    ):
        val = entry.get(required)
        if not isinstance(val, str) or not val.strip():
            raise CatalogValidationError(f"{entry_id}: missing string field {required}")

    _require_https_trusted(entry.get("source_url"), "source_url", entry_id)
    _require_https_trusted(
        entry.get("official_checksum_source_url"),
        "official_checksum_source_url",
        entry_id,
    )
    _validate_sha256(entry.get("published_sha256"), entry_id)

    arches = entry.get("supported_architectures")
    if not isinstance(arches, list) or not arches:
        raise CatalogValidationError(f"{entry_id}: supported_architectures required")

    containers = entry.get("expected_container_types")
    if (
        not isinstance(containers, list)
        or not containers
        or not set(containers).issubset(ALLOWED_CONTAINERS)
    ):
        raise CatalogValidationError(
            f"{entry_id}: invalid expected_container_types {containers!r}"
        )

    status = entry.get("release_status")
    if status not in ALLOWED_STATUSES:
        raise CatalogValidationError(
            f"{entry_id}: unsupported release_status {status!r}"
        )
    if status == "eol_warning":
        eol_msg = entry.get("eol_warning")
        if not isinstance(eol_msg, str) or not eol_msg.strip():
            raise CatalogValidationError(
                f"{entry_id}: eol_warning release requires explicit eol_warning text"
            )

    limits = entry.get("known_limitations")
    if not isinstance(limits, list) or not limits:
        raise CatalogValidationError(
            f"{entry_id}: known_limitations must be a non-empty list"
        )

    min_gb = entry.get("minimum_media_gb")
    if not isinstance(min_gb, int) or min_gb <= 0:
        raise CatalogValidationError(f"{entry_id}: invalid minimum_media_gb")


def validate_catalog_data(data: dict[str, Any]) -> dict[str, Any]:
    """Validate parsed OS catalog structure and enforce ZIES anti-fabrication rules."""
    if not isinstance(data, dict):
        raise CatalogValidationError("catalog root must be an object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise CatalogValidationError(f"schema_version must equal {SCHEMA_VERSION}")
    entries = data.get("entries")
    if not isinstance(entries, list) or len(entries) < 8:
        raise CatalogValidationError("catalog must define at least 8 entries")

    seen_ids: set[str] = set()
    for entry in entries:
        _validate_entry(entry)
        entry_id = entry["id"]
        if entry_id in seen_ids:
            raise CatalogValidationError(f"duplicate catalog id: {entry_id}")
        seen_ids.add(entry_id)

    return {
        "valid": True,
        "schema_version": SCHEMA_VERSION,
        "entry_count": len(entries),
        "ids": sorted(seen_ids),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Phoenix OS image catalog.")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG_PATH)
    args = parser.parse_args(argv)
    try:
        raw = json.loads(args.catalog.read_text(encoding="utf-8"))
        summary = validate_catalog_data(raw)
    except (OSError, json.JSONDecodeError, CatalogValidationError) as exc:
        print(json.dumps({"valid": False, "error": str(exc)}, indent=2))
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
