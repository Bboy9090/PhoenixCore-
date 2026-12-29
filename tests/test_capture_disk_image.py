"""Drive capture: read-only exclusive open, chunked resume, verification.

Real block-device tests use a disposable loop device (root only); the rest
use regular files. No physical disk is opened.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
import capture_disk_image as cap  # noqa: E402

CHUNK = 1024 * 1024


class FileSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.source = self.tmp / "disk.raw"
        self.data = os.urandom(5 * CHUNK + 12345)
        self.source.write_bytes(self.data)

    def test_capture_matches_source_and_records_chunks(self):
        out = self.tmp / "out" / "capture.img"
        receipt = cap.capture(
            str(self.source),
            out,
            chunk_bytes=CHUNK,
            allow_file_source=True,
            verify_source=True,
        )
        self.assertEqual(out.read_bytes(), self.data)
        self.assertEqual(receipt["image_sha256"], hashlib.sha256(self.data).hexdigest())
        self.assertEqual(len(receipt["chunk_sha256"]), 6)
        self.assertTrue(receipt["source_reverified"])
        self.assertFalse(out.with_name(out.name + ".part").exists())
        self.assertFalse(out.with_name(out.name + ".capture.json").exists())

    def test_interrupted_capture_resumes_and_redoes_damaged_chunks(self):
        out = self.tmp / "capture.img"
        with self.assertRaisesRegex(cap.CaptureError, "resume"):
            cap.capture(
                str(self.source),
                out,
                chunk_bytes=CHUNK,
                allow_file_source=True,
                stop_after_chunks=3,
            )
        part = out.with_name(out.name + ".part")
        self.assertEqual(part.stat().st_size, 3 * CHUNK)
        with part.open("r+b") as handle:  # damage chunk 2 on disk
            handle.seek(2 * CHUNK + 10)
            original = handle.read(1)[0]
            handle.seek(2 * CHUNK + 10)
            handle.write(
                bytes([original ^ 0xFF])
            )  # always differs (a fixed byte could match the random data)
        receipt = cap.capture(
            str(self.source), out, chunk_bytes=CHUNK, allow_file_source=True
        )
        self.assertEqual(receipt["resumed_from_chunk"], 2)
        self.assertEqual(out.read_bytes(), self.data)

    def test_resume_after_the_short_final_chunk_was_recorded(self):
        # Interrupted after the last (short) chunk was recorded but before the
        # image was finalised: the resume must not grow the partial file past
        # the source size, or every retry fails the final size check.
        import json as _json

        source = self.tmp / "odd.bin"
        source.write_bytes(os.urandom(25))
        out = self.tmp / "odd.img"
        with self.assertRaises(cap.CaptureError):
            cap.capture(
                str(source),
                out,
                chunk_bytes=16,
                allow_file_source=True,
                stop_after_chunks=1,
            )
        part = out.with_name(out.name + ".part")
        sidecar = out.with_name(out.name + ".capture.json")
        data = source.read_bytes()
        with part.open("ab") as handle:
            handle.write(data[16:])
        state = _json.loads(sidecar.read_text())
        state["chunks"].append(hashlib.sha256(data[16:]).hexdigest())
        sidecar.write_text(_json.dumps(state))
        receipt = cap.capture(str(source), out, chunk_bytes=16, allow_file_source=True)
        self.assertEqual(receipt["resumed_from_chunk"], 2)
        self.assertEqual(out.read_bytes(), data)

    def test_resume_recaptures_from_where_the_source_changed(self):
        source = self.tmp / "changing.bin"
        original = os.urandom(64)
        source.write_bytes(original)
        out = self.tmp / "changing.img"
        with self.assertRaises(cap.CaptureError):
            cap.capture(
                str(source),
                out,
                chunk_bytes=16,
                allow_file_source=True,
                stop_after_chunks=3,
            )
        # Same size, different contents in the second chunk.
        changed = bytearray(original)
        changed[20] ^= 0xFF
        source.write_bytes(bytes(changed))
        receipt = cap.capture(str(source), out, chunk_bytes=16, allow_file_source=True)
        self.assertEqual(receipt["resumed_from_chunk"], 1)
        self.assertEqual(out.read_bytes(), bytes(changed))

    def test_resume_restarts_when_source_or_identity_differs(self):
        out = self.tmp / "capture.img"
        with self.assertRaises(cap.CaptureError):
            cap.capture(
                str(self.source),
                out,
                chunk_bytes=CHUNK,
                allow_file_source=True,
                identity_sha256="a" * 64,
                stop_after_chunks=2,
            )
        receipt = cap.capture(
            str(self.source),
            out,
            chunk_bytes=CHUNK,
            allow_file_source=True,
            identity_sha256="b" * 64,
        )
        self.assertEqual(receipt["resumed_from_chunk"], 0)
        self.assertEqual(receipt["source_identity_sha256"], "b" * 64)

    def test_refusals(self):
        existing = self.tmp / "exists.img"
        existing.write_bytes(b"keep")
        with self.assertRaisesRegex(cap.CaptureError, "already exists"):
            cap.capture(str(self.source), existing, allow_file_source=True)
        self.assertEqual(existing.read_bytes(), b"keep")
        with self.assertRaisesRegex(cap.CaptureError, "whole-drive device"):
            cap.capture(str(self.source), self.tmp / "x.img")
        with self.assertRaisesRegex(cap.CaptureError, "on the drive being captured"):
            cap.assert_output_not_on_source(
                self.tmp / "x.img", "/dev/sdz", disks_of=lambda p: {"/dev/sdz"}
            )
        cap.assert_output_not_on_source(
            self.tmp / "x.img", "/dev/sdz", disks_of=lambda p: {"/dev/sda"}
        )
        with self.assertRaisesRegex(cap.CaptureError, "on the drive being captured"):
            cap.assert_output_not_on_source(
                self.tmp / "x.img", "/dev/rdisk4", disks_of=lambda p: {"/dev/disk4"}
            )


@unittest.skipUnless(
    sys.platform.startswith("linux") and os.geteuid() == 0 and shutil.which("losetup"),
    "needs root and losetup",
)
class LoopDeviceCaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.backing = self.tmp / "disk.img"
        self.data = os.urandom(6 * CHUNK)
        self.backing.write_bytes(self.data)
        proc = subprocess.run(
            ["losetup", "-f", "--show", str(self.backing)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            self.skipTest(proc.stderr.strip())
        self.loop = proc.stdout.strip()
        self.addCleanup(subprocess.run, ["losetup", "-d", self.loop])

    def test_captures_block_device_read_only_and_exclusively(self):
        out = self.tmp / "captured.img"
        receipt = cap.capture(self.loop, out, chunk_bytes=CHUNK, verify_source=True)
        self.assertEqual(out.read_bytes(), self.data)
        self.assertEqual(receipt["source_size_bytes"], len(self.data))
        self.assertEqual(
            self.backing.read_bytes(), self.data, "source must be unchanged"
        )

    def test_refuses_when_device_is_held_exclusively(self):
        holder = os.open(self.loop, os.O_RDONLY | os.O_EXCL)
        try:
            with self.assertRaisesRegex(cap.CaptureError, "exclusively"):
                cap.capture(self.loop, self.tmp / "busy.img", chunk_bytes=CHUNK)
        finally:
            os.close(holder)

    def test_output_on_the_source_loop_backing_is_refused(self):
        # The output folder's filesystem resolves through loop backing files; a
        # folder that resolves to the captured device itself must be refused.
        disks = cap.linux_disks_for_dev(os.stat(self.tmp).st_dev)
        self.assertNotIn(self.loop, disks)
        with self.assertRaisesRegex(cap.CaptureError, "on the drive being captured"):
            cap.assert_output_not_on_source(
                self.tmp / "x.img", self.loop, disks_of=lambda p: disks | {self.loop}
            )


if __name__ == "__main__":
    unittest.main()
