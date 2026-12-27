#!/usr/bin/env python3
"""ARCWYRE Drive image library: resumable downloads, local cache, verification.

Trust comes from verification, not from where a file was downloaded:
publishers spread images across many mirrors, so any HTTPS URL may be used,
but an image only becomes ``verified`` after verify_os_image.py checks it with
its catalog entry's mode (publisher SHA-256 / manifest, Google's ChromeOS feed,
or Apple's installer signature). The desktop only offers verified images to
Media Builder. Nothing here writes to a disk other than the library folder.

Commands (each prints one JSON object as its last line):
  download --library DIR --catalog-entry ID --url URL [--manifest-url URL]
           [--signature-url URL] [--sha256 HEX] [--board BOARD] [--file-name NAME]
           [--progress-file F]
  verify   --library DIR --item ID [--sha256 HEX] [--manifest F] [--signature F]
           [--board BOARD]
  trust-key  --library DIR --key FILE --label TEXT --confirm "TRUST <FINGERPRINT>"
  list-keys  --library DIR
  remove-key --library DIR --fingerprint FPR

A publisher's signed checksum manifest is checked only against keys trusted
with trust-key; no key is trusted by default.
  list     --library DIR [--rehash]
  remove   --library DIR --item ID
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_os_image  # noqa: E402

SCHEMA = "bws.image-library/v1"
DEFAULT_MAX_BYTES = 24 * 1024**3
MAX_MANIFEST_BYTES = 1024 * 1024
CHUNK = 1024 * 1024
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,199}$")
ITEM_RE = re.compile(r"^img-[0-9a-f]{16}$")
EXTRA_SUFFIXES = {
    "chromeos_recovery_manifest": {"zip", "bin"},
    "apple_signed_installer_bundle": {"pkg"},
}
LOCAL_HTTP_ENV = "ARCWYRE_LIBRARY_ALLOW_LOCAL_HTTP"


class LibraryError(RuntimeError):
    """Refusal or failure that the desktop shows to the user."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ─── URL policy ──────────────────────────────────────────────────────────────


def check_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    local_http = (
        os.environ.get(LOCAL_HTTP_ENV) == "1"
        and parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost"}
    )
    if parsed.scheme != "https" and not local_http:
        raise LibraryError(
            "insecure_url", f"Only https:// downloads are allowed ({url!r})."
        )
    if not parsed.hostname or parsed.username or parsed.password:
        raise LibraryError(
            "bad_url", "The download URL must name a host and contain no credentials."
        )
    return url.strip()


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 10

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = urllib.request.build_opener(SafeRedirect)


def safe_file_name(name: str, entry: dict[str, Any], explicit: bool = False) -> str:
    decoded = urllib.parse.unquote(name).replace("\\", "/")
    if explicit and "/" in decoded:
        raise LibraryError("bad_file_name", "The file name must not contain folders.")
    base = decoded.rsplit("/", 1)[-1].strip()
    if not NAME_RE.match(base) or ".." in base:
        raise LibraryError(
            "bad_file_name",
            f"Unsafe or unsupported file name {base!r}. Use letters, digits, dots, dashes and underscores.",
        )
    suffix = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    allowed = {str(c).lower() for c in entry.get("expected_container_types", [])}
    allowed |= EXTRA_SUFFIXES.get(str(entry.get("checksum_verification_mode")), set())
    if suffix not in allowed:
        raise LibraryError(
            "unexpected_file_type",
            f".{suffix or '?'} is not an expected file type for {entry.get('name')} ({', '.join(sorted(allowed))}).",
        )
    return base


# ─── Library storage ─────────────────────────────────────────────────────────


class Library:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.images = self.root / "images"
        self.partial = self.root / "partial"
        self.manifests = self.root / "manifests"
        self.index_path = self.root / "index.json"
        for directory in (self.root, self.images, self.partial, self.manifests):
            directory.mkdir(parents=True, exist_ok=True)

    def contained(self, path: Path) -> Path:
        resolved = path.resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise LibraryError(
                "outside_library", "Path escapes the image library folder."
            )
        return resolved

    def load(self) -> dict[str, Any]:
        if not self.index_path.exists():
            return {"schema": SCHEMA, "items": []}
        data = json.loads(self.index_path.read_text(encoding="utf-8"))
        if data.get("schema") != SCHEMA or not isinstance(data.get("items"), list):
            raise LibraryError(
                "bad_index", "The image library index is not recognised."
            )
        return data

    def save(self, data: dict[str, Any]) -> None:
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.index_path)

    def lock(self):
        return _Lock(self.root / ".lock")

    def find(self, data: dict[str, Any], item_id: str) -> dict[str, Any]:
        if not ITEM_RE.match(item_id):
            raise LibraryError("bad_item", "Unknown library item.")
        for item in data["items"]:
            if item.get("id") == item_id:
                return item
        raise LibraryError("unknown_item", f"No library item {item_id}.")


def _pid_alive(pid: int) -> bool:
    """Whether a process with this id is running on this machine."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            # Access denied still means the process exists.
            return ctypes.GetLastError() == 5
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class _Lock:
    def __init__(self, path: Path):
        self.path = path
        self.content = b""

    def _owner_gone(self) -> bool:
        """A lock is broken only when its owner process is no longer running.
        Age alone is no evidence: verifying a large image takes a long time.
        A lock whose owner cannot be read falls back to a 10-minute age."""
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace").split()
            pid = int(text[0]) if text else 0
        except (OSError, ValueError):
            pid = 0
        if pid > 0:
            return not _pid_alive(pid)
        try:
            return time.time() - self.path.stat().st_mtime > 600
        except FileNotFoundError:
            return False

    def __enter__(self):
        deadline = time.time() + 30
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                # The desktop passes a per-download token so that, if it has to
                # stop a download, it can remove this lock (and only this one).
                token = os.environ.get("ARCWYRE_LIBRARY_LOCK_TOKEN", "")
                self.content = f"{os.getpid()} {token}".strip().encode()
                os.write(self.fd, self.content)
                return self
            except FileExistsError:
                if self._owner_gone():
                    self.path.unlink(missing_ok=True)  # left by a crashed run
                    continue
                if time.time() > deadline:
                    raise LibraryError(
                        "library_busy", "The image library is busy; try again."
                    )
                time.sleep(0.2)

    def __exit__(self, *exc):
        os.close(self.fd)
        # Remove the lock only if it is still the one this process wrote.
        try:
            if self.path.read_bytes() == self.content:
                self.path.unlink(missing_ok=True)
        except FileNotFoundError:
            pass


# ─── Download ────────────────────────────────────────────────────────────────


class Progress:
    def __init__(self, path: Path | None):
        self.path = path
        self.last = 0.0
        self.state: dict[str, Any] = {
            "schema": "bws.image-library-progress/v1",
            "state": "starting",
            "downloaded_bytes": 0,
            "total_bytes": None,
            "started_at": now_iso(),
        }

    def update(self, force: bool = False, **fields: Any) -> None:
        self.state.update(fields)
        if not self.path or (not force and time.time() - self.last < 0.5):
            return
        self.last = time.time()
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        os.replace(tmp, self.path)


def _parse_content_range(value: str | None) -> tuple[int, int, int | None] | None:
    match = re.match(r"^bytes (\d+)-(\d+)/(\d+|\*)$", (value or "").strip())
    if not match:
        return None
    total = None if match.group(3) == "*" else int(match.group(3))
    return int(match.group(1)), int(match.group(2)), total


def fetch_small_bytes(url: str, limit: int = MAX_MANIFEST_BYTES) -> bytes:
    check_url(url)
    with OPENER.open(
        urllib.request.Request(
            url, headers={"User-Agent": "ARCWYRE-Drive-ImageLibrary/1"}
        ),
        timeout=60,
    ) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise LibraryError(
            "manifest_too_large",
            "The checksum manifest or signature is larger than 1 MiB.",
        )
    return data


def trusted_keys(lib: "Library") -> list[dict[str, Any]]:
    index = lib.root / "publisher-keys" / "index.json"
    if not index.exists():
        return []
    keys = json.loads(index.read_text(encoding="utf-8"))
    return [
        dict(k, key_path=str(lib.contained(lib.root / k["key_file"]))) for k in keys
    ]


def download_to_partial(
    url: str, part: Path, meta_path: Path, max_bytes: int, progress: Progress
) -> tuple[str, int, str]:
    """Download or resume into ``part``. Returns (final_url, size, sha256)."""
    meta: dict[str, Any] = {}
    if part.exists() and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except ValueError:
            meta = {}
        if meta.get("url") != url:
            meta = {}
    if not meta:
        part.unlink(missing_ok=True)
    existing = part.stat().st_size if part.exists() else 0

    headers = {
        "User-Agent": "ARCWYRE-Drive-ImageLibrary/1",
        "Accept-Encoding": "identity",
    }
    if existing:
        headers["Range"] = f"bytes={existing}-"
        validator = meta.get("etag") or meta.get("last_modified")
        if validator:
            headers["If-Range"] = validator
    request = urllib.request.Request(url, headers=headers)
    try:
        response = OPENER.open(request, timeout=60)
    except urllib.error.HTTPError as error:
        if error.code == 416 and existing and meta.get("total") == existing:
            return meta.get("final_url", url), existing, _hash_file(part)
        if error.code == 416:
            part.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            raise LibraryError(
                "resume_rejected",
                "The server refused to resume; start the download again.",
            ) from error
        raise LibraryError(
            "http_error", f"The server answered HTTP {error.code}."
        ) from error

    with response:
        final_url = response.geturl()
        check_url(final_url)
        status = response.status
        hasher = hashlib.sha256()
        if status == 206 and existing:
            content_range = _parse_content_range(response.headers.get("Content-Range"))
            if not content_range or content_range[0] != existing:
                raise LibraryError(
                    "bad_range", "The server resumed from the wrong position."
                )
            total = content_range[2]
            if meta.get("total") and total and meta["total"] != total:
                raise LibraryError(
                    "file_changed",
                    "The file on the server changed size since the download started; start again.",
                )
            with part.open("rb") as handle:
                for block in iter(lambda: handle.read(CHUNK), b""):
                    hasher.update(block)
            mode = "ab"
        elif status == 200:
            existing = 0
            length = response.headers.get("Content-Length")
            total = int(length) if length and length.isdigit() else None
            mode = "wb"
        else:
            raise LibraryError("http_error", f"Unexpected HTTP {status}.")

        if total is not None and total > max_bytes:
            raise LibraryError(
                "too_large",
                f"The file is {total} bytes, larger than the {max_bytes}-byte limit.",
            )
        meta = {
            "url": url,
            "final_url": final_url,
            "etag": response.headers.get("ETag"),
            "last_modified": response.headers.get("Last-Modified"),
            "total": total,
        }
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        received = existing
        progress.update(
            force=True,
            state="downloading",
            downloaded_bytes=received,
            total_bytes=total,
            final_url=final_url,
        )
        with part.open(mode) as out:
            while True:
                try:
                    block = response.read(CHUNK)
                except (OSError, urllib.error.URLError) as error:
                    raise LibraryError(
                        "interrupted",
                        f"Download interrupted after {received} bytes; it can resume. ({error})",
                    ) from error
                if not block:
                    break
                received += len(block)
                if received > max_bytes or (total is not None and received > total):
                    raise LibraryError(
                        "too_large", "The server sent more data than announced."
                    )
                out.write(block)
                hasher.update(block)
                progress.update(downloaded_bytes=received)
        if total is not None and received != total:
            raise LibraryError(
                "interrupted",
                f"Download stopped at {received} of {total} bytes; it can resume.",
            )
        return final_url, received, hasher.hexdigest()


def _hash_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _item_id(entry_id: str, sha256: str) -> str:
    return "img-" + hashlib.sha256(f"{entry_id}|{sha256}".encode()).hexdigest()[:16]


def _verify_item(
    lib: Library,
    item: dict[str, Any],
    entry: dict[str, Any],
    sha256: str | None,
    manifest_text: str | bytes | None,
    board: str | None,
    signature: bytes | None = None,
) -> dict[str, Any]:
    image = lib.contained(lib.root / item["path"])
    before = image.stat()
    try:
        receipt = verify_os_image.verify(
            entry=entry,
            image=image,
            sha256=sha256,
            manifest_text=manifest_text,
            board=board,
            manifest_signature=signature,
            trusted_keys=trusted_keys(lib),
        )
    except (verify_os_image.VerificationError, OSError, ValueError) as error:
        # OSError covers an unreachable checksum or recovery feed.
        item["status"] = "failed"
        item["verification"] = {
            "verified": False,
            "error": str(error),
            "checked_at": now_iso(),
        }
        return item
    item["status"] = "verified" if receipt.get("verified") else "failed"
    item["verification"] = receipt
    if receipt.get("verified") and receipt.get("method") == "operator_supplied_sha256":
        # Kept apart from the receipt (which a later failure replaces) so
        # "Verify again" can re-check against the same published checksum.
        item["operator_sha256"] = receipt.get("expected_sha256")
    after = image.stat()
    unchanged = (before.st_size, before.st_mtime_ns) == (
        after.st_size,
        after.st_mtime_ns,
    )
    if receipt.get("verified") and not unchanged:
        # The file changed while it was being read: the receipt covers no one
        # version of it.
        item["status"] = "failed"
        item["verification"] = {
            "verified": False,
            "error": "the file changed while it was being verified",
            "checked_at": now_iso(),
        }
    elif receipt.get("verified") and receipt.get("image_sha256") != item.get("sha256"):
        # Newly verified contents: record their fingerprint and identity, so the
        # next listing compares against what was actually verified.
        item["sha256"] = receipt["image_sha256"]
        item["size_bytes"] = after.st_size
        item["mtime_ns"] = after.st_mtime_ns
        item["id"] = _item_id(item["catalog_entry_id"], item["sha256"])
    return item


def cmd_download(args: argparse.Namespace) -> dict[str, Any]:
    lib = Library(args.library)
    entry = verify_os_image.load_entry(args.catalog, args.catalog_entry)
    url = check_url(args.url)
    if args.file_name:
        name = safe_file_name(args.file_name, entry, explicit=True)
    else:
        name = safe_file_name(urllib.parse.urlparse(url).path, entry)
    key = hashlib.sha256(f"{entry['id']}|{url}|{name}".encode()).hexdigest()[:16]
    part = lib.partial / f"{key}.part"
    meta_path = lib.partial / f"{key}.json"
    progress = Progress(args.progress_file)
    progress.update(
        force=True, state="starting", catalog_entry_id=entry["id"], file_name=name
    )
    try:
        final_url, size, sha = download_to_partial(
            url, part, meta_path, args.max_bytes, progress
        )
    except LibraryError as error:
        progress.update(
            force=True,
            state="interrupted" if error.code == "interrupted" else "failed",
            error=str(error),
        )
        raise

    manifest_text = None
    manifest_rel = None
    signature = None
    signature_rel = None
    if args.manifest_url:
        # Bytes, exactly as published: a detached signature covers them.
        manifest_text = fetch_small_bytes(args.manifest_url)
    if args.signature_url:
        if not args.manifest_url:
            raise LibraryError(
                "signature_without_manifest",
                "A signature URL needs the checksum manifest URL it signs.",
            )
        signature = fetch_small_bytes(args.signature_url)

    progress.update(force=True, state="verifying", downloaded_bytes=size)
    with lib.lock():
        data = lib.load()
        item_id = _item_id(entry["id"], sha)
        dest_dir = lib.images / entry["id"]
        dest_dir.mkdir(parents=True, exist_ok=True)
        # Paths that other library items point at. A file one of them owns is
        # never reused, even when its bytes now match this download, so
        # removing that item can never delete this one's image.
        owned = {i.get("path") for i in data["items"] if i.get("id") != item_id}

        def taken(candidate: Path) -> bool:
            rel = str(candidate.relative_to(lib.root))
            if rel in owned:
                return True
            return candidate.exists() and _hash_file(candidate) != sha

        dest = lib.contained(dest_dir / name)
        if taken(dest):
            # Another version with the same publisher file name is cached. Keep
            # the original name (publisher checksum lists match on it) and put
            # this version in a folder named after its own hash.
            folder = sha[:12]
            attempt = 1
            while True:
                version_dir = lib.contained(dest_dir / folder)
                version_dir.mkdir(exist_ok=True)
                dest = lib.contained(version_dir / name)
                if not taken(dest):
                    break
                attempt += 1
                folder = f"{sha[:12]}-{attempt}"
        os.replace(part, dest)
        meta_path.unlink(missing_ok=True)
        if manifest_text is not None:
            manifest_path = lib.manifests / f"{item_id}.txt"
            manifest_path.write_bytes(manifest_text)
            manifest_rel = str(manifest_path.relative_to(lib.root))
        if signature is not None:
            signature_path = lib.manifests / f"{item_id}.sig"
            signature_path.write_bytes(signature)
            signature_rel = str(signature_path.relative_to(lib.root))
        stat = dest.stat()
        item = {
            "id": item_id,
            "catalog_entry_id": entry["id"],
            "catalog_entry_name": entry.get("name"),
            "file_name": dest.name,
            "path": str(dest.relative_to(lib.root)),
            "size_bytes": size,
            "sha256": sha,
            "mtime_ns": stat.st_mtime_ns,
            "source_url": url,
            "final_url": final_url,
            "manifest_url": args.manifest_url,
            "manifest_path": manifest_rel,
            "signature_url": args.signature_url,
            "signature_path": signature_rel,
            "downloaded_at": now_iso(),
            # Kept so "Verify again" can check a ChromeOS image for the same board.
            "board": args.board,
            "status": "unverified",
        }
        # Record the finished download before verifying it: if verification is
        # interrupted or its feed is unreachable, the image is still listed.
        replaced = [i for i in data["items"] if i.get("id") == item_id]
        data["items"] = [i for i in data["items"] if i.get("id") != item_id] + [item]
        lib.save(data)
        # The same contents saved earlier under another name would otherwise be
        # left on disk with no entry to remove it by.
        still_listed = {i.get("path") for i in data["items"]}
        for old in replaced:
            if old.get("path") and old["path"] not in still_listed:
                try:
                    lib.contained(lib.root / old["path"]).unlink(missing_ok=True)
                except LibraryError:
                    pass
        if not args.no_verify:
            _verify_item(
                lib, item, entry, args.sha256, manifest_text, args.board, signature
            )
            lib.save(data)
    progress.update(force=True, state="done", status=item["status"], item_id=item_id)
    return {"ok": True, "item": item}


def cmd_trust_key(args: argparse.Namespace) -> dict[str, Any]:
    import verify_manifest_signature as vms

    lib = Library(args.library)
    key_file = Path(args.key)
    if not key_file.is_file() or key_file.stat().st_size > 256 * 1024:
        raise LibraryError("bad_key", "Choose a public key file (at most 256 KiB).")
    try:
        info = vms.key_fingerprints(key_file)
    except vms.SignatureError as error:
        raise LibraryError("bad_key", str(error)) from error
    if args.confirm.strip() != f"TRUST {info['fingerprint']}":
        raise LibraryError(
            "confirmation",
            f"Type TRUST {info['fingerprint']} to trust this key ({'; '.join(info['user_ids'][:2])}).",
        )
    label = args.label.strip()
    if not label or len(label) > 80 or any(ord(c) < 32 for c in label):
        raise LibraryError(
            "bad_label", "Give the key a short name (at most 80 characters)."
        )
    folder = lib.root / "publisher-keys"
    folder.mkdir(exist_ok=True)
    with lib.lock():
        index = folder / "index.json"
        keys = json.loads(index.read_text(encoding="utf-8")) if index.exists() else []
        if any(k["fingerprint"] == info["fingerprint"] for k in keys):
            raise LibraryError(
                "already_trusted", f"Key {info['fingerprint']} is already trusted."
            )
        stored = folder / f"{info['fingerprint']}.asc"
        stored.write_bytes(key_file.read_bytes())
        entry = {
            "fingerprint": info["fingerprint"],
            "subkeys": info["subkeys"],
            "user_ids": info["user_ids"],
            "label": label,
            "key_file": str(stored.relative_to(lib.root)),
            "trusted_at": now_iso(),
        }
        keys.append(entry)
        tmp = index.with_suffix(".tmp")
        tmp.write_text(json.dumps(keys, indent=2), encoding="utf-8")
        os.replace(tmp, index)
    return {"ok": True, "key": entry}


def cmd_list_keys(args: argparse.Namespace) -> dict[str, Any]:
    lib = Library(args.library)
    return {
        "ok": True,
        "keys": [
            {k: v for k, v in key.items() if k != "key_path"}
            for key in trusted_keys(lib)
        ],
    }


def cmd_remove_key(args: argparse.Namespace) -> dict[str, Any]:
    lib = Library(args.library)
    index = lib.root / "publisher-keys" / "index.json"
    with lib.lock():
        keys = json.loads(index.read_text(encoding="utf-8")) if index.exists() else []
        keep = [k for k in keys if k["fingerprint"] != args.fingerprint.upper()]
        if len(keep) == len(keys):
            raise LibraryError("not_found", "No such trusted key.")
        for gone in (k for k in keys if k not in keep):
            lib.contained(lib.root / gone["key_file"]).unlink(missing_ok=True)
        tmp = index.with_suffix(".tmp")
        tmp.write_text(json.dumps(keep, indent=2), encoding="utf-8")
        os.replace(tmp, index)
    return {"ok": True, "removed": args.fingerprint.upper()}


def cmd_verify(args: argparse.Namespace) -> dict[str, Any]:
    lib = Library(args.library)
    with lib.lock():
        data = lib.load()
        item = lib.find(data, args.item)
        entry = verify_os_image.load_entry(args.catalog, item["catalog_entry_id"])
        manifest_text = None
        if args.manifest:
            manifest_text = Path(args.manifest).read_bytes()
        elif item.get("manifest_path") and not args.sha256:
            # An explicitly supplied SHA-256 replaces the cached checksum list
            # (verify_publisher accepts exactly one of the two).
            manifest_text = lib.contained(lib.root / item["manifest_path"]).read_bytes()
        signature = None
        if args.signature:
            signature = Path(args.signature).read_bytes()
        elif item.get("signature_path") and not args.manifest:
            signature = lib.contained(lib.root / item["signature_path"]).read_bytes()
        sha256 = args.sha256
        if not sha256 and manifest_text is None:
            # Re-check against the checksum this image was verified with.
            previous = item.get("verification") or {}
            sha256 = item.get("operator_sha256") or (
                previous.get("expected_sha256")
                if previous.get("method") == "operator_supplied_sha256"
                else None
            )
        board = args.board or item.get("board")
        if args.board:
            item["board"] = args.board
        _verify_item(lib, item, entry, sha256, manifest_text, board, signature)
        # A re-identified item replaces any older record of the same contents;
        # files only the replaced records pointed at are removed with them.
        replaced = [
            i for i in data["items"] if i is not item and i.get("id") == item["id"]
        ]
        data["items"] = [
            i for i in data["items"] if not any(i is old for old in replaced)
        ]
        lib.save(data)
        keys = ("path", "manifest_path", "signature_path")
        in_use = {i.get(key) for i in data["items"] for key in keys}
        for old in replaced:
            for key in keys:
                if old.get(key) and old[key] not in in_use:
                    try:
                        lib.contained(lib.root / old[key]).unlink(missing_ok=True)
                    except LibraryError:
                        pass
    return {"ok": True, "item": item}


def _refresh_status(lib: Library, item: dict[str, Any], rehash: bool) -> dict[str, Any]:
    view = dict(item)
    try:
        path = lib.contained(lib.root / item["path"])
    except LibraryError:
        view["status"] = "missing"
        return view
    if not path.is_file():
        view["status"] = "missing"
        return view
    stat = path.stat()
    changed = stat.st_size != item.get("size_bytes") or stat.st_mtime_ns != item.get(
        "mtime_ns"
    )
    if rehash or changed:
        if _hash_file(path) != item.get("sha256"):
            view["status"] = "modified"
    view["absolute_path"] = str(path)
    return view


def cmd_list(args: argparse.Namespace) -> dict[str, Any]:
    lib = Library(args.library)
    data = lib.load()
    items = [_refresh_status(lib, item, args.rehash) for item in data["items"]]
    partials = []
    for meta_path in sorted(lib.partial.glob("*.json")):
        part = meta_path.with_suffix(".part")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        partials.append(
            {
                "url": meta.get("url"),
                "downloaded_bytes": part.stat().st_size if part.exists() else 0,
                "total_bytes": meta.get("total"),
            }
        )
    return {
        "ok": True,
        "schema": SCHEMA,
        "library": str(lib.root),
        "items": items,
        "partial_downloads": partials,
    }


def cmd_remove(args: argparse.Namespace) -> dict[str, Any]:
    lib = Library(args.library)
    with lib.lock():
        data = lib.load()
        item = lib.find(data, args.item)
        # Never delete a file another listed item still points at.
        in_use = {
            i.get(key)
            for i in data["items"]
            if i.get("id") != args.item
            for key in ("path", "manifest_path", "signature_path")
        }
        for key in ("path", "manifest_path", "signature_path"):
            if item.get(key) and item[key] not in in_use:
                lib.contained(lib.root / item[key]).unlink(missing_ok=True)
        data["items"] = [i for i in data["items"] if i.get("id") != args.item]
        lib.save(data)
    return {"ok": True, "removed": args.item}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--catalog", type=Path, default=verify_os_image.DEFAULT_CATALOG)
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("download")
    d.add_argument("--library", type=Path, required=True)
    d.add_argument("--catalog-entry", required=True)
    d.add_argument("--url", required=True)
    d.add_argument("--manifest-url")
    d.add_argument(
        "--signature-url",
        help="publisher's detached signature of the manifest (e.g. SHA256SUMS.gpg)",
    )
    d.add_argument("--sha256")
    d.add_argument("--board")
    d.add_argument("--file-name")
    d.add_argument("--progress-file", type=Path)
    d.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    d.add_argument("--no-verify", action="store_true")
    v = sub.add_parser("verify")
    v.add_argument("--library", type=Path, required=True)
    v.add_argument("--item", required=True)
    v.add_argument("--sha256")
    v.add_argument("--manifest", type=Path)
    v.add_argument("--signature", type=Path)
    tk = sub.add_parser("trust-key")
    tk.add_argument("--library", type=Path, required=True)
    tk.add_argument("--key", type=Path, required=True)
    tk.add_argument("--label", required=True)
    tk.add_argument("--confirm", required=True)
    lk = sub.add_parser("list-keys")
    lk.add_argument("--library", type=Path, required=True)
    rk = sub.add_parser("remove-key")
    rk.add_argument("--library", type=Path, required=True)
    rk.add_argument("--fingerprint", required=True)
    v.add_argument("--board")
    ls = sub.add_parser("list")
    ls.add_argument("--library", type=Path, required=True)
    ls.add_argument("--rehash", action="store_true")
    rm = sub.add_parser("remove")
    rm.add_argument("--library", type=Path, required=True)
    rm.add_argument("--item", required=True)
    args = parser.parse_args(argv)
    handlers = {
        "download": cmd_download,
        "verify": cmd_verify,
        "list": cmd_list,
        "remove": cmd_remove,
        "trust-key": cmd_trust_key,
        "list-keys": cmd_list_keys,
        "remove-key": cmd_remove_key,
    }
    try:
        result = handlers[args.command](args)
    except LibraryError as error:
        print(json.dumps({"ok": False, "error": error.code, "detail": str(error)}))
        return 3 if error.code == "interrupted" else 2
    except verify_os_image.VerificationError as error:
        print(
            json.dumps(
                {"ok": False, "error": "verification_error", "detail": str(error)}
            )
        )
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
