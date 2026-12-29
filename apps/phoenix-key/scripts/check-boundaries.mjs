import "./inspection-passport.test.mjs";
import "./model-search.test.mjs";
import { readFileSync } from "node:fs";

const normalizeNewlines = (value) => value.replace(/\r\n/g, "\n");

const ui = normalizeNewlines(readFileSync(new URL("../src/main.tsx", import.meta.url), "utf8"));
const rust = normalizeNewlines(readFileSync(new URL("../src-tauri/src/main.rs", import.meta.url), "utf8"));
const evidence = normalizeNewlines(readFileSync(new URL("../../../scripts/hardware/capture_windows_drive_evidence.py", import.meta.url), "utf8"));
const writer = normalizeNewlines(readFileSync(new URL("../../../scripts/hardware/write_windows_sacrificial_drive.py", import.meta.url), "utf8"));
const tauri = JSON.parse(readFileSync(new URL("../src-tauri/tauri.conf.json", import.meta.url), "utf8"));
const convergence = normalizeNewlines(readFileSync(new URL("../../../docs/architecture/ARCWYRE_DRIVE_CAPABILITY_CONVERGENCE.md", import.meta.url), "utf8"));
const publicRuntimeSources = [
  ui,
  rust,
  normalizeNewlines(readFileSync(new URL("../src/RecoveryCenter.tsx", import.meta.url), "utf8")),
  normalizeNewlines(readFileSync(new URL("../src-tauri/src/recovery_center.rs", import.meta.url), "utf8")),
  normalizeNewlines(readFileSync(new URL("../src-tauri/src/mac_bootcamp_compat.rs", import.meta.url), "utf8")),
  normalizeNewlines(readFileSync(new URL("../src-tauri/src/platform_recovery.rs", import.meta.url), "utf8")),
  normalizeNewlines(readFileSync(new URL("../src-tauri/src/windows_recovery.rs", import.meta.url), "utf8")),
].join("\n");

const failures = [];
if (tauri.package.productName !== "ARCWYRE Drive") failures.push("public product name is not ARCWYRE Drive");
// The bundle identifier deliberately stays com.bobbysworld.phoenixkey so existing installs,
// store listings, signing and update channels keep the same app identity after the rename.
if (tauri.tauri.bundle.identifier !== "com.bobbysworld.phoenixkey") failures.push("ARCWYRE Drive must keep the stable com.bobbysworld.phoenixkey bundle identifier");
if (publicRuntimeSources.includes("Phoenix Key")) failures.push("public runtime still exposes the retired Phoenix Key name");
for (const capability of [
  "Connected devices",
  "Raw image creation",
  "Cross-platform host support",
  "Windows To Go",
  "Backup-to-drive recovery",
  "Clone and image",
  "Multiboot",
  "macOS installers",
  "OpenCore/OCLP",
  "Boot Camp",
  "Linux media",
  "Boot repair",
  "Drivers and patches",
  "Image library",
  "Diagnostics",
  "Recipes and plugins",
]) {
  if (!convergence.includes(`| ${capability} |`)) failures.push(`ARCWYRE Drive capability contract is missing ${capability}`);
}
if (ui.includes("demoDevices") || ui.includes("DEMO-DEVICE")) failures.push("production UI contains demo hardware");
if (!rust.includes("scan_connected_devices")) failures.push("BootForge peripheral scanner is not wired");
if (!rust.includes("filter(is_actionable_device)")) failures.push("raw USB endpoints are not filtered from Device Forge");
if (!rust.includes("DeviceFamily::IPhone") || !rust.includes("DeviceFamily::AndroidPhone")) failures.push("mobile-device family allowlist is missing");
if (!rust.includes("DeviceMode::Recovery") || !rust.includes("DeviceMode::Fastboot") || !rust.includes("DeviceMode::Dfu")) failures.push("recovery and service-mode allowlist is missing");
if (!ui.includes("Mouse, keyboard, receivers, hubs, host controllers, and internal USB endpoints are intentionally hidden.")) failures.push("service-device empty-state disclosure is missing");
if (!rust.includes("scan_media_targets")) failures.push("PhoenixCore media scanner is not wired");
if (!rust.includes("plan_media_build")) failures.push("PhoenixCore dry-run planner is not wired");
if (!rust.includes("--plan-write")) failures.push("media planner does not use PhoenixCore dry-run contract");
if (!rust.includes("prepare_media_write")) failures.push("safe-device write preparation is not wired");
if (!rust.includes("execute_media_write")) failures.push("safe-device physical writer is not wired");
// Each build's command surface is one `command_set!` list (it also feeds the
// registered_commands manifest), and each handler is selected by cfg.
const storeSafeStart = rust.indexOf('#[cfg(feature = "store-safe")]\ncommand_set! { STORE_SAFE_COMMANDS, store_safe_handler;');
const directStart = rust.indexOf('#[cfg(not(feature = "store-safe"))]\ncommand_set! { FULL_COMMANDS, full_handler;');
const handlersSelectedByCfg =
  rust.includes('#[cfg(feature = "store-safe")]\n    let builder = builder.invoke_handler(store_safe_handler());') &&
  rust.includes('#[cfg(not(feature = "store-safe"))]\n    let builder = builder.invoke_handler(full_handler());');
if (storeSafeStart === -1 || directStart === -1 || directStart <= storeSafeStart || !handlersSelectedByCfg) {
  failures.push("store-safe and direct Tauri command surfaces are not separated");
} else {
  const storeSafeSurface = rust.slice(storeSafeStart, directStart);
  for (const forbidden of [
    "scan_connected_devices",
    "scan_bootforge_inventory",
    "inspect_bootforge_file",
    "scan_media_targets",
    "inspect_macos_media_target",
    "prepare_media_write",
    "execute_media_write",
    "inspect_recovery_target_safety",
    "verify_windows_recovery_target_identity",
    "acquire_google_drive_picker_recovery",
    "capture_windows_recovery_baseline",
    "persist_windows_recovery_rollback_bundle",
  ]) {
    if (storeSafeSurface.includes(forbidden)) {
      failures.push(`store-safe Tauri command surface exposes ${forbidden}`);
    }
  }
  for (const required of [
    "distribution_profile",
    "inspect_image_artifact",
    "load_os_image_catalog",
    "assess_driver_readiness",
    "evaluate_precision_preflight",
    "list_toolkit_profiles",
    "plan_toolkit_profile",
    "create_mobile_pairing_preview",
    "generate_offline_recovery_guide",
    "plan_os_studio_workflow",
    "plan_bootitback_recovery",
    "evaluate_installit_verification",
    "analyze_windows_recovery_source",
    "plan_windows_recovery_source",
  ]) {
    if (!storeSafeSurface.includes(required)) {
      failures.push(`store-safe Tauri command surface is missing ${required}`);
    }
  }
}
if (!rust.includes('#[cfg(not(feature = "store-safe"))]\nconst SACRIFICIAL_WRITER_SOURCE')) {
  failures.push("store-safe builds still compile the embedded sacrificial writer source");
}
if (!rust.includes("verify_windows_recovery_target_identity")) {
  failures.push("fresh recovery target identity verification command is missing");
}
if (!rust.includes("destructive_acknowledgement")) failures.push("backend destructive acknowledgement is missing");
if (!evidence.includes('EXTERNAL_BUS_TYPES = {"USB", "SD", "MMC"}')) failures.push("external bus allowlist is missing");
if (!evidence.includes('target-is-boot-disk') || !evidence.includes('target-is-system-disk')) failures.push("boot/system target blocks are missing");
if (!evidence.includes('target-is-read-only')) failures.push("read-only target block is missing");
if (!evidence.includes('stable-device-identity-missing')) failures.push("stable target identity gate is missing");
if (!writer.includes("verify_live_identity")) failures.push("immediate pre-write identity rescan is missing");
if (!writer.includes("Full read-back SHA-256")) failures.push("full readback verification is missing");
if (!writer.includes("byte_cap")) failures.push("image-sized write cap is missing");
if (tauri.tauri.allowlist.all || tauri.tauri.allowlist.shell.all) failures.push("Tauri shell allowlist is open");
if (!ui.includes("Erase, Write and Verify")) failures.push("guarded physical write action is missing");
if (!ui.includes("authorization !== writePreparation.authorization_phrase")) failures.push("UI identity-bound authorization gate is missing");
const recoveryUi = normalizeNewlines(readFileSync(new URL("../src/RecoveryCenter.tsx", import.meta.url), "utf8"));
if (!recoveryUi.includes("target_stable_identity_sha256")) failures.push("Recovery Center does not expose stable target identity");
if (!recoveryUi.includes('"verify_windows_recovery_target_identity"')) failures.push("Recovery Center fresh target revalidation is not wired");
if (!recoveryUi.includes("Freshly Re-Verify Exact Target")) failures.push("Recovery Center revalidation action is missing");

const desk = normalizeNewlines(readFileSync(new URL("../src/RecoveryDesk.tsx", import.meta.url), "utf8"));
if (!ui.includes('view === "inspection"') || !ui.includes("<RecoveryDesk available=")) failures.push("Boot It Back inspection workspace is not integrated");
if (!desk.includes('invoke<UsbRecord[]>("scan_bootforge_inventory")') || !desk.includes('invoke<FileIdentity>("inspect_bootforge_file"') || !desk.includes('invoke<ImageInspectionReceipt>("inspect_image_artifact"')) failures.push("Boot It Back native commands are not wired");
for (const cmd of [
  "inspect_image_artifact",
  "load_os_image_catalog",
  "assess_driver_readiness",
  "evaluate_precision_preflight",
  "list_toolkit_profiles",
  "plan_toolkit_profile",
  "create_mobile_pairing_preview",
  "generate_offline_recovery_guide",
  "plan_os_studio_workflow",
  "plan_bootitback_recovery",
  "evaluate_installit_verification",
]) {
  if (!rust.slice(directStart).includes(cmd)) failures.push(`Recovery command is missing from direct Tauri command surface: ${cmd}`);
  if (!desk.includes(`"${cmd}"`)) failures.push(`Boot It Back workspace is not wired to ${cmd}`);
}
if (desk.includes("demoDevices") || desk.includes("DEMO-DEVICE")) failures.push("Boot It Back has fabricated hardware");
if (!rust.includes("capture_source_identity(path)?")) failures.push("Boot It Back integrity does not reuse the source identity engine");
if (!ui.includes("setSelectedMedia(null); // Operator must explicitly choose")) failures.push("physical media is not explicitly selected");
const studio = normalizeNewlines(readFileSync(new URL("../src/BootStudio.tsx", import.meta.url), "utf8"));
for (const name of ["boot_workspace_catalog", "plan_opencore_target", "inspect_boot_workspace"]) {
  if (!studio.includes('"'+name+'"') || !rust.slice(directStart).includes(name)) failures.push("Boot workspace missing native wiring: "+name);
  if (rust.slice(storeSafeStart, directStart).includes(name)) failures.push("Boot workspace command exposed to store-safe: "+name);
}
if (!ui.includes("<BootStudio") || !studio.includes("No writes")) failures.push("Boot workspace read-only interface missing");
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
console.log("ARCWYRE Drive repository boundaries verified.");
