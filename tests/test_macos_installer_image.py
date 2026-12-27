"""macOS installer image builder.

Command sequencing, route checks and refusals use a fake runner on any host.
On macOS (CI runner) the real hdiutil pipeline runs with a stand-in
createinstallmedia script, proving the image/convert steps produce a raw GPT
image; a real Apple installer is not downloaded in tests.
"""

from __future__ import annotations

import plistlib
import shutil
import struct
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "hardware"))
import build_macos_installer_image as mac  # noqa: E402

VERIFIED = lambda path: {
    "verified": True,
    "method": "test",
    "trust_note": "test",
}  # noqa: E731
HFS_PLUS = uuid.UUID("48465300-0000-11AA-AA11-00306543ECAC")


def make_app(base: Path, name: str, script: str = "#!/bin/sh\nexit 0\n") -> Path:
    app = base / f"{name}.app"
    (app / "Contents" / "Resources").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleDisplayName": name})
    )
    tool = app / "Contents" / "Resources" / "createinstallmedia"
    tool.write_text(script)
    tool.chmod(0o755)
    return app


class FakeHdiutil:
    def __init__(self, fail_on: str | None = None):
        self.calls: list[list[str]] = []
        self.fail_on = fail_on

    def __call__(self, cmd: list[str]) -> tuple[int, str]:
        self.calls.append(cmd)
        if self.fail_on and self.fail_on in " ".join(cmd):
            return 1, "simulated failure"
        if cmd[:2] == ["hdiutil", "convert"]:
            raw = Path(cmd[-1] + ".cdr")
            with raw.open("wb") as handle:
                handle.truncate(4 * 1024 * 1024)
                handle.seek(512)
                handle.write(b"EFI PART")
        return 0, ""


class SequenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_pipeline_runs_createinstallmedia_against_the_image_only(self):
        app = make_app(self.base, "Install macOS Sequoia")
        fake = FakeHdiutil()
        receipt = mac.build(
            app,
            self.base / "out.img",
            "apple-silicon",
            run=fake,
            verifier=VERIFIED,
            platform="darwin",
        )
        verbs = [
            c[1] if c[0] == "hdiutil" else "createinstallmedia" for c in fake.calls
        ]
        self.assertEqual(
            verbs, ["create", "attach", "createinstallmedia", "detach", "convert"]
        )
        create = fake.calls[0]
        self.assertIn("GPTSPUD", create)
        self.assertIn("HFS+J", create)
        attach = fake.calls[1]
        self.assertIn("-nobrowse", attach)
        mount = attach[attach.index("-mountpoint") + 1]
        cim = fake.calls[2]
        self.assertEqual(cim[1:], ["--volume", mount, "--nointeraction"])
        self.assertFalse(
            any(arg.startswith("/dev/") for call in fake.calls for arg in call),
            "no device path may be used",
        )
        self.assertEqual(receipt["macos_version"], "15")
        self.assertEqual(receipt["target_mac"], "apple-silicon")
        self.assertFalse(receipt["model_compatibility_checked"])
        self.assertIn("power button", receipt["boot_steps"][0])
        self.assertTrue((self.base / "out.img").is_file())

    def test_detach_runs_even_when_createinstallmedia_fails(self):
        app = make_app(self.base, "Install macOS Sonoma")
        fake = FakeHdiutil(fail_on="createinstallmedia")
        with self.assertRaisesRegex(mac.InstallerError, "createinstallmedia failed"):
            mac.build(
                app,
                self.base / "out.img",
                "intel",
                run=fake,
                verifier=VERIFIED,
                platform="darwin",
            )
        self.assertEqual(fake.calls[-1][:2], ["hdiutil", "detach"])
        self.assertFalse((self.base / "out.img").exists())

    def test_routes_and_refusals(self):
        catalina = make_app(self.base, "Install macOS Catalina")
        with self.assertRaisesRegex(mac.InstallerError, "Apple silicon"):
            mac.build(
                catalina,
                self.base / "a.img",
                "apple-silicon",
                run=FakeHdiutil(),
                verifier=VERIFIED,
                platform="darwin",
            )
        receipt = mac.build(
            catalina,
            self.base / "b.img",
            "intel",
            run=FakeHdiutil(),
            verifier=VERIFIED,
            platform="darwin",
        )
        self.assertIn("Option", receipt["boot_steps"][0])
        with self.assertRaisesRegex(mac.InstallerError, "only be built on a Mac"):
            mac.build(
                catalina,
                self.base / "c.img",
                "intel",
                run=FakeHdiutil(),
                verifier=VERIFIED,
                platform="linux",
            )
        with self.assertRaisesRegex(mac.InstallerError, "not verified"):
            mac.build(
                catalina,
                self.base / "d.img",
                "intel",
                run=FakeHdiutil(),
                verifier=lambda p: {"verified": False},
                platform="darwin",
            )
        odd = make_app(self.base, "Install Something Else")
        with self.assertRaisesRegex(mac.InstallerError, "not a recognised"):
            mac.build(
                odd,
                self.base / "e.img",
                "intel",
                run=FakeHdiutil(),
                verifier=VERIFIED,
                platform="darwin",
            )
        stub = make_app(self.base, "Install macOS Ventura")
        (stub / "Contents" / "Resources" / "createinstallmedia").unlink()
        with self.assertRaisesRegex(mac.InstallerError, "no createinstallmedia"):
            mac.build(
                stub,
                self.base / "f.img",
                "intel",
                run=FakeHdiutil(),
                verifier=VERIFIED,
                platform="darwin",
            )


@unittest.skipUnless(
    sys.platform == "darwin" and shutil.which("hdiutil"), "macOS with hdiutil required"
)
class RealHdiutilTest(unittest.TestCase):
    def test_real_hdiutil_pipeline_with_stand_in_installer(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            script = '#!/bin/sh\nmkdir -p "$2/System/Library/CoreServices" && echo stand-in > "$2/System/Library/CoreServices/boot.efi"\n'
            app = make_app(base, "Install macOS Sequoia", script)
            out = base / "installer.img"
            receipt = mac.build(app, out, "apple-silicon", verifier=VERIFIED)
            with out.open("rb") as handle:
                handle.seek(512)
                header = handle.read(92)
                self.assertEqual(header[:8], b"EFI PART")
                entries_lba, count, size = struct.unpack_from("<QII", header, 72)
                handle.seek(entries_lba * 512)
                entries = handle.read(count * size)
            types = {
                uuid.UUID(bytes_le=entries[i * size : i * size + 16])
                for i in range(count)
            }
            self.assertIn(HFS_PLUS, types)
            self.assertEqual(receipt["image_size_bytes"], out.stat().st_size)


if __name__ == "__main__":
    unittest.main()
