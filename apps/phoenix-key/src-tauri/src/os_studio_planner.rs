use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

/// Maximum single-file size permitted on FAT32 filesystems (`4 GiB - 1 byte`).
pub const FAT32_MAX_FILE_BYTES: u64 = 4_294_967_295;

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct OsStudioRequest {
    pub studio_kind: String,
    pub host_os: String,
    pub target_arch: String,
    pub firmware_mode: Option<String>,
    pub distro_or_edition: Option<String>,
    pub install_wim_size_bytes: Option<u64>,
    pub media_capacity_gb: Option<u64>,
    pub persistence_requested: Option<bool>,
    pub chromebook_board_id: Option<String>,
    pub managed_device: Option<bool>,
    pub bypass_requested: Option<bool>,
    pub external_ssd_usb3: Option<bool>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct OsStudioPlanReceipt {
    pub schema: &'static str,
    pub studio_kind: String,
    pub status: &'static str,
    pub evidence_class: &'static str,
    pub recommended_layout: String,
    pub minimum_media_gb: u64,
    pub dedicated_media_required: bool,
    pub persistence_status: Option<String>,
    pub host_capability_ok: bool,
    pub physical_boot_qualification_required: bool,
    pub required_actions: Vec<String>,
    pub blocked_reasons: Vec<String>,
    pub warnings: Vec<String>,
    pub security_boundaries: Vec<String>,
    pub receipt_sha256: String,
}

fn normalized(value: &str) -> String {
    value.trim().to_ascii_lowercase()
}

fn effective_host(host_os: &str) -> String {
    let clean = normalized(host_os);
    if clean.is_empty() {
        std::env::consts::OS.to_ascii_lowercase()
    } else {
        clean
    }
}

fn finalize_receipt(mut receipt: OsStudioPlanReceipt) -> Result<OsStudioPlanReceipt, String> {
    let encoded = serde_json::to_vec(&receipt)
        .map_err(|e| format!("cannot serialize OS studio plan receipt: {e}"))?;
    receipt.receipt_sha256 = format!("{:x}", Sha256::digest(encoded));
    Ok(receipt)
}

pub fn plan_os_studio_workflow(request: &OsStudioRequest) -> Result<OsStudioPlanReceipt, String> {
    let studio = normalized(&request.studio_kind);
    if studio.is_empty() {
        return Err("studio_kind is required".to_string());
    }

    let host = effective_host(&request.host_os);
    let arch = normalized(&request.target_arch);
    let firmware = request
        .firmware_mode
        .as_deref()
        .map(normalized)
        .unwrap_or_else(|| "uefi_gpt".to_string());
    let distro = request
        .distro_or_edition
        .as_deref()
        .map(normalized)
        .unwrap_or_default();

    let mut receipt = OsStudioPlanReceipt {
        schema: "phoenix_key.os_studio_plan.v1",
        studio_kind: studio.clone(),
        status: "ready_for_guided_media_prep",
        evidence_class: "REAL — AUTOMATED TESTED (READ_ONLY_PLAN)",
        recommended_layout: String::new(),
        minimum_media_gb: 8,
        dedicated_media_required: false,
        persistence_status: None,
        host_capability_ok: true,
        physical_boot_qualification_required: true,
        required_actions: Vec::new(),
        blocked_reasons: Vec::new(),
        warnings: Vec::new(),
        security_boundaries: vec![
            "Media planning is strictly non-destructive; explicit operator confirmation on an audited removable target is required before writing.".to_string(),
            "Created installation or recovery media does not prove target bootability or completed OS installation.".to_string(),
        ],
        receipt_sha256: String::new(),
    };

    if request.bypass_requested == Some(true) {
        receipt.status = "blocked";
        receipt.blocked_reasons.push(
            "Security control, activation, licensing, enrollment, or Verified Boot circumvention is prohibited under ZIES."
                .to_string(),
        );
    }

    match studio.as_str() {
        "windows_media" => {
            receipt.minimum_media_gb = 8;
            let wim_size = request.install_wim_size_bytes.unwrap_or(0);
            if firmware == "legacy_mbr" {
                receipt.recommended_layout = "mbr_legacy_bios_restricted".to_string();
                receipt.warnings.push(
                    "Legacy BIOS / MBR layout selected; Windows 11 and modern UEFI systems typically require UEFI + GPT + Secure Boot."
                        .to_string(),
                );
            } else if wim_size > FAT32_MAX_FILE_BYTES {
                receipt.recommended_layout =
                    "uefi_split_wim_or_dual_partition_fat32_esp_plus_ntfs".to_string();
                receipt.warnings.push(
                    "install.wim exceeds the 4 GiB FAT32 file-size limit (> 4,294,967,295 bytes); split into install.swm chunks <= 3800 MiB or use a dual FAT32 ESP + NTFS data layout."
                        .to_string(),
                );
            } else {
                receipt.recommended_layout = "fat32_uefi_gpt".to_string();
            }

            if let Some(cap_gb) = request.media_capacity_gb {
                if cap_gb < receipt.minimum_media_gb {
                    receipt.status = "blocked";
                    receipt.blocked_reasons.push(format!(
                        "insufficient_capacity: Windows installation media requires at least {} GB (provided {} GB).",
                        receipt.minimum_media_gb, cap_gb
                    ));
                }
            }

            receipt.required_actions = vec![
                "Verify official Microsoft Windows ISO/WIM/ESD checksums and architecture match the target hardware.".to_string(),
                "Stage required storage-controller and network drivers explicitly if the target controller is not inbox-supported.".to_string(),
                "Preserve standard Windows activation and licensing without credential injection or security bypasses.".to_string(),
            ];
            receipt.security_boundaries.push(
                "Windows media creation, actual Windows installation, and post-install hardware boot are tracked as separate verification stages."
                    .to_string(),
            );
        }
        "linux_live" => {
            let wants_persistence = request.persistence_requested == Some(true);
            receipt.minimum_media_gb = if wants_persistence { 8 } else { 4 };
            receipt.recommended_layout = if firmware == "legacy_mbr" {
                "hybrid_iso_mbr_legacy_compatible".to_string()
            } else {
                "hybrid_iso_uefi_gpt_live".to_string()
            };

            let persistence = match distro.as_str() {
                "ubuntu" | "linux-mint" | "mint" => {
                    "supported_casper_rw_requires_boot_restart_verification"
                }
                "debian" => "supported_persistence_partition_requires_boot_restart_verification",
                "fedora" => "limited_overlay_livecd_iso_to_disk_only",
                "arch" | "arch-linux" | "systemrescue" => {
                    "not_supported_default_non_persistent_live"
                }
                _ => "unknown_distribution_assume_non_persistent_live",
            };
            receipt.persistence_status = Some(persistence.to_string());

            if wants_persistence
                && matches!(
                    persistence,
                    "not_supported_default_non_persistent_live"
                        | "limited_overlay_livecd_iso_to_disk_only"
                        | "unknown_distribution_assume_non_persistent_live"
                )
            {
                receipt.warnings.push(format!(
                    "Requested live persistence is limited or unsupported for '{}'; verify persistence only via actual boot-and-restart testing.",
                    if distro.is_empty() { "unspecified distro" } else { &distro }
                ));
            }

            if let Some(cap_gb) = request.media_capacity_gb {
                if cap_gb < receipt.minimum_media_gb {
                    receipt.status = "blocked";
                    receipt.blocked_reasons.push(format!(
                        "insufficient_capacity: Linux live media requires at least {} GB for this configuration (provided {} GB).",
                        receipt.minimum_media_gb, cap_gb
                    ));
                }
            }

            receipt.required_actions = vec![
                "Verify distribution SHA-256 signature and confirm live environment boots without touching internal disks.".to_string(),
                "Clearly separate non-destructive live evaluation from internal storage installation.".to_string(),
            ];
        }
        "macos_installer" => {
            receipt.minimum_media_gb = 16;
            receipt.dedicated_media_required = true;
            let is_apple_silicon = arch.contains("arm64") || arch.contains("silicon");
            receipt.recommended_layout = if is_apple_silicon {
                "macos_createinstallmedia_hfs_plus_apple_silicon".to_string()
            } else {
                "macos_createinstallmedia_hfs_plus_intel".to_string()
            };

            if host != "macos" {
                receipt.host_capability_ok = false;
                if receipt.status != "blocked" {
                    receipt.status = "host_capability_restricted";
                }
                receipt.blocked_reasons.push(format!(
                    "createinstallmedia requires a compatible macOS host; host '{}' cannot synthesize an official bootable macOS installer from a raw image write.",
                    host
                ));
            }

            if let Some(cap_gb) = request.media_capacity_gb {
                if cap_gb < receipt.minimum_media_gb {
                    receipt.status = "blocked";
                    receipt.blocked_reasons.push(format!(
                        "insufficient_capacity: macOS installer media requires dedicated >= {} GB storage (provided {} GB).",
                        receipt.minimum_media_gb, cap_gb
                    ));
                }
            }

            receipt.required_actions = vec![
                "Use Apple's official Install macOS bundle and `createinstallmedia` on an authorized Mac host.".to_string(),
                if is_apple_silicon {
                    "On Apple Silicon Macs, hold Power for Startup Options and never treat Intel boot rules as interchangeable.".to_string()
                } else {
                    "On Intel Macs, hold Option (Alt) at startup and respect T2 / External Boot Security settings.".to_string()
                },
            ];
            receipt.security_boundaries.push(
                "Preserve Activation Lock, firmware passwords, and organization MDM supervision; arbitrary DMG/ISO writes are not claimed bootable."
                    .to_string(),
            );
        }
        "chromebook_recovery" => {
            receipt.minimum_media_gb = 8;
            receipt.dedicated_media_required = true;
            let is_flex = distro == "chromeos-flex" || distro == "chromeos_flex";
            receipt.recommended_layout = if is_flex {
                "chromeos_flex_gpt_certified_pc_mac".to_string()
            } else {
                "chromeos_official_board_recovery_gpt".to_string()
            };

            if request.managed_device == Some(true) {
                receipt.status = "blocked";
                receipt.blocked_reasons.push(
                    "enterprise_managed_device: Recovery cannot remove forced re-enrollment or organization ownership; contact the IT administrator and use official recovery only."
                        .to_string(),
                );
            }

            if !is_flex {
                let board = request.chromebook_board_id.as_deref().unwrap_or("").trim();
                if board.is_empty() {
                    receipt.status = "blocked";
                    receipt.blocked_reasons.push(
                        "exact_chromebook_board_id_required: Official ChromeOS recovery must match the exact Chromebook board/hardware ID rather than product-name guesswork."
                            .to_string(),
                    );
                }
            } else {
                receipt.warnings.push(
                    "ChromeOS Flex converts eligible x86_64 PCs/Macs and is distinct from official ChromeOS Chromebook board recovery."
                        .to_string(),
                );
            }

            if let Some(cap_gb) = request.media_capacity_gb {
                if cap_gb < receipt.minimum_media_gb {
                    receipt.status = "blocked";
                    receipt.blocked_reasons.push(format!(
                        "insufficient_capacity: ChromeOS recovery media requires dedicated >= {} GB storage (provided {} GB).",
                        receipt.minimum_media_gb, cap_gb
                    ));
                }
            }

            receipt.required_actions = vec![
                "Match the exact Chromebook Recovery Utility board identifier before flashing.".to_string(),
                "Verify ChromeOS returns to a normal Verified Boot state post-recovery.".to_string(),
            ];
        }
        "windows_portable" => {
            receipt.minimum_media_gb = 64;
            receipt.dedicated_media_required = true;
            receipt.recommended_layout =
                "external_uefi_gpt_windows_portable_qualified_ssd_only".to_string();

            if request.external_ssd_usb3 != Some(true) {
                receipt.status = "blocked";
                receipt.blocked_reasons.push(
                    "external_ssd_usb3_required: Portable Windows requires a qualified USB 3.x+ external SSD rather than low-end flash thumb drives."
                        .to_string(),
                );
            }

            if let Some(cap_gb) = request.media_capacity_gb {
                if cap_gb < receipt.minimum_media_gb {
                    receipt.status = "blocked";
                    receipt.blocked_reasons.push(format!(
                        "insufficient_capacity: Qualified portable Windows workspace requires at least {} GB SSD storage (provided {} GB).",
                        receipt.minimum_media_gb, cap_gb
                    ));
                }
            } else {
                receipt.status = "blocked";
                receipt.blocked_reasons.push(
                    "media_capacity_gb is required to qualify portable Windows external storage (>= 64 GB)."
                        .to_string(),
                );
            }

            receipt.warnings = vec![
                "Microsoft Windows To Go is a discontinued historical feature; external Windows is NOT universally portable across arbitrary hardware.".to_string(),
                "External-drive performance caveat: random IOPS and USB-SATA/NVMe bridge latency severely impact responsiveness.".to_string(),
                "Driver compatibility caveat: hardware differences across host machines can cause BSOD or missing storage/network drivers.".to_string(),
                "Windows Update caveat: major feature updates may fail or refuse to apply on external USB installations.".to_string(),
                "Encryption caveat: BitLocker/device encryption bindings differ across TPMs and portable hosts.".to_string(),
                "Host hardware differences caveat: firmware Secure Boot keys, ACPI tables, and CPU/GPU drivers vary per machine.".to_string(),
                "Licensing caveat: genuine Windows licensing/activation per host or permitted enterprise entitlement remains mandatory.".to_string(),
                "Boot reliability caveat: USB power management or enumeration order changes can break boot.".to_string(),
                "Data persistence and surprise removal caveat: unplugging an active external Windows volume risks severe filesystem corruption.".to_string(),
            ];

            receipt.required_actions = vec![
                "Perform physical boot qualification separately for every target hardware class.".to_string(),
                "Back up critical portable data externally before cross-host boot attempts.".to_string(),
            ];
        }
        other => {
            return Err(format!("unsupported studio_kind '{other}'"));
        }
    }

    finalize_receipt(receipt)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_studio_splits_wim_above_fat32_limit_and_preserves_licensing() {
        let receipt = plan_os_studio_workflow(&OsStudioRequest {
            studio_kind: "windows_media".to_string(),
            host_os: "windows".to_string(),
            target_arch: "x86_64".to_string(),
            firmware_mode: Some("uefi_gpt".to_string()),
            distro_or_edition: Some("windows-11".to_string()),
            install_wim_size_bytes: Some(FAT32_MAX_FILE_BYTES + 1024),
            media_capacity_gb: Some(16),
            persistence_requested: None,
            chromebook_board_id: None,
            managed_device: None,
            bypass_requested: None,
            external_ssd_usb3: None,
        })
        .expect("windows plan");

        assert_eq!(receipt.status, "ready_for_guided_media_prep");
        assert_eq!(
            receipt.recommended_layout,
            "uefi_split_wim_or_dual_partition_fat32_esp_plus_ntfs"
        );
        assert!(receipt.warnings.iter().any(|w| w.contains("4 GiB FAT32")));
        assert_eq!(receipt.receipt_sha256.len(), 64);
    }

    #[test]
    fn linux_studio_distinguishes_persistence_and_macos_requires_mac_host() {
        let ubuntu = plan_os_studio_workflow(&OsStudioRequest {
            studio_kind: "linux_live".to_string(),
            host_os: "linux".to_string(),
            target_arch: "x86_64".to_string(),
            firmware_mode: None,
            distro_or_edition: Some("ubuntu".to_string()),
            install_wim_size_bytes: None,
            media_capacity_gb: Some(16),
            persistence_requested: Some(true),
            chromebook_board_id: None,
            managed_device: None,
            bypass_requested: None,
            external_ssd_usb3: None,
        })
        .expect("ubuntu plan");
        assert_eq!(
            ubuntu.persistence_status.as_deref(),
            Some("supported_casper_rw_requires_boot_restart_verification")
        );

        let arch = plan_os_studio_workflow(&OsStudioRequest {
            studio_kind: "linux_live".to_string(),
            host_os: "linux".to_string(),
            target_arch: "x86_64".to_string(),
            firmware_mode: None,
            distro_or_edition: Some("arch".to_string()),
            install_wim_size_bytes: None,
            media_capacity_gb: Some(16),
            persistence_requested: Some(true),
            chromebook_board_id: None,
            managed_device: None,
            bypass_requested: None,
            external_ssd_usb3: None,
        })
        .expect("arch plan");
        assert_eq!(
            arch.persistence_status.as_deref(),
            Some("not_supported_default_non_persistent_live")
        );
        assert!(!arch.warnings.is_empty());

        let mac_from_win = plan_os_studio_workflow(&OsStudioRequest {
            studio_kind: "macos_installer".to_string(),
            host_os: "windows".to_string(),
            target_arch: "arm64".to_string(),
            firmware_mode: Some("apple_boot".to_string()),
            distro_or_edition: Some("macos-installer".to_string()),
            install_wim_size_bytes: None,
            media_capacity_gb: Some(32),
            persistence_requested: None,
            chromebook_board_id: None,
            managed_device: None,
            bypass_requested: None,
            external_ssd_usb3: None,
        })
        .expect("macos from windows");
        assert!(!mac_from_win.host_capability_ok);
        assert_eq!(mac_from_win.status, "host_capability_restricted");
        assert!(mac_from_win.dedicated_media_required);
    }

    #[test]
    fn chromebook_and_portable_windows_enforce_strict_safety_boundaries() {
        let missing_board = plan_os_studio_workflow(&OsStudioRequest {
            studio_kind: "chromebook_recovery".to_string(),
            host_os: "macos".to_string(),
            target_arch: "x86_64".to_string(),
            firmware_mode: None,
            distro_or_edition: Some("chromeos_official".to_string()),
            install_wim_size_bytes: None,
            media_capacity_gb: Some(16),
            persistence_requested: None,
            chromebook_board_id: Some(String::new()),
            managed_device: Some(false),
            bypass_requested: Some(false),
            external_ssd_usb3: None,
        })
        .expect("missing board");
        assert_eq!(missing_board.status, "blocked");
        assert!(missing_board
            .blocked_reasons
            .iter()
            .any(|b| b.contains("exact_chromebook_board_id_required")));

        let portable = plan_os_studio_workflow(&OsStudioRequest {
            studio_kind: "windows_portable".to_string(),
            host_os: "windows".to_string(),
            target_arch: "x86_64".to_string(),
            firmware_mode: Some("uefi_gpt".to_string()),
            distro_or_edition: Some("windows-11".to_string()),
            install_wim_size_bytes: None,
            media_capacity_gb: Some(128),
            persistence_requested: None,
            chromebook_board_id: None,
            managed_device: None,
            bypass_requested: None,
            external_ssd_usb3: Some(true),
        })
        .expect("portable plan");
        assert_eq!(portable.status, "ready_for_guided_media_prep");
        assert!(portable.physical_boot_qualification_required);
        assert_eq!(portable.warnings.len(), 9);
        assert!(portable.warnings[0].contains("discontinued"));
    }
}
