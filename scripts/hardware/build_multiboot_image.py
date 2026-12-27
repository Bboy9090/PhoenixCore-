#!/usr/bin/env python3
"""Build a GPT/UEFI multiboot USB image that starts several Linux ISOs from files.

Layout (via build_fat32_media_image.py): GPT + one FAT32 partition holding
  /EFI/BOOT/BOOTX64.EFI          GRUB, built here with grub-mkstandalone
  /boot/grub/arcwyre-multiboot.cfg  generated menu
  /iso/<name>.iso                the verified ISOs, unchanged
  /arcwyre-multiboot.json        deterministic manifest (sorted, hashed)

Each menu entry uses the live system's own boot-from-ISO-file support, with
kernel and initrd paths read from the ISO's directory tree (never guessed):
  casper (Ubuntu)      iso-scan/filename=
  live-boot (Debian)   findiso=
  dracut (Fedora)      iso-scan/filename= + root=live:CDLABEL=<volume label>
  archiso (Arch)       img_dev=/dev/disk/by-uuid/<FAT serial> img_loop=
Other ISOs are refused. Each ISO must be smaller than 4 GiB (FAT32).
GRUB built here is unsigned: PCs with Secure Boot enabled will refuse it.
The image is written to a USB drive only by ARCWYRE Drive's guarded writer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_fat32_media_image as fat  # noqa: E402

SCHEMA = "bws.multiboot-image/v1"
GRUB_MODULES = "part_gpt part_msdos fat iso9660 loopback linux normal configfile echo test search search_fs_file regexp all_video gfxterm halt"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,120}\.iso$")
CFG_SAFE = re.compile(r"^[A-Za-z0-9._+/=:-]*$")
PROBE_MARKER = "PHOENIX_KEY_UEFI_BOOT_OK"


class MultibootError(RuntimeError):
    pass


# ─── ISO-9660 directory reading (Rock Ridge names when present) ─────────────


class Iso:
    def __init__(self, path: Path):
        self.path = path
        self.f = path.open("rb")
        self.f.seek(16 * 2048)
        pvd = self.f.read(2048)
        if pvd[0] != 1 or pvd[1:6] != b"CD001":
            raise MultibootError(f"{path.name} is not an ISO-9660 image")
        self.volume_label = pvd[40:72].decode("ascii", errors="ignore").strip()
        self.root = self._record_extent(pvd[156:190])

    def close(self) -> None:
        self.f.close()

    @staticmethod
    def _record_extent(record: bytes) -> tuple[int, int]:
        return (
            struct.unpack_from("<I", record, 2)[0],
            struct.unpack_from("<I", record, 10)[0],
        )

    def _entries(
        self, extent: tuple[int, int]
    ) -> list[tuple[str, bool, tuple[int, int]]]:
        lba, length = extent
        self.f.seek(lba * 2048)
        data = self.f.read(min(length, 4 * 1024 * 1024))
        out, i = [], 0
        while i < len(data):
            size = data[i]
            if size == 0:
                i = (i // 2048 + 1) * 2048
                continue
            rec = data[i : i + size]
            name_len = rec[32]
            raw = rec[33 : 33 + name_len]
            if raw not in (b"\x00", b"\x01"):
                name = raw.decode("ascii", errors="ignore").split(";")[0].rstrip(".")
                su_start = 33 + name_len + (1 - name_len % 2)
                rr = self._rock_ridge_name(rec[su_start:])
                out.append(
                    (rr or name.lower(), bool(rec[25] & 0x02), self._record_extent(rec))
                )
            i += size
        return out

    @staticmethod
    def _rock_ridge_name(su: bytes) -> str | None:
        j, parts = 0, []
        while j + 4 <= len(su):
            sig, length = su[j : j + 2], su[j + 2]
            if length < 4:
                break
            if sig == b"NM" and j + 5 <= len(su):
                parts.append(su[j + 5 : j + length].decode("utf-8", errors="ignore"))
            j += length
        return "".join(parts) or None

    def listdir(self, path: str) -> list[str]:
        extent = self.root
        for part in [p for p in path.strip("/").split("/") if p]:
            match = [e for e in self._entries(extent) if e[0] == part and e[1]]
            if not match:
                return []
            extent = match[0][2]
        return [name for name, _, _ in self._entries(extent)]


# ─── Menu entries ────────────────────────────────────────────────────────────


def _pick(names: list[str], *patterns: str) -> str | None:
    for pattern in patterns:
        hits = sorted(n for n in names if re.fullmatch(pattern, n))
        if hits:
            return hits[-1]
    return None


def plan_entry(iso_path: Path, file_name: str, title: str) -> dict[str, Any]:
    iso = Iso(iso_path)
    try:
        top = set(iso.listdir("/"))
        loop_path = f"/iso/{file_name}"
        if "casper" in top:
            names = iso.listdir("/casper")
            kernel, initrd = _pick(names, r"vmlinuz", r"vmlinuz\.efi"), _pick(
                names, r"initrd", r"initrd\.lz", r"initrd\.gz"
            )
            flavor, base = "casper", "/casper"
            params = f"boot=casper iso-scan/filename={loop_path} quiet splash ---"
        elif "live" in top:
            names = iso.listdir("/live")
            kernel, initrd = _pick(names, r"vmlinuz", r"vmlinuz-.*"), _pick(
                names, r"initrd\.img", r"initrd\.img-.*"
            )
            flavor, base = "live-boot", "/live"
            params = f"boot=live components findiso={loop_path} quiet splash"
        elif "arch" in top:
            names = iso.listdir("/arch/boot/x86_64")
            kernel, initrd = _pick(names, r"vmlinuz-linux"), _pick(
                names, r"initramfs-linux\.img"
            )
            flavor, base = "archiso", "/arch/boot/x86_64"
            params = f"img_dev=/dev/disk/by-uuid/@FAT_SERIAL@ img_loop={loop_path} archisobasedir=arch"
        elif "images" in top and "pxeboot" in iso.listdir("/images"):
            names = iso.listdir("/images/pxeboot")
            kernel, initrd = _pick(names, r"vmlinuz"), _pick(names, r"initrd\.img")
            flavor, base = "dracut", "/images/pxeboot"
            label = iso.volume_label
            if not label or not CFG_SAFE.match(label):
                raise MultibootError(
                    f"{file_name}: volume label {label!r} cannot be passed safely on the kernel command line"
                )
            params = f"iso-scan/filename={loop_path} root=live:CDLABEL={label} rd.live.image quiet"
        else:
            raise MultibootError(
                f"{file_name}: not a casper, live-boot, archiso or Fedora live ISO; multiboot does not support it"
            )
        if not kernel or not initrd:
            raise MultibootError(
                f"{file_name}: kernel or initrd not found under {base}"
            )
        return {
            "file_name": file_name,
            "title": title,
            "flavor": flavor,
            "kernel": f"{base}/{kernel}",
            "initrd": f"{base}/{initrd}",
            "kernel_params": params,
            "iso_volume_label": iso.volume_label,
        }
    finally:
        iso.close()


def render_menu(entries: list[dict[str, Any]], fat_serial: str, probe: bool) -> str:
    lines = [
        "# Generated by ARCWYRE Drive. Each entry starts an unchanged ISO file from /iso.",
        "set timeout=10",
        "set default=0",
        "insmod part_gpt",
        "insmod fat",
        "insmod iso9660",
        "insmod loopback",
        "insmod linux",
        "search --no-floppy --file --set=root /arcwyre-multiboot.json",
        "",
    ]
    if probe:
        lines[1] = "set timeout=0"
        lines += ['menuentry "ARCWYRE self-check" {']
        for e in entries:
            lines += [
                f'  if loopback loop ($root)/iso/{e["file_name"]}; then',
                f'    if test -f (loop){e["kernel"]}; then if test -f (loop){e["initrd"]}; then echo "ARCWYRE_PROBE_OK {e["file_name"]}"; fi; fi',
                "    loopback -d loop",
                "  fi",
            ]
        lines += [f'  echo "{PROBE_MARKER}"', "  halt", "}", ""]
    for e in entries:
        params = e["kernel_params"].replace("@FAT_SERIAL@", fat_serial)
        for value in (e["file_name"], e["kernel"], e["initrd"]):
            if not CFG_SAFE.match(value):
                raise MultibootError(f"unsafe character in {value!r}")
        title = re.sub(r"[^A-Za-z0-9 ._()+-]", "", e["title"])[:60] or e["file_name"]
        lines += [
            f'menuentry "{title}" {{',
            f'  loopback loop ($root)/iso/{e["file_name"]}',
            f'  linux (loop){e["kernel"]} {params}',
            f'  initrd (loop){e["initrd"]}',
            "}",
            "",
        ]
    lines += ['menuentry "Reboot" { reboot }', 'menuentry "Power off" { halt }', ""]
    return "\n".join(lines)


def build_grub_efi(out: Path) -> str:
    tool = shutil.which("grub-mkstandalone")
    if not tool or not Path("/usr/lib/grub/x86_64-efi").is_dir():
        raise MultibootError(
            "grub-mkstandalone with x86_64-efi modules is required (install grub-efi-amd64-bin)"
        )
    with tempfile.TemporaryDirectory(prefix="arcwyre-grub-") as tmp:
        stub = Path(tmp) / "grub.cfg"
        stub.write_text(
            "search --no-floppy --file --set=root /boot/grub/arcwyre-multiboot.cfg\nconfigfile ($root)/boot/grub/arcwyre-multiboot.cfg\n",
            encoding="ascii",
        )
        result = subprocess.run(
            [
                tool,
                "-O",
                "x86_64-efi",
                f"--modules={GRUB_MODULES}",
                "--locales=",
                "--fonts=",
                "--themes=",
                "-o",
                str(out),
                f"boot/grub/grub.cfg={stub}",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise MultibootError(f"grub-mkstandalone failed: {result.stderr.strip()}")
    version = subprocess.run(
        [tool, "--version"], capture_output=True, text=True
    ).stdout.strip()
    return version


def build(
    isos: list[tuple[Path, str]], output: Path, probe: bool = False
) -> dict[str, Any]:
    if not isos:
        raise MultibootError("choose at least one ISO")
    if output.exists():
        raise MultibootError("output already exists; choose a new file name")
    seen: set[str] = set()
    planned = []
    for path, title in isos:
        if not path.is_file():
            raise MultibootError(f"{path} not found")
        name = path.name
        if not NAME_RE.match(name):
            raise MultibootError(
                f"{name}: rename the file to letters, digits, dots, dashes or underscores ending in .iso"
            )
        if name.lower() in seen:
            raise MultibootError(f"{name} is listed twice")
        seen.add(name.lower())
        if path.stat().st_size > fat.FAT32_MAX_FILE:
            raise MultibootError(
                f"{name} is 4 GiB or larger and cannot be stored on FAT32 multiboot media"
            )
        planned.append((path, plan_entry(path, name, title)))
    planned.sort(key=lambda item: item[1]["title"].lower())

    volume_id = int.from_bytes(os.urandom(4), "little")
    fat_serial = f"{volume_id >> 16:04X}-{volume_id & 0xFFFF:04X}"
    with tempfile.TemporaryDirectory(prefix="arcwyre-multiboot-") as tmp:
        tree = Path(tmp) / "tree"
        (tree / "EFI" / "BOOT").mkdir(parents=True)
        (tree / "boot" / "grub").mkdir(parents=True)
        (tree / "iso").mkdir()
        grub_version = build_grub_efi(tree / "EFI" / "BOOT" / "BOOTX64.EFI")
        entries = []
        for path, entry in planned:
            dest = tree / "iso" / entry["file_name"]
            try:
                os.link(path, dest)
            except OSError:
                shutil.copyfile(path, dest)
            entry["iso_sha256"] = fat.sha256_file(dest)
            entry["iso_size_bytes"] = dest.stat().st_size
            entries.append(entry)
        menu = render_menu(entries, fat_serial, probe)
        (tree / "boot" / "grub" / "arcwyre-multiboot.cfg").write_text(
            menu, encoding="ascii"
        )
        manifest = {
            "schema": SCHEMA + "-manifest",
            "grub": grub_version,
            "grub_efi_sha256": fat.sha256_file(tree / "EFI" / "BOOT" / "BOOTX64.EFI"),
            "menu_sha256": hashlib.sha256(menu.encode()).hexdigest(),
            "fat_serial": fat_serial,
            "entries": [
                {
                    k: e[k]
                    for k in (
                        "title",
                        "file_name",
                        "flavor",
                        "kernel",
                        "initrd",
                        "kernel_params",
                        "iso_sha256",
                        "iso_size_bytes",
                    )
                }
                for e in entries
            ],
        }
        (tree / "arcwyre-multiboot.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )
        image = fat.build_image(tree, output, "ARCWYREMB", volume_id=volume_id)
    if image["volume_serial"] != fat_serial:
        output.unlink(missing_ok=True)
        raise MultibootError("internal error: FAT serial mismatch")
    receipt = {
        "schema": SCHEMA,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "image_path": image["image_path"],
        "image_size_bytes": image["image_size_bytes"],
        "image_sha256": image["image_sha256"],
        "manifest": manifest,
        "manifest_sha256": hashlib.sha256(
            json.dumps(manifest, sort_keys=True).encode()
        ).hexdigest(),
        "self_check_entry": probe,
        "secure_boot": "unsigned GRUB: disable Secure Boot to start this media",
        "bootability_claim": "none",
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True).encode()
    ).hexdigest()
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--iso", action="append", default=[], help="PATH or PATH=Menu title (repeat)"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="test only: default entry opens every ISO and powers off",
    )
    args = parser.parse_args(argv)
    isos = []
    for item in args.iso:
        path, _, title = item.partition("=")
        isos.append((Path(path), title or Path(path).stem))
    try:
        receipt = build(isos, args.output, args.self_check)
    except (MultibootError, fat.BuildError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2
    print(json.dumps({"ok": True, "receipt": receipt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
