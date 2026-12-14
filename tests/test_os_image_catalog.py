"""Tests for Wave 8 Trusted OS Image Catalog integrity and ZIES validation."""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import validate_os_image_catalog as catalog_validator  # noqa: E402


class TestOsImageCatalog(unittest.TestCase):
    def test_official_catalog_validates_cleanly(self) -> None:
        raw = json.loads(
            (REPO_ROOT / "catalog" / "os_image_catalog.json").read_text(
                encoding="utf-8"
            )
        )
        summary = catalog_validator.validate_catalog_data(raw)
        self.assertTrue(summary["valid"])
        for required_id in (
            "windows-11",
            "windows-10",
            "macos-installer",
            "ubuntu-desktop-lts",
            "chromeos-recovery",
            "chromeos-flex",
        ):
            self.assertIn(required_id, summary["ids"])

    def test_rejects_untrusted_http_url_and_placeholder_hash(self) -> None:
        base = json.loads(
            (REPO_ROOT / "catalog" / "os_image_catalog.json").read_text(
                encoding="utf-8"
            )
        )
        bad_url = copy.deepcopy(base)
        bad_url["entries"][0]["source_url"] = "http://mirror.example.com/win.iso"
        with self.assertRaises(catalog_validator.CatalogValidationError):
            catalog_validator.validate_catalog_data(bad_url)

        bad_hash = copy.deepcopy(base)
        bad_hash["entries"][0]["published_sha256"] = "0" * 64
        with self.assertRaises(catalog_validator.CatalogValidationError):
            catalog_validator.validate_catalog_data(bad_hash)

    def test_requires_eol_warning_when_status_is_eol_warning(self) -> None:
        base = json.loads(
            (REPO_ROOT / "catalog" / "os_image_catalog.json").read_text(
                encoding="utf-8"
            )
        )
        bad_eol = copy.deepcopy(base)
        for item in bad_eol["entries"]:
            if item["id"] == "windows-10":
                item["eol_warning"] = ""
        with self.assertRaises(catalog_validator.CatalogValidationError):
            catalog_validator.validate_catalog_data(bad_eol)


if __name__ == "__main__":
    unittest.main()
