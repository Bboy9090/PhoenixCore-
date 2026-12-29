"""Driver verification and DISM injection into a copy of a Windows image.

Everywhere: INF catalog parsing, approval rules (fake Authenticode) and the
DISM command sequence (fake DISM). On Windows as administrator: a real
Microsoft-signed DriverStore package verifies, and a real DISM mount of a small
captured WIM shows the failure path discards and cleans up. Adding a driver to
a real Windows image needs an install.wim, which CI runners do not have.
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
import inject_windows_drivers as inj  # noqa: E402

VALID = lambda path: {
    "checked": True,
    "status": "Valid",
    "signer_subject": "CN=Test Driver Publisher",
}  # noqa: E731


def MATCH(cat, package):
    """A catalog that lists every file in the package with its current hash."""
    files = {
        str(p.relative_to(package)).replace("\\", "/").lower(): [inj.sha256(p).upper()]
        for p in package.rglob("*")
        if p.is_file() and p.suffix.lower() != ".cat"
    }
    members = [{"tag": tags[0], "name": name} for name, tags in files.items()]
    return {"checked": True, "members": members, "files": files}


def make_package(
    root: Path,
    name: str = "net",
    catalog: str | None = "net.cat",
    utf16: bool = False,
    write_cat: bool = True,
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    lines = ["; sample", "[Version]", 'Signature="$WINDOWS NT$"', "Class=Net"]
    if catalog:
        lines.append(f"CatalogFile.NTamd64 = {catalog} ; signed catalog")
    lines += ["", "[Manufacturer]", "%Mfg%=Models"]
    text = "\r\n".join(lines) + "\r\n"
    (root / f"{name}.inf").write_bytes(
        text.encode("utf-16") if utf16 else text.encode()
    )
    (root / f"{name}.sys").write_bytes(os.urandom(64))
    if catalog and write_cat:
        (root / catalog).write_bytes(os.urandom(32))


class FakeDism:
    def __init__(self, fail_on: str | None = None, adds: bool = True):
        self.calls: list[list[str]] = []
        self.fail_on, self.adds, self.added = fail_on, adds, False

    def __call__(self, args):
        self.calls.append(args)
        verb = next(
            (a for a in args[2:] if a.startswith("/") and not a.startswith("/Image:")),
            "",
        )
        if self.fail_on and verb == self.fail_on:
            return subprocess.CompletedProcess(args, 1, "Error: 0x800f081f", "")
        if verb == "/Add-Driver":
            self.added = self.adds
        if verb == "/Get-Drivers":
            names = "Published Name : oem1.inf\n" + (
                "Published Name : oem7.inf\n" if self.added else ""
            )
            return subprocess.CompletedProcess(args, 0, names, "")
        return subprocess.CompletedProcess(
            args, 0, "The operation completed successfully.", ""
        )


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_files_changed_after_signing_are_not_approved(self):
        make_package(self.tmp / "pkg")

        def changed(cat, package):
            members = MATCH(cat, package)
            name = next(n for n in members["files"] if n.endswith(".inf"))
            members["files"][name] = ["0" * 64]
            return members

        report = inj.inspect_drivers(
            self.tmp / "pkg", authenticode=VALID, catalog_members=changed
        )
        self.assertFalse(report["approved"])
        self.assertTrue(
            any("differs from the signed catalog" in p for p in report["problems"])
        )
        unchecked = inj.inspect_drivers(
            self.tmp / "pkg",
            authenticode=VALID,
            catalog_members=lambda c, p: {"checked": False},
        )
        self.assertFalse(unchecked["approved"])

    def test_a_version_header_with_a_trailing_comment_is_read(self):
        folder = self.tmp / "commented"
        folder.mkdir()
        (folder / "net.inf").write_text(
            '[Version] ; version information\r\nSignature="$Windows NT$"\r\n'
            "CatalogFile=net.cat\r\n\r\n[Manufacturer] ; vendors\r\n"
        )
        self.assertEqual(inj.inf_catalogs(folder / "net.inf"), ["net.cat"])

    def test_renamed_or_swapped_payloads_are_not_approved(self):
        make_package(self.tmp / "pkg")
        signed = MATCH(None, self.tmp / "pkg")
        sys_file = next(n for n in signed["files"] if n.endswith(".sys"))
        inf_file = next(n for n in signed["files"] if n.endswith(".inf"))

        def renamed(cat, package):
            members = MATCH(cat, package)
            members["members"] = signed["members"]
            files = dict(members["files"])
            files["renamed.sys"] = files.pop(sys_file)
            members["files"] = files
            return members

        report = inj.inspect_drivers(
            self.tmp / "pkg", authenticode=VALID, catalog_members=renamed
        )
        self.assertFalse(report["approved"])
        self.assertTrue(any(sys_file in p for p in report["problems"]), report)

        def swapped(cat, package):
            members = MATCH(cat, package)
            members["members"] = signed["members"]
            files = dict(signed["files"])
            files[sys_file], files[inf_file] = files[inf_file], files[sys_file]
            members["files"] = files
            return members

        report = inj.inspect_drivers(
            self.tmp / "pkg", authenticode=VALID, catalog_members=swapped
        )
        self.assertFalse(report["approved"])

    def test_catalog_parsing_handles_utf16_and_decorations(self):
        make_package(self.tmp / "a", utf16=True)
        self.assertEqual(inj.inf_catalogs(self.tmp / "a" / "net.inf"), ["net.cat"])
        make_package(self.tmp / "b", catalog=None)
        self.assertEqual(inj.inf_catalogs(self.tmp / "b" / "net.inf"), [])

    def test_approval_rules(self):
        make_package(self.tmp / "ok")
        self.assertTrue(
            inj.inspect_drivers(
                self.tmp / "ok", authenticode=VALID, catalog_members=MATCH
            )["approved"]
        )
        make_package(self.tmp / "nocat", write_cat=False)
        self.assertIn(
            "missing",
            " ".join(
                inj.inspect_drivers(
                    self.tmp / "nocat", authenticode=VALID, catalog_members=MATCH
                )["problems"]
            ),
        )
        make_package(self.tmp / "unsigned")
        report = inj.inspect_drivers(
            self.tmp / "unsigned",
            authenticode=lambda p: {
                "checked": True,
                "status": "NotSigned",
                "signer_subject": None,
            },
        )
        self.assertFalse(report["approved"])
        self.assertIn("NotSigned", " ".join(report["problems"]))
        make_package(self.tmp / "nodecl", catalog=None)
        self.assertIn(
            "no CatalogFile",
            " ".join(
                inj.inspect_drivers(
                    self.tmp / "nodecl", authenticode=VALID, catalog_members=MATCH
                )["problems"]
            ),
        )
        unchecked = inj.inspect_drivers(
            self.tmp / "ok",
            authenticode=lambda p: {
                "checked": False,
                "status": "pending-windows-signature-check",
            },
        )
        self.assertFalse(unchecked["approved"])
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertIn(
            "no .inf",
            " ".join(
                inj.inspect_drivers(empty, authenticode=VALID, catalog_members=MATCH)[
                    "problems"
                ]
            ),
        )

    def test_manifest_must_match_every_file(self):
        make_package(self.tmp / "pkg")
        files = [
            {
                "relative_path": p.name,
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            }
            for p in sorted((self.tmp / "pkg").iterdir())
        ]
        self.assertTrue(
            inj.inspect_drivers(
                self.tmp / "pkg",
                authenticode=VALID,
                catalog_members=MATCH,
                manifest={"files": files},
            )["approved"]
        )
        files[0]["sha256"] = "0" * 64
        self.assertFalse(
            inj.inspect_drivers(
                self.tmp / "pkg",
                authenticode=VALID,
                catalog_members=MATCH,
                manifest={"files": files},
            )["approved"]
        )


class InjectionSequenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.wim = self.tmp / "install.wim"
        self.wim.write_bytes(os.urandom(4096))
        self.original = self.wim.read_bytes()
        make_package(self.tmp / "drivers")

    def go(self, dism, output="out/install-drivers.wim"):
        return inj.inject(
            self.wim,
            3,
            self.tmp / "drivers",
            self.tmp / output,
            run=dism,
            authenticode=VALID,
            catalog_members=MATCH,
            platform="win32",
            mount_root=self.tmp,
        )

    def test_success_runs_on_a_copy_in_order_and_never_forces_unsigned(self):
        dism = FakeDism()
        receipt = self.go(dism)
        verbs = [
            next(a for a in c[2:] if a.startswith("/") and not a.startswith("/Image:"))
            for c in dism.calls
        ]
        self.assertEqual(
            verbs,
            [
                "/Mount-Image",
                "/Get-Drivers",
                "/Add-Driver",
                "/Get-Drivers",
                "/Unmount-Image",
            ],
        )
        self.assertIn("/Commit", dism.calls[-1])
        mount_arg = next(a for a in dism.calls[0] if a.startswith("/ImageFile:"))
        self.assertTrue(
            mount_arg.endswith(".wim.part"), "DISM must mount the copy, not the source"
        )
        self.assertIn("/Index:3", dism.calls[0])
        self.assertFalse(any("ForceUnsigned" in a for c in dism.calls for a in c))
        self.assertEqual(receipt["published_drivers_added"], ["oem7.inf"])
        self.assertEqual(self.wim.read_bytes(), self.original)
        self.assertTrue((self.tmp / "out" / "install-drivers.wim").exists())
        self.assertFalse(receipt["force_unsigned"] or receipt["disk_written"])

    def test_failure_discards_and_leaves_nothing(self):
        for dism, needle in (
            (FakeDism(fail_on="/Add-Driver"), "Add-Driver failed"),
            (FakeDism(adds=False), "no new driver"),
        ):
            with self.subTest(needle):
                with self.assertRaisesRegex(inj.DriverError, needle):
                    self.go(dism, output=f"o-{needle[:3]}.wim")
                self.assertIn("/Discard", dism.calls[-1])
                self.assertFalse((self.tmp / f"o-{needle[:3]}.wim").exists())
                self.assertFalse((self.tmp / f"o-{needle[:3]}.wim.part").exists())
                self.assertEqual(self.wim.read_bytes(), self.original)
                self.assertEqual(
                    list(self.tmp.glob("arcwyre-wim-*")), [], "mount folder cleaned up"
                )

    def test_a_failed_discard_keeps_the_mount_and_backing_file(self):
        class DiscardFails(FakeDism):
            def __call__(self, args):
                if "/Discard" in args:
                    self.calls.append(args)
                    return subprocess.CompletedProcess(args, 1, "Error: 0xc1420117", "")
                return super().__call__(args)

        dism = DiscardFails(fail_on="/Add-Driver")
        with self.assertRaisesRegex(inj.DriverError, "could not discard"):
            self.go(dism, output="kept.wim")
        self.assertTrue((self.tmp / "kept.wim.part").exists())
        self.assertNotEqual(list(self.tmp.glob("arcwyre-wim-*")), [])
        self.assertFalse((self.tmp / "kept.wim").exists())
        # Retrying with the same output must not delete the retained image.
        kept = (self.tmp / "kept.wim.part").read_bytes()
        with self.assertRaisesRegex(inj.DriverError, "earlier attempt"):
            self.go(FakeDism(), output="kept.wim")
        self.assertEqual((self.tmp / "kept.wim.part").read_bytes(), kept)

    def test_refusals(self):
        with self.assertRaisesRegex(inj.DriverError, "needs Windows"):
            inj.inject(
                self.wim,
                1,
                self.tmp / "drivers",
                self.tmp / "x.wim",
                run=FakeDism(),
                authenticode=VALID,
                catalog_members=MATCH,
                platform="linux",
            )
        (self.tmp / "exists.wim").write_bytes(b"x")
        with self.assertRaisesRegex(inj.DriverError, "already exists"):
            self.go(FakeDism(), output="exists.wim")
        with self.assertRaisesRegex(inj.DriverError, "index"):
            inj.inject(
                self.wim,
                0,
                self.tmp / "drivers",
                self.tmp / "y.wim",
                run=FakeDism(),
                authenticode=VALID,
                catalog_members=MATCH,
                platform="win32",
            )
        dism = FakeDism()
        with self.assertRaisesRegex(inj.DriverError, "not approved"):
            inj.inject(
                self.wim,
                1,
                self.tmp / "drivers",
                self.tmp / "z.wim",
                run=dism,
                authenticode=lambda p: {"checked": True, "status": "HashMismatch"},
                platform="win32",
            )
        self.assertEqual(
            dism.calls, [], "nothing is mounted when drivers are not approved"
        )


def _windows_admin() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


@unittest.skipUnless(_windows_admin(), "needs Windows as administrator")
class WindowsRealTests(unittest.TestCase):
    def test_real_signed_driverstore_package_verifies(self):
        store = (
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32"
            / "DriverStore"
            / "FileRepository"
        )
        candidates = []
        for folder in store.iterdir():
            infs = list(folder.glob("*.inf"))
            if (
                len(infs) == 1
                and inj.inf_catalogs(infs[0])
                and all((folder / c).is_file() for c in inj.inf_catalogs(infs[0]))
            ):
                size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
                candidates.append((size, folder))
        self.assertTrue(candidates, "no DriverStore package with a local catalog found")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        pkg = tmp / "pkg"
        shutil.copytree(min(candidates)[1], pkg)
        report = inj.inspect_drivers(pkg)
        self.assertTrue(report["approved"], report["problems"])
        self.assertTrue(
            all(
                c["status"] == "Valid"
                for p in report["packages"]
                for c in p["catalogs"]
            )
        )

    def test_real_dism_failure_path_discards_and_cleans_up(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        content = tmp / "content"
        content.mkdir()
        (content / "readme.txt").write_text("not a Windows image")
        wim = tmp / "tiny.wim"
        cap = subprocess.run(
            [
                "dism.exe",
                "/English",
                "/Capture-Image",
                f"/ImageFile:{wim}",
                f"/CaptureDir:{content}",
                "/Name:arcwyre-test",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cap.returncode, 0, cap.stdout[-800:])
        before = hashlib.sha256(wim.read_bytes()).hexdigest()
        drivers = tmp / "drivers"
        make_package(drivers)
        with self.assertRaises(inj.DriverError):
            inj.inject(
                wim,
                1,
                drivers,
                tmp / "out.wim",
                authenticode=VALID,
                catalog_members=MATCH,
                mount_root=tmp,
            )
        self.assertEqual(hashlib.sha256(wim.read_bytes()).hexdigest(), before)
        self.assertFalse((tmp / "out.wim").exists() or (tmp / "out.wim.part").exists())
        self.assertEqual(list(tmp.glob("arcwyre-wim-*")), [])
        mounted = subprocess.run(
            ["dism.exe", "/English", "/Get-MountedImageInfo"],
            capture_output=True,
            text=True,
        ).stdout
        self.assertNotIn(str(tmp), mounted)


@unittest.skipUnless(sys.platform == "win32", "Windows catalog API")
class RealDriverCatalogTests(unittest.TestCase):
    """A real, Microsoft-signed driver package from this machine's driver
    store: its catalog stores member names under the File attribute, which
    Test-FileCatalog cannot read."""

    def real_package(self):
        store = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
            "System32/DriverStore/FileRepository"
        )
        for folder in sorted(store.glob("*"))[:400]:
            infs = sorted(folder.glob("*.inf"))
            if len(infs) != 1:
                continue
            cats = inj.inf_catalogs(infs[0])
            if len(cats) == 1 and (folder / cats[0]).is_file():
                return folder, infs[0], folder / cats[0]
        self.skipTest("no single-INF signed package in the driver store")

    def test_a_real_driver_catalog_verifies_every_member(self):
        folder, inf, cat = self.real_package()
        members = inj.catalog_member_hashes(cat, folder)
        self.assertTrue(members["checked"], members)
        self.assertEqual(inj.catalog_problems(members, inf.name, cat.name), [])

    def test_a_changed_copy_of_a_real_package_is_refused(self):
        folder, inf, cat = self.real_package()
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        copy = tmp / folder.name
        shutil.copytree(folder, copy)
        changed = copy / inf.name
        changed.write_bytes(changed.read_bytes() + b"\r\n; changed\r\n")
        members = inj.catalog_member_hashes(copy / cat.name, copy)
        self.assertTrue(members["checked"], members)
        problems = inj.catalog_problems(members, inf.name, cat.name)
        self.assertTrue(any("differs from the signed catalog" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
