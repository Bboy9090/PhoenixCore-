# Unified recovery platform — capability and qualification ledger

Date: 2026-11-30. Owner-requested product consolidation proposal: Boot It Back + Phoenix Key. Working suite label: Phoenix Key Recovery Suite; public naming remains owner review. No repository deletion, wholesale merge, rebranding, new license sale, release or production activation authorized by this ledger.

## Baselines and boundary

- PhoenixCore main 487730bdd07f15db7d8c017832a8858633a2cbca; Bootforge-usb main 8e25bcf657984a80d92545487657979ab1cbf898.
- PhoenixCore PR #150 is merged (head ae8d4a962c3a77cc0eb5fe516816813dcabd41fc); historical 24/24 checkpoint is not current full-device certification.
- Read [product boundaries](PRODUCT_BOUNDARIES.md), [launch claims](LAUNCH_CLAIMS_MATRIX.json), [recovery hardening](evidence/RECOVERY_HARDENING_LEDGER_2026-09-18.md), [ZIES](../ZERO_ILLUSION_STANDARD.md). Existing evidence ledger is runtime append-only JSONL, not a backlog; do not append fictional implementation receipts.
- Boot It Back public brand and BootForge lineage are documented in the separate Bootforge-usb repository. Its read-only API policy remains intact. New mutation executors must live in a separate explicitly authorized layer, not weaken that library's policy.
- Adopt existing code through exact source review, tests, provenance, and license review. Preserve original assets, package IDs, branches and existing compatibility. No changes to unrelated native OS repositories.
- Status vocabulary: foundation = documented code/fixture evidence only; planned = not established; blocked = cannot execute until named gates pass. None implies installed or physical hardware qualification.

## Capability backlog (all items are release work, not shipped claims)

| ID | Priority | Capability | Current evidence | Required acceptance |
|---|---|---|---|---|
| U01 | P0 | Unified shell and shared device identity | Foundation | Import read-only observer without duplicating detection; identical source/target facts across modules; no implicit selection |
| U02 | P0 | Cross-host Windows/macOS/Linux removable-media inventory | Foundation | Real enumeration, stable and snapshot IDs, unplug/replug/substitution tests; reject ambiguous/internal/boot/system disks for media writes |
| U03 | P0 | Trusted OS acquisition and verified catalog | Foundation | Official source, version/build/architecture, signature/hash where supplied, license, resumable verified downloads; no untrusted fallback |
| U04 | P0 | Single-image ISO/IMG USB writer | Bounded writer contract; hardware blocked | Explicit selected sacrificial media; full byte readback; real BIOS/UEFI boot receipt; interruption and short-write failure |
| U05 | P1 | Windows installer creation incl. WIM/ESD/SWM | Planning foundation | Exact image index, FAT32 size handling, boot files and verified install on physical test target |
| U06 | P1 | Ventoy-class multiboot | Planned | Adopt reviewed compatible engine or implement; preserve existing image files; add/remove/update without reformat when supported; UEFI/legacy matrix |
| U07 | P1 | Persistence and removable SSD profiles | Planned | Per-image persistence tested after reboot; no cross-image state leakage |
| U08 | P1 | Secure Boot, GPT/MBR, BIOS/UEFI readiness | Foundation | Report actual signed boot chain and observed firmware state, test both modes; no key changes or disablement by default |
| U09 | P1 | Boot Readiness Passport and repair existing USB | Foundation | Distinguish verified bytes from actual boot; inspect boot files and partition state; repair only required boot partition; preserve payload hashes |
| U10 | P0 | Mac hardware/model and OS compatibility catalog | Boot Camp assessment foundation | Exact model identifier, CPU/GPU/Wi-Fi/storage/firmware and OS build; unknown hardware blocks unsupported claims |
| U11 | P0 | OpenCore Legacy Patcher integration | Planned; upstream review required | Pin supported upstream release and licenses/NOTICE; integrated target model/settings/build flow; no mere download link |
| U12 | P0 | Target-specific OpenCore EFI builder | Planned | Host vs target selection; validated target profile and model-specific SMBIOS compatibility settings; compare against upstream output; no unauthorized identity spoofing |
| U13 | P1 | EFI/kext manager and OpenCore validator | Planned | Resolve exact dependencies, validate config, inspect version and signatures/hashes; stage candidate and back up old EFI |
| U14 | P1 | macOS installer preparation on Mac | Planned | Use qualified Apple installer acquisition/createinstallmedia or upstream-supported adapter; actual boot proof on supported Intel target |
| U15 | P1 | macOS installer/EFI preparation from Windows | Planned; host limitation | Build validated portable EFI/artifacts and use qualified Mac-host helper or recovery handoff where macOS tools are required; no fake native createinstallmedia equivalence |
| U16 | P1 | macOS post-install/root patch management | Planned | Exact OS build and model; GPU/Wi-Fi/Bluetooth patch requirements, risk disclosure incl. SIP/AMFI where relevant; macOS-only adapter; restart and rollback qualification |
| U17 | P0 | Repair existing OpenCore EFI without reinstalling macOS | Planned | Backup current EFI to separate device; stage and validate new EFI; preserve APFS/data and other OS boot files; hardware boot + rollback receipt |
| U18 | P1 | OpenCore updates, patch reapplication and rollback | Planned | Detect upstream compatibility, retain last-known-good EFI, update only supported models/builds; verify post-update boot and patch status |
| U19 | P1 | Mac-native recovery and Boot Camp | Read-only compatibility and driver manifest foundation | Exact Intel Mac model/driver package, native supported routes; Apple Silicon is ARM/VM/recovery route, no traditional Boot Camp or universal OCLP claims |
| U20 | P0 | Windows boot-state analysis (EFI/BCD/WinRE) | Non-executable contract and planner | Distinct offline target; actual filesystem/boot state evidence; report healthy/no-fault instead of inventing repair |
| U21 | P0 | Non-reinstall Windows boot repair | Execution blocked today | Guarded native Windows/WinPE executor for verified BCDBoot/BCD/WinRE actions; save rollback, revalidate, preserve Windows/data partition, boot test |
| U22 | P0 | Portable Windows creation (Windows To Go style) | Planned; legacy Microsoft feature removed | Explicit edition/build/license and host capability; qualifying Windows external SSD installation and actual supported PC boot; no official support claim for modern unofficial variants |
| U23 | P0 | Repair portable Windows USB/SSD without rebuilding | Planned | Read current ESP/BCD/Windows partition and architecture; exact target and offline backup; repair boot only; compare payload hashes, real boot, rollback test |
| U24 | P1 | Windows creation/repair initiated from macOS | Planned; tool dependency | Mac frontend stages source and target plan; qualified Windows/WinPE or compatible VM adapter for required NTFS/DISM/BCDBoot operations; explicit safe USB ownership handoff |
| U25 | P1 | Repair macOS/OpenCore initiated from Windows | Planned | Inspect EFI and restore verified target-specific EFI only when safe; APFS/root patches require appropriate Mac/recovery context; no Windows-native claim beyond qualified scope |
| U26 | P1 | Linux boot repair and GRUB recovery | Planned | Verified distro-compatible rescue adapter; offline root/ESP mapping; preserve data; real boot and rollback |
| U27 | P0 | Read-only drive health and failing-drive acquisition | Planned | Real SMART/NVMe evidence with unknown states; ddrescue-class bounded image capture to distinct target, mapfile/resume, failing-drive test; never write source |
| U28 | P1 | Disk imaging, cloning and migration | Planned | Verified source read, image checksum, sparse/used-block support when qualified, restore to isolated target; partition/boot/data validation |
| U29 | P1 | Full system backup and bare-metal restore | Execution blocked | Backup/restore with explicit destructive authorization only after complete independent rollback and target proof; actual restored OS boots and file checks |
| U30 | P1 | Deleted file/partition recovery | Planned | Read-only TestDisk/PhotoRec-class adapters; recover to different storage; prove known-answer files; no guaranteed recovery promise |
| U31 | P1 | Filesystem inspection and repair | Planned | NTFS/APFS/ext/FAT/exFAT capability matrix; read-only first, offline supported tools only, backup/consent before mutation |
| U32 | P1 | Directory comparison and recovery preview | Planned / donor audit needed | Real file manifests, content hashes, changed/missing/added lists, bounded traversal and error disclosure |
| U33 | P1 | Snapshot vault and versioned backup/restore points | Planned | Independent backup destination, retention, incremental manifests, restore test and corrupt/missing snapshot detection |
| U34 | P1 | Rescue environment and curated utilities | Planned | Licensed WinPE/Linux components, signed/verifiable catalog, offline boot and repair scenario tests; no unauthorized redistribution |
| U35 | P2 | Fleet/PXE/automation and technician cases | Planned | Versioned recipes, approval gates, per-target receipts, role isolation, no silent batch writes |
| U36 | P0 | Evidence/rollback/session reports | Foundation | Bind source and target, actual operation, pre/post hashes, failure states, rollback proof, physical boot receipt; JSON/PDF where verified; no inferred success |
| U37 | P0 | Packaging, dependency and hardware qualification | Blocked | License inventory, reproducible builds, signing, OS/device matrix, failure injection, independent negative tests, exact artifact hash; no production promotion on planning/fixtures |

## Execution architecture

One frontend, capability registry, and policy engine; separate read-only discovery and privileged execution processes. Shared versioned contracts for target identity, source verification, plan, authorization, rollback, execution receipt, and boot proof. Native adapters only when supported, explicit handoff otherwise. A recovery attempt can end with unsupported, blocked, failed, verification pending, or verified; never automatic success. Repair-in-place is default preference, not a promise: failing hardware or missing rollback requires backup/recovery first. Never repartition or reformat merely to repair a boot entry. Internal/system disk recovery requires a separate offline, explicit authorization policy, not reuse of removable-media permissions. No security credential bypass, anti-theft bypass, silent firmware changes, or unauthorized keys/settings.

## Platform and upstream qualification references

- OpenCore Legacy Patcher: https://dortania.github.io/OpenCore-Legacy-Patcher/BUILD.html ; https://dortania.github.io/OpenCore-Legacy-Patcher/INSTALLER.html ; https://dortania.github.io/OpenCore-Legacy-Patcher/POST-INSTALL.html ; https://github.com/dortania/OpenCore-Legacy-Patcher/releases . Choose pinned stable release, exact model/build support; prerelease support is not production proof. OCLP targets supported legacy Intel Macs, not Apple Silicon/PowerPC. Review license and third-party payload notices before redistribution.
- Microsoft Windows To Go: https://learn.microsoft.com/windows/deployment/planning/windows-to-go-overview (removed Windows 10 2004 onward); BCDBoot: https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/bcdboot-command-line-options-techref-di . Modern portable Windows requires explicit unsupported/qualified labeling and licensing review.
- Apple Boot Camp: https://support.apple.com/en-la/102622 (Intel Mac Windows 10 path).
- Competitor acceptance targets: Rufus, Ventoy, balenaEtcher, Rescuezilla, Clonezilla, Macrium Reflect, SystemRescue, Hiren's BootCD PE, WinToUSB, TestDisk/PhotoRec and GNU ddrescue. Compare documented features and actual benchmarks later; no superiority claim now.

## Delivery order

1. Reconcile shared source/identity interfaces and existing candidate branches; no product source merge solely because of this ledger.
2. Add read-only inventory/catalog + target-model and boot inspection; use exact upstream fixtures.
3. Build EFI-only and portable-Windows repair plans; extend existing non-executable contracts with negative cases; stage rollback separately.
4. Qualify isolated Mac and Windows/WinPE execution adapters on disposable images, then sacrificial external hardware with explicit approval.
5. Multiboot, recovery engines and full restore after adapter gates; qualify packaging and hardware before any store or release claims.

Each row must acquire commit, exact-head test, evidence type, hardware identifier (redacted), artifact hash and blocker status before promotion. This document creates no hardware or CI evidence and grants no mutation authority.

## Boot workspaces candidate (2026-11-30)
U10–U13 and U22–U25: 83 exact target models from OCLP 2.5.1 (f40057a5292f4804b51bcfe78d5047c7302a6434); non-executable argument-vector planning; bounded read-only header observations from selected mounted EFI/Windows roots. No OCLP binary execution, EFI config parse, signing/boot verification, OS-specific compatibility conclusion, partition mutation, repair or installer creation. Separate direct desktop IPC only. Actual hardware/CI qualification outstanding. Upstream license retained in docs/third-party/OCLP-2.5.1-LICENSE.txt.

## Flagship interface candidate
Independent theme tokens (Obsidian, Arctic, Titanium), responsive recovery workspace, keyboard command palette for navigation only, native profile availability guard and reduced-motion support. No new physical operation enabled. In-browser preview remains non-executing. Requires actual browser/desktop keyboard, contrast, scaling and interaction qualification; FPS and latency are design targets only.

## 2026-12-04 BootMatch model discovery candidate
Search the pinned model catalog by exact identifier, descriptive name, CPU or stock graphics. Display matching counts and require a fresh exact selection after changing the filter. Eight deterministic fixture assertions added to the existing boundary-check entrypoint. Catalog data is not observed target hardware. No new native command, disk write, boot certification, or security setting change. Fresh CI and native usability qualification required.

## 2026-12-04 Boot Readiness Passport candidate
Serializes actual completed read-only header inspections with client observation timestamp, counts for observed/missing/other statuses, and explicit unsigned/non-certified/no-repair flags. User can view and copy JSON; clipboard failure offers manual copy. Clears result on path or role change. No filesystem write or new native command. Local path disclosure is explicit. Eight regression assertions in existing boundary check. Native clipboard usability and fresh CI unverified.
