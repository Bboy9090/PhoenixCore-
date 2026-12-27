# ARCWYRE Drive capability convergence

ARCWYRE Drive is the public desktop product that converges the preserved BootForge Studio workflows with the guarded ARCWYRE Drive/PhoenixCore recovery interface. The product must not claim full parity until each row below is wired into the ARCWYRE Drive UI and passes its stated gate.

## Source authorities

- Current guarded desktop and recovery implementation: PhoenixCore `main` at `2b16b6718fce98567038ec0d26f8ba0f3350c4f4`, under `apps/phoenix-key`.
- Preserved full BootForge Studio source: PhoenixCore commit `92ae215c`, under `bootable_usb/BootForge`, `build_system`, `create_recovery_usb.py`, and `usb_toolkit`.
- Connected-device engine: pinned `libbootforge` revision in `apps/phoenix-key/src-tauri/Cargo.toml`.

The historical BootForge implementation is evidence of intended capability, not automatic release proof. It contains incomplete and placeholder paths, so code is migrated behind PhoenixCore's current fail-closed safety contracts rather than copied wholesale into a release.

## Required product surface

| Capability family | Required ARCWYRE Drive behavior | Current authority | Convergence state |
|---|---|---|---|
| Connected devices | Detect actionable USB peripherals, iPhone Recovery/DFU, and Android ADB/Fastboot while hiding ordinary endpoints | `libbootforge` + current desktop | Wired |
| Mobile companion | Phone app that connects to the desktop to see drives and connected devices, plan media, carry offline guides and diagnose, without ever writing media itself | `apps/arcwyre-mobile` (restored PhoenixCore Mobile) + desktop phone link (`companion_bridge.rs`) | Partial: signed read/propose phone link and app wired; phone client proven against the real Rust bridge over TCP; not yet run on a physical phone or simulator, no store build |
| Phone firmware inspection | Check Samsung Odin sets and Fastboot factory images before use, read-only, without talking to a phone | `firmware_bundles.rs` (migrated from Bobby's Workshop `samsung_bundle.rs` and `fastboot_factory.rs`) + Diagnostics view | Wired, inspection only. Samsung: slot classification, streamed `.tar.md5` MD5 with an explicit status (verified, mismatch, not checked, no footer), TAR headers checksum-verified with GNU long names, base-256 sizes and the ustar prefix read only on POSIX headers, LZ4, sparse and PIT detection, CSC and HOME_CSC conflict, cross-model and data-wipe warnings, PIT magic check. Fastboot: steps into the extracted folder, reads `android-info.txt` from the folder or from inside `image-*.zip` (zip64-aware reader, deflate capped at 64 KiB), lists the archive's partition images, previews vendor flash order, checks the board against the bootloader name, optional SHA-256. A/B is reported as a name hint only. No flashing executor; tested with synthetic archives, not yet with real vendor downloads |
| Edition feature gates | The UI shows a feature only when this build's backend serves it, and says why when not | `command_set!` + `registered_commands` in `main.rs`, `featureGates.ts`, `FeatureGate.tsx` (migrated from Bobby's Workshop and adapted) | Wired: each build's handler and its reported manifest come from one macro list, so they cannot drift (Bobby's Workshop kept a hand-written list). Image Library, macOS installer builder, host diagnostics, firmware check and Phone Link are gated on their commands, replacing the hard-coded store-safe flag. Firmware checking is now reachable in the store-safe build. A failed manifest locks gated features, with a Retry button. A Node drift test fails if the UI gates on an unregistered command or store-safe gains a write command. Paid licensing (Bobby's Workshop `license.rs`, Lemon Squeezy) not migrated: product decision pending |
| Removable media | Discover and identity-lock removable/external targets; block system, boot, fixed, read-only, unstable, or ambiguous disks | PhoenixCore current safety core | Wired |
| Raw image creation | Create media from a verified image with dry-run, explicit destructive consent, exact byte cap, cancellation, and full SHA-256 readback | PhoenixCore Windows writer + `write_posix_sacrificial_drive.py` | Windows wired; Linux/macOS writer wired into the desktop (Linux verified on a disposable loop device only); physical-USB runs on Linux and macOS still required |
| Cross-platform host support | Run on Windows, macOS, and Linux and create supported Windows, macOS, Linux, and ARCWYRE media where licensing and host tooling permit | historical platform providers + current scanners | Migration required |
| Windows installation media | Inspect ISO/WIM/ESD/SWM and extracted media, handle FAT32 limits and split-WIM layouts, and build UEFI-compatible media | current Recovery Forge + historical builder | Partial: inspection, FAT32 planning, verified staging and DISM split (Windows host) wired; creation now builds a GPT + FAT32 UEFI image bound to the prepared manifest (read back, checked by fsck.fat/mtools, booted by OVMF in QEMU) and hands it to the guarded writer. Legacy BIOS boot, NTFS/exFAT layouts for >4 GiB files without splitting, and real-PC boot evidence still required |
| Windows To Go | Create a portable Windows workspace only from a verified eligible Windows image, supported edition, external target, and validated boot layout | user-required product contract | Implementation and hardware proof required |
| Backup-to-drive recovery | Inspect WindowsImageBackup, VHD/VHDX, FFU, WinRE, local/external/cloud sources; bind source and target identities; preserve rollback evidence | current Recovery Forge | Read-only/evidence wired; restore executor intentionally locked |
| Clone and image | Capture a permitted source disk or partition to an image, verify it, resume safely, and restore only through a separately authorized plan | historical intent + current evidence primitives | Partial: capture of a whole drive or a single partition is wired on Windows, Linux and macOS. The source is opened read-only and busy or mounted sources are refused: Linux opens with O_EXCL; macOS checks every mounted volume, with APFS volumes resolved to their physical store (previously missed); Windows refuses the boot or system disk and any drive letter or folder mount, and needs administrator rights. An output stored on the source is refused (partitions, LVM/RAID, loop backing, Windows volume to disk). Images are checked with 64 MiB chunk SHA-256 and resume after verification, there is an optional second read of the source, and the receipt is bound to the drive's identity and records the source kind. Restore only goes through the guarded writer, and partition images are marked as having no partition table. Tested on a Linux loop device with partitions and on a fixed VHD mounted on Windows without a drive letter. Images are sparse (all-zero 1 MiB runs left as holes; NTFS files marked sparse) and optionally compressed with gzip or xz, but only after verification: the compressed copy must decompress to the raw image's SHA-256 before the raw image is removed. Expand re-checks that SHA-256 before a compressed capture reaches the guarded writer. The Media Builder partition picker lists the selected drive's partitions read-only (lsblk, diskutil, Get-Partition) and greys out mounted ones; partition capture is bound to the scanned drive with --parent-disk under the drive's identity. Restore of partition images still required |
| Multiboot | Build GPT/UEFI multiboot media for eligible Windows, Linux, macOS/OpenCore, and ARCWYRE sources with deterministic manifests | historical GRUB manager/builder | Partial: GPT/UEFI multiboot image wired for Linux live ISOs (casper, live-boot, archiso, Fedora dracut) booted from unchanged ISO files by an unsigned GRUB 2 menu, with kernel/initrd paths read from each ISO (Rock Ridge), a sorted hashed manifest, verified library ISOs only, and OVMF proof that GRUB loop-mounts every ISO and finds its kernel and initrd. Windows, macOS/OpenCore and ARCWYRE entries, Secure Boot (signed shim), ISOs of 4 GiB or more and real-hardware boot matrix still required |
| macOS installers | Build supported macOS installer/recovery media; distinguish Intel and Apple Silicon routes | historical macOS provider/OCLP pipeline + current platform gates | Implemented on macOS hosts: `scripts/hardware/build_macos_installer_image.py` verifies the Apple-signed installer, runs Apple's `createinstallmedia` into an hdiutil disk image (never a physical disk), converts it to a raw image and hands it to the guarded Media Builder writer. Apple silicon targets refuse installers older than macOS 11. Receipt records per-architecture boot steps, `model_compatibility_checked: false` and `bootability_claim: none`. Sequence tests run everywhere; the real-hdiutil test runs on macos-latest with a stand-in installer. Not yet tested with a real Apple installer or booted on a Mac. |
| OpenCore/OCLP | Detect exact Mac model, assess compatibility, obtain user-supplied or licensed assets, create EFI, retain consent and evidence, and never invent support | historical OCLP pipeline + current Intel/Apple Silicon gate | Migration and current OCLP validation required |
| Boot Camp | Inspect and verify Boot Camp support software, plan Intel Mac Windows recovery, preserve APFS/macOS, and reject traditional Boot Camp on Apple Silicon | current Recovery Forge | Planning wired; mutating execution locked |
| Linux media | Verify Linux images and build supported UEFI/BIOS media with optional persistence when explicitly configured | historical Linux provider/GRUB manager | Partial: hybrid-ISO/disk-image layout gate wired into the guarded writer; Linux image verification through the catalog verifier; optional persistence for casper (Ubuntu, "casper-rw") and live-boot (Debian, "persistence" + persistence.conf) built as a new image from a verified library ISO (GPT tables of any entry count or MBR isohybrid, validated by sgdisk/sfdisk/e2fsck, still booted by OVMF). Persistence needs mkfs.ext4 (Linux host) and the distribution's boot option; Fedora/other live systems and file-copy builds for non-hybrid ISOs still require migration |
| Boot repair | Inspect and plan EFI/BCD/WinRE and Linux bootloader repairs, require backups, and retain rollback evidence before mutation | current Recovery Forge | Windows planning/evidence wired; executors locked |
| Drivers and patches | Inventory, verify, and inject approved Windows/Boot Camp drivers or apply supported patch recipes without bundled unlicensed payloads | historical plugins/patch planner + current manifests | Migration and trust hardening required |
| Image library | Add, classify, hash, cache, download, and verify OS/recovery images with provenance and resumable transfer | historical image manager + current cloud stage + `verify_os_image.py` | Partial: library, cache and resumable HTTPS download wired (Range/If-Range resume, restarts when the server file changes, size cap, https-only redirects); every image is verified with its catalog mode and only verified, unchanged images are offered to Media Builder. Verification modes: publisher SHA-256/manifest, exact-board ChromeOS feed (the .zip by SHA-1 and size; an extracted .bin is never marked verified because the feed publishes only its size), Apple installer signature on macOS. Publisher manifest signatures (GPG) are not yet checked |
| Diagnostics | Hardware/profile detection, logs, reports, SMART/health where supported, and exportable evidence bundles | historical diagnostics + current evidence bundle | Partial: unified Diagnostics workspace wired (host profile, drives, SMART via smartctl / macOS SMART status / Windows reliability counters, battery wear on Linux, verdicts only from reported values, serials fingerprinted by default, exportable hashed report) and exposed read-only to ARCWYRE Drive Mobile; Windows/macOS battery data, logs collection and folding the report into recovery evidence bundles still required |
| Recipes and plugins | Signed/versioned recipes and governed plugins with explicit capabilities; fail closed for unknown or unsigned actions | historical managers + PhoenixCore governance | Migration required |
| Packaging | Produce signed/notarized Windows, macOS, and Linux installers from one release train with exact-SHA receipts | current workflows + historical packager | Windows/macOS workflows exist. macOS direct-download signing hardened: `tauri.conf.json` signs with the hardened runtime and an empty Developer ID entitlements file (`src-tauri/entitlements.developer-id.plist`), and `check-release-config.py` refuses JIT, library-validation, sandbox and committed-identity drift. Local scripts in `apps/phoenix-key/scripts/macos/` (migrated from Bobby's Workshop and adapted): app verify, release preflight, inside-out Developer ID signing with team check, keychain notary profile, and notarize with Accepted gate, staple and Gatekeeper check. Ad-hoc signing is exercised on macos-latest in CI. No real Developer ID signing or notarization has run yet: that needs the owner's Apple credentials. Linux product packaging required |

## Non-negotiable safety and truth rules

1. Browser and store-safe editions never expose raw disk mutation or external helper execution.
2. No target is selected automatically and no stale disk identity authorizes a write.
3. Every destructive action requires a fresh scan, exact target identity, preview, typed authorization, explicit data-loss acknowledgement, and retained result receipt.
4. Backup inspection never implies that a backup is restorable. A restore path stays locked until source integrity, destination safety, rollback evidence, and platform compatibility are proven.
5. Third-party bootloaders, patchers, operating-system images, drivers, and firmware are user-supplied or obtained from authorized upstream sources with license/provenance records.
6. Placeholder, template, simulated, or TODO implementations are never presented as completed features.

## Release gate

### Lane 1 implementation checkpoint

On 2026-10-05, the focused suite ran on Windows: 173 tests, no failures or
errors, 9 platform/privilege skips. The Linux run passed with one Windows-only
skip. Native Windows storage smoke created an app-owned 128 MB VHD, formatted
FAT32, detached/remounted read-only, verified 1 MB by SHA-256, and verified final
detach/deletion. This proves storage primitives only. It does not prove the
complete installer builder, OS image application, Windows To Go, or boot.
The retained evidence states that the storage run preceded final manifest
hardening and is not an exact final-commit native attestation.

Windows execution exposed zero file IDs in cached directory entries and
inconsistent ctime semantics between file handles and path stat. The manifest
now uses fresh path identities and explicit Windows creation timestamps while
retaining descriptor change-time checks. Named file/directory data streams are
rejected because they are outside the copy manifest. Windows identity checks
require Python 3.12 or newer.

The Windows installer preparation path now captures a complete source file manifest,
rechecks it before copying, creates an exclusive local workspace, verifies copied
bytes by readback, and invokes native DISM to split oversized WIM files. The desktop
UI exposes preparation, retained failure paths, and cooperative cancellation.
Live target planning binds fresh source and destination identities and remains
read-only. Unknown safety facts and unproven empty partition inventories block it.

Offline WIM application uses a new disposable workspace, a verified source snapshot,
native DISM image-index inspection and application, cancellation, and output hashes.
The desktop exposes this file-only application with native-owned cancellation.
Collectors resolve PowerShell through the native Windows system-directory API
and reject absent Boolean safety facts before converting their values. A portable
boot plan verifies the applied tree and VHDX binding facts but never grants write
authorization from supplied facts alone.
It is not a completed Windows To Go builder. Physical partitioning, volume binding,
boot configuration, portable-workspace policy, native Windows execution, and boot
validation remain required. Mocked tool tests establish contracts, not native tool
or hardware proof. These additions do not promote any capability row to `Wired`.

ARCWYRE Drive cannot be called feature-complete until every required row is either `Wired` with retained tests/evidence or explicitly excluded from the product contract by an approved decision. Store submission must use a capability-accurate description for the exact signed artifact; it must not advertise the still-locked writers, restore executors, or repair executors.
