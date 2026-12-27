#!/usr/bin/env python3
"""Verify a publisher's signed checksum manifest with keys the person trusted.

Publishers sign their checksum files: Ubuntu `SHA256SUMS` + `SHA256SUMS.gpg`
(detached), Debian `SHA512SUMS` + `SHA512SUMS.sign` (detached), Fedora
`*-CHECKSUM` (clearsigned). This module checks such a signature with `gpgv`
against a keyring built only from public keys the person explicitly trusted
(by fingerprint). No key is trusted by default and no fingerprint is built in.

Accepted only when gpgv reports VALIDSIG for a trusted primary key or subkey
and no BADSIG/ERRSIG/EXPKEYSIG/REVKEYSIG/EXPSIG. For clearsigned manifests
only the text gpgv confirms as signed is returned, so lines outside the
signed block cannot be smuggled in. Without gpgv on the host the result says
so; it never passes silently.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

BAD_STATUS = ("BADSIG", "ERRSIG", "EXPKEYSIG", "REVKEYSIG", "EXPSIG", "NO_PUBKEY")


class SignatureError(RuntimeError):
    pass


def gpg_tool(name: str) -> str | None:
    found = shutil.which(name)
    if not found and os.name == "nt":
        for base in (
            os.environ.get("ProgramFiles(x86)"),
            os.environ.get("ProgramFiles"),
        ):
            if base:
                candidate = Path(base) / "GnuPG" / "bin" / f"{name}.exe"
                if candidate.is_file():
                    return str(candidate)
    return found


def _run(
    cmd: list[str], home: Path, stdin: bytes | None = None
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["GNUPGHOME"] = str(home)
    return subprocess.run(cmd, input=stdin, capture_output=True, env=env, timeout=60)


def key_fingerprints(key_file: Path) -> dict[str, Any]:
    """Primary and subkey fingerprints and user ids of a public key file (nothing is imported anywhere)."""
    gpg = gpg_tool("gpg")
    if not gpg:
        raise SignatureError("GnuPG (gpg) is not installed on this computer")
    with tempfile.TemporaryDirectory(prefix="arcwyre-gpg-") as home:
        os.chmod(home, 0o700)
        proc = _run(
            [
                gpg,
                "--batch",
                "--with-colons",
                "--import-options",
                "show-only",
                "--import",
                str(key_file),
            ],
            Path(home),
        )
    if proc.returncode != 0:
        raise SignatureError(
            f"not a readable OpenPGP public key: {proc.stderr.decode(errors='replace').strip()[:200]}"
        )
    primary, subkeys, uids, current = None, [], [], None
    for line in proc.stdout.decode(errors="replace").splitlines():
        fields = line.split(":")
        if fields[0] in ("pub", "sub"):
            current = fields[0]
        elif fields[0] == "sec":
            raise SignatureError(
                "this file contains a secret key; only public keys can be trusted"
            )
        elif fields[0] == "fpr" and len(fields) > 9:
            if current == "pub" and primary is None:
                primary = fields[9].upper()
            elif current == "sub":
                subkeys.append(fields[9].upper())
        elif fields[0] == "uid" and len(fields) > 9:
            uids.append(fields[9])
    if not primary:
        raise SignatureError("no public key found in the file")
    return {"fingerprint": primary, "subkeys": subkeys, "user_ids": uids}


def cleartext_body(manifest: bytes) -> bytes:
    """The signed text of a single OpenPGP cleartext-signed message (RFC 4880 section 7).

    Everything outside the signed block is dropped; more than one signed block
    is refused, so the text returned is exactly what one signature covers.
    """
    text = manifest.decode("utf-8", errors="strict").replace("\r\n", "\n")
    if (
        text.count("-----BEGIN PGP SIGNED MESSAGE-----") != 1
        or text.count("-----BEGIN PGP SIGNATURE-----") != 1
    ):
        raise SignatureError("expected exactly one clearsigned block")
    after = text.split("-----BEGIN PGP SIGNED MESSAGE-----\n", 1)[1]
    headers, _, rest = after.partition("\n\n")
    if any(not line.startswith("Hash:") for line in headers.splitlines() if line):
        raise SignatureError("unexpected armor header in the clearsigned block")
    body = rest.split("\n-----BEGIN PGP SIGNATURE-----", 1)[0]
    lines = [line[2:] if line.startswith("- ") else line for line in body.split("\n")]
    return ("\n".join(lines) + "\n").encode("utf-8")


def verify(
    manifest: bytes,
    signature: bytes | None,
    trusted_key_files: list[Path],
    trusted_fingerprints: set[str],
) -> dict[str, Any]:
    """Return {'verified', 'signer_fingerprint', 'signed_text', ...}. signature=None means clearsigned."""
    gpg, gpgv = gpg_tool("gpg"), gpg_tool("gpgv")
    if not gpg or not gpgv:
        return {
            "verified": False,
            "status": "gpgv-unavailable",
            "signer_fingerprint": None,
            "signed_text": None,
            "note": "GnuPG is not installed, so the publisher's signature could not be checked.",
        }
    if not trusted_key_files:
        return {
            "verified": False,
            "status": "no-trusted-keys",
            "signer_fingerprint": None,
            "signed_text": None,
            "note": "No publisher key is trusted yet; import the publisher's key to check its signature.",
        }
    wanted = {f.upper().replace(" ", "") for f in trusted_fingerprints}
    with tempfile.TemporaryDirectory(prefix="arcwyre-gpgv-") as raw:
        home = Path(raw)
        os.chmod(home, 0o700)
        for key in trusted_key_files:
            imported = _run([gpg, "--batch", "--import", str(key)], home)
            if imported.returncode != 0:
                raise SignatureError(f"trusted key {key.name} could not be loaded")
        keyring = home / "trusted.gpg"
        exported = _run(
            [gpg, "--batch", "--yes", "--export", "--output", str(keyring)], home
        )
        if exported.returncode != 0 or not keyring.exists():
            raise SignatureError("could not build the trusted keyring")
        data = home / "manifest"
        data.write_bytes(manifest)
        if signature is None:
            try:
                body = cleartext_body(manifest)
            except (SignatureError, UnicodeDecodeError) as error:
                return {
                    "verified": False,
                    "status": "invalid",
                    "signer_fingerprint": None,
                    "signed_text": None,
                    "note": f"clearsigned manifest is malformed: {error}",
                }
            cmd = [gpgv, "--status-fd", "1", "--keyring", str(keyring), str(data)]
        else:
            body = manifest
            sig = home / "manifest.sig"
            sig.write_bytes(signature)
            cmd = [
                gpgv,
                "--status-fd",
                "1",
                "--keyring",
                str(keyring),
                str(sig),
                str(data),
            ]
        proc = _run(cmd, home)
        status = proc.stdout.decode(errors="replace").splitlines()
        signed_text = body if proc.returncode == 0 else None

    def has(tag: str) -> bool:
        return any(line.startswith(f"[GNUPG:] {tag}") for line in status)

    bad = [
        line
        for line in status
        if any(line.startswith(f"[GNUPG:] {b}") for b in BAD_STATUS)
    ]
    valid = [line.split() for line in status if line.startswith("[GNUPG:] VALIDSIG")]
    signer = None
    for fields in valid:
        signing, primary = fields[2].upper(), fields[-1].upper()
        if signing in wanted or primary in wanted:
            signer = primary
    ok = proc.returncode == 0 and not bad and signer is not None
    if ok:
        state = "valid"
    elif has("BADSIG"):
        state = "bad-signature"  # the manifest was changed after signing
    elif has("EXPKEYSIG") or has("REVKEYSIG") or has("EXPSIG"):
        state = "expired-or-revoked"
    elif has("NO_PUBKEY") or (valid and signer is None):
        state = "untrusted-signer"
    else:
        state = "invalid"
    return {
        "verified": ok,
        "status": state,
        "signer_fingerprint": signer,
        "signed_text": (
            signed_text.decode("utf-8", errors="replace")
            if ok and signed_text is not None
            else None
        ),
        "gpg_status": [
            line.replace("[GNUPG:] ", "")
            for line in status
            if not line.startswith("[GNUPG:] NEWSIG")
        ][:12],
        "note": (
            "Publisher signature verified with a key you trusted."
            if ok
            else "The manifest signature did not verify with any key you trusted."
        ),
    }


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fingerprint-of", type=Path, help="print the fingerprint of a public key file"
    )
    args = parser.parse_args()
    if args.fingerprint_of:
        try:
            print(json.dumps({"ok": True, **key_fingerprints(args.fingerprint_of)}))
        except SignatureError as error:
            print(json.dumps({"ok": False, "error": str(error)}))
            sys.exit(2)
