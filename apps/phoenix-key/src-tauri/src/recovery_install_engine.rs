use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct BootItBackRequest {
    pub target_model: String,
    pub installed_os: String,
    pub symptom: String,
    pub has_accessible_user_data: bool,
    pub encrypted_volume_detected: bool,
    pub smart_or_io_failure_evidence: bool,
    pub bobclone_backup_verified: bool,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct BootItBackPlanReceipt {
    pub schema: &'static str,
    pub recommended_path: String,
    pub alternative_paths: Vec<String>,
    pub destructive_reinstall_recommended: bool,
    pub backup_required_before_reinstall: bool,
    pub bobclone_raw_disk_writes_prohibited: bool,
    pub encryption_boundary_active: bool,
    pub drive_failure_proven: bool,
    pub steps: Vec<String>,
    pub blocked_actions: Vec<String>,
    pub limitations: Vec<String>,
    pub receipt_sha256: String,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct InstallItVerificationInput {
    pub target_model: String,
    pub target_os: String,
    pub expected_os_version: String,
    pub media_created: bool,
    pub media_readback_verified: bool,
    pub boot_qualified: bool,
    pub installer_loaded: bool,
    pub os_booted_without_usb: bool,
    pub observed_os_version: Option<String>,
    pub hardware_recognized: bool,
    pub storage_available: bool,
    pub network_ready: bool,
    pub required_drivers_verified: bool,
    pub critical_errors: Vec<String>,
    pub unattended_requested: bool,
    pub contains_embedded_credentials: bool,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct InstallStageState {
    pub stage: &'static str,
    pub passed: bool,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct InstallItVerificationReceipt {
    pub schema: &'static str,
    pub verification_status: &'static str,
    pub evidence_class: &'static str,
    pub stage_states: Vec<InstallStageState>,
    pub blockers: Vec<String>,
    pub next_steps: Vec<String>,
    pub internal_disk_auto_erase_prohibited: bool,
    pub receipt_sha256: String,
}

fn normalized(value: &str) -> String {
    value.trim().to_ascii_lowercase()
}

pub fn plan_bootitback_recovery(request: &BootItBackRequest) -> Result<BootItBackPlanReceipt, String> {
    let model = request.target_model.trim();
    let os_name = request.installed_os.trim();
    let symptom = normalized(&request.symptom);
    if model.is_empty() || os_name.is_empty() || symptom.is_empty() {
        return Err("target_model, installed_os, and symptom are required".to_string());
    }

    let os_lower = normalized(os_name);
    let backup_needed = request.has_accessible_user_data && !request.bobclone_backup_verified;
    let drive_failure_proven = request.smart_or_io_failure_evidence;

    let mut blocked_actions = vec![
        "Generic one-click bootloader replacement without exact target/partition verification"
            .to_string(),
        "BobClone raw block-device or partition-table writes (file-level backup/restore only)"
            .to_string(),
    ];
    if request.encrypted_volume_detected {
        blocked_actions.push(
            "Disk encryption (BitLocker / FileVault / LUKS) or account-credential bypass"
                .to_string(),
        );
    }

    let mut limitations = vec![
        "Data recovery on failing media, encrypted volumes without keys, or hardware controller defects may exceed software recovery boundaries."
            .to_string(),
    ];
    if request.encrypted_volume_detected {
        limitations.push(
            "Encrypted internal storage detected: unlock with authorized owner credentials or escrow recovery key before file backup or repair."
                .to_string(),
        );
    }

    let (recommended_path, alternative_paths, destructive_reinstall_recommended, mut steps) =
        match symptom.as_str() {
            "drive_failure_suspected" => {
                if !drive_failure_proven {
                    (
                        "read_only_smart_and_storage_diagnostics_before_replacement".to_string(),
                        vec![
                            "bobclone_file_backup_if_mounted".to_string(),
                            "replacement_drive_clean_install".to_string(),
                        ],
                        false,
                        vec![
                            "No SMART or I/O failure evidence supplied yet; do NOT diagnose drive failure solely from boot symptoms."
                                .to_string(),
                            "Inspect storage SMART health counters and read-only I/O error logs from live/rescue media."
                                .to_string(),
                        ],
                    )
                } else {
                    (
                        "priority_data_preservation_then_replacement_drive_install".to_string(),
                        vec!["professional_data_recovery_escalation".to_string()],
                        false,
                        vec![
                            "SMART/I/O failure evidence observed; minimize internal disk writes immediately."
                                .to_string(),
                            "Run BobClone read-only file backup of accessible priority user data before replacing storage."
                                .to_string(),
                        ],
                    )
                }
            }
            "data_rescue_first" => (
                "live_rescue_bobclone_verified_backup".to_string(),
                vec![
                    "non_destructive_boot_repair".to_string(),
                    "clean_os_reinstall_after_backup_receipt".to_string(),
                ],
                false,
                vec![
                    "Boot verified live rescue environment or external diagnostics without modifying internal partitions."
                        .to_string(),
                    "Verify BobClone backup checksum receipt on separate destination storage before any repair."
                        .to_string(),
                ],
            ),
            "corrupted_boot_config" | "wont_boot" | "failed_update" => {
                let path = if os_lower.contains("mac") {
                    "macos_recovery_disk_repair_and_signed_boot_verification".to_string()
                } else if os_lower.contains("chrome") {
                    "chromeos_diagnostics_or_board_recovery".to_string()
                } else if os_lower.contains("linux") {
                    "linux_live_fsck_and_grub_efi_inspection".to_string()
                } else {
                    "windows_startup_repair_winre_and_bcd_inspection".to_string()
                };
                (
                    path,
                    vec![
                        "bobclone_file_backup_first".to_string(),
                        "targeted_os_reinstall".to_string(),
                    ],
                    false,
                    vec![
                        "Inspect ESP/BCD/WinRE or EFI boot entries read-only prior to writing repair changes."
                            .to_string(),
                        "Prefer non-destructive startup repair / update rollback before OS reinstallation."
                            .to_string(),
                    ],
                )
            }
            "missing_storage_driver" => (
                "offline_omnidriver_stage_and_non_destructive_repair".to_string(),
                vec!["driver_assisted_os_installation".to_string()],
                false,
                vec![
                    "Stage signed target storage-controller drivers matching verified PCI/ACPI IDs onto recovery media."
                        .to_string(),
                    "Verify internal storage volumes appear in recovery environment before planning any write."
                        .to_string(),
                ],
            ),
            "mac_recovery" => (
                "macos_recovery_or_revive_preserving_ownership".to_string(),
                vec!["createinstallmedia_dedicated_usb_reinstall".to_string()],
                false,
                vec![
                    "Select Apple Recovery or Intel Option-boot path matching Mac architecture."
                        .to_string(),
                    "Check FileVault status and preserve Activation Lock / firmware password protections."
                        .to_string(),
                ],
            ),
            "chromebook_recovery" => (
                "official_board_matched_chromebook_recovery".to_string(),
                vec!["enterprise_admin_coordination_if_managed".to_string()],
                true,
                vec![
                    "Inspect exact Chromebook board hardware ID on the recovery screen."
                        .to_string(),
                    "Prepare dedicated board-matched ChromeOS recovery USB without bypassing Verified Boot or management."
                        .to_string(),
                ],
            ),
            "os_reinstall_requested" => {
                if backup_needed {
                    (
                        "bobclone_backup_required_prior_to_reinstall".to_string(),
                        vec!["non_destructive_in_place_repair".to_string()],
                        false,
                        vec![
                            "Accessible user data detected without verified BobClone backup receipt; complete backup before reinstall."
                                .to_string(),
                            "Re-evaluate Clean OS Reinstall once backup receipt SHA-256 is verified."
                                .to_string(),
                        ],
                    )
                } else {
                    (
                        "guided_installit_os_reinstall".to_string(),
                        vec!["in_place_startup_repair".to_string()],
                        true,
                        vec![
                            "Confirm operator acknowledgement that internal OS volume partitioning requires explicit interactive steps."
                                .to_string(),
                            "Prepare InstallIt verified media, driver bundle, and manual partition checklist."
                                .to_string(),
                        ],
                    )
                }
            }
            other => return Err(format!("unsupported bootitback symptom '{other}'")),
        };

    if backup_needed && symptom != "os_reinstall_requested" {
        steps.insert(
            0,
            "Verify accessible user files with BobClone before executing any destructive OS recovery operation."
                .to_string(),
        );
    }

    let mut receipt = BootItBackPlanReceipt {
        schema: "phoenix_key.bootitback_plan.v1",
        recommended_path,
        alternative_paths,
        destructive_reinstall_recommended,
        backup_required_before_reinstall: backup_needed,
        bobclone_raw_disk_writes_prohibited: true,
        encryption_boundary_active: request.encrypted_volume_detected,
        drive_failure_proven,
        steps,
        blocked_actions,
        limitations,
        receipt_sha256: String::new(),
    };
    let encoded = serde_json::to_vec(&receipt)
        .map_err(|e| format!("cannot serialize bootitback receipt: {e}"))?;
    receipt.receipt_sha256 = format!("{:x}", Sha256::digest(encoded));
    Ok(receipt)
}

pub fn evaluate_installit_verification(
    input: &InstallItVerificationInput,
) -> Result<InstallItVerificationReceipt, String> {
    if input.target_model.trim().is_empty()
        || input.target_os.trim().is_empty()
        || input.expected_os_version.trim().is_empty()
    {
        return Err("target_model, target_os, and expected_os_version are required".to_string());
    }

    let mut blockers = Vec::new();
    let mut next_steps = Vec::new();

    if input.contains_embedded_credentials {
        blockers.push(
            "embedded_credentials_prohibited: InstallIt refuses answer files or templates containing embedded passwords/credentials."
                .to_string(),
        );
    }
    if input.unattended_requested {
        next_steps.push(
            "Unattended installation requires explicit per-target review and must never embed private credentials or silently erase internal disks."
                .to_string(),
        );
    }

    let observed_matches = input
        .observed_os_version
        .as_deref()
        .map(|v| {
            let obs = normalized(v);
            let exp = normalized(&input.expected_os_version);
            !obs.is_empty() && (obs == exp || obs.contains(&exp))
        })
        .unwrap_or(false);

    let hardware_and_drivers_ok = input.os_booted_without_usb
        && input.hardware_recognized
        && input.storage_available
        && input.network_ready
        && input.required_drivers_verified
        && input.critical_errors.is_empty();

    let stage_states = vec![
        InstallStageState {
            stage: "media_created",
            passed: input.media_created,
            detail: if input.media_created {
                "Installation media written (does not prove bootability or installation)."
                    .to_string()
            } else {
                "Media creation pending.".to_string()
            },
        },
        InstallStageState {
            stage: "media_verified",
            passed: input.media_created && input.media_readback_verified,
            detail: if input.media_created && input.media_readback_verified {
                "Post-write readback SHA-256 verified.".to_string()
            } else {
                "Independent readback verification missing.".to_string()
            },
        },
        InstallStageState {
            stage: "boot_qualified",
            passed: input.media_readback_verified && input.boot_qualified,
            detail: if input.media_readback_verified && input.boot_qualified {
                "Boot qualification evidence recorded.".to_string()
            } else {
                "Boot qualification evidence not recorded.".to_string()
            },
        },
        InstallStageState {
            stage: "installer_loaded",
            passed: input.boot_qualified && input.installer_loaded,
            detail: if input.boot_qualified && input.installer_loaded {
                "Installer environment reached on target (installer load != OS install complete)."
                    .to_string()
            } else {
                "Installer load not observed.".to_string()
            },
        },
        InstallStageState {
            stage: "os_booted",
            passed: input.installer_loaded && input.os_booted_without_usb,
            detail: if input.installer_loaded && input.os_booted_without_usb {
                "Installed operating system booted independently of installation USB."
                    .to_string()
            } else {
                "Independent post-install internal boot not yet verified.".to_string()
            },
        },
        InstallStageState {
            stage: "version_matched",
            passed: input.os_booted_without_usb && observed_matches,
            detail: if input.os_booted_without_usb && observed_matches {
                format!(
                    "Observed OS version '{}' matches expected '{}'.",
                    input.observed_os_version.as_deref().unwrap_or(""),
                    input.expected_os_version
                )
            } else {
                format!(
                    "Expected OS version '{}' not yet confirmed post-install.",
                    input.expected_os_version
                )
            },
        },
        InstallStageState {
            stage: "hardware_and_drivers_verified",
            passed: hardware_and_drivers_ok,
            detail: if hardware_and_drivers_ok {
                "Hardware recognition, storage, network, and required drivers verified with zero critical errors."
                    .to_string()
            } else {
                "Post-install hardware/storage/network/driver checks incomplete or critical errors present."
                    .to_string()
            },
        },
    ];

    if !input.critical_errors.is_empty() {
        for err in &input.critical_errors {
            blockers.push(format!("critical_error: {err}"));
        }
    }

    let all_stages_passed = stage_states.iter().all(|s| s.passed);
    let verification_status = if !blockers.is_empty() {
        "blocked"
    } else if all_stages_passed {
        "verified_complete"
    } else {
        for st in &stage_states {
            if !st.passed {
                next_steps.push(format!("Complete stage '{}': {}", st.stage, st.detail));
            }
        }
        "incomplete"
    };

    let evidence_class = match verification_status {
        "verified_complete" => "REAL — AUTOMATED TESTED (POST_INSTALL_VERIFIED)",
        "blocked" => "PARTIAL / BLOCKED",
        _ => "PARTIAL / INCOMPLETE",
    };

    let mut receipt = InstallItVerificationReceipt {
        schema: "phoenix_key.installit_verification.v1",
        verification_status,
        evidence_class,
        stage_states,
        blockers,
        next_steps,
        internal_disk_auto_erase_prohibited: true,
        receipt_sha256: String::new(),
    };
    let encoded = serde_json::to_vec(&receipt)
        .map_err(|e| format!("cannot serialize installit receipt: {e}"))?;
    receipt.receipt_sha256 = format!("{:x}", Sha256::digest(encoded));
    Ok(receipt)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bootitback_prefers_non_destructive_paths_and_refuses_unproven_drive_failure() {
        let unproven_failure = plan_bootitback_recovery(&BootItBackRequest {
            target_model: "ThinkPad X1 Carbon".to_string(),
            installed_os: "Windows 11".to_string(),
            symptom: "drive_failure_suspected".to_string(),
            has_accessible_user_data: true,
            encrypted_volume_detected: true,
            smart_or_io_failure_evidence: false,
            bobclone_backup_verified: false,
        })
        .expect("unproven drive failure plan");

        assert!(!unproven_failure.drive_failure_proven);
        assert_eq!(
            unproven_failure.recommended_path,
            "read_only_smart_and_storage_diagnostics_before_replacement"
        );
        assert!(unproven_failure.bobclone_raw_disk_writes_prohibited);
        assert!(unproven_failure.encryption_boundary_active);
        assert!(!unproven_failure.destructive_reinstall_recommended);

        let reinstall_blocked_for_backup = plan_bootitback_recovery(&BootItBackRequest {
            target_model: "ThinkPad X1 Carbon".to_string(),
            installed_os: "Windows 11".to_string(),
            symptom: "os_reinstall_requested".to_string(),
            has_accessible_user_data: true,
            encrypted_volume_detected: false,
            smart_or_io_failure_evidence: false,
            bobclone_backup_verified: false,
        })
        .expect("backup gate");
        assert!(reinstall_blocked_for_backup.backup_required_before_reinstall);
        assert_eq!(
            reinstall_blocked_for_backup.recommended_path,
            "bobclone_backup_required_prior_to_reinstall"
        );
        assert!(!reinstall_blocked_for_backup.destructive_reinstall_recommended);
    }

    #[test]
    fn installit_strictly_separates_media_creation_installer_load_and_post_install_verification() {
        // Created & verified USB + loaded installer is NOT a completed install
        let partial = evaluate_installit_verification(&InstallItVerificationInput {
            target_model: "Precision 5570".to_string(),
            target_os: "Ubuntu LTS".to_string(),
            expected_os_version: "24.04".to_string(),
            media_created: true,
            media_readback_verified: true,
            boot_qualified: true,
            installer_loaded: true,
            os_booted_without_usb: false,
            observed_os_version: None,
            hardware_recognized: false,
            storage_available: false,
            network_ready: false,
            required_drivers_verified: false,
            critical_errors: Vec::new(),
            unattended_requested: false,
            contains_embedded_credentials: false,
        })
        .expect("partial install");
        assert_eq!(partial.verification_status, "incomplete");
        assert!(partial.internal_disk_auto_erase_prohibited);

        // Embedded credentials must always hard-block
        let cred_blocked = evaluate_installit_verification(&InstallItVerificationInput {
            target_model: "Precision 5570".to_string(),
            target_os: "Windows 11".to_string(),
            expected_os_version: "24H2".to_string(),
            media_created: true,
            media_readback_verified: true,
            boot_qualified: true,
            installer_loaded: true,
            os_booted_without_usb: true,
            observed_os_version: Some("24H2".to_string()),
            hardware_recognized: true,
            storage_available: true,
            network_ready: true,
            required_drivers_verified: true,
            critical_errors: Vec::new(),
            unattended_requested: true,
            contains_embedded_credentials: true,
        })
        .expect("cred blocked");
        assert_eq!(cred_blocked.verification_status, "blocked");
        assert!(cred_blocked
            .blockers
            .iter()
            .any(|b| b.contains("embedded_credentials_prohibited")));

        // Full post-install evidence reaches verified_complete
        let complete = evaluate_installit_verification(&InstallItVerificationInput {
            target_model: "Precision 5570".to_string(),
            target_os: "Ubuntu LTS".to_string(),
            expected_os_version: "24.04".to_string(),
            media_created: true,
            media_readback_verified: true,
            boot_qualified: true,
            installer_loaded: true,
            os_booted_without_usb: true,
            observed_os_version: Some("Ubuntu 24.04.1 LTS".to_string()),
            hardware_recognized: true,
            storage_available: true,
            network_ready: true,
            required_drivers_verified: true,
            critical_errors: Vec::new(),
            unattended_requested: false,
            contains_embedded_credentials: false,
        })
        .expect("complete install");
        assert_eq!(complete.verification_status, "verified_complete");
        assert_eq!(complete.receipt_sha256.len(), 64);
    }
}
