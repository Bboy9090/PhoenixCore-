"""Image library: resumable download, verification gating and cache hygiene.

Uses a local HTTP server (Range/ETag/If-Range support, injectable connection
drops) and the opt-in local-HTTP test switch. No external network.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import sys
import tempfile
import subprocess
import threading
import time
from unittest import mock
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
import image_library as lib  # noqa: E402

PAYLOAD = os.urandom(3 * 1024 * 1024 + 123)
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


class State:
    payload = PAYLOAD
    etag = '"v1"'
    drop_after: int | None = None
    redirect_to: str | None = None
    ignore_range = False


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/redirect") and State.redirect_to:
            self.send_response(302)
            self.send_header("Location", State.redirect_to)
            self.end_headers()
            return
        if self.path.endswith("SHA256SUMS"):
            body = f"{hashlib.sha256(State.payload).hexdigest()}  ubuntu-test.iso\n".encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        data = State.payload
        start = 0
        range_header = self.headers.get("Range")
        if_range = self.headers.get("If-Range")
        if (
            range_header
            and not State.ignore_range
            and (if_range is None or if_range == State.etag)
        ):
            start = int(range_header.split("=")[1].split("-")[0])
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header(
                "Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}"
            )
        else:
            self.send_response(200)
        body = data[start:]
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", State.etag)
        self.end_headers()
        if State.drop_after is not None and start == 0:
            self.wfile.write(body[: State.drop_after])
            self.wfile.flush()
            self.connection.shutdown(2)
            return
        self.wfile.write(body)


class ImageLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ[lib.LOCAL_HTTP_ENV] = "1"
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        os.environ.pop(lib.LOCAL_HTTP_ENV, None)

    def setUp(self):
        State.payload = PAYLOAD
        State.etag = '"v1"'
        State.drop_after = None
        State.redirect_to = None
        State.ignore_range = False
        self.tmp = tempfile.TemporaryDirectory()
        self.library = Path(self.tmp.name) / "library"

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> tuple[int, dict]:
        from io import StringIO
        from contextlib import redirect_stdout

        out = StringIO()
        with redirect_stdout(out):
            code = lib.main(list(args))
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def download(self, *extra: str, url: str | None = None) -> tuple[int, dict]:
        return self.run_cli(
            "download",
            "--library",
            str(self.library),
            "--catalog-entry",
            "ubuntu-desktop-lts",
            "--url",
            url or f"{self.base}/ubuntu-test.iso",
            *extra,
        )

    def test_download_with_published_manifest_is_verified(self):
        code, result = self.download("--manifest-url", f"{self.base}/SHA256SUMS")
        self.assertEqual(code, 0, result)
        item = result["item"]
        self.assertEqual(item["status"], "verified")
        self.assertEqual(item["sha256"], PAYLOAD_SHA)
        self.assertEqual((self.library / item["path"]).read_bytes(), PAYLOAD)
        self.assertEqual(item["verification"]["bootability_claim"], "none")
        code, listing = self.run_cli("list", "--library", str(self.library))
        self.assertEqual(listing["items"][0]["status"], "verified")
        self.assertEqual(listing["partial_downloads"], [])

    def test_explicit_sha256_replaces_the_cached_manifest_on_verify(self):
        code, result = self.download("--manifest-url", f"{self.base}/SHA256SUMS")
        self.assertEqual(result["item"]["status"], "verified")
        code, again = self.run_cli(
            "verify",
            "--library",
            str(self.library),
            "--item",
            result["item"]["id"],
            "--sha256",
            PAYLOAD_SHA,
        )
        self.assertEqual(code, 0, again)
        self.assertEqual(again["item"]["status"], "verified")
        self.assertEqual(
            again["item"]["verification"]["method"], "operator_supplied_sha256"
        )

    def test_updated_file_with_same_name_keeps_name_and_verifies(self):
        code, first = self.download("--manifest-url", f"{self.base}/SHA256SUMS")
        self.assertEqual(first["item"]["status"], "verified")
        State.payload = PAYLOAD[::-1] + b"v2"
        State.etag = '"v2"'
        code, second = self.download("--manifest-url", f"{self.base}/SHA256SUMS")
        self.assertEqual(code, 0, second)
        item = second["item"]
        self.assertEqual(
            item["file_name"], "ubuntu-test.iso"
        )  # publisher name kept for manifest matching
        self.assertEqual(item["status"], "verified")
        self.assertNotEqual(item["path"], first["item"]["path"])
        self.assertEqual(
            (self.library / first["item"]["path"]).read_bytes(), PAYLOAD
        )  # old version untouched
        self.assertEqual((self.library / item["path"]).read_bytes(), State.payload)

    def test_same_contents_under_a_new_name_do_not_orphan_the_old_file(self):
        code, first = self.download("--sha256", PAYLOAD_SHA)
        code, second = self.download(
            "--sha256", PAYLOAD_SHA, url=f"{self.base}/renamed.iso"
        )
        self.assertEqual(code, 0, second)
        self.assertEqual(first["item"]["id"], second["item"]["id"])
        self.assertNotEqual(first["item"]["path"], second["item"]["path"])
        self.assertFalse((self.library / first["item"]["path"]).exists())
        self.assertTrue((self.library / second["item"]["path"]).exists())
        code, listed = self.run_cli("list", "--library", str(self.library))
        self.assertEqual(len(listed["items"]), 1)

    def test_a_modified_cached_file_is_never_shared_with_a_new_download(self):
        code, first = self.download("--sha256", PAYLOAD_SHA)
        old_path = self.library / first["item"]["path"]
        new = PAYLOAD + b"changed"
        old_path.write_bytes(new)
        State.payload = new
        State.etag = '"v2"'
        new_sha = hashlib.sha256(new).hexdigest()
        code, second = self.download("--sha256", new_sha)
        self.assertEqual(code, 0, second)
        self.assertNotEqual(first["item"]["id"], second["item"]["id"])
        self.assertNotEqual(first["item"]["path"], second["item"]["path"])
        code, removed = self.run_cli(
            "remove", "--library", str(self.library), "--item", first["item"]["id"]
        )
        self.assertEqual(code, 0, removed)
        kept = self.library / second["item"]["path"]
        self.assertTrue(kept.exists())
        self.assertEqual(hashlib.sha256(kept.read_bytes()).hexdigest(), new_sha)

    def test_verify_again_reuses_the_published_checksum(self):
        code, first = self.download("--sha256", PAYLOAD_SHA)
        self.assertEqual(first["item"]["status"], "verified")
        code, again = self.run_cli(
            "verify", "--library", str(self.library), "--item", first["item"]["id"]
        )
        self.assertEqual(code, 0, again)
        self.assertEqual(again["item"]["status"], "verified")

    def test_a_record_replaced_by_verification_does_not_strand_its_file(self):
        code, first = self.download("--sha256", PAYLOAD_SHA)
        new = PAYLOAD + b"v2"
        new_sha = hashlib.sha256(new).hexdigest()
        State.payload = new
        State.etag = '"v2"'
        code, second = self.download("--sha256", new_sha)
        second_file = self.library / second["item"]["path"]
        self.assertTrue(second_file.exists())
        # The first file is changed to the second version and verified again.
        (self.library / first["item"]["path"]).write_bytes(new)
        code, again = self.run_cli(
            "verify",
            "--library",
            str(self.library),
            "--item",
            first["item"]["id"],
            "--sha256",
            new_sha,
        )
        self.assertEqual(again["item"]["id"], second["item"]["id"])
        code, listed = self.run_cli("list", "--library", str(self.library))
        self.assertEqual(len(listed["items"]), 1)
        self.assertFalse(second_file.exists())
        self.assertTrue((self.library / listed["items"][0]["path"]).exists())

    def test_an_old_lock_held_by_a_live_process_is_not_broken(self):
        self.library.mkdir(parents=True)
        lock = self.library / ".lock"
        lock.write_text(f"{os.getpid()} other-run")
        old = time.time() - 3600
        os.utime(lock, (old, old))
        with mock.patch.object(lib.time, "sleep"), mock.patch.object(
            lib.time, "time", side_effect=[0.0] + [100.0] * 10
        ):
            with self.assertRaises(lib.LibraryError):
                with lib._Lock(lock):
                    pass
        self.assertEqual(lock.read_text(), f"{os.getpid()} other-run")

    def test_a_lock_left_by_an_exited_process_is_taken_over(self):
        self.library.mkdir(parents=True)
        lock = self.library / ".lock"
        proc = subprocess.run(
            [sys.executable, "-c", "import os; print(os.getpid())"],
            capture_output=True,
            text=True,
        )
        lock.write_text(f"{proc.stdout.strip()} crashed-run")
        with lib._Lock(lock):
            self.assertTrue(lock.read_text().startswith(str(os.getpid())))
        self.assertFalse(lock.exists())

    def test_reverified_new_contents_stay_verified_in_the_listing(self):
        code, result = self.download("--sha256", PAYLOAD_SHA)
        self.assertEqual(result["item"]["status"], "verified")
        path = self.library / result["item"]["path"]
        new = PAYLOAD + b"changed"
        path.write_bytes(new)
        new_sha = hashlib.sha256(new).hexdigest()
        code, listed = self.run_cli("list", "--library", str(self.library))
        self.assertEqual(listed["items"][0]["status"], "modified")
        code, again = self.run_cli(
            "verify",
            "--library",
            str(self.library),
            "--item",
            result["item"]["id"],
            "--sha256",
            new_sha,
        )
        self.assertEqual(again["item"]["status"], "verified")
        self.assertEqual(again["item"]["sha256"], new_sha)
        code, listed = self.run_cli("list", "--library", str(self.library))
        self.assertEqual(len(listed["items"]), 1)
        self.assertEqual(listed["items"][0]["status"], "verified")
        self.assertEqual(listed["items"][0]["id"], again["item"]["id"])

    def test_download_is_listed_even_if_its_verification_feed_is_unreachable(self):
        from unittest import mock

        with mock.patch.object(
            lib.verify_os_image, "verify", side_effect=OSError("feed unreachable")
        ):
            code, result = self.download("--sha256", PAYLOAD_SHA, "--board", "octopus")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["item"]["status"], "failed")
        self.assertIn("feed unreachable", result["item"]["verification"]["error"])
        code, listed = self.run_cli("list", "--library", str(self.library))
        self.assertEqual([i["id"] for i in listed["items"]], [result["item"]["id"]])
        self.assertEqual(listed["items"][0]["board"], "octopus")

    def test_verify_again_reuses_the_board_given_at_download(self):
        from unittest import mock

        code, result = self.download("--sha256", PAYLOAD_SHA, "--board", "octopus")
        seen = {}

        def fake_verify(**kwargs):
            seen["board"] = kwargs.get("board")
            return {"verified": True, "image_sha256": PAYLOAD_SHA}

        with mock.patch.object(lib.verify_os_image, "verify", side_effect=fake_verify):
            code, again = self.run_cli(
                "verify", "--library", str(self.library), "--item", result["item"]["id"]
            )
        self.assertEqual(code, 0, again)
        self.assertEqual(seen["board"], "octopus")

    def test_download_without_checksum_stays_unverified(self):
        code, result = self.download()
        self.assertEqual(code, 0, result)
        self.assertEqual(result["item"]["status"], "failed")
        code, verified = self.run_cli(
            "verify",
            "--library",
            str(self.library),
            "--item",
            result["item"]["id"],
            "--sha256",
            PAYLOAD_SHA,
        )
        self.assertEqual(verified["item"]["status"], "verified")
        code, wrong = self.run_cli(
            "verify",
            "--library",
            str(self.library),
            "--item",
            result["item"]["id"],
            "--sha256",
            "ab" * 32,
        )
        self.assertEqual(wrong["item"]["status"], "failed")

    def test_interrupted_download_resumes_with_range(self):
        State.drop_after = 1024 * 1024 + 7
        code, result = self.download()
        self.assertEqual(code, 3, result)
        self.assertEqual(result["error"], "interrupted")
        partials = list((self.library / "partial").glob("*.part"))
        self.assertEqual(len(partials), 1)
        self.assertEqual(partials[0].stat().st_size, 1024 * 1024 + 7)
        State.drop_after = None
        code, result = self.download("--sha256", PAYLOAD_SHA)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["item"]["sha256"], PAYLOAD_SHA)
        self.assertEqual(result["item"]["status"], "verified")
        self.assertEqual(list((self.library / "partial").glob("*.part")), [])

    def test_changed_file_on_server_restarts_instead_of_splicing(self):
        State.drop_after = 512 * 1024
        self.download()
        State.drop_after = None
        State.payload = os.urandom(len(PAYLOAD))
        State.etag = '"v2"'
        code, result = self.download(
            "--sha256", hashlib.sha256(State.payload).hexdigest()
        )
        self.assertEqual(code, 0, result)
        self.assertEqual(
            result["item"]["sha256"], hashlib.sha256(State.payload).hexdigest()
        )
        self.assertEqual(result["item"]["status"], "verified")

    def test_server_ignoring_range_restarts_cleanly(self):
        State.drop_after = 256 * 1024
        self.download()
        State.drop_after = None
        State.ignore_range = True
        code, result = self.download("--sha256", PAYLOAD_SHA)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["item"]["size_bytes"], len(PAYLOAD))

    def test_refuses_insecure_urls_redirects_and_bad_names(self):
        os.environ.pop(lib.LOCAL_HTTP_ENV)
        try:
            code, result = self.download(url="http://example.com/ubuntu.iso")
            self.assertEqual(result["error"], "insecure_url")
        finally:
            os.environ[lib.LOCAL_HTTP_ENV] = "1"
        State.redirect_to = "http://example.com/evil.iso"
        code, result = self.download(url=f"{self.base}/redirect/ubuntu-test.iso")
        self.assertEqual(result["error"], "insecure_url")
        code, result = self.download("--file-name", "../../etc/passwd.iso")
        self.assertEqual(result["error"], "bad_file_name")
        code, result = self.download("--file-name", "ubuntu.exe")
        self.assertEqual(result["error"], "unexpected_file_type")
        code, result = self.download("--max-bytes", "1000")
        self.assertEqual(result["error"], "too_large")

    def test_list_detects_tampering_and_remove_cleans_up(self):
        code, result = self.download("--sha256", PAYLOAD_SHA)
        path = self.library / result["item"]["path"]
        with path.open("r+b") as handle:
            handle.seek(10)
            handle.write(b"X")
        code, listing = self.run_cli("list", "--library", str(self.library), "--rehash")
        self.assertEqual(listing["items"][0]["status"], "modified")
        code, removed = self.run_cli(
            "remove", "--library", str(self.library), "--item", result["item"]["id"]
        )
        self.assertEqual(code, 0)
        self.assertFalse(path.exists())
        code, result = self.run_cli(
            "remove", "--library", str(self.library), "--item", "../../x"
        )
        self.assertEqual(result["error"], "bad_item")


if __name__ == "__main__":
    unittest.main()
