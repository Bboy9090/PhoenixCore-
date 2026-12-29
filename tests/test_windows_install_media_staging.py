import ctypes
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from tests.test_fat32_windows_media_plan import make_tree, write_wim

SPEC = importlib.util.spec_from_file_location(
    "staging",
    Path(__file__).resolve().parents[1]
    / "scripts/hardware/stage_windows_install_media.py",
)
staging = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(staging)


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        write_wim(make_tree(self.source) / "install.wim")
        self.manifest = staging.media.capture_media_manifest(self.source)

    def tearDown(self):
        self.tmp.cleanup()

    def test_actual_bytes_are_readback_verified(self):
        progress = []
        receipt = staging.stage_media(
            self.source,
            self.root,
            "out",
            self.manifest,
            progress=lambda done, total: progress.append((done, total)),
        )
        self.assertTrue(receipt["staging_verified"])
        self.assertFalse(receipt["boot_verified"])
        self.assertFalse(receipt["raw_disk_operations_performed"])
        self.assertTrue(receipt["staging_files_written"])
        self.assertEqual(
            progress[-1], (self.manifest["total_bytes"], self.manifest["total_bytes"])
        )
        self.assertEqual((self.root / "out/setup.exe").read_bytes(), b"setup")

    def test_stale_manifest_and_existing_destination_rejected(self):
        (self.source / "setup.exe").write_bytes(b"different")
        with self.assertRaises(staging.StagingError):
            staging.stage_media(self.source, self.root, "out", self.manifest)
        self.assertFalse((self.root / "out").exists())
        self.manifest = staging.media.capture_media_manifest(self.source)
        (self.root / "out").mkdir()
        with self.assertRaises(staging.StagingError):
            staging.stage_media(self.source, self.root, "out", self.manifest)

    def test_cancellation_retains_explicit_unresolved_directory(self):
        requested = False

        def cancel():
            return requested

        def progress(done, total):
            nonlocal requested
            requested = True

        with self.assertRaises(staging.StagingError) as caught:
            staging.stage_media(
                self.source,
                self.root,
                "out",
                self.manifest,
                cancelled=cancel,
                progress=progress,
            )
        self.assertTrue(caught.exception.unresolved)
        self.assertEqual(caught.exception.partial_directory, self.root / "out")
        self.assertTrue((self.root / "out").exists())

    def test_initial_manifest_cancellation_does_not_create_destination(self):
        with self.assertRaisesRegex(staging.StagingError, "Cancelled") as caught:
            staging.stage_media(
                self.source, self.root, "out", self.manifest, cancelled=lambda: True
            )
        self.assertFalse(caught.exception.unresolved)
        self.assertFalse((self.root / "out").exists())

    def test_source_overlap_rejected(self):
        with self.assertRaises(staging.StagingError):
            staging.stage_media(
                self.source, self.source / ".." / "source", "out", self.manifest
            )
        with self.assertRaises(staging.StagingError):
            staging.stage_media(self.source, self.source, "out", self.manifest)

    def test_symlink_parent_rejected(self):
        try:
            (self.root / "link").symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows account lacks symbolic-link creation privilege")
            raise
        with self.assertRaises(staging.StagingError):
            staging.stage_media(self.source, self.root / "link", "out", self.manifest)

    def test_windows_unsafe_names_rejected(self):
        for name in ("CON", "nul.txt", "trailing.", "trailing ", "bad?name"):
            with self.subTest(name=name), self.assertRaises(staging.StagingError):
                staging.stage_media(self.source, self.root, name, self.manifest)

    def test_blocked_media_never_creates_destination(self):
        (self.source / "setup.exe").unlink()
        self.manifest = staging.media.capture_media_manifest(self.source)
        with self.assertRaises(staging.StagingError):
            staging.stage_media(self.source, self.root, "out", self.manifest)
        self.assertFalse((self.root / "out").exists())


# Three 90-character directories put the payload well past MAX_PATH (260)
# under any temporary folder, for both the source and the staged copy.
LONG_RELATIVE = Path("support", "a" * 90, "b" * 90, "c" * 90, "payload.dll")
LONG_PAYLOAD = b"long Windows path bytes"


def windows_long_path_policy_enabled() -> bool | None:
    """Read (never change) this process's long-path policy; None if unknown."""
    try:
        query = ctypes.WinDLL("ntdll").RtlAreLongPathsEnabled
    except (AttributeError, OSError):
        return None
    query.restype = ctypes.c_ubyte
    query.argtypes = []
    return bool(query())


def add_long_path_file(source: Path) -> Path:
    """Create LONG_RELATIVE under source using an extended-length path."""
    payload = staging.media.native_path(source).joinpath(*LONG_RELATIVE.parts)
    payload.parent.mkdir(parents=True)
    payload.write_bytes(LONG_PAYLOAD)
    return payload


@unittest.skipUnless(os.name == "nt", "Extended-length paths are Windows-specific")
class LongPathStagingTests(unittest.TestCase):
    """Staging must not depend on the machine-wide long-path policy.

    The tree is created through extended-length paths, so it exists whether or
    not the policy is enabled. When the policy is off, the test also proves
    that an ordinary path to the payload cannot be opened in this process.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).absolute()
        # Ordinary cleanup cannot remove over-long paths without the policy.
        self.addCleanup(shutil.rmtree, staging.media.native_path(self.root), True)
        self.source = self.root / "source"
        self.source.mkdir()
        write_wim(make_tree(self.source) / "install.wim")
        add_long_path_file(self.source)
        self.policy = windows_long_path_policy_enabled()
        print(f"WINDOWS_LONG_PATH_POLICY={self.policy}", file=sys.stderr)

    def test_long_source_and_staged_paths_stage_with_matching_manifest(self):
        plain_source = self.source / LONG_RELATIVE
        plain_target = self.root / "out" / LONG_RELATIVE
        self.assertGreater(len(str(plain_source)), 260)
        self.assertGreater(len(str(plain_target)), 260)
        if self.policy is False:
            with self.assertRaises(OSError):
                open(plain_source, "rb").close()

        manifest = staging.media.capture_media_manifest(self.source)
        self.assertIn(
            LONG_RELATIVE.as_posix(), [item["path"] for item in manifest["files"]]
        )
        receipt = staging.stage_media(self.source, self.root, "out", manifest)

        self.assertTrue(receipt["staging_verified"])
        self.assertFalse(receipt["boot_verified"])
        self.assertEqual(receipt["manifest_sha256"], manifest["manifest_sha256"])
        self.assertEqual(receipt["verified_bytes"], manifest["total_bytes"])
        self.assertEqual(receipt["staging_directory"], str(self.root / "out"))
        staged = staging.media.capture_media_manifest(self.root / "out")
        self.assertEqual(staged, manifest)
        self.assertEqual(
            staging.media.native_path(plain_target).read_bytes(), LONG_PAYLOAD
        )


if __name__ == "__main__":
    unittest.main()
