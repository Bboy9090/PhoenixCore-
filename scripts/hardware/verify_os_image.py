#!/usr/bin/env python3
"""Verify an OS image against the verification mode its catalog entry declares.

Read-only. Never downloads or writes media; it only hashes a local file and,
for ChromeOS, reads Google's public recovery feed (or a supplied copy of it).

Modes (``checksum_verification_mode`` in catalog/os_image_catalog.json):

* ``official_publisher_manifest_or_user_supplied`` — the image SHA-256 must match
  either an operator-supplied SHA-256 or exactly one entry for the image's file
  name in a publisher checksum manifest (GNU ``<hash>  <name>`` or BSD
  ``SHA256 (<name>) = <hash>``). With a detached signature (or a clearsigned
  manifest) and keys the person trusted, the manifest's publisher signature is
  checked with gpgv (verify_manifest_signature.py); otherwise it is NOT checked
  here, and the receipt says so.
* ``chromeos_recovery_manifest`` — the exact board's newest Stable-channel entry
  is selected from Google's recovery feed (Flex uses board ``reven``). A ``.zip``
  must match the feed's size and SHA-1; an extracted ``.bin`` must match the
  feed's uncompressed size, which is weaker and reported as such.

* ``apple_signed_installer_bundle`` — macOS only. A ``.pkg`` must pass
  ``pkgutil --check-signature`` as "signed Apple Software"; an ``.app`` or
  ``.dmg`` must pass ``codesign --verify --strict`` with Apple's own
  "Software Signing" authority chained to "Apple Root CA" (``.app`` also needs
  ``spctl`` acceptance). Unsigned DMGs are reported unverified: verify the
  installer app inside instead.

A receipt with ``verified: false`` is never an authorization to write.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = "bws.os-image-verification/v1"
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CATALOG = ROOT / "catalog" / "os_image_catalog.json"
CHROMEOS_FEEDS = {
    "chromeos-flex": "https://dl.google.com/dl/edgedl/chromeos/recovery/cloudready_recovery2.json",
    "chromeos-recovery": "https://dl.google.com/dl/edgedl/chromeos/recovery/recovery2.json",
}
BOARD_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
CROS_FILE_RE = re.compile(r"^chromeos_[0-9.]+_([a-z0-9-]+)_recovery_")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
GNU_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
BSD_LINE = re.compile(r"^SHA256\s*\((.+)\)\s*=\s*([0-9a-fA-F]{64})\s*$")


class VerificationError(RuntimeError):
    """The request cannot be evaluated (bad input), as opposed to a mismatch."""


def canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def file_digests(path: Path) -> dict[str, Any]:
    sha256, sha1 = hashlib.sha256(), hashlib.sha1()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            sha256.update(chunk)
            sha1.update(chunk)
            size += len(chunk)
    return {"size_bytes": size, "sha256": sha256.hexdigest(), "sha1": sha1.hexdigest()}


def load_entry(catalog_path: Path, entry_id: str) -> dict[str, Any]:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    for entry in catalog.get("entries", []):
        if entry.get("id") == entry_id:
            return entry
    raise VerificationError(f"catalog entry {entry_id!r} not found")


# --- publisher manifest -------------------------------------------------------


def parse_manifest(text: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if match := BSD_LINE.match(line):
            pairs.append((match.group(1).strip(), match.group(2).lower()))
        elif match := GNU_LINE.match(line):
            pairs.append((match.group(2).strip().lstrip("./"), match.group(1).lower()))
    return pairs


def check_manifest_signature(
    manifest_bytes: bytes,
    signature: bytes | None,
    trusted_keys: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """None when there is nothing to check (no signature, not clearsigned).

    The signature covers the manifest's exact bytes, so these are never
    re-encoded from decoded text (which would turn CRLF into LF)."""
    clearsigned = b"-----BEGIN PGP SIGNED MESSAGE-----" in manifest_bytes
    if signature is None and not clearsigned:
        return None
    import verify_manifest_signature as vms

    keys = trusted_keys or []
    return vms.verify(
        manifest_bytes,
        signature,
        [Path(k["key_path"]) for k in keys],
        {str(k["fingerprint"]) for k in keys},
    )


def verify_publisher(
    image: Path,
    digests: dict[str, Any],
    sha256: str | None,
    manifest_text: str | bytes | None,
    manifest_signature: bytes | None = None,
    trusted_keys: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    # Keep the manifest's original bytes for the signature check and decode a
    # separate copy for reading the checksums.
    manifest_bytes = (
        manifest_text.encode("utf-8")
        if isinstance(manifest_text, str)
        else manifest_text
    )
    manifest_text = (
        manifest_bytes.decode("utf-8", errors="replace")
        if manifest_bytes is not None
        else None
    )
    if bool(sha256) == bool(manifest_text):
        raise VerificationError(
            "give exactly one of --sha256 or --manifest for this catalog entry"
        )
    if sha256:
        expected = sha256.strip().lower()
        if not HEX64.fullmatch(expected):
            raise VerificationError("--sha256 must be a 64-character hex digest")
        return {
            "method": "operator_supplied_sha256",
            "expected_sha256": expected,
            "verified": digests["sha256"] == expected,
            "manifest_signature_verified": None,
            "trust_note": "Matches only the hash the operator supplied; its source is the operator's responsibility.",
        }
    signature = check_manifest_signature(
        manifest_bytes or b"", manifest_signature, trusted_keys
    )
    if signature and signature["status"] == "bad-signature":
        raise VerificationError(
            "the checksum manifest was changed after the publisher signed it; do not use this image"
        )
    text = (
        signature["signed_text"]
        if signature and signature["verified"]
        else (manifest_text or "")
    )
    matches = {h for name, h in parse_manifest(text) if Path(name).name == image.name}
    if not matches:
        raise VerificationError(f"manifest has no SHA-256 entry for {image.name!r}")
    if len(matches) > 1:
        raise VerificationError(
            f"manifest lists conflicting SHA-256 values for {image.name!r}"
        )
    expected = matches.pop()
    signed = bool(signature and signature["verified"])
    return {
        "method": (
            "publisher_signed_manifest_sha256"
            if signed
            else "publisher_manifest_sha256"
        ),
        "expected_sha256": expected,
        "verified": digests["sha256"] == expected,
        "manifest_signature_verified": signed,
        "manifest_signature_status": signature["status"] if signature else "not-signed",
        "manifest_signer_fingerprint": (
            signature["signer_fingerprint"] if signature else None
        ),
        "trust_note": (
            "The checksum manifest's publisher signature was verified with a key you trusted ("
            + str(signature["signer_fingerprint"])
            + ")."
            if signed
            else "The checksum manifest's own signature was not verified"
            + (
                f" ({signature['status']})."
                if signature
                else " (no signature was given)."
            )
        ),
    }


# --- ChromeOS recovery feed ---------------------------------------------------


def board_of(file_name: str) -> str:
    match = CROS_FILE_RE.match(file_name.lower())
    return match.group(1) if match else ""


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) if part.isdigit() else 0 for part in str(version).split("."))


def select_chromeos_entry(
    entry_id: str, board: str | None, feed: list[dict[str, Any]]
) -> dict[str, Any]:
    if entry_id == "chromeos-flex":
        wanted = "reven"
    else:
        wanted = (board or "").strip().lower()
        if not BOARD_RE.fullmatch(wanted):
            raise VerificationError(
                "an exact Chromebook board name is required (e.g. hatch, dedede, octopus)"
            )
    candidates = [
        e
        for e in feed
        if board_of(str(e.get("file", ""))) == wanted
        and str(e.get("channel", "")).lower() == "stable"
    ]
    if not candidates:
        raise VerificationError(
            f"no Stable-channel image for board {wanted!r} in Google's recovery feed"
        )
    newest = max(version_key(e.get("version", "0")) for e in candidates)
    top = [e for e in candidates if version_key(e.get("version", "0")) == newest]
    if len({(e.get("url"), str(e.get("sha1", "")).lower()) for e in top}) != 1:
        raise VerificationError(
            f"ambiguous: several different Stable images for board {wanted!r}; refusing to guess"
        )
    chosen = top[0]
    if (
        not HEX40.fullmatch(str(chosen.get("sha1", "")).lower())
        or int(chosen.get("zipfilesize") or 0) <= 0
    ):
        raise VerificationError("feed entry has no usable SHA-1/size")
    if not str(chosen.get("url", "")).startswith("https://dl.google.com/"):
        raise VerificationError(
            f"unexpected download host in feed: {chosen.get('url')}"
        )
    return chosen


def fetch_feed(url: str) -> list[dict[str, Any]]:
    with urllib.request.urlopen(url, timeout=60) as response:
        return json.loads(response.read())


def verify_chromeos(
    image: Path, digests: dict[str, Any], chosen: dict[str, Any]
) -> dict[str, Any]:
    base = {
        "feed_file": chosen.get("file"),
        "feed_channel": chosen.get("channel"),
        "feed_version": chosen.get("version"),
        "feed_url": chosen.get("url"),
        "manifest_signature_verified": None,
    }
    if image.suffix.lower() == ".zip":
        expected_sha1 = str(chosen["sha1"]).lower()
        expected_size = int(chosen["zipfilesize"])
        return {
            **base,
            "method": "chromeos_feed_zip_sha1_and_size",
            "expected_sha1": expected_sha1,
            "expected_size_bytes": expected_size,
            "verified": digests["sha1"] == expected_sha1
            and digests["size_bytes"] == expected_size,
            "trust_note": "Archive matches Google's published size and SHA-1 over HTTPS from dl.google.com.",
        }
    expected_size = int(chosen.get("filesize") or 0)
    if expected_size <= 0:
        raise VerificationError(
            "feed entry has no uncompressed size to compare an extracted image against"
        )
    return {
        **base,
        "method": "chromeos_feed_extracted_size_only",
        "expected_size_bytes": expected_size,
        # A matching length is a diagnostic only: a corrupted image can keep its
        # size. Without a content digest from the feed it is never "verified".
        "size_matches_feed": digests["size_bytes"] == expected_size,
        "verified": False,
        "trust_note": (
            "Not verified: the feed publishes no checksum for an extracted image, only its size"
            + (
                " (which matches)."
                if digests["size_bytes"] == expected_size
                else " (which does not match)."
            )
            + " Verify the downloaded .zip instead for a cryptographic match."
        ),
    }


# --- Apple signed installers --------------------------------------------------


def run_tool(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _apple_first_party(details: str) -> bool:
    return (
        "Authority=Software Signing" in details and "Authority=Apple Root CA" in details
    )


def verify_apple(
    image: Path,
    run: Callable[[list[str]], tuple[int, str]],
    platform: str = sys.platform,
) -> dict[str, Any]:
    if platform != "darwin":
        raise VerificationError(
            "Apple installer signature verification requires macOS (pkgutil/codesign/spctl)"
        )
    suffix = image.suffix.lower()
    checks: list[dict[str, Any]] = []

    def record(cmd: list[str]) -> tuple[int, str]:
        code, out = run(cmd)
        checks.append({"command": " ".join(cmd[:-1] + [image.name]), "exit_code": code})
        return code, out

    if suffix == ".pkg":
        code, out = record(["pkgutil", "--check-signature", str(image)])
        verified = code == 0 and "signed Apple Software" in out
        method = "apple_pkgutil_signature"
    elif suffix in {".app", ".dmg"}:
        code, _ = record(
            ["codesign", "--verify", "--strict", "--deep", str(image)]
            if suffix == ".app"
            else ["codesign", "--verify", "--strict", str(image)]
        )
        _, details = record(["codesign", "-dvv", str(image)])
        verified = code == 0 and _apple_first_party(details)
        if suffix == ".app" and verified:
            spctl_code, _ = record(
                ["spctl", "--assess", "--type", "execute", str(image)]
            )
            verified = spctl_code == 0
        method = "apple_codesign_first_party"
    else:
        raise VerificationError(
            "Apple installer verification accepts .pkg, .app or .dmg"
        )
    return {
        "method": method,
        "verified": verified,
        "tool_checks": checks,
        "manifest_signature_verified": verified,
        "trust_note": (
            "Apple first-party signature verified by the macOS tools on this host."
            if verified
            else "Not verified as an Apple-signed installer. For an unsigned DMG, mount it and verify the installer app inside."
        ),
    }


# --- entry point --------------------------------------------------------------


def verify(
    *,
    entry: dict[str, Any],
    image: Path,
    sha256: str | None = None,
    manifest_text: str | bytes | None = None,
    manifest_signature: bytes | None = None,
    trusted_keys: list[dict[str, Any]] | None = None,
    board: str | None = None,
    feed_loader: Callable[[str], list[dict[str, Any]]] = fetch_feed,
    tool_runner: Callable[[list[str]], tuple[int, str]] = run_tool,
    platform: str = sys.platform,
) -> dict[str, Any]:
    mode = entry.get("checksum_verification_mode")
    is_app_bundle = (
        mode == "apple_signed_installer_bundle"
        and image.is_dir()
        and image.suffix.lower() == ".app"
    )
    if not (image.is_file() or is_app_bundle):
        raise VerificationError("image does not exist or is not a regular file")
    containers = {str(c).upper() for c in entry.get("expected_container_types", [])}
    suffix = image.suffix.lower().lstrip(".").upper()
    digests = (
        {"size_bytes": None, "sha256": None, "sha1": None}
        if is_app_bundle
        else file_digests(image)
    )

    if mode == "official_publisher_manifest_or_user_supplied":
        result = verify_publisher(
            image, digests, sha256, manifest_text, manifest_signature, trusted_keys
        )
    elif mode == "chromeos_recovery_manifest":
        feed_url = CHROMEOS_FEEDS.get(str(entry.get("id")))
        if not feed_url:
            raise VerificationError(
                f"no ChromeOS feed known for catalog entry {entry.get('id')!r}"
            )
        chosen = select_chromeos_entry(str(entry["id"]), board, feed_loader(feed_url))
        result = verify_chromeos(image, digests, chosen)
    elif mode == "apple_signed_installer_bundle":
        result = verify_apple(image, tool_runner, platform)
    else:
        raise VerificationError(f"unsupported checksum_verification_mode {mode!r}")

    published = entry.get("published_sha256")
    if (
        published
        and result.get("method") != "operator_supplied_sha256"
        and digests["sha256"] != published
    ):
        result["verified"] = False
        result["trust_note"] += " The catalog's pinned SHA-256 does not match."

    container_note = None
    allowed_extra = {
        "chromeos_recovery_manifest": {"ZIP", "BIN"},
        "apple_signed_installer_bundle": {"PKG", "APP"},
    }
    if suffix not in containers and suffix not in allowed_extra.get(str(mode), set()):
        container_note = f"file type .{suffix.lower()} is not one of the entry's expected containers {sorted(containers)}"

    receipt = {
        "schema_version": SCHEMA_VERSION,
        "checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "catalog_entry_id": entry.get("id"),
        "catalog_entry_name": entry.get("name"),
        "checksum_verification_mode": mode,
        "image_path": str(image.resolve()),
        "image_name": image.name,
        "image_size_bytes": digests["size_bytes"],
        "image_sha256": digests["sha256"],
        "container_warning": container_note,
        "authenticity_claim": (
            (
                "publisher-signed-checksum"
                if result.get("manifest_signature_verified")
                else "checksum-match-only"
            )
            if result["verified"]
            else "not-verified"
        ),
        "bootability_claim": "none",
        **result,
    }
    receipt["receipt_sha256"] = hashlib.sha256(canonical_json(receipt)).hexdigest()
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--catalog-entry", required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--sha256")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--board")
    parser.add_argument(
        "--feed-json",
        type=Path,
        help="use a saved copy of the ChromeOS feed instead of fetching",
    )
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument(
        "--receipt-only",
        action="store_true",
        help="exit 0 whenever a receipt is produced (for the desktop bridge)",
    )
    args = parser.parse_args()

    entry = load_entry(args.catalog, args.catalog_entry)
    loader = (
        (lambda _url: json.loads(args.feed_json.read_text(encoding="utf-8")))
        if args.feed_json
        else fetch_feed
    )
    receipt = verify(
        entry=entry,
        image=args.image,
        sha256=args.sha256,
        manifest_text=(args.manifest.read_bytes() if args.manifest else None),
        board=args.board,
        feed_loader=loader,
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["verified"] or args.receipt_only else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (VerificationError, OSError, ValueError) as exc:
        print(f"OS_IMAGE_VERIFICATION_BLOCKED: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
