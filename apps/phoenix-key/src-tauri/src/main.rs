#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod boot_repair_contract;
mod boot_workspace;
#[cfg(not(feature = "store-safe"))]
mod companion_bridge;
#[cfg(not(feature = "store-safe"))]
mod diagnostics;
mod firmware_bundles;
#[cfg_attr(feature = "store-safe", allow(dead_code))]
mod recipes;
mod data_preservation;
mod data_preservation_proof;
mod intel_mac_restore_gate;
mod mac_bootcamp_compat;
mod recovery_center;
mod recovery_diagnostics;
mod recovery_evidence_bundle;
mod recovery_hardware_campaign;
mod final_recovery_preflight;
mod image_inspector;
#[cfg(not(feature = "store-safe"))]
mod image_library;
mod mobile_pairing;
mod omnidriver_adapter;
mod os_catalog;
mod os_studio_planner;
mod preflight_state_machine;
mod recovery_install_engine;
mod recovery_session;
mod toolkit_builder;
#[cfg(test)]
mod adversarial_safety_tests;
mod restore_preflight;
mod rollback_destination;
mod restore_readiness;
mod restore_rollback_contract;
mod source_identity;
mod target_reenumeration;
mod target_safety;
mod windows_recovery;
mod windows_recovery_guard;
mod windows_target;

use boot_repair_contract::plan_windows_boot_repair;
use data_preservation::{
    create_target_data_preservation_decision, load_verified_target_data_backup_receipt,
    resolve_target_data_preservation_with_backup,
};
use data_preservation_proof::{
    load_backup_destination_identity_verification,
    load_target_data_backup_coverage_proof,
};
use intel_mac_restore_gate::assess_intel_mac_restore_readiness;
use mac_bootcamp_compat::inspect_mac_bootcamp_host;
use libbootforge::{scan_devices, DeviceFamily, DeviceInfo, DeviceMode};
use restore_preflight::assess_windows_restore_hardware_preflight;
use restore_readiness::assess_windows_restore_readiness;
use restore_rollback_contract::{
    plan_restore_target_rollback_contract, verify_restore_target_rollback_contract_sha256,
};
use rollback_destination::{assess_rollback_destination, RollbackDestinationVerification};
use recovery_center::{
    analyze_windows_recovery_source, plan_windows_recovery_source,
    verify_windows_recovery_source_identity,
};
use recovery_diagnostics::build_windows_recovery_diagnostics_export;
use recovery_evidence_bundle::{
    build_windows_recovery_evidence_bundle_v2,
    load_windows_recovery_hardware_campaign_manifest,
};
use recovery_hardware_campaign::assess_windows_recovery_hardware_campaign;
use final_recovery_preflight::assess_final_windows_recovery_preflight;
use recovery_session::build_windows_recovery_session_state;
use serde::Serialize;
use serde_json::{json, Value};
use source_identity::capture_source_identity;
use target_reenumeration::{
    compare_recovery_target_reenumeration,
};
use target_safety::{
    assess_recovery_target, verify_recovery_target_identity,
    RecoveryTargetIdentityVerification, RecoveryTargetSafety,
};
use std::{
    ffi::OsStr,
    fs,
    path::{Path, PathBuf},
    process::Command,
};
use windows_target::{resolve_target, TargetResolution};

#[cfg(not(feature = "store-safe"))]
const USB_CREATOR_SOURCE: &str = include_str!("../../../../usb_creator.py");
#[cfg(not(feature = "store-safe"))]
const DEVICE_SCANNER_SOURCE: &str = include_str!("../../../../device_scanner.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_SYSTEM_TOOLS_SOURCE: &str =
    include_str!("../../../../scripts/hardware/windows_system_tools.py");
#[cfg(not(feature = "store-safe"))]
const DRIVE_EVIDENCE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/capture_windows_drive_evidence.py");
#[cfg(not(feature = "store-safe"))]
const LINUX_DRIVE_EVIDENCE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/capture_linux_drive_evidence.py");
#[cfg(not(feature = "store-safe"))]
const MACOS_DRIVE_EVIDENCE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/capture_macos_drive_evidence.py");
#[cfg(not(feature = "store-safe"))]
const STABLE_TARGET_LOCATOR_SOURCE: &str =
    include_str!("../../../../scripts/hardware/find_windows_drive_by_stable_identity.py");
#[cfg(not(feature = "store-safe"))]
const SOURCE_DISK_RESOLVER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/resolve_windows_source_disk.py");
#[cfg(not(feature = "store-safe"))]
const PACKAGE_TRUST_INSPECTOR_SOURCE: &str =
    include_str!("../../../../scripts/hardware/inspect_recovery_package_trust.py");
#[cfg(not(feature = "store-safe"))]
const CLOUD_STAGE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/stage_cloud_recovery_payload.py");
#[cfg(not(feature = "store-safe"))]
const GOOGLE_DRIVE_ACQUISITION_SOURCE: &str =
    include_str!("../../../../scripts/hardware/acquire_google_drive_recovery.py");
#[cfg(not(feature = "store-safe"))]
const GOOGLE_DRIVE_PICKER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/google_drive_picker_recovery.py");
#[cfg(not(feature = "store-safe"))]
const FAT32_WINDOWS_MEDIA_PLANNER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/plan_fat32_windows_media.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_INSTALL_STAGING_SOURCE: &str =
    include_str!("../../../../scripts/hardware/stage_windows_install_media.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_INSTALL_PREPARATION_SOURCE: &str =
    include_str!("../../../../scripts/hardware/prepare_windows_install_media.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_INSTALL_TARGET_PLANNER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/plan_windows_install_target.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_OFFLINE_WORKSPACE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/prepare_windows_workspace.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_WORKSPACE_BOOT_PLANNER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/plan_windows_workspace_boot.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_IMAGE_METADATA_SOURCE: &str =
    include_str!("../../../../scripts/hardware/inspect_windows_image_metadata.py");
#[cfg(not(feature = "store-safe"))]
const BOOTCAMP_DRIVER_INSPECTOR_SOURCE: &str =
    include_str!("../../../../scripts/hardware/inspect_bootcamp_driver_package.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_BOOT_STATE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/capture_windows_boot_state.py");
#[cfg(not(feature = "store-safe"))]
const WINDOWS_ROLLBACK_BUNDLE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/persist_windows_rollback_bundle.py");
#[cfg(not(feature = "store-safe"))]
const RESTORE_ROLLBACK_CAPTURE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/capture_windows_restore_rollback.py");
#[cfg(not(feature = "store-safe"))]
const RESTORE_TARGET_BOOT_METADATA_SOURCE: &str =
    include_str!("../../../../scripts/hardware/capture_windows_restore_target_boot_metadata.py");
#[cfg(not(feature = "store-safe"))]
const SACRIFICIAL_WRITER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/write_windows_sacrificial_drive.py");
#[cfg(not(feature = "store-safe"))]
const MANIFEST_SIGNATURE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/verify_manifest_signature.py");
const OS_IMAGE_VERIFIER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/verify_os_image.py");
const PARTITION_RESTORE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/restore_partition_image.py");
const DRIVER_INJECTION_SOURCE: &str =
    include_str!("../../../../scripts/hardware/inject_windows_drivers.py");
const MACOS_INSTALLER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/build_macos_installer_image.py");
const DISK_CAPTURE_SOURCE: &str =
    include_str!("../../../../scripts/hardware/capture_disk_image.py");
const POSIX_WRITER_SOURCE: &str =
    include_str!("../../../../scripts/hardware/write_posix_sacrificial_drive.py");
const SMOKE_RECEIPT_ENV: &str = "PHOENIX_KEY_SMOKE_RECEIPT";
const TARGET_RESOLUTION_SCHEMA: &str = "phoenix_key.target_resolution.v1";
const WRITE_UNLOCK_ENV: &str = "BWS_ENABLE_SACRIFICIAL_DRIVE_WRITE";
const WRITE_UNLOCK_VALUE: &str = "I_ACCEPT_COMPLETE_DESTRUCTION_OF_NAMED_TEST_DRIVE";
const GOOGLE_DRIVE_CLIENT_ID_ENV: &str = "PHOENIX_KEY_GOOGLE_DRIVE_CLIENT_ID";
const GOOGLE_DRIVE_FILE_SCOPE: &str = "https://www.googleapis.com/auth/drive.file";
const STORE_SAFE_DISTRIBUTION: bool = cfg!(feature = "store-safe");

#[derive(Debug, Serialize)]
struct DistributionProfile {
    schema: &'static str,
    channel: &'static str,
    host_os: &'static str,
    store_safe: bool,
    hardware_scan: bool,
    media_planning: bool,
    physical_media_write: bool,
    external_helper_execution: bool,
    cloud_acquisition: bool,
    native_recovery_analysis: bool,
}

fn current_distribution_profile() -> DistributionProfile {
    if STORE_SAFE_DISTRIBUTION {
        DistributionProfile {
            schema: "phoenix_key.distribution_profile.v1",
            channel: "store-safe",
            host_os: std::env::consts::OS,
            store_safe: true,
            hardware_scan: false,
            media_planning: false,
            physical_media_write: false,
            external_helper_execution: false,
            cloud_acquisition: false,
            native_recovery_analysis: true,
        }
    } else {
        DistributionProfile {
            schema: "phoenix_key.distribution_profile.v1",
            channel: "direct",
            host_os: std::env::consts::OS,
            store_safe: false,
            hardware_scan: true,
            media_planning: true,
            physical_media_write: cfg!(any(windows, target_os = "linux", target_os = "macos")),
            external_helper_execution: true,
            cloud_acquisition: true,
            native_recovery_analysis: true,
        }
    }
}

#[tauri::command]
fn distribution_profile() -> DistributionProfile {
    current_distribution_profile()
}

#[derive(Debug, Serialize)]
struct SmokeSafetyBoundary {
    hardware_scan: &'static str,
    media_plan: &'static str,
    physical_write: &'static str,
    browser_hardware_fabrication: &'static str,
}

#[derive(Debug, Serialize)]
struct InstalledSmokeReceipt {
    schema_version: &'static str,
    app_id: &'static str,
    product_name: &'static str,
    version: &'static str,
    source_commit: &'static str,
    target_os: &'static str,
    target_arch: &'static str,
    process_id: u32,
    mode: &'static str,
    safety_boundary: SmokeSafetyBoundary,
    status: &'static str,
}

fn installed_smoke_receipt(process_id: u32) -> InstalledSmokeReceipt {
    InstalledSmokeReceipt {
        schema_version: "bws.phoenix-key-installed-smoke/v1",
        app_id: "phoenix-usb-creator",
        product_name: "ARCWYRE Drive",
        version: env!("CARGO_PKG_VERSION"),
        source_commit: option_env!("PHOENIX_KEY_SOURCE_COMMIT").unwrap_or("unrecorded"),
        target_os: std::env::consts::OS,
        target_arch: std::env::consts::ARCH,
        process_id,
        mode: "installed-executable-guarded-writer-smoke",
        safety_boundary: SmokeSafetyBoundary {
            hardware_scan: "not-invoked",
            media_plan: "not-invoked",
            physical_write: "guarded-not-invoked",
            browser_hardware_fabrication: "prohibited",
        },
        status: "pass",
    }
}

fn smoke_mode_requested() -> bool {
    std::env::args_os()
        .skip(1)
        .any(|argument| argument == OsStr::new("--smoke-test"))
}

fn write_installed_smoke_receipt(path: &Path) -> Result<(), String> {
    if let Some(parent) = path.parent().filter(|parent| !parent.as_os_str().is_empty()) {
        fs::create_dir_all(parent)
            .map_err(|error| format!("cannot create smoke receipt directory: {error}"))?;
    }

    let receipt = installed_smoke_receipt(std::process::id());
    let payload = serde_json::to_vec_pretty(&receipt)
        .map_err(|error| format!("cannot serialize installed smoke receipt: {error}"))?;
    fs::write(path, payload).map_err(|error| format!("cannot write installed smoke receipt: {error}"))
}

fn run_smoke_mode_if_requested() -> Result<bool, String> {
    if !smoke_mode_requested() {
        return Ok(false);
    }

    let receipt_path = std::env::var_os(SMOKE_RECEIPT_ENV)
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
        .ok_or_else(|| format!("{SMOKE_RECEIPT_ENV} is required for --smoke-test"))?;

    write_installed_smoke_receipt(&receipt_path)?;
    Ok(true)
}

#[tauri::command]
fn scan_connected_devices() -> Result<Vec<DeviceInfo>, String> {
    if STORE_SAFE_DISTRIBUTION {
        return Err("hardware scanning is disabled in the store-safe distribution".to_string());
    }
    scan_devices()
        .map(|devices| {
            devices
                .into_iter()
                .filter(is_actionable_device)
                .collect()
        })
        .map_err(|error| error.to_string())
}

// Boot It Back inventory: the unfiltered read-only engine is separate from
// Device Forge's service-device allowlist. Store-safe builds expose neither.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn scan_bootforge_inventory() -> Result<Vec<DeviceInfo>, String> {
    tauri::async_runtime::spawn_blocking(|| scan_devices().map_err(|error| error.to_string()))
        .await
        .map_err(|error| format!("USB inventory worker failed: {error}"))?
}

#[cfg(not(feature = "store-safe"))]
fn inspect_bootforge_file_inner(path: &Path) -> Result<source_identity::RecoverySourceIdentity, String> {
    let metadata = fs::symlink_metadata(path)
        .map_err(|error| format!("cannot inspect selected file: {error}"))?;
    if !metadata.is_file() || metadata.file_type().is_symlink() {
        return Err("select a regular local file, not a directory or device".to_string());
    }
    let identity = capture_source_identity(path)?;
    if identity.source_kind != "file_sha256" || !identity.complete || identity.scan_limited {
        return Err("complete regular-file SHA-256 evidence is required".to_string());
    }
    Ok(identity)
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn inspect_bootforge_file(file_path: String) -> Result<source_identity::RecoverySourceIdentity, String> {
    if file_path.trim().is_empty() {
        return Err("a local file path is required".to_string());
    }
    tauri::async_runtime::spawn_blocking(move || inspect_bootforge_file_inner(Path::new(&file_path)))
        .await
        .map_err(|error| format!("file integrity worker failed: {error}"))?
}

fn is_actionable_device(device: &DeviceInfo) -> bool {
    matches!(
        device.mode,
        DeviceMode::Recovery
            | DeviceMode::Dfu
            | DeviceMode::Bootloader
            | DeviceMode::Fastboot
            | DeviceMode::Adb
    ) || matches!(
        device.fingerprint.family,
        DeviceFamily::IPhone
            | DeviceFamily::IPad
            | DeviceFamily::AndroidPhone
            | DeviceFamily::AndroidTablet
    )
}

#[cfg(feature = "store-safe")]
fn bridge_directory() -> Result<PathBuf, String> {
    Err("external helper execution is disabled in the store-safe distribution".to_string())
}

/// Every helper `bridge_directory` stages, with its embedded source. The
/// elevated runner checks staged files against these (not against the
/// user-writable copies on disk) before anything runs as administrator. A test
/// keeps this list in step with `bridge_directory`.
#[cfg(not(feature = "store-safe"))]
const TRUSTED_HELPERS: &[(&str, &str)] = &[
    ("usb_creator.py", USB_CREATOR_SOURCE),
    ("device_scanner.py", DEVICE_SCANNER_SOURCE),
    ("windows_system_tools.py", WINDOWS_SYSTEM_TOOLS_SOURCE),
    ("capture_windows_drive_evidence.py", DRIVE_EVIDENCE_SOURCE),
    ("capture_linux_drive_evidence.py", LINUX_DRIVE_EVIDENCE_SOURCE),
    ("capture_macos_drive_evidence.py", MACOS_DRIVE_EVIDENCE_SOURCE),
    ("find_windows_drive_by_stable_identity.py", STABLE_TARGET_LOCATOR_SOURCE),
    ("resolve_windows_source_disk.py", SOURCE_DISK_RESOLVER_SOURCE),
    ("inspect_recovery_package_trust.py", PACKAGE_TRUST_INSPECTOR_SOURCE),
    ("stage_cloud_recovery_payload.py", CLOUD_STAGE_SOURCE),
    ("acquire_google_drive_recovery.py", GOOGLE_DRIVE_ACQUISITION_SOURCE),
    ("google_drive_picker_recovery.py", GOOGLE_DRIVE_PICKER_SOURCE),
    ("plan_fat32_windows_media.py", FAT32_WINDOWS_MEDIA_PLANNER_SOURCE),
    ("stage_windows_install_media.py", WINDOWS_INSTALL_STAGING_SOURCE),
    ("prepare_windows_install_media.py", WINDOWS_INSTALL_PREPARATION_SOURCE),
    ("plan_windows_install_target.py", WINDOWS_INSTALL_TARGET_PLANNER_SOURCE),
    ("prepare_windows_workspace.py", WINDOWS_OFFLINE_WORKSPACE_SOURCE),
    ("plan_windows_workspace_boot.py", WINDOWS_WORKSPACE_BOOT_PLANNER_SOURCE),
    ("inspect_windows_image_metadata.py", WINDOWS_IMAGE_METADATA_SOURCE),
    ("inspect_bootcamp_driver_package.py", BOOTCAMP_DRIVER_INSPECTOR_SOURCE),
    ("capture_windows_boot_state.py", WINDOWS_BOOT_STATE_SOURCE),
    ("persist_windows_rollback_bundle.py", WINDOWS_ROLLBACK_BUNDLE_SOURCE),
    ("capture_windows_restore_rollback.py", RESTORE_ROLLBACK_CAPTURE_SOURCE),
    ("capture_windows_restore_target_boot_metadata.py", RESTORE_TARGET_BOOT_METADATA_SOURCE),
    ("write_windows_sacrificial_drive.py", SACRIFICIAL_WRITER_SOURCE),
    ("write_posix_sacrificial_drive.py", POSIX_WRITER_SOURCE),
    ("capture_disk_image.py", DISK_CAPTURE_SOURCE),
    ("build_macos_installer_image.py", MACOS_INSTALLER_SOURCE),
    ("inject_windows_drivers.py", DRIVER_INJECTION_SOURCE),
    ("restore_partition_image.py", PARTITION_RESTORE_SOURCE),
    ("verify_os_image.py", OS_IMAGE_VERIFIER_SOURCE),
    ("verify_manifest_signature.py", MANIFEST_SIGNATURE_SOURCE),
    ("os_image_catalog.json", os_catalog::EMBEDDED_CATALOG_JSON),
    ("collect_diagnostics.py", diagnostics::COLLECTOR_SOURCE),
];

#[cfg(not(feature = "store-safe"))]
fn bridge_directory() -> Result<PathBuf, String> {
    let directory = std::env::temp_dir().join(format!("phoenix-key-{}", std::process::id()));
    fs::create_dir_all(&directory)
        .map_err(|error| format!("cannot create PhoenixCore bridge directory: {error}"))?;
    fs::write(directory.join("usb_creator.py"), USB_CREATOR_SOURCE)
        .map_err(|error| format!("cannot stage embedded USB creator: {error}"))?;
    fs::write(directory.join("device_scanner.py"), DEVICE_SCANNER_SOURCE)
        .map_err(|error| format!("cannot stage embedded device scanner: {error}"))?;
    fs::write(directory.join("windows_system_tools.py"), WINDOWS_SYSTEM_TOOLS_SOURCE)
        .map_err(|error| format!("cannot stage Windows system tool resolver: {error}"))?;
    fs::write(
        directory.join("capture_windows_drive_evidence.py"),
        DRIVE_EVIDENCE_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded drive evidence collector: {error}"))?;
    fs::write(
        directory.join("capture_linux_drive_evidence.py"),
        LINUX_DRIVE_EVIDENCE_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded Linux drive evidence collector: {error}"))?;
    fs::write(
        directory.join("capture_macos_drive_evidence.py"),
        MACOS_DRIVE_EVIDENCE_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded macOS drive evidence collector: {error}"))?;
    fs::write(
        directory.join("find_windows_drive_by_stable_identity.py"),
        STABLE_TARGET_LOCATOR_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded stable-target locator: {error}"))?;
    fs::write(
        directory.join("resolve_windows_source_disk.py"),
        SOURCE_DISK_RESOLVER_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded source-disk resolver: {error}"))?;
    fs::write(
        directory.join("inspect_recovery_package_trust.py"),
        PACKAGE_TRUST_INSPECTOR_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded package trust inspector: {error}"))?;
    fs::write(
        directory.join("stage_cloud_recovery_payload.py"),
        CLOUD_STAGE_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded cloud staging helper: {error}"))?;
    fs::write(
        directory.join("acquire_google_drive_recovery.py"),
        GOOGLE_DRIVE_ACQUISITION_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded Drive acquisition helper: {error}"))?;
    fs::write(
        directory.join("google_drive_picker_recovery.py"),
        GOOGLE_DRIVE_PICKER_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded Google Picker helper: {error}"))?;
    fs::write(
        directory.join("plan_fat32_windows_media.py"),
        FAT32_WINDOWS_MEDIA_PLANNER_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded FAT32 media planner: {error}"))?;
    fs::write(directory.join("stage_windows_install_media.py"), WINDOWS_INSTALL_STAGING_SOURCE)
        .map_err(|error| format!("cannot stage Windows installer staging helper: {error}"))?;
    fs::write(directory.join("prepare_windows_install_media.py"), WINDOWS_INSTALL_PREPARATION_SOURCE)
        .map_err(|error| format!("cannot stage Windows installer preparation helper: {error}"))?;
    fs::write(directory.join("plan_windows_install_target.py"), WINDOWS_INSTALL_TARGET_PLANNER_SOURCE)
        .map_err(|error| format!("cannot stage Windows installer target planner: {error}"))?;
    fs::write(directory.join("prepare_windows_workspace.py"), WINDOWS_OFFLINE_WORKSPACE_SOURCE)
        .map_err(|error| format!("cannot stage Windows offline workspace helper: {error}"))?;
    fs::write(
        directory.join("plan_windows_workspace_boot.py"),
        WINDOWS_WORKSPACE_BOOT_PLANNER_SOURCE,
    )
    .map_err(|error| format!("cannot stage Windows workspace boot planner: {error}"))?;
    fs::write(
        directory.join("inspect_windows_image_metadata.py"),
        WINDOWS_IMAGE_METADATA_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded Windows image metadata inspector: {error}"))?;
    fs::write(
        directory.join("inspect_bootcamp_driver_package.py"),
        BOOTCAMP_DRIVER_INSPECTOR_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded Boot Camp driver inspector: {error}"))?;
    fs::write(
        directory.join("capture_windows_boot_state.py"),
        WINDOWS_BOOT_STATE_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded Windows boot-state collector: {error}"))?;
    fs::write(
        directory.join("persist_windows_rollback_bundle.py"),
        WINDOWS_ROLLBACK_BUNDLE_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded rollback-bundle helper: {error}"))?;
    fs::write(
        directory.join("capture_windows_restore_rollback.py"),
        RESTORE_ROLLBACK_CAPTURE_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded restore rollback-capture helper: {error}"))?;
    fs::write(
        directory.join("capture_windows_restore_target_boot_metadata.py"),
        RESTORE_TARGET_BOOT_METADATA_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded restore target boot-metadata helper: {error}"))?;
    fs::write(
        directory.join("write_windows_sacrificial_drive.py"),
        SACRIFICIAL_WRITER_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded physical writer: {error}"))?;
    fs::write(
        directory.join("write_posix_sacrificial_drive.py"),
        POSIX_WRITER_SOURCE,
    )
    .map_err(|error| format!("cannot stage embedded Linux/macOS physical writer: {error}"))?;
    fs::write(directory.join("capture_disk_image.py"), DISK_CAPTURE_SOURCE)
        .map_err(|error| format!("cannot stage the drive capture helper: {error}"))?;
    fs::write(directory.join("build_macos_installer_image.py"), MACOS_INSTALLER_SOURCE)
        .map_err(|error| format!("cannot stage the macOS installer builder: {error}"))?;
    fs::write(directory.join("inject_windows_drivers.py"), DRIVER_INJECTION_SOURCE)
        .map_err(|error| format!("cannot stage the driver injector: {error}"))?;
    fs::write(directory.join("restore_partition_image.py"), PARTITION_RESTORE_SOURCE)
        .map_err(|error| format!("cannot stage the partition restorer: {error}"))?;
    fs::write(directory.join("verify_os_image.py"), OS_IMAGE_VERIFIER_SOURCE)
        .map_err(|error| format!("cannot stage embedded OS image verifier: {error}"))?;
    fs::write(directory.join("verify_manifest_signature.py"), MANIFEST_SIGNATURE_SOURCE)
        .map_err(|error| format!("cannot stage the manifest signature checker: {error}"))?;
    fs::write(
        directory.join("os_image_catalog.json"),
        os_catalog::EMBEDDED_CATALOG_JSON,
    )
    .map_err(|error| format!("cannot stage embedded OS image catalog: {error}"))?;
    fs::write(directory.join("collect_diagnostics.py"), diagnostics::COLLECTOR_SOURCE)
        .map_err(|error| format!("cannot stage the diagnostics collector: {error}"))?;
    Ok(directory)
}

fn python_candidates() -> &'static [&'static str] {
    if cfg!(windows) {
        &["python", "py"]
    } else {
        &["python3", "python"]
    }
}

fn run_python_json(
    script: &Path,
    args: &[&str],
    environment: &[(&str, &str)],
) -> Result<Value, String> {
    let mut failures = Vec::new();
    for candidate in python_candidates() {
        let mut command = Command::new(candidate);
        if *candidate == "py" {
            command.arg("-3");
        }
        command.arg(script).args(args).envs(environment.iter().copied());
        match command.output() {
            Ok(output) if output.status.success() => {
                return serde_json::from_slice::<Value>(&output.stdout).map_err(|error| {
                    format!(
                        "ARCWYRE Drive helper returned invalid JSON: {error}; stdout={}",
                        String::from_utf8_lossy(&output.stdout)
                    )
                });
            }
            Ok(output) => {
                // The helper ran and reported its own failure: pass that on
                // rather than calling Python unavailable.
                if let Some(error) = helper_error_envelope(&output.stdout) {
                    return Err(error);
                }
                failures.push(format!(
                    "{candidate}: {}",
                    String::from_utf8_lossy(&output.stderr).trim()
                ))
            }
            Err(error) => failures.push(format!("{candidate}: {error}")),
        }
    }
    Err(format!(
        "ARCWYRE Drive Python helper unavailable: {}",
        failures.join(" | ")
    ))
}

/// The `{"ok": false, "error": ...}` line a helper printed before exiting
/// with an error status, if any.
fn helper_error_envelope(stdout: &[u8]) -> Option<String> {
    let text = String::from_utf8_lossy(stdout);
    let line = text.lines().rev().find(|line| line.trim_start().starts_with('{'))?;
    let value: Value = serde_json::from_str(line).ok()?;
    if value.get("ok") != Some(&Value::Bool(false)) {
        return None;
    }
    let error = value.get("error").and_then(Value::as_str)?;
    Some(match value.get("detail").and_then(Value::as_str) {
        Some(detail) if !detail.is_empty() => format!("{error}: {detail}"),
        _ => error.to_string(),
    })
}

#[cfg_attr(windows, allow(dead_code))]
fn shell_single_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

/// Run a helper as root on Linux (pkexec) or macOS (the system administrator
/// prompt). The user approves every elevation; nothing is cached by this app.
///
/// The staged helper folder is writable by the app's own user, so its files
/// are not trusted across the privilege boundary. As root, a fixed bootstrap
/// (passed on the command line, never read from disk) copies the helpers into
/// a fresh root-only folder, checks each copy against the SHA-256 of the
/// source embedded in this app, refuses to run if any differs, and then runs
/// only the verified copy with an isolated interpreter (`python3 -I`).
#[cfg(not(windows))]
fn run_python_json_elevated(
    script: &Path,
    args: &[&str],
    environment: &[(&str, &str)],
) -> Result<Value, String> {
    let words = elevated_command_words(script, args, environment)?;
    let output = if cfg!(target_os = "macos") {
        let shell = words
            .iter()
            .map(|word| shell_single_quote(word))
            .collect::<Vec<_>>()
            .join(" ");
        let applescript = format!(
            "do shell script \"{}\" with administrator privileges",
            shell.replace('\\', "\\\\").replace('"', "\\\"")
        );
        Command::new("/usr/bin/osascript")
            .arg("-e")
            .arg(applescript)
            .output()
    } else {
        Command::new("pkexec").args(&words).output()
    }
    .map_err(|error| format!("cannot request administrator rights for the writer: {error}"))?;

    if !output.status.success() {
        return Err(format!(
            "writer did not complete: {} {}",
            String::from_utf8_lossy(&output.stderr).trim(),
            String::from_utf8_lossy(&output.stdout).trim()
        ));
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    let line = stdout
        .lines()
        .rev()
        .find(|line| line.trim_start().starts_with('{'))
        .ok_or_else(|| format!("writer returned no JSON receipt: {stdout}"))?;
    serde_json::from_str::<Value>(line.trim())
        .map_err(|error| format!("writer returned invalid JSON: {error}; stdout={stdout}"))
}

/// The root command line: env, `python3 -I -c BOOTSTRAP`, the staging folder,
/// the pinned `name=sha256` list, the helper name and its arguments.
#[cfg(not(windows))]
fn elevated_command_words(script: &Path, args: &[&str], environment: &[(&str, &str)]) -> Result<Vec<String>, String> {
    let directory = script
        .parent()
        .ok_or_else(|| "helper has no staging folder".to_string())?
        .to_string_lossy()
        .to_string();
    let script_name = script
        .file_name()
        .ok_or_else(|| "helper has no file name".to_string())?
        .to_string_lossy()
        .to_string();
    let pins = trusted_helper_pins()?;
    if !pins.iter().any(|pin| pin.starts_with(&format!("{script_name}="))) {
        return Err(format!("{script_name} is not an embedded helper; refusing to run it as administrator"));
    }
    Ok(bootstrap_words(&directory, pins, &script_name, args, environment))
}

#[cfg(not(windows))]
fn bootstrap_words(directory: &str, pins: Vec<String>, script_name: &str, args: &[&str], environment: &[(&str, &str)]) -> Vec<String> {
    let mut words: Vec<String> = vec!["/usr/bin/env".to_string()];
    for (key, value) in environment {
        words.push(format!("{key}={value}"));
    }
    words.extend(["python3".to_string(), "-I".to_string(), "-c".to_string(), ELEVATED_BOOTSTRAP.to_string()]);
    words.push(directory.to_string());
    words.push(pins.len().to_string());
    words.extend(pins);
    words.push(script_name.to_string());
    words.extend(args.iter().map(|arg| arg.to_string()));
    words
}

/// `name=sha256` for every embedded helper, computed from the sources compiled
/// into this binary (never from the staged files).
#[cfg(all(not(windows), not(feature = "store-safe")))]
fn trusted_helper_pins() -> Result<Vec<String>, String> {
    use sha2::{Digest, Sha256};
    Ok(TRUSTED_HELPERS
        .iter()
        .map(|(name, source)| {
            let digest = Sha256::digest(source.as_bytes());
            let hex: String = digest.iter().map(|byte| format!("{byte:02x}")).collect();
            format!("{name}={hex}")
        })
        .collect())
}

#[cfg(all(not(windows), feature = "store-safe"))]
fn trusted_helper_pins() -> Result<Vec<String>, String> {
    Err("external helper execution is disabled in the store-safe distribution".to_string())
}

/// Runs as root: copy the pinned helpers from the staging folder into a new
/// root-only folder, verify each copy's SHA-256, then run the requested one.
#[cfg(not(windows))]
const ELEVATED_BOOTSTRAP: &str = r#"import hashlib, json, os, runpy, shutil, sys, tempfile
src = sys.argv[1]; n = int(sys.argv[2]); pins = sys.argv[3:3 + n]; script = sys.argv[3 + n]; rest = sys.argv[4 + n:]
dst = tempfile.mkdtemp(prefix="arcwyre-elevated-")
try:
    names = []
    for pin in pins:
        name, digest = pin.split("=", 1)
        if not name or "/" in name or name.startswith("."):
            print(json.dumps({"ok": False, "error": "invalid helper name"}))
            raise SystemExit(3)
        path = os.path.join(src, name)
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as handle:
            data = handle.read()
        if hashlib.sha256(data).hexdigest() != digest:
            print(json.dumps({"ok": False, "error": "helper " + name + " changed after staging; refusing to run it as administrator"}))
            raise SystemExit(3)
        with open(os.path.join(dst, name), "xb") as handle:
            handle.write(data)
        names.append(name)
    if script not in names:
        print(json.dumps({"ok": False, "error": "helper " + script + " is missing"}))
        raise SystemExit(3)
    sys.argv = [os.path.join(dst, script)] + rest
    sys.path.insert(0, dst)
    runpy.run_path(sys.argv[0], run_name="__main__")
finally:
    shutil.rmtree(dst, ignore_errors=True)
"#;

fn run_phoenixcore(args: &[&str]) -> Result<Value, String> {
    let directory = bridge_directory()?;
    let script = directory.join("usb_creator.py");
    let result = run_python_json(&script, args, &[]);
    let _ = fs::remove_dir_all(&directory);
    result
}

fn source_commit() -> Result<&'static str, String> {
    let commit = option_env!("PHOENIX_KEY_SOURCE_COMMIT").unwrap_or("");
    if commit.len() == 40
        && commit
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    {
        Ok(commit)
    } else {
        Err("this ARCWYRE Drive build lacks a valid 40-character source commit".to_string())
    }
}

fn expected_authorization(
    target: &str,
    identity: &str,
    size: u64,
    source_sha256: &str,
) -> String {
    format!(
        "I AUTHORIZE COMPLETE DESTRUCTION OF {} IDENTITY {} SIZE {} SOURCE_SHA256 {}",
        target.to_uppercase(),
        identity,
        size,
        source_sha256
    )
}

fn require_write_candidate(evidence: &Value) -> Result<(&str, &str, u64), String> {
    let disk = evidence
        .get("disk")
        .ok_or_else(|| "drive evidence is missing its disk record".to_string())?;
    if disk.get("write_candidate").and_then(Value::as_bool) != Some(true) {
        return Err(format!(
            "target is not a safe write candidate: {}",
            disk.get("write_block_reasons")
                .cloned()
                .unwrap_or(Value::Null)
        ));
    }
    let target = disk
        .get("target")
        .and_then(Value::as_str)
        .ok_or_else(|| "drive evidence is missing the canonical target".to_string())?;
    let identity = disk
        .get("identity_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "drive evidence is missing its stable identity".to_string())?;
    if identity.len() != 64 || !identity.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err("drive evidence contains an invalid identity SHA-256".to_string());
    }
    let size = disk
        .get("size_bytes")
        .and_then(Value::as_u64)
        .ok_or_else(|| "drive evidence is missing its capacity".to_string())?;
    Ok((target, identity, size))
}

/// Which host writer handles a target. Each backend keeps the same contract:
/// live identity-locked evidence, typed authorization, exact byte cap and full
/// SHA-256 read-back.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum WriteBackend {
    Windows,
    Linux,
    MacOs,
}

impl WriteBackend {
    fn evidence_script(self) -> &'static str {
        match self {
            WriteBackend::Windows => "capture_windows_drive_evidence.py",
            WriteBackend::Linux => "capture_linux_drive_evidence.py",
            WriteBackend::MacOs => "capture_macos_drive_evidence.py",
        }
    }

    fn writer_script(self) -> &'static str {
        match self {
            WriteBackend::Windows => "write_windows_sacrificial_drive.py",
            WriteBackend::Linux | WriteBackend::MacOs => "write_posix_sacrificial_drive.py",
        }
    }
}

/// Route a resolved target to this host's writer. The Python collectors do the
/// exact whole-disk validation; this only refuses targets for another OS.
fn write_backend_for(resolution: &TargetResolution) -> Result<WriteBackend, String> {
    let path = resolution.canonical_path.as_str();
    if resolution.is_windows_physical_drive() {
        return if cfg!(windows) {
            Ok(WriteBackend::Windows)
        } else {
            Err("a Windows PHYSICALDRIVE target can only be written on Windows".to_string())
        };
    }
    if cfg!(target_os = "linux") && path.starts_with("/dev/") {
        return Ok(WriteBackend::Linux);
    }
    if cfg!(target_os = "macos") && path.starts_with("/dev/disk") {
        return Ok(WriteBackend::MacOs);
    }
    Err(if cfg!(windows) {
        "write target must be an exact Windows PHYSICALDRIVE path".to_string()
    } else if cfg!(target_os = "macos") {
        "write target must be an exact macOS whole disk such as /dev/disk4".to_string()
    } else {
        "write target must be an exact Linux whole disk such as /dev/sdb".to_string()
    })
}

fn capture_write_evidence(
    directory: &Path,
    backend: WriteBackend,
    target: &str,
    name: &str,
) -> Result<Value, String> {
    if backend == WriteBackend::Windows && !cfg!(windows) {
        return Err("Windows drive evidence can only be captured on Windows".to_string());
    }
    let script = directory.join(backend.evidence_script());
    let output = directory.join(name);
    let output_text = output.to_string_lossy().to_string();
    run_python_json(
        &script,
        &[
            "--target",
            target,
            "--output",
            &output_text,
            "--source-commit",
            source_commit()?,
        ],
        &[],
    )
}

fn receipt_directory() -> Result<PathBuf, String> {
    let base = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir);
    let directory = base.join("PhoenixKey").join("receipts");
    fs::create_dir_all(&directory)
        .map_err(|error| format!("cannot create ARCWYRE Drive receipt directory: {error}"))?;
    Ok(directory)
}

fn attach_target_resolution(
    plan: &mut Value,
    resolution: &TargetResolution,
) -> Result<(), String> {
    let planner_root = plan
        .pointer("/drive_safety/drive/root")
        .and_then(Value::as_str)
        .map(str::to_string);

    let scanner_planner_consistent = if resolution.is_windows_physical_drive() {
        planner_root
            .as_deref()
            .map(|root| root.eq_ignore_ascii_case(&resolution.canonical_path))
            .unwrap_or(false)
    } else {
        true
    };

    let resolution_status = if resolution.is_windows_physical_drive() {
        if scanner_planner_consistent {
            "target_resolved_from_scanner_evidence"
        } else {
            "target_not_resolved_from_scanner_evidence"
        }
    } else {
        "target_passthrough"
    };

    let object = plan
        .as_object_mut()
        .ok_or_else(|| "phoenixcore_plan_not_json_object".to_string())?;

    object.insert(
        "target_resolution".to_string(),
        json!({
            "schema": TARGET_RESOLUTION_SCHEMA,
            "requested_path": &resolution.requested_path,
            "canonical_path": &resolution.canonical_path,
            "resolution_source": resolution.resolution_source,
            "resolution_status": resolution_status,
            "target_kind": resolution.target_kind,
            "canonicalized": resolution.canonicalized,
            "planner_root": planner_root,
            "scanner_planner_consistent": scanner_planner_consistent,
        }),
    );

    Ok(())
}

#[tauri::command]
fn capture_windows_recovery_baseline(
    source_path: String,
    target_drive: String,
) -> Result<Value, String> {
    if !cfg!(windows) {
        return Err("Windows boot-state capture requires Windows".to_string());
    }
    let source = PathBuf::from(source_path.trim());
    if !source.exists() {
        return Err("recovery source does not exist".to_string());
    }
    let identity = capture_source_identity(&source)?;
    if !identity.complete {
        return Err("recovery source identity is incomplete".to_string());
    }
    let resolution = resolve_target(&target_drive)?;
    if !resolution.is_windows_physical_drive() {
        return Err("rollback target must resolve to an exact Windows PHYSICALDRIVE".to_string());
    }

    let evidence_root = receipt_directory()?.join(format!(
        "recovery-baseline-{}-{}",
        std::process::id(),
        &identity.sha256[..12]
    ));
    fs::create_dir_all(&evidence_root)
        .map_err(|error| format!("cannot create recovery baseline directory: {error}"))?;

    let directory = bridge_directory()?;
    let result = (|| {
        let drive_script = directory.join("capture_windows_drive_evidence.py");
        let drive_receipt = evidence_root.join("drive-evidence.json");
        let drive_receipt_text = drive_receipt.to_string_lossy().to_string();
        let _drive_evidence = run_python_json(
            &drive_script,
            &[
                "--target",
                &resolution.canonical_path,
                "--output",
                &drive_receipt_text,
                "--source-commit",
                source_commit()?,
            ],
            &[],
        )?;

        let boot_script = directory.join("capture_windows_boot_state.py");
        let boot_state = evidence_root.join("boot-state.json");
        let rollback_manifest = evidence_root.join("rollback-manifest.json");
        let source_text = source.to_string_lossy().to_string();
        let boot_state_text = boot_state.to_string_lossy().to_string();
        let rollback_text = rollback_manifest.to_string_lossy().to_string();
        let rollback = run_python_json(
            &boot_script,
            &[
                "--source-identity-sha256",
                &identity.sha256,
                "--source-path",
                &source_text,
                "--drive-receipt",
                &drive_receipt_text,
                "--boot-state-output",
                &boot_state_text,
                "--rollback-output",
                &rollback_text,
            ],
            &[],
        )?;
        let boot: Value = serde_json::from_slice(
            &fs::read(&boot_state)
                .map_err(|error| format!("cannot read persisted boot-state evidence: {error}"))?,
        )
        .map_err(|error| format!("persisted boot-state evidence is invalid JSON: {error}"))?;

        Ok(json!({
            "schema": "phoenix_key.recovery_baseline.v1",
            "source_identity": identity,
            "target": resolution.canonical_path,
            "drive_evidence_path": drive_receipt_text,
            "boot_state_path": boot_state_text,
            "rollback_manifest_path": rollback_text,
            "boot_state": boot,
            "rollback_manifest": rollback,
            "system_mutations_performed": false
        }))
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn persist_windows_recovery_rollback_bundle(
    boot_state_path: String,
    rollback_manifest_path: String,
) -> Result<Value, String> {
    if !cfg!(windows) {
        return Err("Windows rollback bundle persistence requires Windows".to_string());
    }
    let boot_state = PathBuf::from(boot_state_path.trim());
    let rollback_manifest = PathBuf::from(rollback_manifest_path.trim());
    if !boot_state.is_file() || !rollback_manifest.is_file() {
        return Err("boot-state and rollback-manifest evidence files are required".to_string());
    }

    let output_root = receipt_directory()?.join(format!(
        "rollback-bundle-{}",
        std::process::id()
    ));
    fs::create_dir_all(&output_root)
        .map_err(|error| format!("cannot create rollback bundle directory: {error}"))?;

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("persist_windows_rollback_bundle.py");
        let boot_text = boot_state.to_string_lossy().to_string();
        let rollback_text = rollback_manifest.to_string_lossy().to_string();
        let output_text = output_root.to_string_lossy().to_string();
        let mut bundle = run_python_json(
            &script,
            &[
                "--boot-state",
                &boot_text,
                "--rollback-manifest",
                &rollback_text,
                "--output-dir",
                &output_text,
            ],
            &[],
        )?;
        if let Some(object) = bundle.as_object_mut() {
            object.insert(
                "bundle_directory".to_string(),
                Value::String(output_text),
            );
        }
        Ok(bundle)
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn persist_windows_recovery_diagnostics_export(
    evidence_json: String,
) -> Result<Value, String> {
    let export = build_windows_recovery_diagnostics_export(evidence_json)?;
    let root = receipt_directory()?;
    let final_path = root.join(format!(
        "recovery-diagnostics-{}.json",
        &export.export_sha256[..24]
    ));
    let final_path_text = final_path.to_string_lossy().to_string();

    let mut value = serde_json::to_value(&export)
        .map_err(|error| format!("cannot serialize recovery diagnostics export: {error}"))?;
    let object = value
        .as_object_mut()
        .ok_or_else(|| "recovery diagnostics export is not a JSON object".to_string())?;
    object.insert(
        "export_path".to_string(),
        Value::String(final_path_text.clone()),
    );
    object.insert("export_persisted".to_string(), Value::Bool(true));

    let mut bytes = serde_json::to_vec_pretty(&value)
        .map_err(|error| format!("cannot encode recovery diagnostics export: {error}"))?;
    bytes.push(b'\n');

    if final_path.exists() {
        let existing = fs::read(&final_path)
            .map_err(|error| format!("cannot read existing diagnostics export: {error}"))?;
        if existing != bytes {
            return Err("recovery diagnostics export path collision".to_string());
        }
        return Ok(value);
    }

    let temporary_path = final_path.with_extension("json.tmp");
    fs::write(&temporary_path, &bytes)
        .map_err(|error| format!("cannot persist recovery diagnostics export: {error}"))?;
    fs::rename(&temporary_path, &final_path)
        .map_err(|error| format!("cannot finalize recovery diagnostics export: {error}"))?;
    Ok(value)
}

#[tauri::command]
fn persist_windows_recovery_session_state(
    evidence_json: String,
) -> Result<Value, String> {
    let state = build_windows_recovery_session_state(evidence_json)?;
    let root = receipt_directory()?;
    let final_path = root.join(format!("recovery-session-{}.json", state.session_id));
    let final_path_text = final_path.to_string_lossy().to_string();

    let mut value = serde_json::to_value(&state)
        .map_err(|error| format!("cannot serialize recovery session state: {error}"))?;
    let object = value
        .as_object_mut()
        .ok_or_else(|| "recovery session state is not a JSON object".to_string())?;
    object.insert(
        "session_path".to_string(),
        Value::String(final_path_text.clone()),
    );
    object.insert("session_persisted".to_string(), Value::Bool(true));
    object.insert(
        "destructive_authorization_persisted".to_string(),
        Value::Bool(false),
    );

    let mut bytes = serde_json::to_vec_pretty(&value)
        .map_err(|error| format!("cannot encode recovery session state: {error}"))?;
    bytes.push(b'\n');

    if final_path.exists() {
        let existing = fs::read(&final_path)
            .map_err(|error| format!("cannot read existing recovery session state: {error}"))?;
        if existing != bytes {
            return Err("recovery session path collision".to_string());
        }
        return Ok(value);
    }

    let temporary_path = final_path.with_extension("json.tmp");
    fs::write(&temporary_path, &bytes)
        .map_err(|error| format!("cannot persist recovery session state: {error}"))?;
    fs::rename(&temporary_path, &final_path)
        .map_err(|error| format!("cannot finalize recovery session state: {error}"))?;
    Ok(value)
}

fn google_drive_client_id() -> Option<String> {
    std::env::var(GOOGLE_DRIVE_CLIENT_ID_ENV)
        .ok()
        .or_else(|| option_env!("PHOENIX_KEY_GOOGLE_DRIVE_CLIENT_ID").map(str::to_string))
        .map(|value| value.trim().to_string())
        .filter(|value| value.ends_with(".apps.googleusercontent.com"))
}

#[tauri::command]
fn google_drive_picker_status() -> Value {
    let configured = !STORE_SAFE_DISTRIBUTION && google_drive_client_id().is_some();
    json!({
        "schema": "phoenix_key.google_drive_picker_status.v1",
        "configured": configured,
        "scope": GOOGLE_DRIVE_FILE_SCOPE,
        "selection_mode": "explicit_single_file",
        "system_browser_required": true,
        "oauth_token_persisted": false,
        "cloud_mutation_allowed": false
    })
}

fn validate_drive_operation_id(value: &str) -> Result<String, String> {
    let value = value.trim();
    if !(8..=64).contains(&value.len())
        || !value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-' || byte == b'_')
    {
        return Err("Google Drive operation ID is malformed".to_string());
    }
    Ok(value.to_string())
}

fn drive_operation_paths(operation_id: &str) -> Result<(PathBuf, PathBuf), String> {
    let operation_id = validate_drive_operation_id(operation_id)?;
    let root = receipt_directory()?;
    Ok((
        root.join(format!("google-drive-{operation_id}.progress.json")),
        root.join(format!("google-drive-{operation_id}.cancel")),
    ))
}

#[tauri::command]
fn google_drive_acquisition_status(operation_id: String) -> Result<Value, String> {
    let (progress, cancel) = drive_operation_paths(&operation_id)?;
    if !progress.is_file() {
        return Ok(json!({
            "schema": "phoenix_key.google_drive_progress.v1",
            "phase": "waiting",
            "downloaded_size_bytes": 0,
            "provider_size_bytes": 0,
            "resume_offset_bytes": 0,
            "percent": 0.0,
            "cancel_requested": cancel.exists(),
            "read_only": true,
            "cloud_original_modified": false
        }));
    }
    let mut value: Value = serde_json::from_slice(
        &fs::read(&progress)
            .map_err(|error| format!("cannot read Drive progress receipt: {error}"))?,
    )
    .map_err(|error| format!("Drive progress receipt is invalid JSON: {error}"))?;
    if let Some(object) = value.as_object_mut() {
        object.insert(
            "cancel_requested".to_string(),
            Value::Bool(cancel.exists()),
        );
    }
    Ok(value)
}

#[tauri::command]
fn cancel_google_drive_acquisition(operation_id: String) -> Result<Value, String> {
    let (_, cancel) = drive_operation_paths(&operation_id)?;
    fs::write(&cancel, b"cancel")
        .map_err(|error| format!("cannot request Drive acquisition cancellation: {error}"))?;
    Ok(json!({
        "schema": "phoenix_key.google_drive_cancel.v1",
        "cancel_requested": true,
        "read_only": true,
        "cloud_original_modified": false
    }))
}

#[tauri::command]
async fn acquire_google_drive_picker_recovery(
    destination_dir: String,
    operation_id: String,
) -> Result<Value, String> {
    let destination = PathBuf::from(destination_dir.trim());
    if destination.as_os_str().is_empty() {
        return Err("Google Drive staging destination is required".to_string());
    }
    let client_id = google_drive_client_id().ok_or_else(|| {
        "ARCWYRE Drive build is missing its Google Drive desktop OAuth client ID".to_string()
    })?;
    let (progress_file, cancel_file) = drive_operation_paths(&operation_id)?;
    let _ = fs::remove_file(&progress_file);
    let _ = fs::remove_file(&cancel_file);

    tauri::async_runtime::spawn_blocking(move || {
        let directory = bridge_directory()?;
        let result = (|| {
            let script = directory.join("google_drive_picker_recovery.py");
            let destination_text = destination.to_string_lossy().to_string();
            let progress_text = progress_file.to_string_lossy().to_string();
            let cancel_text = cancel_file.to_string_lossy().to_string();
            let mut receipt = run_python_json(
                &script,
                &[
                    "--destination-dir",
                    &destination_text,
                    "--progress-file",
                    &progress_text,
                    "--cancel-file",
                    &cancel_text,
                ],
                &[(GOOGLE_DRIVE_CLIENT_ID_ENV, client_id.as_str())],
            )?;
            if receipt.get("complete").and_then(Value::as_bool) != Some(true) {
                return Ok(receipt);
            }
            let staged_path = receipt
                .get("staged_path")
                .and_then(Value::as_str)
                .ok_or_else(|| {
                    "Google Picker receipt did not contain a staged path".to_string()
                })?;
            let identity = capture_source_identity(PathBuf::from(staged_path))?;
            if !identity.complete {
                return Err(
                    "Google Picker download source identity is incomplete".to_string(),
                );
            }
            let observed = receipt
                .get("observed_sha256")
                .and_then(Value::as_str)
                .ok_or_else(|| {
                    "Google Picker receipt did not contain a SHA-256".to_string()
                })?;
            if observed != identity.sha256 {
                return Err(
                    "Google Picker download changed before identity lock".to_string(),
                );
            }
            let object = receipt
                .as_object_mut()
                .ok_or_else(|| "Google Picker receipt is not a JSON object".to_string())?;
            object.insert(
                "source_identity".to_string(),
                serde_json::to_value(&identity)
                    .map_err(|error| format!("cannot serialize source identity: {error}"))?,
            );
            object.insert(
                "identity_lock_verified".to_string(),
                Value::Bool(true),
            );
            Ok(receipt)
        })();
        let _ = fs::remove_dir_all(&directory);
        let _ = fs::remove_file(&cancel_file);
        result
    })
    .await
    .map_err(|error| format!("Google Picker worker failed: {error}"))?
}

#[tauri::command]
fn plan_fat32_windows_media(source_root: String) -> Result<Value, String> {
    let source = PathBuf::from(source_root.trim());
    if !source.is_dir() {
        return Err(
            "FAT32 media planning requires an extracted Windows installation folder"
                .to_string(),
        );
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("plan_fat32_windows_media.py");
        let source_text = source.to_string_lossy().to_string();
        run_python_json(
            &script,
            &["--source-root", &source_text, "--split-size-mb", "3800", "--capture-manifest"],
            &[],
        )
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn cancel_windows_offline_workspace(operation_id: String) -> Result<Value, String> {
    cancel_windows_install_preparation(operation_id)
}

#[tauri::command]
async fn prepare_windows_offline_workspace(
    operation_id: String,
    source_file: String,
    expected_source_sha256: String,
    selected_index: u32,
) -> Result<Value, String> {
    if STORE_SAFE_DISTRIBUTION || !cfg!(target_os = "windows") {
        return Err("Offline Windows image preparation requires the native Windows distribution".to_string());
    }
    if operation_id.len() < 8 || operation_id.len() > 64
        || !operation_id.bytes().all(|byte| byte.is_ascii_alphanumeric() || byte == b'-' || byte == b'_') {
        return Err("invalid offline preparation operation ID".to_string());
    }
    if selected_index == 0 || expected_source_sha256.len() != 64
        || !expected_source_sha256.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err("explicit positive image index and source SHA-256 are required".to_string());
    }
    let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .map_err(|error| format!("cannot identify offline preparation attempt: {error}"))?.as_nanos();
    let controls = std::env::temp_dir().join(format!("arcwyre-offline-control-{}-{nonce}", std::process::id()));
    fs::create_dir(&controls)
        .map_err(|error| format!("cannot create offline operation controls: {error}"))?;
    let signal = controls.join("cancel.signal");
    {
        let mut active = windows_preparation_operations().lock()
            .map_err(|_| "preparation operation registry is unavailable".to_string())?;
        if active.contains_key(&operation_id) { return Err("operation ID is already active".to_string()); }
        active.insert(operation_id.clone(), signal.clone());
    }
    let worker = tauri::async_runtime::spawn_blocking(move || {
        let directory = bridge_directory()?;
        let index_text = selected_index.to_string();
        let signal_text = signal.to_string_lossy().to_string();
        let args = [source_file.as_str(), "--sha256", expected_source_sha256.as_str(),
                    "--index", index_text.as_str(), "--cancel-file", signal_text.as_str()];
        for candidate in python_candidates() {
            let mut command = Command::new(candidate);
            if *candidate == "py" { command.arg("-3"); }
            command.arg(directory.join("prepare_windows_workspace.py")).args(args);
            match command.output() {
                Ok(output) => {
                    // No retries once any interpreter started: partial output is retained.
                    let value: Value = serde_json::from_slice(&output.stdout)
                        .map_err(|error| format!("offline preparation returned invalid JSON; controls {} retained: {error}", controls.display()))?;
                    let schema = value.get("schema").and_then(Value::as_str);
                    if output.status.success() && schema == Some("arcwyre.windows_offline_image_application.v1") {
                        return Ok(value);
                    }
                    if schema == Some("arcwyre.windows_offline_image_application_failure.v1") {
                        return Ok(value);
                    }
                    return Err("offline preparation failed with unknown output contract".to_string());
                }
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
                Err(error) => return Err(format!("cannot start offline preparation: {error}")),
            }
        }
        Err("no configured Python interpreter is available".to_string())
    }).await.map_err(|error| format!("offline preparation worker failed: {error}"));
    let mut receipt = match worker { Ok(receipt) => receipt, Err(error) => Err(error) };
    {
        let mut active = windows_preparation_operations().lock()
            .map_err(|_| "preparation operation registry is unavailable".to_string())?;
        let cancelled = active.get(&operation_id).map(|path| path.exists()).unwrap_or(false);
        active.remove(&operation_id);
        if cancelled {
            if let Ok(value) = receipt.as_mut() {
                if value.get("schema").and_then(Value::as_str) == Some("arcwyre.windows_offline_image_application.v1") {
                    let partial = value.get("workspace_directory").cloned().unwrap_or(Value::Null);
                    *value = json!({"schema": "arcwyre.windows_offline_image_application_failure.v1",
                        "status": "cancelled", "message": "Cancellation accepted before native completion",
                        "partial_directory": partial, "partial_output_unresolved": true,
                        "cleanup_performed": false, "raw_disk_operations_performed": false,
                        "boot_verified": false, "windows_to_go_ready": false});
                }
            }
        }
    }
    receipt
}

#[tauri::command]
async fn plan_windows_workspace_boot(
    application_receipt_json: String,
    vhd_path: String,
    volume_facts_json: String,
) -> Result<Value, String> {
    if STORE_SAFE_DISTRIBUTION || !cfg!(target_os = "windows") {
        return Err("Windows workspace boot planning requires the native Windows distribution".to_string());
    }
    let receipt: Value = serde_json::from_str(&application_receipt_json)
        .map_err(|error| format!("invalid offline application receipt: {error}"))?;
    let facts: Value = serde_json::from_str(&volume_facts_json)
        .map_err(|error| format!("invalid workspace volume facts: {error}"))?;
    if !receipt.is_object() || !facts.is_object() {
        return Err("workspace boot planning inputs must be JSON objects".to_string());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let directory = bridge_directory()?;
        let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
            .map_err(|error| format!("cannot identify boot planning attempt: {error}"))?.as_nanos();
        let receipt_path = directory.join(format!("workspace-application-{nonce}.json"));
        let facts_path = directory.join(format!("workspace-volume-facts-{nonce}.json"));
        fs::write(&receipt_path, application_receipt_json.as_bytes())
            .map_err(|error| format!("cannot stage application receipt: {error}"))?;
        fs::write(&facts_path, volume_facts_json.as_bytes())
            .map_err(|error| format!("cannot stage workspace volume facts: {error}"))?;
        let receipt_text = receipt_path.to_string_lossy().to_string();
        let facts_text = facts_path.to_string_lossy().to_string();
        let result = run_python_json(
            &directory.join("plan_windows_workspace_boot.py"),
            &["--receipt-json", receipt_text.as_str(), "--vhd-path", vhd_path.as_str(),
              "--volume-facts-json", facts_text.as_str()],
            &[],
        );
        let _ = fs::remove_dir_all(&directory);
        let plan = result?;
        if plan.get("execution_authorized").and_then(Value::as_bool) != Some(false)
            || plan.get("physical_writes_authorized").and_then(Value::as_bool) != Some(false)
            || plan.get("boot_proven").and_then(Value::as_bool) != Some(false) {
            return Err("workspace boot planner violated its read-only contract".to_string());
        }
        Ok(plan)
    }).await.map_err(|error| format!("workspace boot planning worker failed: {error}"))?
}

#[tauri::command]
async fn plan_windows_install_target(
    source_root: String,
    expected_source_manifest: String,
    target: String,
    expected_snapshot_sha256: String,
    expected_stable_sha256: String,
) -> Result<Value, String> {
    if STORE_SAFE_DISTRIBUTION || !cfg!(target_os = "windows") {
        return Err("Live installer target planning requires the native Windows distribution".to_string());
    }
    let manifest: Value = serde_json::from_str(&expected_source_manifest)
        .map_err(|error| format!("invalid expected source manifest: {error}"))?;
    if !manifest.is_object() {
        return Err("expected source manifest must be an object".to_string());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let directory = bridge_directory()?;
        let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
            .map_err(|error| format!("cannot identify target planning attempt: {error}"))?.as_nanos();
        let manifest_path = directory.join(format!("target-plan-manifest-{nonce}.json"));
        fs::write(&manifest_path, expected_source_manifest.as_bytes())
            .map_err(|error| format!("cannot materialize expected source manifest: {error}"))?;
        let manifest_text = manifest_path.to_string_lossy().to_string();
        let args = ["--source-root", source_root.as_str(), "--manifest", manifest_text.as_str(),
                    "--target", target.as_str(), "--expected-snapshot-sha256", expected_snapshot_sha256.as_str(),
                    "--expected-stable-sha256", expected_stable_sha256.as_str()];
        for candidate in python_candidates() {
            let mut command = Command::new(candidate);
            if *candidate == "py" { command.arg("-3"); }
            command.arg(directory.join("plan_windows_install_target.py")).args(args);
            match command.output() {
                Ok(output) => {
                    let value: Value = serde_json::from_slice(&output.stdout)
                        .map_err(|error| format!("target planner returned invalid JSON: {error}"))?;
                    if value.get("schema").and_then(Value::as_str) != Some("arcwyre.windows_install_target_plan.v1") {
                        return Err("target planner returned an unknown schema".to_string());
                    }
                    // Known blocked plans use exit 2, and remain usable read-only results.
                    if output.status.success() || output.status.code() == Some(2) { return Ok(value); }
                    return Err("target planner process failed".to_string());
                }
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
                Err(error) => return Err(format!("cannot start target planner: {error}")),
            }
        }
        Err("no configured Python interpreter is available".to_string())
    }).await.map_err(|error| format!("target planning worker failed: {error}"))?
}

#[tauri::command]
fn cancel_windows_install_preparation(operation_id: String) -> Result<Value, String> {
    if STORE_SAFE_DISTRIBUTION || !cfg!(target_os = "windows") {
        return Err("Windows preparation cancellation is unavailable in this distribution".to_string());
    }
    let active = windows_preparation_operations().lock()
        .map_err(|_| "preparation operation registry is unavailable".to_string())?;
    let signal = active.get(&operation_id)
        .ok_or_else(|| "preparation operation is not active".to_string())?;
    // The path comes only from the native registry, never from an IPC argument.
    fs::write(signal, b"cancel requested\n")
        .map_err(|error| format!("cannot signal preparation cancellation: {error}"))?;
    Ok(json!({"operation_id": operation_id, "cancellation_requested": true,
              "operation_stopped": false}))
}

fn windows_preparation_operations() -> &'static std::sync::Mutex<std::collections::HashMap<String, PathBuf>> {
    static OPERATIONS: std::sync::OnceLock<std::sync::Mutex<std::collections::HashMap<String, PathBuf>>> = std::sync::OnceLock::new();
    OPERATIONS.get_or_init(|| std::sync::Mutex::new(std::collections::HashMap::new()))
}

#[tauri::command]
async fn prepare_windows_install_media(
    operation_id: String,
    source_root: String,
    expected_source_manifest: String,
    staging_name: String,
) -> Result<Value, String> {
    if STORE_SAFE_DISTRIBUTION {
        return Err("Windows media preparation is disabled in the store-safe distribution".to_string());
    }
    if !cfg!(target_os = "windows") {
        return Err("Windows installer preparation requires a native Windows host".to_string());
    }
    let manifest: Value = serde_json::from_str(&expected_source_manifest)
        .map_err(|error| format!("invalid expected source manifest: {error}"))?;
    if !manifest.is_object() {
        return Err("expected source manifest must be an object".to_string());
    }
    if operation_id.len() < 8 || operation_id.len() > 64
        || !operation_id.bytes().all(|byte| byte.is_ascii_alphanumeric() || byte == b'-' || byte == b'_') {
        return Err("preparation operation ID must contain 8 to 64 letters, digits, hyphens or underscores".to_string());
    }
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_err(|error| format!("cannot establish staging attempt identity: {error}"))?
        .as_nanos();
    let parent = std::env::temp_dir().join(format!(
        "arcwyre-install-preparation-{}-{nonce}", std::process::id()));
    fs::create_dir(&parent)
        .map_err(|error| format!("cannot create exclusive preparation workspace: {error}"))?;
    let cancel_file = parent.join("cancel.signal");
    {
        let mut active = windows_preparation_operations().lock()
            .map_err(|_| "preparation operation registry is unavailable".to_string())?;
        if active.contains_key(&operation_id) {
            return Err("preparation operation ID is already active".to_string());
        }
        active.insert(operation_id.clone(), cancel_file.clone());
    }
    let result = tauri::async_runtime::spawn_blocking(move || {
        // The caller supplies no staging parent or raw target path. Every attempt
        // gets a new native temporary workspace retained for review on failure.
        let directory = bridge_directory()?;
        let manifest_path = directory.join(format!("expected-media-{nonce}.json"));
        fs::write(&manifest_path, expected_source_manifest.as_bytes())
            .map_err(|error| format!("cannot materialize expected source manifest: {error}"))?;
        let source_text = source_root;
        let parent_text = parent.to_string_lossy().to_string();
        let manifest_text = manifest_path.to_string_lossy().to_string();
        let cancel_text = cancel_file.to_string_lossy().to_string();
        let args = ["--source-root", source_text.as_str(), "--staging-parent", parent_text.as_str(),
                    "--name", staging_name.as_str(), "--expected-manifest-json", manifest_text.as_str(),
                    "--cancel-file", cancel_text.as_str()];
        for candidate in python_candidates() {
            let mut command = Command::new(candidate);
            if *candidate == "py" {
                command.arg("-3");
            }
            command.arg(directory.join("prepare_windows_install_media.py")).args(args);
            match command.output() {
                Ok(output) => {
                    // Once a helper started, never retry another interpreter:
                    // it may already have written a retained staging directory.
                    let mut result: Value = serde_json::from_slice(&output.stdout)
                        .map_err(|error| format!("preparation output invalid; workspace {} retained: {error}", parent.display()))?;
                    if output.status.success() && result.get("complete").and_then(Value::as_bool) == Some(true) {
                        if cancel_file.exists() {
                            result["schema"] = json!("arcwyre.windows_install_preparation_failure.v1");
                            result["complete"] = json!(false);
                            result["cancelled"] = json!(true);
                            result["cancellation_requested"] = json!(true);
                            result["unresolved"] = json!(true);
                            result["error"] = json!("Cancellation requested before native completion");
                        }
                        return Ok(result);
                    }
                    if result.get("schema").and_then(Value::as_str) == Some("arcwyre.windows_install_preparation_failure.v1") {
                        return Ok(result);
                    }
                    return Err(format!("preparation failed; workspace {} retained", parent.display()));
                }
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
                Err(error) => return Err(format!("cannot start preparation helper: {error}")),
            }
        }
        Err("no configured Python interpreter is available".to_string())
    })
    .await
    .map_err(|error| format!("Windows media preparation worker failed: {error}"));
    let mut receipt = match result {
        Ok(receipt) => receipt,
        Err(error) => Err(error),
    };
    {
        // Completion and cancellation use the same lock, so a cancellation
        // accepted while active cannot race into a success receipt.
        let mut active = windows_preparation_operations().lock()
            .map_err(|_| "preparation operation registry is unavailable".to_string())?;
        let cancelled = active.get(&operation_id).map(|path| path.exists()).unwrap_or(false);
        active.remove(&operation_id);
        if cancelled {
            if let Ok(value) = receipt.as_mut() {
                if value.get("complete").and_then(Value::as_bool) == Some(true) {
                    value["schema"] = json!("arcwyre.windows_install_preparation_failure.v1");
                    value["complete"] = json!(false);
                    value["cancelled"] = json!(true);
                    value["cancellation_requested"] = json!(true);
                    value["unresolved"] = json!(true);
                    value["error"] = json!("Cancellation accepted before native completion");
                }
            }
        }
    }
    receipt
}

#[tauri::command]
fn stage_cloud_recovery_payload(
    source_file: String,
    destination: String,
    provider: String,
    provider_file_id: String,
    provider_name: String,
    provider_size_bytes: u64,
    provider_md5: Option<String>,
    expected_sha256: Option<String>,
) -> Result<Value, String> {
    let source = PathBuf::from(source_file.trim());
    if !source.is_file() {
        return Err("materialized cloud payload is not a regular file".to_string());
    }
    let destination = PathBuf::from(destination.trim());
    if destination.as_os_str().is_empty() {
        return Err("cloud staging destination is required".to_string());
    }
    if provider.trim().is_empty() || provider_file_id.trim().is_empty() {
        return Err("cloud provider and provider file ID are required".to_string());
    }
    if provider_size_bytes == 0 {
        return Err("cloud provider size must be positive".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("stage_cloud_recovery_payload.py");
        let receipt = receipt_directory()?.join(format!(
            "phoenix-key-cloud-stage-{}-{}.json",
            std::process::id(),
            provider_file_id
                .chars()
                .filter(|ch| ch.is_ascii_alphanumeric())
                .take(12)
                .collect::<String>()
        ));
        let mut args = vec![
            "--source-file".to_string(),
            source.to_string_lossy().to_string(),
            "--destination".to_string(),
            destination.to_string_lossy().to_string(),
            "--receipt".to_string(),
            receipt.to_string_lossy().to_string(),
            "--provider".to_string(),
            provider.trim().to_string(),
            "--provider-file-id".to_string(),
            provider_file_id.trim().to_string(),
            "--provider-name".to_string(),
            provider_name,
            "--provider-size-bytes".to_string(),
            provider_size_bytes.to_string(),
        ];
        if let Some(md5) = provider_md5
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
        {
            args.push("--provider-md5".to_string());
            args.push(md5.to_string());
        }
        if let Some(sha256) = expected_sha256
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
        {
            args.push("--expected-sha256".to_string());
            args.push(sha256.to_string());
        }
        let refs: Vec<&str> = args.iter().map(String::as_str).collect();
        run_python_json(&script, &refs, &[])
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn inspect_recovery_package_trust(
    package_path: String,
    expected_sha256: Option<String>,
    expected_signer_contains: Option<String>,
) -> Result<Value, String> {
    let package = PathBuf::from(package_path.trim());
    if !package.is_file() {
        return Err("recovery package does not exist or is not a regular file".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("inspect_recovery_package_trust.py");
        let package_text = package.to_string_lossy().to_string();
        let mut args = vec!["--path".to_string(), package_text];
        if let Some(expected) = expected_sha256
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
        {
            args.push("--expected-sha256".to_string());
            args.push(expected.to_string());
        }
        if let Some(signer) = expected_signer_contains
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
        {
            args.push("--expected-signer-contains".to_string());
            args.push(signer.to_string());
        }
        let refs: Vec<&str> = args.iter().map(String::as_str).collect();
        run_python_json(&script, &refs, &[])
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn inspect_windows_image_metadata(
    image_path: String,
    selected_index: Option<u32>,
    target_architecture: Option<String>,
) -> Result<Value, String> {
    let image = PathBuf::from(image_path.trim());
    if !image.is_file() {
        return Err("Windows image does not exist or is not a regular file".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("inspect_windows_image_metadata.py");
        let image_text = image.to_string_lossy().to_string();
        let mut args = vec!["--path".to_string(), image_text];
        if let Some(index) = selected_index {
            if index == 0 {
                return Err("Windows image index must be greater than zero".to_string());
            }
            args.push("--index".to_string());
            args.push(index.to_string());
        }
        if let Some(architecture) = target_architecture
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
        {
            args.push("--target-architecture".to_string());
            args.push(architecture.to_string());
        }
        let refs: Vec<&str> = args.iter().map(String::as_str).collect();
        run_python_json(&script, &refs, &[])
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn inspect_bootcamp_driver_package(
    package_root: String,
    mac_model: String,
    expected_manifest_sha256: Option<String>,
) -> Result<Value, String> {
    let root = PathBuf::from(package_root.trim());
    if !root.is_dir() {
        return Err("Boot Camp support-software path is not a directory".to_string());
    }
    if mac_model.trim().is_empty() {
        return Err("exact Mac model identifier is required".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("inspect_bootcamp_driver_package.py");
        let root_text = root.to_string_lossy().to_string();
        let mut args = vec![
            "--root".to_string(),
            root_text,
            "--mac-model".to_string(),
            mac_model.trim().to_string(),
        ];
        if let Some(expected) = expected_manifest_sha256
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
        {
            args.push("--expected-manifest-sha256".to_string());
            args.push(expected.to_string());
        }
        let refs: Vec<&str> = args.iter().map(String::as_str).collect();
        run_python_json(&script, &refs, &[])
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn verify_windows_recovery_target_identity(
    target_drive: String,
    expected_snapshot_identity_sha256: String,
    expected_stable_identity_sha256: String,
) -> Result<RecoveryTargetIdentityVerification, String> {
    if !cfg!(windows) {
        return Err("Windows target identity verification requires Windows.".to_string());
    }

    let resolution = resolve_target(target_drive.trim())?;
    if !resolution.is_windows_physical_drive() {
        return Err("recovery target must be an exact Windows PHYSICALDRIVE path".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let evidence = capture_write_evidence(
            &directory,
            WriteBackend::Windows,
            &resolution.canonical_path,
            "phoenix-key-target-revalidation-evidence.json",
        )?;
        Ok(verify_recovery_target_identity(
            &evidence,
            &expected_snapshot_identity_sha256,
            &expected_stable_identity_sha256,
        ))
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn locate_windows_recovery_target_by_stable_identity(
    expected_stable_identity_sha256: String,
) -> Result<Value, String> {
    if !cfg!(windows) {
        return Err("Stable target discovery requires Windows.".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("find_windows_drive_by_stable_identity.py");
        run_python_json(
            &script,
            &[
                "--expected-stable-identity-sha256",
                expected_stable_identity_sha256.trim(),
            ],
            &[],
        )
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn inspect_windows_recovery_target_reenumeration(
    current_target_drive: String,
    expected_target_drive: Option<String>,
    expected_snapshot_identity_sha256: String,
    expected_stable_identity_sha256: String,
) -> Result<Value, String> {
    if !cfg!(windows) {
        return Err("Windows target re-enumeration inspection requires Windows.".to_string());
    }

    let resolution = resolve_target(current_target_drive.trim())?;
    if !resolution.is_windows_physical_drive() {
        return Err("current recovery target must be an exact Windows PHYSICALDRIVE path".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let evidence = capture_write_evidence(
            &directory,
            WriteBackend::Windows,
            &resolution.canonical_path,
            "phoenix-key-target-reenumeration-evidence.json",
        )?;
        let receipt = compare_recovery_target_reenumeration(
            &evidence,
            expected_target_drive.as_deref(),
            &expected_snapshot_identity_sha256,
            &expected_stable_identity_sha256,
        );

        let root = receipt_directory()?;
        let final_path = root.join(format!(
            "target-reenumeration-{}-{}.json",
            std::process::id(),
            &receipt.receipt_sha256[..12]
        ));
        let final_path_text = final_path.to_string_lossy().to_string();

        let mut value = serde_json::to_value(&receipt)
            .map_err(|error| format!("cannot serialize target re-enumeration receipt: {error}"))?;
        let object = value
            .as_object_mut()
            .ok_or_else(|| "target re-enumeration receipt is not a JSON object".to_string())?;
        object.insert(
            "receipt_path".to_string(),
            Value::String(final_path_text.clone()),
        );
        object.insert("receipt_persisted".to_string(), Value::Bool(true));

        let mut bytes = serde_json::to_vec_pretty(&value)
            .map_err(|error| format!("cannot encode target re-enumeration receipt: {error}"))?;
        bytes.push(b'\n');

        if final_path.exists() {
            let existing = fs::read(&final_path)
                .map_err(|error| format!("cannot read existing re-enumeration receipt: {error}"))?;
            if existing != bytes {
                return Err("target re-enumeration receipt path collision".to_string());
            }
            return Ok(value);
        }

        let temporary_path = final_path.with_extension("json.tmp");
        fs::write(&temporary_path, &bytes)
            .map_err(|error| format!("cannot persist target re-enumeration receipt: {error}"))?;
        fs::rename(&temporary_path, &final_path)
            .map_err(|error| format!("cannot finalize target re-enumeration receipt: {error}"))?;
        Ok(value)
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn capture_restore_target_rollback_artifacts(
    target_drive: String,
    rollback_destination_path: String,
    rollback_contract_json: String,
) -> Result<Value, String> {
    if !cfg!(windows) {
        return Err("Restore rollback artifact capture requires Windows.".to_string());
    }

    let rollback_contract: Value = serde_json::from_str(&rollback_contract_json)
        .map_err(|error| format!("invalid rollback contract JSON: {error}"))?;
    if !verify_restore_target_rollback_contract_sha256(&rollback_contract) {
        return Err("rollback contract checksum is invalid".to_string());
    }
    if rollback_contract.get("schema").and_then(Value::as_str)
        != Some("phoenix_key.restore_target_rollback_contract.v1")
        || rollback_contract
            .get("restore_unlock_ready")
            .and_then(Value::as_bool)
            != Some(false)
        || rollback_contract
            .get("system_mutations_performed")
            .and_then(Value::as_bool)
            != Some(false)
    {
        return Err("rollback contract is not in the required locked planning state".to_string());
    }
    let contract_sha256 = rollback_contract
        .get("contract_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback contract SHA-256 is missing".to_string())?;
    let expected_snapshot = rollback_contract
        .get("target_identity_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback contract target snapshot identity is missing".to_string())?;
    let expected_stable = rollback_contract
        .get("target_stable_identity_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback contract target stable identity is missing".to_string())?;

    let valid_sha256 = |value: &str| {
        value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
    };
    if !valid_sha256(contract_sha256)
        || !valid_sha256(expected_snapshot)
        || !valid_sha256(expected_stable)
    {
        return Err("rollback contract contains an invalid SHA-256 identity".to_string());
    }
    let apply_system_image_blocked = rollback_contract
        .get("always_blocked_by_this_contract")
        .and_then(Value::as_array)
        .is_some_and(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .any(|item| item == "apply_system_image")
        });
    if !apply_system_image_blocked
        || rollback_contract
            .get("artifact_destination_requirement")
            .and_then(Value::as_str)
            != Some("separate-physical-device-from-restore-target")
        || rollback_contract
            .get("fresh_target_revalidation_required")
            .and_then(Value::as_bool)
            != Some(true)
    {
        return Err("rollback contract is missing mandatory restore safety locks".to_string());
    }

    let target_resolution = resolve_target(target_drive.trim())?;
    if !target_resolution.is_windows_physical_drive() {
        return Err("restore target must be an exact Windows PHYSICALDRIVE path".to_string());
    }

    let destination_root = PathBuf::from(rollback_destination_path.trim());
    if !destination_root.is_dir() {
        return Err("rollback destination must be an existing directory".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let target_evidence_name = "phoenix-key-restore-rollback-target-evidence.json";
        let target_evidence = capture_write_evidence(
            &directory,
            WriteBackend::Windows,
            &target_resolution.canonical_path,
            target_evidence_name,
        )?;
        let target_evidence_path = directory.join(target_evidence_name);

        let resolver = directory.join("resolve_windows_source_disk.py");
        let destination_text = destination_root.to_string_lossy().to_string();
        let destination_resolution = run_python_json(
            &resolver,
            &["--source", &destination_text],
            &[],
        )?;
        let destination_verification = assess_rollback_destination(
            &target_evidence,
            &destination_resolution,
            &destination_text,
            expected_stable,
        );
        if !destination_verification.ready_for_hardware_rollback_capture {
            return Err(format!(
                "rollback destination is not safely separated from the restore target: {:?}",
                destination_verification.block_reasons
            ));
        }

        let destination_stable = destination_verification
            .destination_stable_identity_sha256
            .as_deref()
            .ok_or_else(|| "rollback destination stable identity is missing".to_string())?;
        let logical_sector_size = target_evidence
            .pointer("/disk/logical_sector_size")
            .and_then(Value::as_u64)
            .ok_or_else(|| "target logical sector size is missing from drive evidence".to_string())?;
        if !(512..=4096).contains(&logical_sector_size) {
            return Err("target logical sector size is outside the supported 512-4096 range".to_string());
        }

        let output_root = destination_root.join(format!(
            "phoenix-key-restore-rollback-{}-{}",
            std::process::id(),
            &expected_snapshot[..12]
        ));
        if output_root.exists() {
            return Err("dedicated rollback capture directory already exists".to_string());
        }

        let script = directory.join("capture_windows_restore_rollback.py");
        let evidence_text = target_evidence_path.to_string_lossy().to_string();
        let output_text = output_root.to_string_lossy().to_string();
        let sector_text = logical_sector_size.to_string();
        run_python_json(
            &script,
            &[
                "--target",
                &target_resolution.canonical_path,
                "--drive-evidence",
                &evidence_text,
                "--output-dir",
                &output_text,
                "--logical-sector-size",
                &sector_text,
                "--expected-target-snapshot-identity-sha256",
                expected_snapshot,
                "--expected-target-stable-identity-sha256",
                expected_stable,
                "--expected-destination-stable-identity-sha256",
                destination_stable,
                "--destination-stable-identity-sha256",
                destination_stable,
                "--rollback-contract-sha256",
                contract_sha256,
            ],
            &[],
        )
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn capture_restore_target_boot_metadata(
    rollback_capture_receipt_json: String,
    rollback_contract_json: String,
) -> Result<Value, String> {
    if !cfg!(windows) {
        return Err("Restore target boot-metadata capture requires Windows.".to_string());
    }

    let rollback_capture: Value = serde_json::from_str(&rollback_capture_receipt_json)
        .map_err(|error| format!("invalid rollback capture receipt JSON: {error}"))?;
    let rollback_contract: Value = serde_json::from_str(&rollback_contract_json)
        .map_err(|error| format!("invalid rollback contract JSON: {error}"))?;

    if !verify_restore_target_rollback_contract_sha256(&rollback_contract) {
        return Err("rollback contract checksum is invalid".to_string());
    }
    if rollback_capture.get("schema").and_then(Value::as_str)
        != Some("phoenix_key.restore_target_rollback_capture.v1")
        || rollback_capture
            .get("target_bytes_written")
            .and_then(Value::as_u64)
            != Some(0)
        || rollback_capture
            .get("target_write_attempted")
            .and_then(Value::as_bool)
            != Some(false)
        || rollback_capture
            .get("restore_unlock_ready")
            .and_then(Value::as_bool)
            != Some(false)
    {
        return Err("rollback capture receipt does not preserve required safety locks".to_string());
    }

    let target = rollback_capture
        .get("target")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback capture target is missing".to_string())?;
    let expected_snapshot = rollback_capture
        .get("target_snapshot_identity_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback capture target snapshot identity is missing".to_string())?;
    let expected_stable = rollback_capture
        .get("target_stable_identity_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback capture target stable identity is missing".to_string())?;
    let capture_contract_sha = rollback_capture
        .get("rollback_contract_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback capture contract SHA-256 is missing".to_string())?;
    let contract_sha = rollback_contract
        .get("contract_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback contract SHA-256 is missing".to_string())?;
    let contract_snapshot = rollback_contract
        .get("target_identity_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback contract target snapshot identity is missing".to_string())?;
    let contract_stable = rollback_contract
        .get("target_stable_identity_sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback contract target stable identity is missing".to_string())?;

    let valid_sha256 = |value: &str| {
        value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
    };
    if !valid_sha256(expected_snapshot)
        || !valid_sha256(expected_stable)
        || !valid_sha256(capture_contract_sha)
        || !valid_sha256(contract_sha)
        || !valid_sha256(contract_snapshot)
        || !valid_sha256(contract_stable)
        || !capture_contract_sha.eq_ignore_ascii_case(contract_sha)
        || !expected_snapshot.eq_ignore_ascii_case(contract_snapshot)
        || !expected_stable.eq_ignore_ascii_case(contract_stable)
    {
        return Err("rollback capture and rollback contract identities do not match".to_string());
    }

    let target_resolution = resolve_target(target)?;
    if !target_resolution.is_windows_physical_drive() {
        return Err("restore target must remain an exact Windows PHYSICALDRIVE path".to_string());
    }

    let rollback_output = rollback_capture
        .get("output_directory")
        .and_then(Value::as_str)
        .ok_or_else(|| "rollback capture output directory is missing".to_string())?;
    let rollback_output = PathBuf::from(rollback_output);
    if !rollback_output.is_dir() {
        return Err("rollback capture output directory is not available".to_string());
    }
    let output_dir = rollback_output.join("boot-metadata");
    if output_dir.exists() {
        return Err("boot-metadata output directory already exists".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let evidence_name = "phoenix-key-boot-metadata-target-evidence.json";
        let evidence = capture_write_evidence(
            &directory,
            WriteBackend::Windows,
            &target_resolution.canonical_path,
            evidence_name,
        )?;
        let observed_snapshot = evidence
            .pointer("/disk/identity_sha256")
            .and_then(Value::as_str)
            .ok_or_else(|| "fresh target snapshot identity is missing".to_string())?;
        let observed_stable = evidence
            .pointer("/disk/stable_identity_sha256")
            .and_then(Value::as_str)
            .ok_or_else(|| "fresh target stable identity is missing".to_string())?;
        if !observed_snapshot.eq_ignore_ascii_case(expected_snapshot)
            || !observed_stable.eq_ignore_ascii_case(expected_stable)
        {
            return Err(
                "restore target identity changed after GPT rollback capture; reanalysis required"
                    .to_string(),
            );
        }

        let rollback_receipt_path = directory.join("restore-rollback-capture.json");
        let mut rollback_bytes = serde_json::to_vec_pretty(&rollback_capture)
            .map_err(|error| format!("cannot encode rollback capture receipt: {error}"))?;
        rollback_bytes.push(b'\n');
        fs::write(&rollback_receipt_path, rollback_bytes)
            .map_err(|error| format!("cannot stage rollback capture receipt: {error}"))?;

        let script = directory.join("capture_windows_restore_target_boot_metadata.py");
        let evidence_path = directory.join(evidence_name);
        let evidence_text = evidence_path.to_string_lossy().to_string();
        let rollback_text = rollback_receipt_path.to_string_lossy().to_string();
        let output_text = output_dir.to_string_lossy().to_string();
        run_python_json(
            &script,
            &[
                "--target",
                &target_resolution.canonical_path,
                "--drive-evidence",
                &evidence_text,
                "--rollback-capture-receipt",
                &rollback_text,
                "--rollback-contract-sha256",
                contract_sha,
                "--output-dir",
                &output_text,
            ],
            &[],
        )
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn inspect_restore_rollback_destination(
    target_drive: String,
    rollback_destination_path: String,
    expected_target_stable_identity_sha256: String,
) -> Result<RollbackDestinationVerification, String> {
    if !cfg!(windows) {
        return Err("Rollback destination verification requires Windows.".to_string());
    }

    let target_resolution = resolve_target(target_drive.trim())?;
    if !target_resolution.is_windows_physical_drive() {
        return Err("restore target must be an exact Windows PHYSICALDRIVE path".to_string());
    }

    let destination = PathBuf::from(rollback_destination_path.trim());
    if !destination.is_dir() {
        return Err("rollback destination must be an existing directory".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let target_evidence = capture_write_evidence(
            &directory,
            WriteBackend::Windows,
            &target_resolution.canonical_path,
            "phoenix-key-rollback-destination-target-evidence.json",
        )?;

        let resolver = directory.join("resolve_windows_source_disk.py");
        let destination_text = destination.to_string_lossy().to_string();
        let destination_resolution = run_python_json(
            &resolver,
            &["--source", &destination_text],
            &[],
        )?;

        Ok(assess_rollback_destination(
            &target_evidence,
            &destination_resolution,
            &destination_text,
            &expected_target_stable_identity_sha256,
        ))
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn inspect_recovery_target_safety(
    target_drive: String,
    source_path: String,
) -> Result<RecoveryTargetSafety, String> {
    if !cfg!(windows) {
        return Err("Windows physical-target safety inspection requires Windows.".to_string());
    }

    let resolution = resolve_target(target_drive.trim())?;
    if !resolution.is_windows_physical_drive() {
        return Err("recovery target must be an exact Windows PHYSICALDRIVE path".to_string());
    }

    let source = PathBuf::from(source_path.trim());
    let source_identity = capture_source_identity(&source)?;
    if !source_identity.complete || source_identity.size_bytes == 0 {
        return Err("recovery source identity is incomplete or empty".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let evidence = capture_write_evidence(
            &directory,
            WriteBackend::Windows,
            &resolution.canonical_path,
            "phoenix-key-recovery-target-evidence.json",
        )?;

        let resolver = directory.join("resolve_windows_source_disk.py");
        let source_text = source.to_string_lossy().to_string();
        let source_disk = run_python_json(
            &resolver,
            &["--source", &source_text],
            &[],
        )?;
        let source_physical_target = source_disk
            .pointer("/source/physical_target")
            .and_then(Value::as_str)
            .ok_or_else(|| "source physical-device proof is missing".to_string())?;
        let source_stable_identity = source_disk
            .pointer("/source/stable_identity_sha256")
            .and_then(Value::as_str)
            .ok_or_else(|| "source stable physical-device identity is missing".to_string())?;

        Ok(assess_recovery_target(
            &evidence,
            source_identity.size_bytes,
            Some(source_physical_target),
            Some(source_stable_identity),
        ))
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn scan_media_targets() -> Result<Value, String> {
    run_phoenixcore(&["--list-json"])
}

#[tauri::command]
fn inspect_linux_media_target(target_drive: String) -> Result<Value, String> {
    if !cfg!(target_os = "linux") {
        return Err("Linux media-target evidence inspection requires Linux.".to_string());
    }
    let target = target_drive.trim();
    if target.is_empty() {
        return Err("target drive is required".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("capture_linux_drive_evidence.py");
        let output = directory.join("phoenix-key-linux-drive-evidence.json");
        let output_text = output.to_string_lossy().to_string();
        run_python_json(
            &script,
            &[
                "--target",
                target,
                "--output",
                &output_text,
                "--source-commit",
                source_commit()?,
            ],
            &[],
        )
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn inspect_macos_media_target(target_drive: String) -> Result<Value, String> {
    if !cfg!(target_os = "macos") {
        return Err("macOS media-target evidence inspection requires macOS.".to_string());
    }
    let target = target_drive.trim();
    if target.is_empty() {
        return Err("target drive is required".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("capture_macos_drive_evidence.py");
        let output = directory.join("phoenix-key-macos-drive-evidence.json");
        let output_text = output.to_string_lossy().to_string();
        run_python_json(
            &script,
            &[
                "--target",
                target,
                "--output",
                &output_text,
                "--source-commit",
                source_commit()?,
            ],
            &[],
        )
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn plan_media_build(target_drive: String, image_path: String) -> Result<Value, String> {
    if target_drive.trim().is_empty() || image_path.trim().is_empty() {
        return Err("target drive and image path are required".to_string());
    }

    let target_resolution = resolve_target(&target_drive)?;
    let normalized_image = image_path.trim().to_string();

    let mut plan = run_phoenixcore(&[
        "--plan-write",
        "--target-drive",
        &target_resolution.canonical_path,
        "--image",
        &normalized_image,
    ])?;
    attach_target_resolution(&mut plan, &target_resolution)?;
    Ok(plan)
}

/// Inspect the source image once (this also produces its SHA-256) and refuse
/// raw writes of images whose on-disk layout firmware cannot start from a USB
/// drive, such as non-hybrid ISOs or Apple disk images.
fn assess_raw_write_source(
    image: &Path,
) -> Result<(String, image_inspector::RawWriteAssessment), String> {
    let report = image_inspector::inspect_image_artifact(image)?;
    let assessment = image_inspector::assess_raw_write_compatibility(&report);
    if !assessment.raw_write_allowed {
        return Err(format!(
            "raw write refused: {}",
            assessment
                .refusal_reason
                .clone()
                .unwrap_or_else(|| "image layout is not raw-writable".to_string())
        ));
    }
    Ok((report.sha256, assessment))
}

#[tauri::command]
fn prepare_media_write(target_drive: String, image_path: String) -> Result<Value, String> {
    if target_drive.trim().is_empty() || image_path.trim().is_empty() {
        return Err("target drive and image path are required".to_string());
    }
    let resolution = resolve_target(&target_drive)?;
    let backend = write_backend_for(&resolution)?;
    let image = PathBuf::from(image_path.trim());
    if !image.is_file() {
        return Err("source image does not exist or is not a regular file".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let evidence = capture_write_evidence(
            &directory,
            backend,
            &resolution.canonical_path,
            "phoenix-key-prewrite-evidence.json",
        )?;
        let (target, identity, size) = require_write_candidate(&evidence)?;
        let image_size = image
            .metadata()
            .map_err(|error| format!("cannot inspect source image: {error}"))?
            .len();
        if image_size == 0 {
            return Err("source image is empty".to_string());
        }
        if image_size > size {
            return Err("source image is larger than the selected target".to_string());
        }
        let (image_sha256, raw_write) = assess_raw_write_source(&image)?;
        Ok(json!({
            "schema": "phoenix_key.write_preparation.v1",
            "target": target,
            "target_identity_sha256": identity,
            "target_size_bytes": size,
            "image_path": image.to_string_lossy(),
            "image_size_bytes": image_size,
            "image_sha256": image_sha256.clone(),
            "raw_write_assessment": raw_write,
            "authorization_phrase": expected_authorization(
                target,
                identity,
                size,
                &image_sha256,
            ),
            "write_candidate": true,
            "physical_write_attempted": false,
            "bytes_written": 0
        }))
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[tauri::command]
fn execute_media_write(
    target_drive: String,
    image_path: String,
    authorization: String,
    destructive_acknowledgement: bool,
) -> Result<Value, String> {
    if !destructive_acknowledgement {
        return Err("destructive acknowledgement is required".to_string());
    }
    let resolution = resolve_target(&target_drive)?;
    let backend = write_backend_for(&resolution)?;
    let image = PathBuf::from(image_path.trim());
    if !image.is_file() {
        return Err("source image does not exist or is not a regular file".to_string());
    }

    let directory = bridge_directory()?;
    let result = (|| {
        let evidence = capture_write_evidence(
            &directory,
            backend,
            &resolution.canonical_path,
            "phoenix-key-write-evidence.json",
        )?;
        let (target, identity, size) = require_write_candidate(&evidence)?;
        let (image_sha256, _raw_write) = assess_raw_write_source(&image)?;
        let required = expected_authorization(target, identity, size, &image_sha256);
        if authorization != required {
            return Err("authorization phrase does not match the freshly scanned target".to_string());
        }

        let script = directory.join(backend.writer_script());
        let evidence_path = directory.join("phoenix-key-write-evidence.json");
        let receipt_path = receipt_directory()?.join(format!(
            "phoenix-key-write-receipt-{}-{}.json",
            std::process::id(),
            &identity[..12]
        ));
        let evidence_text = evidence_path.to_string_lossy().to_string();
        let image_text = image.to_string_lossy().to_string();
        let receipt_text = receipt_path.to_string_lossy().to_string();
        let writer_args = [
            "--drive-receipt",
            evidence_text.as_str(),
            "--image",
            image_text.as_str(),
            "--target",
            target,
            "--authorization",
            authorization.as_str(),
            "--source-commit",
            source_commit()?,
            "--output",
            receipt_text.as_str(),
            "--execute",
        ];
        let unlock = [(WRITE_UNLOCK_ENV, WRITE_UNLOCK_VALUE)];
        let mut receipt = match backend {
            WriteBackend::Windows => run_python_json(&script, &writer_args, &unlock)?,
            #[cfg(not(windows))]
            WriteBackend::Linux | WriteBackend::MacOs => {
                run_python_json_elevated(&script, &writer_args, &unlock)?
            }
            #[cfg(windows)]
            WriteBackend::Linux | WriteBackend::MacOs => {
                return Err("Linux/macOS writers cannot run on Windows".to_string())
            }
        };
        let object = receipt
            .as_object_mut()
            .ok_or_else(|| "writer receipt is not a JSON object".to_string())?;
        object.insert(
            "receipt_path".to_string(),
            Value::String(receipt_text),
        );
        Ok(receipt)
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}


#[tauri::command]
fn inspect_image_artifact(
    file_path: String,
) -> Result<image_inspector::ImageInspectionReceipt, String> {
    let trimmed = file_path.trim();
    if trimmed.is_empty() {
        return Err("image file path is required".to_string());
    }
    image_inspector::inspect_image_artifact(Path::new(trimmed))
}

/// Read-only: hash a local image and check it with the verification mode its
/// catalog entry declares (publisher checksum, Google's ChromeOS recovery feed,
/// or Apple's installer signature on macOS). Never writes media.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn verify_os_image(
    catalog_entry_id: String,
    image_path: String,
    sha256: Option<String>,
    manifest_path: Option<String>,
    board: Option<String>,
) -> Result<Value, String> {
    let entry_id = catalog_entry_id.trim().to_string();
    if entry_id.is_empty() || image_path.trim().is_empty() {
        return Err("catalog entry and image path are required".to_string());
    }
    let catalog = os_catalog::load_os_image_catalog()?;
    if os_catalog::find_catalog_entry(&catalog, &entry_id).is_none() {
        return Err(format!("unknown catalog entry {entry_id}"));
    }
    let directory = bridge_directory()?;
    let result = (|| {
        let script = directory.join("verify_os_image.py");
        let catalog_path = directory.join("os_image_catalog.json").to_string_lossy().to_string();
        let image = image_path.trim().to_string();
        let mut args: Vec<String> = vec![
            "--catalog-entry".into(),
            entry_id.clone(),
            "--image".into(),
            image,
            "--catalog".into(),
            catalog_path,
            "--receipt-only".into(),
        ];
        for (flag, value) in [("--sha256", &sha256), ("--manifest", &manifest_path), ("--board", &board)] {
            if let Some(value) = value.as_ref().map(|v| v.trim()).filter(|v| !v.is_empty()) {
                args.push(flag.to_string());
                args.push(value.to_string());
            }
        }
        let arg_refs: Vec<&str> = args.iter().map(String::as_str).collect();
        run_python_json(&script, &arg_refs, &[])
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

/// Read-only phone firmware inspection (Samsung Odin sets, Fastboot factory images).
#[tauri::command]
async fn inspect_samsung_firmware(paths: Vec<String>, verify_md5: bool) -> Result<firmware_bundles::SamsungBundleReport, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let files = firmware_bundles::expand_paths(&paths)?;
        Ok(firmware_bundles::inspect_samsung_bundle(&files, verify_md5))
    })
    .await
    .map_err(|e| format!("background task failed: {e}"))?
}

#[tauri::command]
async fn inspect_fastboot_factory(folder: String, compute_hashes: bool) -> Result<firmware_bundles::FastbootFactoryReport, String> {
    tauri::async_runtime::spawn_blocking(move || Ok(firmware_bundles::inspect_fastboot_factory(std::path::Path::new(&folder), compute_hashes)))
        .await
        .map_err(|e| format!("background task failed: {e}"))?
}

/// Read-only check of a driver package folder: INF catalogs, Authenticode
/// (Windows), optional approved manifest.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn inspect_driver_folder(folder: String, manifest_path: Option<String>) -> Result<Value, String> {
    blocking(move || {
        let directory = bridge_directory()?;
        let mut args = vec!["--inspect-only", "--drivers", folder.as_str()];
        if let Some(manifest) = manifest_path.as_deref() {
            args.push("--manifest");
            args.push(manifest);
        }
        let result = run_python_json(&directory.join("inject_windows_drivers.py"), &args, &[]);
        let _ = fs::remove_dir_all(&directory);
        let value = result?;
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("driver inspection failed").to_string());
        }
        Ok(value["result"].clone())
    })
    .await
}

/// Windows only: add approved, signed drivers to a copy of a WIM with DISM.
/// The source image is never changed and no disk is touched.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn inject_windows_drivers(wim_path: String, index: u32, drivers_folder: String, manifest_path: Option<String>) -> Result<Value, String> {
    blocking(move || {
        if !cfg!(windows) {
            return Err("Adding drivers to a Windows image needs Windows (DISM).".to_string());
        }
        let out_dir = image_library::library_root()?.join("built-media");
        fs::create_dir_all(&out_dir).map_err(|e| format!("cannot create built-media folder: {e}"))?;
        let stem: String = Path::new(&wim_path).file_stem().and_then(|n| n.to_str()).unwrap_or("image").chars().filter(|c| c.is_ascii_alphanumeric() || *c == '-').collect();
        let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        let output = out_dir.join(format!("{stem}-drivers-{secs}.wim"));
        let directory = bridge_directory()?;
        let result = (|| {
            let index_text = index.to_string();
            let output_text = output.to_string_lossy().to_string();
            let mut args = vec!["--wim", wim_path.as_str(), "--index", index_text.as_str(), "--drivers", drivers_folder.as_str(), "--output", output_text.as_str()];
            if let Some(manifest) = manifest_path.as_deref() {
                args.push("--manifest");
                args.push(manifest);
            }
            let value = run_python_json(&directory.join("inject_windows_drivers.py"), &args, &[])?;
            if value.get("ok") != Some(&Value::Bool(true)) {
                return Err(value.get("error").and_then(Value::as_str).unwrap_or("driver injection failed").to_string());
            }
            Ok(value["result"].clone())
        })();
        let _ = fs::remove_dir_all(&directory);
        result
    })
    .await
}

/// Shape check for a partition path from the partition list (the helpers do the
/// real checks: partition of the scanned drive, not mounted).
#[cfg(not(feature = "store-safe"))]
fn valid_partition_path(part: &str) -> bool {
    part.len() < 128
        && (part.starts_with("/dev/") || part.to_ascii_uppercase().starts_with("\\\\?\\GLOBALROOT\\DEVICE\\HARDDISK"))
        && part.chars().all(|c| c.is_ascii_alphanumeric() || "/\\?._-".contains(c))
}

/// Must match restore_partition_image.authorization_phrase exactly.
#[cfg(not(feature = "store-safe"))]
fn partition_restore_phrase(partition: &str, identity: &str, image_sha256: &str) -> String {
    format!("I AUTHORIZE OVERWRITING PARTITION {} ON DRIVE IDENTITY {} WITH IMAGE_SHA256 {}", partition.to_uppercase(), identity, image_sha256)
}

#[cfg(not(feature = "store-safe"))]
fn partition_restore_inputs(partition: &str, image_path: &str) -> Result<(PathBuf, u64, String), String> {
    if !valid_partition_path(partition) {
        return Err("choose a partition from the partition list".to_string());
    }
    let image = PathBuf::from(image_path.trim());
    if !image.is_file() {
        return Err("the image file does not exist".to_string());
    }
    let name = image.file_name().and_then(|n| n.to_str()).unwrap_or("");
    if name.ends_with(".gz") || name.ends_with(".xz") {
        return Err("expand the compressed capture first; only raw images are written".to_string());
    }
    let (size, sha) = data_preservation::sha256_file(&image)?;
    if size == 0 || size % 512 != 0 {
        return Err("the image must be a non-empty whole number of 512-byte sectors".to_string());
    }
    Ok((image, size, sha))
}

/// Fresh scan + authorization phrase for overwriting one partition with a raw
/// partition image. Nothing is written here.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn prepare_partition_restore(target_drive: String, partition: String, image_path: String) -> Result<Value, String> {
    blocking(move || {
        let (image, image_size, image_sha) = partition_restore_inputs(&partition, &image_path)?;
        let resolution = resolve_target(&target_drive)?;
        let backend = write_backend_for(&resolution)?;
        let directory = bridge_directory()?;
        let result = (|| {
            let evidence = capture_write_evidence(&directory, backend, &resolution.canonical_path, "partition-restore-evidence.json")?;
            let (target, identity, size) = require_write_candidate(&evidence)?;
            if image_size > size {
                return Err("the image is larger than the whole drive".to_string());
            }
            Ok(json!({
                "schema": "arcwyre-drive.partition-restore-preparation.v1",
                "drive": target,
                "drive_identity_sha256": identity,
                "partition": partition,
                "image_path": image.to_string_lossy(),
                "image_size_bytes": image_size,
                "image_sha256": image_sha,
                "authorization_phrase": partition_restore_phrase(&partition, identity, &image_sha),
                "bytes_written": 0
            }))
        })();
        let _ = fs::remove_dir_all(&directory);
        result
    })
    .await
}

/// Overwrite one partition after a second fresh scan and the typed phrase.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn execute_partition_restore(target_drive: String, partition: String, image_path: String, authorization: String, destructive_acknowledgement: bool) -> Result<Value, String> {
    blocking(move || {
        if !destructive_acknowledgement {
            return Err("destructive acknowledgement is required".to_string());
        }
        let (image, _image_size, image_sha) = partition_restore_inputs(&partition, &image_path)?;
        let resolution = resolve_target(&target_drive)?;
        let backend = write_backend_for(&resolution)?;
        let directory = bridge_directory()?;
        let result = (|| {
            let evidence = capture_write_evidence(&directory, backend, &resolution.canonical_path, "partition-restore-evidence.json")?;
            let (target, identity, _size) = require_write_candidate(&evidence)?;
            if authorization != partition_restore_phrase(&partition, identity, &image_sha) {
                return Err("authorization phrase does not match the freshly scanned drive, partition and image".to_string());
            }
            let image_text = image.to_string_lossy().to_string();
            let args = [
                "--image", image_text.as_str(),
                "--target", partition.as_str(),
                "--parent-disk", target,
                "--identity-sha256", identity,
                "--authorization", authorization.as_str(),
            ];
            let unlock = [(WRITE_UNLOCK_ENV, WRITE_UNLOCK_VALUE)];
            let script = directory.join("restore_partition_image.py");
            #[cfg(windows)]
            let value = run_python_json(&script, &args, &unlock)?;
            #[cfg(not(windows))]
            let value = run_python_json_elevated(&script, &args, &unlock)?;
            if value.get("ok") != Some(&Value::Bool(true)) {
                return Err(value.get("error").and_then(Value::as_str).unwrap_or("partition restore failed").to_string());
            }
            Ok(value["receipt"].clone())
        })();
        let _ = fs::remove_dir_all(&directory);
        result
    })
    .await
}

// ARCWYRE Drive recipes: built-in and signed recipe packs (data only). Full build only.
#[cfg(not(feature = "store-safe"))]
fn recipe_dir() -> Result<PathBuf, String> {
    let dir = image_library::library_root()?.join("recipes");
    fs::create_dir_all(&dir).map_err(|e| format!("cannot create the recipes folder: {e}"))?;
    Ok(dir)
}

#[cfg(not(feature = "store-safe"))]
fn load_trusted_recipe_keys() -> Result<Vec<recipes::TrustedKey>, String> {
    let path = recipe_dir()?.join("trusted-keys.json");
    match fs::read_to_string(&path) {
        Ok(text) => serde_json::from_str(&text).map_err(|e| format!("trusted recipe keys file is damaged ({e}); fix or remove {}", path.display())),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Vec::new()),
        Err(e) => Err(format!("cannot read trusted recipe keys: {e}")),
    }
}

#[cfg(not(feature = "store-safe"))]
fn save_trusted_recipe_keys(keys: &[recipes::TrustedKey]) -> Result<(), String> {
    let path = recipe_dir()?.join("trusted-keys.json");
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, serde_json::to_string_pretty(keys).map_err(|e| e.to_string())?).map_err(|e| format!("cannot save trusted keys: {e}"))?;
    fs::rename(&tmp, &path).map_err(|e| format!("cannot save trusted keys: {e}"))
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn recipe_catalog() -> Vec<recipes::RecipeReport> {
    recipes::BUILT_IN.iter().map(|(_, text)| recipes::inspect(text, true, &[])).collect()
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn inspect_recipe_file(path: String) -> Result<Value, String> {
    blocking(move || {
        let metadata = fs::metadata(&path).map_err(|e| format!("cannot open the recipe: {e}"))?;
        if metadata.len() > 64 * 1024 {
            return Err("recipe is larger than 64 KiB".to_string());
        }
        let text = fs::read_to_string(&path).map_err(|e| format!("cannot read the recipe: {e}"))?;
        let report = recipes::inspect(&text, false, &load_trusted_recipe_keys()?);
        serde_json::to_value(report).map_err(|e| e.to_string())
    })
    .await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn recipe_trusted_keys() -> Result<Vec<recipes::TrustedKey>, String> {
    load_trusted_recipe_keys()
}

/// Trusting a key lets recipes signed by it run. The person must type
/// "TRUST <key id>" so it is never a single click.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn trust_recipe_key(public_key_hex: String, label: String, confirmation: String) -> Result<recipes::TrustedKey, String> {
    let verifying = recipes::parse_public_key(&public_key_hex)?;
    let id = recipes::key_id(verifying.as_bytes());
    if confirmation.trim() != format!("TRUST {id}") {
        return Err(format!("type TRUST {id} to trust this key"));
    }
    let label = label.trim();
    if label.is_empty() || label.len() > 80 || label.chars().any(|c| c.is_control()) {
        return Err("give the key a short name (at most 80 characters)".to_string());
    }
    let mut keys = load_trusted_recipe_keys()?;
    if keys.iter().any(|k| k.key_id == id) {
        return Err(format!("key {id} is already trusted"));
    }
    let key = recipes::TrustedKey {
        key_id: id,
        public_key_hex: verifying.as_bytes().iter().map(|b| format!("{b:02x}")).collect(),
        label: label.to_string(),
        added_at_unix: std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0),
    };
    keys.push(key.clone());
    save_trusted_recipe_keys(&keys)?;
    Ok(key)
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn remove_recipe_key(key_id: String) -> Result<(), String> {
    let mut keys = load_trusted_recipe_keys()?;
    let before = keys.len();
    keys.retain(|k| k.key_id != key_id);
    if keys.len() == before {
        return Err("no such trusted key".to_string());
    }
    save_trusted_recipe_keys(&keys)
}

/// Store what a recipe run did, bound to the exact recipe (canonical SHA-256).
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn record_recipe_run(recipe_sha256: String, recipe_id: String, version: String, outcome: String, results: Value) -> Result<String, String> {
    if recipe_sha256.len() != 64 || !recipe_sha256.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("recipe hash must be a SHA-256".to_string());
    }
    if !matches!(outcome.as_str(), "completed" | "failed" | "stopped") {
        return Err("outcome must be completed, failed or stopped".to_string());
    }
    let safe_id: String = recipe_id.chars().filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '.').take(64).collect();
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let receipt = serde_json::json!({
        "schema": "arcwyre-drive.recipe-run.v1",
        "recipe_id": safe_id,
        "recipe_version": version,
        "recipe_sha256": recipe_sha256.to_ascii_lowercase(),
        "finished_at_unix": now,
        "outcome": outcome,
        "steps": results,
        "drive_written": false,
    });
    let dir = recipe_dir()?.join("runs");
    fs::create_dir_all(&dir).map_err(|e| format!("cannot create the runs folder: {e}"))?;
    // Each run keeps its own receipt: a random run id plus exclusive creation,
    // so runs finishing in the same second never overwrite one another.
    let text = serde_json::to_string_pretty(&receipt).map_err(|e| e.to_string())?;
    for _ in 0..8 {
        let mut id = [0u8; 6];
        getrandom::getrandom(&mut id).map_err(|e| format!("secure random source unavailable: {e}"))?;
        let run_id: String = id.iter().map(|b| format!("{b:02x}")).collect();
        let path = dir.join(format!("{safe_id}-{now}-{run_id}.json"));
        match fs::OpenOptions::new().write(true).create_new(true).open(&path) {
            Ok(mut file) => {
                use std::io::Write as _;
                file.write_all(text.as_bytes()).map_err(|e| format!("cannot save the run receipt: {e}"))?;
                file.sync_all().map_err(|e| format!("cannot save the run receipt: {e}"))?;
                return Ok(path.to_string_lossy().to_string());
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(format!("cannot save the run receipt: {e}")),
        }
    }
    Err("cannot save the run receipt: no unused file name".to_string())
}

// ARCWYRE Drive image library (download, cache, verify). Not in store-safe builds.
#[cfg(not(feature = "store-safe"))]
async fn blocking<T: Send + 'static>(work: impl FnOnce() -> Result<T, String> + Send + 'static) -> Result<T, String> {
    tauri::async_runtime::spawn_blocking(work)
        .await
        .map_err(|e| format!("background task failed: {e}"))?
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_list() -> Result<Value, String> {
    blocking(image_library::list).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn library_start_download(
    catalog_entry_id: String,
    url: String,
    manifest_url: Option<String>,
    signature_url: Option<String>,
    sha256: Option<String>,
    board: Option<String>,
) -> Result<Value, String> {
    image_library::start_download(&catalog_entry_id, &url, manifest_url, signature_url, sha256, board)
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_trust_publisher_key(key_path: String, label: String, confirmation: String) -> Result<Value, String> {
    blocking(move || image_library::trust_publisher_key(&key_path, &label, &confirmation)).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_publisher_keys() -> Result<Value, String> {
    blocking(image_library::publisher_keys).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_remove_publisher_key(fingerprint: String) -> Result<Value, String> {
    blocking(move || image_library::remove_publisher_key(&fingerprint)).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn library_download_status() -> Result<Value, String> {
    image_library::download_status()
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn library_cancel_download() -> Result<Value, String> {
    image_library::cancel_download()
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_verify(
    item_id: String,
    sha256: Option<String>,
    manifest_path: Option<String>,
    board: Option<String>,
) -> Result<Value, String> {
    blocking(move || image_library::verify(&item_id, sha256, manifest_path, board)).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_remove(item_id: String) -> Result<Value, String> {
    blocking(move || image_library::remove(&item_id)).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn build_windows_media_image(
    staging_directory: String,
    prepared_manifest: String,
    legacy_bios: Option<bool>,
) -> Result<Value, String> {
    blocking(move || image_library::build_media_image(&staging_directory, &prepared_manifest, legacy_bios.unwrap_or(false))).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_build_persistent_image(item_id: String, size_mb: u64) -> Result<Value, String> {
    blocking(move || image_library::build_persistent_image(&item_id, size_mb)).await
}

/// The newest interrupted capture (`.img.part` plus `.capture.json`) of this
/// drive name and identity in the captures folder, if any.
#[cfg(not(feature = "store-safe"))]
fn pending_capture_output(out_dir: &Path, name: &str, identity: &str) -> Option<PathBuf> {
    let prefix = format!("capture-{name}-");
    let suffix = format!("-{}.img.part", identity.get(..12)?);
    fs::read_dir(out_dir)
        .ok()?
        .filter_map(|entry| entry.ok())
        .filter_map(|entry| {
            let file = entry.file_name().to_string_lossy().to_string();
            // capture-<name>-<seconds>-<identity12>.img.part: the middle must be the
            // timestamp alone, so "sdb" never picks up a capture of partition "sdb1".
            let middle = file.strip_prefix(&prefix)?.strip_suffix(&suffix)?;
            if middle.is_empty() || !middle.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            let image = out_dir.join(file.trim_end_matches(".part"));
            let sidecar = out_dir.join(format!("{}.capture.json", image.file_name()?.to_string_lossy()));
            if image.exists() || !sidecar.is_file() {
                return None;
            }
            let modified = entry.metadata().ok()?.modified().ok()?;
            Some((modified, image))
        })
        .max_by_key(|(modified, _)| *modified)
        .map(|(_, image)| image)
}

/// Read-only capture of a whole drive to an image in the library's captures
/// folder (Linux/macOS, administrator rights). Writing an image back to a
/// drive only ever happens through prepare/execute_media_write.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn capture_drive_image(target_drive: String, verify_source: bool, compress: Option<String>, partition: Option<String>) -> Result<Value, String> {
    blocking(move || capture_drive_image_blocking(&target_drive, verify_source, compress.as_deref(), partition.as_deref())).await
}

/// Read-only list of a scanned drive's partitions (path to capture, size, mount state).
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn list_drive_partitions(target_drive: String) -> Result<Value, String> {
    blocking(move || {
        let resolution = resolve_target(&target_drive)?;
        write_backend_for(&resolution)?;
        let directory = bridge_directory()?;
        let result = run_python_json(&directory.join("capture_disk_image.py"), &["--list-partitions", resolution.canonical_path.as_str()], &[]);
        let _ = fs::remove_dir_all(&directory);
        let value = result?;
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("partition listing failed").to_string());
        }
        Ok(value)
    })
    .await
}

/// Turn a compressed capture (.img.gz / .img.xz) back into a raw image for the
/// guarded writer. The receipt's image_sha256 must match or nothing is produced.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn expand_capture_image(image_path: String, expected_sha256: String) -> Result<Value, String> {
    blocking(move || {
        let source = PathBuf::from(&image_path);
        let captures = image_library::library_root()?.join("captures");
        let canonical = source.canonicalize().map_err(|e| format!("capture not found: {e}"))?;
        if !canonical.starts_with(captures.canonicalize().map_err(|e| format!("captures folder missing: {e}"))?) {
            return Err("only captures in the ARCWYRE Drive captures folder can be expanded".to_string());
        }
        let name = canonical.file_name().and_then(|n| n.to_str()).ok_or("invalid capture name")?;
        let stem = name.strip_suffix(".gz").or_else(|| name.strip_suffix(".xz")).ok_or("only .gz or .xz captures need expanding")?;
        let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        let output = canonical.with_file_name(format!("{}-expanded-{secs}.img", stem.trim_end_matches(".img")));
        let directory = bridge_directory()?;
        let result = (|| {
            let output_text = output.to_string_lossy().to_string();
            let source_text = canonical.to_string_lossy().to_string();
            let value = run_python_json(
                &directory.join("capture_disk_image.py"),
                &["--expand", source_text.as_str(), "--output", output_text.as_str(), "--expected-sha256", expected_sha256.trim()],
                &[],
            )?;
            if value.get("ok") != Some(&Value::Bool(true)) {
                return Err(value.get("error").and_then(Value::as_str).unwrap_or("expand failed").to_string());
            }
            Ok(value["receipt"].clone())
        })();
        let _ = fs::remove_dir_all(&directory);
        result
    })
    .await
}

#[cfg(not(feature = "store-safe"))]
fn capture_drive_image_blocking(target_drive: &str, verify_source: bool, compress: Option<&str>, partition: Option<&str>) -> Result<Value, String> {
    if let Some(part) = partition {
        if !valid_partition_path(part) {
            return Err("partition must be a path from the partition list".to_string());
        }
    }
    if let Some(format) = compress {
        if format != "gz" && format != "xz" {
            return Err("compression must be gz or xz".to_string());
        }
    }
    let resolution = resolve_target(target_drive)?;
    let backend = write_backend_for(&resolution)?;
    let directory = bridge_directory()?;
    let result = (|| {
        let evidence = capture_write_evidence(&directory, backend, &resolution.canonical_path, "capture-evidence.json")?;
        let disk = evidence.get("disk").ok_or_else(|| "drive evidence is missing its disk record".to_string())?;
        let target = disk.get("target").and_then(Value::as_str).ok_or_else(|| "drive evidence is missing the target".to_string())?.to_string();
        let identity = disk
            .get("identity_sha256")
            .and_then(Value::as_str)
            .filter(|id| id.len() == 64 && id.bytes().all(|b| b.is_ascii_hexdigit()))
            .ok_or_else(|| "drive evidence has no stable identity; capture refused".to_string())?
            .to_ascii_lowercase();
        let out_dir = image_library::library_root()?.join("captures");
        fs::create_dir_all(&out_dir).map_err(|e| format!("cannot create the captures folder: {e}"))?;
        let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        // \\.\PHYSICALDRIVE2 -> PHYSICALDRIVE2, /dev/sdb -> sdb (device paths are not file names).
        let name: String = target.rsplit(['\\', '/']).next().unwrap_or("drive").chars().filter(|c| c.is_ascii_alphanumeric()).collect();
        let name = if name.is_empty() { "drive".to_string() } else { name };
        let part_suffix: String = partition.map(|p| p.rsplit(['\\', '/']).next().unwrap_or("").chars().filter(|c| c.is_ascii_alphanumeric()).collect()).unwrap_or_default();
        let base = if part_suffix.is_empty() { name.clone() } else { format!("{name}-{part_suffix}") };
        // Reuse an interrupted capture of this same drive (or partition) and identity
        // so the helper resumes it (it re-checks every recorded chunk) instead of
        // starting over.
        let output = pending_capture_output(&out_dir, &base, &identity)
            .unwrap_or_else(|| out_dir.join(format!("capture-{base}-{secs}-{}.img", &identity[..12])));
        let output_text = output.to_string_lossy().to_string();
        // A partition is captured only with --parent-disk: the helper refuses one that
        // is not on the drive whose identity was just captured.
        let source = partition.unwrap_or(target.as_str());
        let mut args = vec!["--source", source, "--output", output_text.as_str(), "--identity-sha256", identity.as_str()];
        if partition.is_some() {
            args.push("--parent-disk");
            args.push(target.as_str());
        }
        if verify_source {
            args.push("--verify-source");
        }
        if let Some(format) = compress {
            args.push("--compress");
            args.push(format);
        }
        // Windows: like the guarded writer, capture runs in this (administrator)
        // process and the helper refuses without administrator rights.
        // Linux/macOS: elevate the helper, then hand the image back to the user.
        #[cfg(windows)]
        let value = run_python_json(&directory.join("capture_disk_image.py"), &args, &[])?;
        #[cfg(not(windows))]
        let value = {
            let id_of = |flag: &str| -> String {
                Command::new("id").arg(flag).output().ok().map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default()
            };
            let owner = format!("{}:{}", id_of("-u"), id_of("-g"));
            if owner.split(':').all(|part| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit())) {
                args.push("--chown");
                args.push(owner.as_str());
            }
            run_python_json_elevated(&directory.join("capture_disk_image.py"), &args, &[])?
        };
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("capture failed").to_string());
        }
        Ok(value["receipt"].clone())
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_build_filecopy_image(item_id: String, legacy_bios: Option<bool>) -> Result<Value, String> {
    blocking(move || image_library::build_filecopy_image(&item_id, legacy_bios.unwrap_or(false))).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn linux_media_tools() -> Result<Value, String> {
    image_library::require_linux_host("Checking Linux image tools")?;
    Ok(image_library::linux_media_tools())
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_build_multiboot_image(items: Vec<(String, String)>, legacy_bios: Option<bool>, secure_boot: Option<bool>) -> Result<Value, String> {
    blocking(move || image_library::build_multiboot_image(&items, legacy_bios.unwrap_or(false), secure_boot.unwrap_or(false))).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn run_host_diagnostics(elevated: bool, include_serials: bool) -> Result<Value, String> {
    blocking(move || diagnostics::collect(elevated, include_serials)).await
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn export_host_diagnostics(report: Value) -> Result<String, String> {
    diagnostics::export(&report)
}

/// macOS host only: Apple's createinstallmedia runs against a disk image, which
/// is converted to a raw image for Media Builder's guarded writer.
#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn build_macos_installer_image(installer_path: String, target_mac: String) -> Result<Value, String> {
    blocking(move || build_macos_installer_image_blocking(&installer_path, &target_mac)).await
}

#[cfg(all(not(feature = "store-safe"), not(target_os = "macos")))]
fn build_macos_installer_image_blocking(_installer_path: &str, _target_mac: &str) -> Result<Value, String> {
    Err("macOS installer media can only be built on a Mac (Apple's createinstallmedia and hdiutil).".to_string())
}

#[cfg(all(not(feature = "store-safe"), target_os = "macos"))]
fn build_macos_installer_image_blocking(installer_path: &str, target_mac: &str) -> Result<Value, String> {
    if target_mac != "apple-silicon" && target_mac != "intel" {
        return Err("choose Apple silicon or Intel".to_string());
    }
    let installer = PathBuf::from(installer_path.trim());
    if !installer.is_dir() {
        return Err("installer app not found".to_string());
    }
    let directory = bridge_directory()?;
    let result = (|| {
        let out_dir = image_library::library_root()?.join("built-media");
        fs::create_dir_all(&out_dir).map_err(|e| format!("cannot create built-media folder: {e}"))?;
        let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        let output = out_dir.join(format!("macos-installer-{target_mac}-{secs}.img"));
        let id_of = |flag: &str| -> String {
            Command::new("id").arg(flag).output().ok().map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default()
        };
        let owner = format!("{}:{}", id_of("-u"), id_of("-g"));
        let installer_text = installer.to_string_lossy().to_string();
        let output_text = output.to_string_lossy().to_string();
        let catalog_text = directory.join("os_image_catalog.json").to_string_lossy().to_string();
        let mut args = vec!["--installer", installer_text.as_str(), "--output", output_text.as_str(), "--target-mac", target_mac, "--catalog", catalog_text.as_str()];
        if owner.split(':').all(|part| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit())) {
            args.push("--chown");
            args.push(owner.as_str());
        }
        let value = run_python_json_elevated(&directory.join("build_macos_installer_image.py"), &args, &[])?;
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("macOS installer build failed").to_string());
        }
        Ok(value["receipt"].clone())
    })();
    let _ = fs::remove_dir_all(&directory);
    result
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
async fn library_image_path(item_id: String) -> Result<String, String> {
    blocking(move || image_library::verified_image_path(&item_id)).await
}

#[tauri::command]
fn load_os_image_catalog() -> Result<os_catalog::OsImageCatalog, String> {
    os_catalog::load_os_image_catalog()
}

#[tauri::command]
fn assess_driver_readiness(
    repository_path: String,
    hardware_ids: Vec<String>,
    target_os: String,
    target_arch: String,
) -> Result<omnidriver_adapter::DriverReadinessReceipt, String> {
    let trimmed = repository_path.trim();
    if trimmed.is_empty() {
        return Err("driver repository directory path is required".to_string());
    }
    omnidriver_adapter::assess_driver_readiness(
        Path::new(trimmed),
        &hardware_ids,
        &target_os,
        &target_arch,
    )
}

#[tauri::command]
fn evaluate_precision_preflight(
    request: preflight_state_machine::PrecisionPreflightRequest,
) -> Result<preflight_state_machine::PrecisionPreflightReceipt, String> {
    preflight_state_machine::evaluate_precision_preflight(&request)
}

#[tauri::command]
fn list_toolkit_profiles() -> Vec<toolkit_builder::ToolkitProfileSpec> {
    toolkit_builder::list_toolkit_profiles()
}

#[tauri::command]
fn plan_toolkit_profile(
    profile_id: String,
    custom_entry_ids: Vec<String>,
    media_capacity_gb: Option<u64>,
) -> Result<toolkit_builder::ToolkitPlanReceipt, String> {
    toolkit_builder::plan_toolkit_profile(&profile_id, &custom_entry_ids, media_capacity_gb)
}

// ARCWYRE Drive Mobile phone link. Read/propose only; see companion_bridge.rs.
#[cfg(not(feature = "store-safe"))]
static COMPANION_BRIDGE: std::sync::Mutex<Option<companion_bridge::Bridge>> =
    std::sync::Mutex::new(None);

#[cfg(not(feature = "store-safe"))]
fn companion_providers() -> companion_bridge::BridgeProviders {
    companion_bridge::BridgeProviders {
        status: || {
            let profile = current_distribution_profile();
            json!({
                "product": "ARCWYRE Drive",
                "version": env!("CARGO_PKG_VERSION"),
                "host_os": profile.host_os,
                "host_arch": std::env::consts::ARCH,
                "hardware_scan": profile.hardware_scan,
                "physical_media_write_on_desktop": profile.physical_media_write,
                "phone_can_write": false,
            })
        },
        media_targets: scan_media_targets,
        peripherals: || {
            scan_connected_devices().and_then(|devices| {
                serde_json::to_value(devices).map_err(|e| format!("cannot encode devices: {e}"))
            })
        },
        diagnostics: || diagnostics::collect(false, false),
        catalog: || {
            os_catalog::load_os_image_catalog().and_then(|catalog| {
                serde_json::to_value(catalog).map_err(|e| format!("cannot encode catalog: {e}"))
            })
        },
        guide: |body| {
            let field = |key: &str| body.get(key).and_then(Value::as_str).unwrap_or("").to_string();
            let guide = mobile_pairing::generate_offline_recovery_guide(
                &field("target_model"),
                &field("target_arch"),
                &field("catalog_entry_id"),
                None,
            )?;
            serde_json::to_value(guide).map_err(|e| format!("cannot encode guide: {e}"))
        },
    }
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn start_companion_bridge(
    ttl_seconds: Option<u64>,
) -> Result<companion_bridge::PairingInfo, String> {
    let mut slot = COMPANION_BRIDGE
        .lock()
        .map_err(|_| "phone link state is unavailable".to_string())?;
    if let Some(existing) = slot.take() {
        existing.stop();
    }
    let bridge = companion_bridge::Bridge::start(ttl_seconds, companion_providers())?;
    let pairing = bridge.pairing().clone();
    *slot = Some(bridge);
    Ok(pairing)
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn companion_bridge_status() -> companion_bridge::BridgeStatus {
    COMPANION_BRIDGE
        .lock()
        .ok()
        .and_then(|slot| slot.as_ref().map(|bridge| bridge.status()))
        .unwrap_or_else(companion_bridge::inactive_status)
}

#[cfg(not(feature = "store-safe"))]
#[tauri::command]
fn stop_companion_bridge() -> companion_bridge::BridgeStatus {
    if let Ok(mut slot) = COMPANION_BRIDGE.lock() {
        if let Some(bridge) = slot.take() {
            bridge.stop();
            return bridge.status();
        }
    }
    companion_bridge::inactive_status()
}

#[tauri::command]
fn create_mobile_pairing_preview(
    desktop_host_id: String,
    ttl_seconds: Option<u64>,
) -> Result<mobile_pairing::MobilePairingSession, String> {
    mobile_pairing::create_mobile_pairing_session(&desktop_host_id, ttl_seconds, None)
}

#[tauri::command]
fn generate_offline_recovery_guide(
    target_model: String,
    target_arch: String,
    catalog_entry_id: String,
    plan_sha256: Option<String>,
) -> Result<mobile_pairing::OfflineRecoveryGuide, String> {
    mobile_pairing::generate_offline_recovery_guide(
        &target_model,
        &target_arch,
        &catalog_entry_id,
        plan_sha256,
    )
}

#[tauri::command]
fn plan_os_studio_workflow(
    request: os_studio_planner::OsStudioRequest,
) -> Result<os_studio_planner::OsStudioPlanReceipt, String> {
    os_studio_planner::plan_os_studio_workflow(&request)
}

#[tauri::command]
fn plan_bootitback_recovery(
    request: recovery_install_engine::BootItBackRequest,
) -> Result<recovery_install_engine::BootItBackPlanReceipt, String> {
    recovery_install_engine::plan_bootitback_recovery(&request)
}

#[tauri::command]
fn evaluate_installit_verification(
    input: recovery_install_engine::InstallItVerificationInput,
) -> Result<recovery_install_engine::InstallItVerificationReceipt, String> {
    recovery_install_engine::evaluate_installit_verification(&input)
}

#[tauri::command]
fn boot_workspace_catalog() -> Result<serde_json::Value, String> {
    let facts=boot_workspace::model_facts()?;
    Ok(serde_json::json!({"models": boot_workspace::MODELS, "version": boot_workspace::OCLP_VERSION, "revision": boot_workspace::OCLP_REVISION, "facts": facts}))
}
#[tauri::command]
fn plan_opencore_target(model: String, mode: String, os_family: String) -> Result<boot_workspace::BuildPlan, String> {
    boot_workspace::plan(&model, &mode, std::env::consts::OS, &os_family)
}
#[tauri::command]
fn inspect_boot_workspace(path: String, kind: String) -> Result<boot_workspace::BootInspection, String> {
    boot_workspace::inspect(Path::new(&path), &kind)
}


/// Declares one build's command set once: the Tauri handler and the name list
/// that `registered_commands` reports come from the same tokens, so the UI's
/// feature gates can never disagree with what the backend actually serves.
macro_rules! command_set {
    ($names:ident, $handler:ident; $($command:ident),* $(,)?) => {
        pub(crate) const $names: &[&str] = &[$(stringify!($command)),*];
        fn $handler() -> impl Fn(tauri::Invoke<tauri::Wry>) + Send + Sync + 'static {
            tauri::generate_handler![$($command),*]
        }
    };
}

/// Commands this build registers. The UI gates features on this list
/// (`useCommandManifest` / `FeatureGate`) instead of guessing from the edition.
/// Image builders that need Linux-only tools (GRUB, e2fsprogs). Mac and Windows
/// builds leave them out of the reported manifest, so the UI hides them, and
/// each refuses to run when the host is not Linux.
pub(crate) const LINUX_HOST_ONLY_COMMANDS: &[&str] = &[
    "library_build_multiboot_image",
    "library_build_persistent_image",
    "linux_media_tools",
];

fn reported_commands(all: &[&'static str], linux_host: bool) -> Vec<&'static str> {
    all.iter().copied().filter(|c| linux_host || !LINUX_HOST_ONLY_COMMANDS.contains(c)).collect()
}

#[tauri::command]
fn registered_commands() -> Vec<&'static str> {
    #[cfg(feature = "store-safe")]
    let all = STORE_SAFE_COMMANDS;
    #[cfg(not(feature = "store-safe"))]
    let all = FULL_COMMANDS;
    reported_commands(all, cfg!(target_os = "linux"))
}

#[cfg(feature = "store-safe")]
command_set! { STORE_SAFE_COMMANDS, store_safe_handler;
    registered_commands,
    inspect_samsung_firmware,
    inspect_fastboot_factory,
    distribution_profile,
    inspect_image_artifact,
    load_os_image_catalog,
    assess_driver_readiness,
    evaluate_precision_preflight,
    list_toolkit_profiles,
    plan_toolkit_profile,
    create_mobile_pairing_preview,
    generate_offline_recovery_guide,
    plan_os_studio_workflow,
    plan_bootitback_recovery,
    evaluate_installit_verification,
    analyze_windows_recovery_source,
    plan_windows_recovery_source,
    verify_windows_recovery_source_identity
}

#[cfg(not(feature = "store-safe"))]
command_set! { FULL_COMMANDS, full_handler;
    registered_commands,
    inspect_samsung_firmware,
    inspect_fastboot_factory,
    distribution_profile,
    inspect_image_artifact,
    load_os_image_catalog,
    assess_driver_readiness,
    evaluate_precision_preflight,
    list_toolkit_profiles,
    plan_toolkit_profile,
    create_mobile_pairing_preview,
    generate_offline_recovery_guide,
    start_companion_bridge,
    companion_bridge_status,
    stop_companion_bridge,
    library_list,
    library_start_download,
    library_download_status,
    library_cancel_download,
    library_verify,
    library_remove,
    library_image_path,
    build_windows_media_image,
    library_build_persistent_image,
    capture_drive_image,
    expand_capture_image,
    list_drive_partitions,
    recipe_catalog,
    inspect_recipe_file,
    recipe_trusted_keys,
    trust_recipe_key,
    remove_recipe_key,
    record_recipe_run,
    inspect_driver_folder,
    inject_windows_drivers,
    prepare_partition_restore,
    execute_partition_restore,
    library_build_multiboot_image,
    library_build_filecopy_image,
    linux_media_tools,
    library_trust_publisher_key,
    library_publisher_keys,
    library_remove_publisher_key,
    run_host_diagnostics,
    export_host_diagnostics,
    build_macos_installer_image,
    plan_os_studio_workflow,
    plan_bootitback_recovery,
    evaluate_installit_verification,
    boot_workspace_catalog,
    plan_opencore_target,
    inspect_boot_workspace,
    scan_connected_devices,
    scan_bootforge_inventory,
    inspect_bootforge_file,
    scan_media_targets,
    inspect_linux_media_target,
    inspect_macos_media_target,
    plan_media_build,
    prepare_media_write,
    execute_media_write,
    verify_os_image,
    analyze_windows_recovery_source,
    plan_windows_recovery_source,
    verify_windows_recovery_source_identity,
    build_windows_recovery_evidence_bundle_v2,
    load_windows_recovery_hardware_campaign_manifest,
    assess_windows_recovery_hardware_campaign,
    assess_final_windows_recovery_preflight,
    build_windows_recovery_diagnostics_export,
    persist_windows_recovery_diagnostics_export,
    build_windows_recovery_session_state,
    persist_windows_recovery_session_state,
    plan_windows_boot_repair,
    create_target_data_preservation_decision,
    load_verified_target_data_backup_receipt,
    resolve_target_data_preservation_with_backup,
    load_target_data_backup_coverage_proof,
    load_backup_destination_identity_verification,
    inspect_mac_bootcamp_host,
    inspect_recovery_package_trust,
    inspect_windows_image_metadata,
    assess_windows_restore_readiness,
    assess_windows_restore_hardware_preflight,
    plan_restore_target_rollback_contract,
    inspect_bootcamp_driver_package,
    inspect_recovery_target_safety,
    inspect_restore_rollback_destination,
    capture_restore_target_rollback_artifacts,
    capture_restore_target_boot_metadata,
    verify_windows_recovery_target_identity,
    locate_windows_recovery_target_by_stable_identity,
    inspect_windows_recovery_target_reenumeration,
    assess_intel_mac_restore_readiness,
    google_drive_picker_status,
    google_drive_acquisition_status,
    cancel_google_drive_acquisition,
    acquire_google_drive_picker_recovery,
    plan_fat32_windows_media,
    prepare_windows_install_media,
    prepare_windows_offline_workspace,
    cancel_windows_offline_workspace,
    plan_windows_workspace_boot,
    plan_windows_install_target,
    cancel_windows_install_preparation,
    stage_cloud_recovery_payload,
    capture_windows_recovery_baseline,
    persist_windows_recovery_rollback_bundle
}

fn main() {
    match run_smoke_mode_if_requested() {
        Ok(true) => return,
        Ok(false) => {}
        Err(_) => std::process::exit(70),
    }

    let builder = tauri::Builder::default();

    #[cfg(feature = "store-safe")]
    let builder = builder.invoke_handler(store_safe_handler());

    #[cfg(not(feature = "store-safe"))]
    let builder = builder.invoke_handler(full_handler());

    builder
        .run(tauri::generate_context!())
        .expect("failed to run ARCWYRE Drive desktop application");
}

#[cfg(test)]
mod tests {
    use super::{
        attach_target_resolution, current_distribution_profile, expected_authorization,
        installed_smoke_receipt, require_write_candidate, resolve_target,
        validate_drive_operation_id,
    };
    use serde_json::json;

    #[test]
    fn linux_only_builders_are_left_out_of_the_manifest_off_linux() {
        let all: &[&'static str] = &["registered_commands", "library_build_multiboot_image", "library_build_persistent_image", "linux_media_tools", "library_build_filecopy_image"];
        assert_eq!(super::reported_commands(all, false), vec!["registered_commands", "library_build_filecopy_image"]);
        assert_eq!(super::reported_commands(all, true), all.to_vec());
    }

    #[cfg(not(feature = "store-safe"))]
    #[test]
    fn this_host_reports_linux_builders_only_on_linux() {
        let reported = super::registered_commands();
        for command in super::LINUX_HOST_ONLY_COMMANDS {
            assert!(super::FULL_COMMANDS.contains(command), "{command} is not registered");
            assert_eq!(reported.contains(command), cfg!(target_os = "linux"), "{command}");
        }
        assert!(reported.contains(&"library_build_filecopy_image"));
        assert_eq!(super::image_library::require_linux_host("test").is_ok(), cfg!(target_os = "linux"));
    }

    #[test]
    fn helper_error_envelopes_are_passed_on() {
        assert_eq!(super::helper_error_envelope(b"noise\n{\"ok\": false, \"error\": \"bad index\"}\n").as_deref(), Some("bad index"));
        assert_eq!(super::helper_error_envelope(b"{\"ok\": false, \"error\": \"x\", \"detail\": \"y\"}").as_deref(), Some("x: y"));
        assert_eq!(super::helper_error_envelope(b"{\"ok\": true}"), None);
        assert_eq!(super::helper_error_envelope(b"Traceback"), None);
    }

    #[cfg(not(feature = "store-safe"))]
    #[test]
    fn interrupted_capture_of_the_same_drive_is_reused() {
        let dir = std::env::temp_dir().join(format!("arcwyre-pending-capture-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let identity = "ab".repeat(32);
        assert!(super::pending_capture_output(&dir, "sdb", &identity).is_none());
        let image = dir.join(format!("capture-sdb-100-{}.img", &identity[..12]));
        std::fs::write(dir.join(format!("capture-sdb-100-{}.img.part", &identity[..12])), b"x").unwrap();
        // Without its sidecar a partial file is not resumable.
        assert!(super::pending_capture_output(&dir, "sdb", &identity).is_none());
        std::fs::write(dir.join(format!("capture-sdb-100-{}.img.capture.json", &identity[..12])), b"{}").unwrap();
        assert_eq!(super::pending_capture_output(&dir, "sdb", &identity), Some(image.clone()));
        // A partition capture of the same drive is a different capture.
        std::fs::write(dir.join(format!("capture-sdb-sdb1-200-{}.img.part", &identity[..12])), b"x").unwrap();
        std::fs::write(dir.join(format!("capture-sdb-sdb1-200-{}.img.capture.json", &identity[..12])), b"{}").unwrap();
        assert_eq!(super::pending_capture_output(&dir, "sdb", &identity), Some(image.clone()));
        assert_eq!(super::pending_capture_output(&dir, "sdb-sdb1", &identity), Some(dir.join(format!("capture-sdb-sdb1-200-{}.img", &identity[..12]))));
        // Another drive identity or name never picks it up.
        assert!(super::pending_capture_output(&dir, "sdb", &"cd".repeat(32)).is_none());
        assert!(super::pending_capture_output(&dir, "sdc", &identity).is_none());
        // A finished image with that name means the capture is done, not pending.
        std::fs::write(&image, b"done").unwrap();
        assert!(super::pending_capture_output(&dir, "sdb", &identity).is_none());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(not(feature = "store-safe"))]
    #[test]
    fn trusted_helpers_match_exactly_what_bridge_directory_stages() {
        let directory = super::bridge_directory().expect("stage helpers");
        let mut staged: Vec<String> = std::fs::read_dir(&directory)
            .unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().to_string())
            .collect();
        staged.sort();
        let mut trusted: Vec<String> = super::TRUSTED_HELPERS.iter().map(|(name, _)| name.to_string()).collect();
        trusted.sort();
        assert_eq!(staged, trusted, "TRUSTED_HELPERS must list every file bridge_directory stages");
        for (name, source) in super::TRUSTED_HELPERS {
            assert_eq!(std::fs::read_to_string(directory.join(name)).unwrap(), *source, "{name} staged content differs");
        }
        let _ = std::fs::remove_dir_all(&directory);
    }

    #[cfg(all(not(windows), not(feature = "store-safe")))]
    #[test]
    fn elevated_runner_refuses_helpers_that_are_not_embedded() {
        let error = super::elevated_command_words(std::path::Path::new("/tmp/x/not_embedded.py"), &[], &[]).unwrap_err();
        assert!(error.contains("not an embedded helper"), "{error}");
        let words = super::elevated_command_words(std::path::Path::new("/tmp/x/write_posix_sacrificial_drive.py"), &["--flag"], &[("K", "V")]).unwrap();
        assert_eq!(&words[..5], &["/usr/bin/env", "K=V", "python3", "-I", "-c"]);
        assert_eq!(words.last().unwrap(), "--flag");
    }

    /// Runs the real bootstrap without root against a temporary folder: a
    /// verified helper runs, a modified one is refused before any of its code
    /// executes, and an unpinned helper is refused.
    #[cfg(not(windows))]
    #[test]
    fn elevated_bootstrap_runs_only_verified_copies() {
        use sha2::{Digest, Sha256};
        let python = ["python3", "python"].into_iter().find(|p| std::process::Command::new(p).arg("--version").output().map(|o| o.status.success()).unwrap_or(false));
        let Some(python) = python else { return };
        let dir = std::env::temp_dir().join(format!("arcwyre-bootstrap-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let marker = dir.join("ran-tampered");
        let good = "import json, sys\nimport helper_lib\nprint(json.dumps({'ok': True, 'args': sys.argv[1:], 'lib': helper_lib.VALUE}))\n";
        let lib = "VALUE = 7\n";
        std::fs::write(dir.join("good.py"), good).unwrap();
        std::fs::write(dir.join("helper_lib.py"), lib).unwrap();
        let pin = |name: &str, source: &str| format!("{name}={}", Sha256::digest(source.as_bytes()).iter().map(|b| format!("{b:02x}")).collect::<String>());
        let pins = vec![pin("good.py", good), pin("helper_lib.py", lib)];
        let run = |pins: Vec<String>, script: &str| {
            let words = super::bootstrap_words(dir.to_str().unwrap(), pins, script, &["--x", "1"], &[]);
            // words[0] and [1] are /usr/bin/env and python3 (no environment here);
            // run the same arguments with the interpreter found above.
            assert_eq!(&words[..2], &["/usr/bin/env", "python3"]);
            let output = std::process::Command::new(python).args(&words[2..]).output().unwrap();
            (output.status.success(), String::from_utf8_lossy(&output.stdout).to_string())
        };
        let (ok, out) = run(pins.clone(), "good.py");
        assert!(ok, "{out}");
        assert!(out.contains("\"lib\": 7") && out.contains("\"--x\", \"1\""), "{out}");

        std::fs::write(dir.join("helper_lib.py"), format!("open({:?}, 'w').write('x')\nVALUE = 7\n", marker.to_str().unwrap())).unwrap();
        let (ok, out) = run(pins.clone(), "good.py");
        assert!(!ok && out.contains("changed after staging"), "{out}");
        assert!(!marker.exists(), "tampered helper code must never run");

        std::fs::write(dir.join("helper_lib.py"), lib).unwrap();
        std::fs::write(dir.join("other.py"), "print('should not run')\n").unwrap();
        let (ok, out) = run(pins, "other.py");
        assert!(!ok && out.contains("is missing"), "{out}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(feature = "store-safe")]
    #[test]
    fn store_safe_manifest_is_read_only_and_self_describing() {
        let names = super::STORE_SAFE_COMMANDS;
        assert!(names.contains(&"registered_commands"));
        assert!(names.contains(&"inspect_samsung_firmware"));
        for forbidden in ["execute_media_write", "prepare_media_write", "capture_drive_image", "library_start_download", "start_companion_bridge", "build_macos_installer_image", "run_host_diagnostics"] {
            assert!(!names.contains(&forbidden), "{forbidden} must not be in the store-safe build");
        }
        assert_eq!(super::registered_commands().len(), names.len());
    }

    #[cfg(not(feature = "store-safe"))]
    #[test]
    fn full_manifest_lists_every_command_once() {
        let names = super::FULL_COMMANDS;
        let mut sorted = names.to_vec();
        sorted.sort();
        sorted.dedup();
        assert_eq!(sorted.len(), names.len(), "duplicate command in the full build");
        for expected in ["registered_commands", "execute_media_write", "inspect_samsung_firmware", "run_host_diagnostics", "library_list", "start_companion_bridge"] {
            assert!(names.contains(&expected), "{expected} missing from the full build");
        }
        // Off Linux the manifest leaves out the Linux-only image builders.
        assert_eq!(super::registered_commands(), super::reported_commands(names, cfg!(target_os = "linux")));
    }

    #[cfg(feature = "store-safe")]
    #[test]
    fn store_safe_build_cannot_stage_external_helpers() {
        let error = super::bridge_directory().unwrap_err();
        assert_eq!(
            error,
            "external helper execution is disabled in the store-safe distribution"
        );
    }

    #[cfg(not(feature = "store-safe"))]
    #[test]
    fn bootforge_file_inspection_hashes_known_bytes_and_rejects_non_files() {
        let root = std::env::temp_dir().join(format!(
            "phoenix-integrity-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()
        ));
        std::fs::create_dir(&root).unwrap();
        let file = root.join("known.img");
        std::fs::write(&file, b"abc").unwrap();
        let result = super::inspect_bootforge_file_inner(&file).unwrap();
        assert_eq!(result.sha256, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assert_eq!(result.size_bytes, 3);
        assert_eq!(result.source_kind, "file_sha256");
        assert!(super::inspect_bootforge_file_inner(&root).is_err());
        assert!(super::inspect_bootforge_file_inner(&root.join("missing")).is_err());
        assert_eq!(std::fs::read(&file).unwrap(), b"abc");
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn distribution_profile_matches_compile_time_channel() {
        let profile = current_distribution_profile();
        assert_eq!(profile.schema, "phoenix_key.distribution_profile.v1");
        assert_eq!(profile.host_os, std::env::consts::OS);
        assert_eq!(profile.store_safe, cfg!(feature = "store-safe"));
        assert_eq!(profile.native_recovery_analysis, true);
        assert_eq!(
            profile.physical_media_write,
            !cfg!(feature = "store-safe")
                && cfg!(any(windows, target_os = "linux", target_os = "macos"))
        );
        assert_eq!(profile.external_helper_execution, !cfg!(feature = "store-safe"));
    }

    #[test]
    fn drive_operation_id_blocks_path_traversal() {
        assert!(validate_drive_operation_id("drive-123456").is_ok());
        assert!(validate_drive_operation_id("../../escape").is_err());
        assert!(validate_drive_operation_id("short").is_err());
    }

    #[test]
    fn installed_smoke_receipt_is_read_only_and_non_destructive() {
        let receipt = installed_smoke_receipt(42);
        let value = serde_json::to_value(receipt).expect("smoke receipt should serialize");

        assert_eq!(value["schema_version"], "bws.phoenix-key-installed-smoke/v1");
        assert_eq!(value["app_id"], "phoenix-usb-creator");
        assert_eq!(value["process_id"], 42);
        assert_eq!(value["status"], "pass");
        assert_eq!(value["safety_boundary"]["hardware_scan"], "not-invoked");
        assert_eq!(value["safety_boundary"]["media_plan"], "not-invoked");
        assert_eq!(
            value["safety_boundary"]["physical_write"],
            "guarded-not-invoked"
        );
        assert_eq!(
            value["safety_boundary"]["browser_hardware_fabrication"],
            "prohibited"
        );
    }

    #[test]
    fn records_consistent_scanner_planner_resolution() {
        let resolution = resolve_target("PHYSICALDRIVE1").unwrap();
        let mut plan = json!({
            "drive_safety": {
                "drive": {
                    "root": "\\\\.\\PHYSICALDRIVE1"
                }
            }
        });

        attach_target_resolution(&mut plan, &resolution).unwrap();

        assert_eq!(
            plan.pointer("/target_resolution/schema")
                .and_then(|value| value.as_str()),
            Some("phoenix_key.target_resolution.v1")
        );
        assert_eq!(
            plan.pointer("/target_resolution/canonical_path")
                .and_then(|value| value.as_str()),
            Some(r"\\.\PHYSICALDRIVE1")
        );
        assert_eq!(
            plan.pointer("/target_resolution/resolution_status")
                .and_then(|value| value.as_str()),
            Some("target_resolved_from_scanner_evidence")
        );
        assert_eq!(
            plan.pointer("/target_resolution/scanner_planner_consistent")
                .and_then(|value| value.as_bool()),
            Some(true)
        );
    }

    #[test]
    fn records_missing_planner_root_as_inconsistent() {
        let resolution = resolve_target("PHYSICALDRIVE1").unwrap();
        let mut plan = json!({
            "blocked": true,
            "block_reasons": ["target_not_found_in_scan_evidence"]
        });

        attach_target_resolution(&mut plan, &resolution).unwrap();

        assert_eq!(
            plan.pointer("/target_resolution/resolution_status")
                .and_then(|value| value.as_str()),
            Some("target_not_resolved_from_scanner_evidence")
        );
        assert_eq!(
            plan.pointer("/target_resolution/scanner_planner_consistent")
                .and_then(|value| value.as_bool()),
            Some(false)
        );
        assert!(plan
            .pointer("/target_resolution/planner_root")
            .is_some_and(|value| value.is_null()));
    }

    #[test]
    fn records_passthrough_target_status() {
        let resolution = resolve_target("E:\\").unwrap();
        let mut plan = json!({
            "drive_safety": {
                "drive": {
                    "root": "E:\\"
                }
            }
        });

        attach_target_resolution(&mut plan, &resolution).unwrap();

        assert_eq!(
            plan.pointer("/target_resolution/resolution_status")
                .and_then(|value| value.as_str()),
            Some("target_passthrough")
        );
        assert_eq!(
            plan.pointer("/target_resolution/scanner_planner_consistent")
                .and_then(|value| value.as_bool()),
            Some(true)
        );
    }

    #[test]
    fn rejects_non_object_plan_payload() {
        let resolution = resolve_target("PHYSICALDRIVE1").unwrap();
        let mut plan = json!(["unexpected"]);

        let error = attach_target_resolution(&mut plan, &resolution).unwrap_err();
        assert_eq!(error, "phoenixcore_plan_not_json_object");
    }

    #[test]
    fn authorization_binds_target_and_source_identity() {
        assert_eq!(
            expected_authorization(
                r"\\.\physicaldrive7",
                "abc123",
                4096,
                &"d".repeat(64),
            ),
            format!(
                r"I AUTHORIZE COMPLETE DESTRUCTION OF \\.\PHYSICALDRIVE7 IDENTITY abc123 SIZE 4096 SOURCE_SHA256 {}",
                "d".repeat(64)
            )
        );
    }

    #[test]
    fn accepts_only_positive_safe_device_evidence() {
        let evidence = json!({
            "disk": {
                "target": r"\\.\PHYSICALDRIVE7",
                "identity_sha256": "a".repeat(64),
                "size_bytes": 8192,
                "write_candidate": true,
                "write_block_reasons": []
            }
        });
        let (target, identity, size) = require_write_candidate(&evidence).unwrap();
        assert_eq!(target, r"\\.\PHYSICALDRIVE7");
        assert_eq!(identity, "a".repeat(64));
        assert_eq!(size, 8192);
    }

    #[test]
    fn rejects_blocked_or_ambiguous_device_evidence() {
        let evidence = json!({
            "disk": {
                "target": r"\\.\PHYSICALDRIVE0",
                "identity_sha256": "b".repeat(64),
                "size_bytes": 8192,
                "write_candidate": false,
                "write_block_reasons": ["target-is-system-disk"]
            }
        });
        let error = require_write_candidate(&evidence).unwrap_err();
        assert!(error.contains("target-is-system-disk"));
    }
}
