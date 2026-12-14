use crate::image_inspector::{inspect_image_artifact, ImageInspectionReceipt};
use crate::omnidriver_adapter::{assess_driver_readiness, DriverReadinessReceipt};
use crate::os_catalog::{find_catalog_entry, load_os_image_catalog, match_inspected_image};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::path::Path;

pub const PREFLIGHT_STAGES: [&str; 13] = [
    "TARGET_IDENTIFIED",
    "PROBLEM_ASSESSED",
    "COMPATIBILITY_ESTABLISHED",
    "RECOVERY_PLAN_GENERATED",
    "IMAGE_SELECTED",
    "IMAGE_VERIFIED",
    "DRIVERS_QUALIFIED",
    "MEDIA_TARGET_APPROVED",
    "MEDIA_PREPARED",
    "CONTENT_VERIFIED",
    "BOOT_QUALIFIED",
    "INSTALLATION_GUIDED",
    "POST_INSTALLATION_VERIFIED",
];

#[derive(Debug, Clone, Deserialize, Default)]
pub struct MediaTargetInput {
    pub drive_path: Option<String>,
    pub capacity_bytes: Option<u64>,
    pub is_system: bool,
    pub is_eligible: bool,
    pub stable_id: Option<String>,
    pub disconnected: bool,
    pub authorization_present: bool,
}

#[derive(Debug, Clone, Deserialize, Default)]
pub struct PrecisionPreflightRequest {
    pub target_model: String,
    pub target_arch: String,
    pub apple_silicon: bool,
    pub problem_category: String,
    pub catalog_entry_id: String,
    pub image_path: Option<String>,
    pub expected_sha256: Option<String>,
    pub driver_repo_path: Option<String>,
    #[serde(default)]
    pub hardware_ids: Vec<String>,
    pub require_offline_drivers: bool,
    pub media_target: Option<MediaTargetInput>,
    pub media_prepared: bool,
    pub readback_verified: bool,
    pub qemu_vm_boot_verified: bool,
    pub physical_boot_verified: bool,
    pub installation_guided: bool,
    pub post_install_verified: bool,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct StageTransitionRecord {
    pub stage: &'static str,
    pub status: &'static str,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct PrecisionPreflightReceipt {
    pub schema: &'static str,
    pub highest_completed_stage: Option<String>,
    pub stages: Vec<StageTransitionRecord>,
    pub failure_codes: Vec<String>,
    pub compatible: bool,
    pub recommended_recovery_path: String,
    pub alternative_paths: Vec<String>,
    pub required_media_capacity_gb: u64,
    pub dedicated_media_required: bool,
    pub image_inspection: Option<ImageInspectionReceipt>,
    pub driver_readiness: Option<DriverReadinessReceipt>,
    pub can_advance_to_media_write: bool,
    pub vm_boot_qualified_only: bool,
    pub physical_boot_qualified: bool,
    pub destructive_actions_performed: bool,
    pub warnings: Vec<String>,
    pub plan_sha256: String,
}

fn push_code(codes: &mut Vec<String>, code: &str) {
    if !codes.iter().any(|existing| existing == code) {
        codes.push(code.to_string());
    }
}

fn is_valid_sha256_hex(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn check_target_and_compatibility(
    req: &PrecisionPreflightRequest,
    entry: &crate::os_catalog::OsCatalogEntry,
    failure_codes: &mut Vec<String>,
    warnings: &mut Vec<String>,
) -> (bool, bool, bool) {
    let target_ok = !req.target_model.trim().is_empty() && !req.target_arch.trim().is_empty();
    if !target_ok {
        push_code(failure_codes, "target_ambiguous");
    }

    let problem_ok = !req.problem_category.trim().is_empty();
    if !problem_ok {
        push_code(failure_codes, "recovery_required");
    }

    let arch_norm = req.target_arch.trim().to_ascii_lowercase();
    let arch_supported = entry
        .supported_architectures
        .iter()
        .any(|a| a.eq_ignore_ascii_case(&arch_norm));

    let apple_bootcamp_conflict = req.apple_silicon && entry.family == "windows";

    if apple_bootcamp_conflict {
        push_code(failure_codes, "unsupported_hardware");
        push_code(failure_codes, "unsupported_operating_system");
        warnings.push(
            "Apple Silicon Macs do not support native x86_64 Windows / traditional Boot Camp installation.".to_string(),
        );
    } else if target_ok && !arch_supported {
        push_code(failure_codes, "unsupported_operating_system");
        warnings.push(format!(
            "Target architecture '{}' is not listed in supported architectures {:?} for '{}'.",
            req.target_arch.trim(),
            entry.supported_architectures,
            entry.name
        ));
    }

    if let Some(ref eol) = entry.eol_warning {
        warnings.push(eol.clone());
    }

    let compat_ok = target_ok && problem_ok && arch_supported && !apple_bootcamp_conflict;
    (target_ok, problem_ok, compat_ok)
}

pub fn evaluate_precision_preflight(
    req: &PrecisionPreflightRequest,
) -> Result<PrecisionPreflightReceipt, String> {
    let catalog = load_os_image_catalog()?;
    let entry = find_catalog_entry(&catalog, &req.catalog_entry_id)
        .ok_or_else(|| format!("unknown OS catalog entry '{}'", req.catalog_entry_id.trim()))?;

    let mut failure_codes: Vec<String> = Vec::new();
    let mut warnings: Vec<String> = Vec::new();

    let (target_ok, problem_ok, compat_ok) =
        check_target_and_compatibility(req, entry, &mut failure_codes, &mut warnings);

    let mut image_inspection = None;
    let mut image_selected_ok = false;
    let mut image_verified_ok = false;
    if let Some(ref raw_img) = req.image_path.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        image_selected_ok = true;
        match inspect_image_artifact(Path::new(raw_img)) {
            Ok(inspected) => {
                let cat_match = match_inspected_image(&inspected, &catalog, Some(&entry.id));
                warnings.extend(cat_match.warnings.clone());
                let mut hash_ok = true;
                if let Some(ref exp) = req.expected_sha256.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                    if !is_valid_sha256_hex(exp) || !exp.eq_ignore_ascii_case(&inspected.sha256) {
                        hash_ok = false;
                        push_code(&mut failure_codes, "image_corruption");
                    }
                }
                if !cat_match.container_compatible {
                    push_code(&mut failure_codes, "unsupported_operating_system");
                }
                image_verified_ok = hash_ok && cat_match.container_compatible;
                image_inspection = Some(inspected);
            }
            Err(err) => {
                warnings.push(format!("InspectIt could not open/verify image: {err}"));
                push_code(&mut failure_codes, "image_unavailable");
            }
        }
    }

    let mut driver_readiness = None;
    let mut drivers_ok = !req.require_offline_drivers;
    if let Some(ref repo) = req
        .driver_repo_path
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        match assess_driver_readiness(Path::new(repo), &req.hardware_ids, &entry.family, &req.target_arch) {
            Ok(dr) => {
                let any_matched = !dr.matches.is_empty();
                if req.require_offline_drivers && (!any_matched || !dr.unmatched_hardware_ids.is_empty()) {
                    push_code(&mut failure_codes, "driver_unavailable");
                    drivers_ok = false;
                } else {
                    drivers_ok = true;
                }
                driver_readiness = Some(dr);
            }
            Err(err) => {
                warnings.push(format!("OmniDriver repository check failed: {err}"));
                if req.require_offline_drivers {
                    push_code(&mut failure_codes, "driver_unavailable");
                    drivers_ok = false;
                }
            }
        }
    } else if req.require_offline_drivers {
        push_code(&mut failure_codes, "driver_unavailable");
        drivers_ok = false;
    }

    let required_bytes = entry.minimum_media_gb.saturating_mul(1_000_000_000);
    let mut media_approved_ok = false;
    if let Some(ref media) = req.media_target {
        if media.disconnected {
            push_code(&mut failure_codes, "device_disconnected");
        } else if media.is_system || !media.is_eligible {
            push_code(&mut failure_codes, "protected_disk");
        } else if media.stable_id.as_deref().map(str::trim).unwrap_or("").is_empty()
            || media.drive_path.as_deref().map(str::trim).unwrap_or("").is_empty()
        {
            push_code(&mut failure_codes, "target_ambiguous");
        } else if media.capacity_bytes.unwrap_or(0) < required_bytes {
            push_code(&mut failure_codes, "insufficient_capacity");
        } else if !media.authorization_present {
            push_code(&mut failure_codes, "authorization_missing");
        } else {
            media_approved_ok = true;
        }
    }

    let plan_generated_ok = target_ok && problem_ok && compat_ok;
    let boot_qualified_ok = req.physical_boot_verified || req.qemu_vm_boot_verified;
    let vm_boot_qualified_only = req.qemu_vm_boot_verified && !req.physical_boot_verified;
    if vm_boot_qualified_only {
        warnings.push(
            "Boot qualification currently covers copy-on-write QEMU/OVMF VM execution only; physical target hardware boot remains unverified.".to_string(),
        );
    }

    let conds = [
        target_ok,
        target_ok && problem_ok,
        compat_ok,
        plan_generated_ok,
        plan_generated_ok && image_selected_ok,
        plan_generated_ok && image_verified_ok,
        plan_generated_ok && image_verified_ok && drivers_ok,
        plan_generated_ok && image_verified_ok && drivers_ok && media_approved_ok,
        req.media_prepared && media_approved_ok && image_verified_ok,
        req.readback_verified && req.media_prepared && media_approved_ok,
        boot_qualified_ok && req.readback_verified,
        req.installation_guided && boot_qualified_ok,
        req.post_install_verified && req.installation_guided,
    ];

    let mut halted = false;
    let mut highest_completed_stage = None;
    let mut stages = Vec::with_capacity(PREFLIGHT_STAGES.len());
    for (idx, stage_name) in PREFLIGHT_STAGES.iter().enumerate() {
        let passed = !halted && conds[idx];
        let status = if passed {
            highest_completed_stage = Some((*stage_name).to_string());
            "completed"
        } else if !halted {
            halted = true;
            if failure_codes.is_empty() {
                "awaiting_input_or_evidence"
            } else {
                "blocked"
            }
        } else {
            "pending_prior_stage"
        };
        stages.push(StageTransitionRecord {
            stage: stage_name,
            status,
            detail: if passed {
                "Verified without skipping prior gates".to_string()
            } else {
                format!("Stopped at {stage_name}; prior/current prerequisites incomplete")
            },
        });
    }

    let can_advance_to_media_write =
        compat_ok && image_verified_ok && drivers_ok && media_approved_ok && failure_codes.is_empty();

    let recommended_recovery_path = if !compat_ok {
        "blocked_incompatible_target_or_os".to_string()
    } else if req.problem_category.eq_ignore_ascii_case("data_rescue") {
        format!("non_destructive_live_rescue_first ({})", entry.name)
    } else if entry.requires_dedicated_media {
        format!("dedicated_single_purpose_media ({})", entry.name)
    } else {
        format!("precision_usb_guarded_preparation ({})", entry.name)
    };

    let alternative_paths = if compat_ok {
        vec![
            "Non-destructive diagnostic live boot before internal storage modification".to_string(),
            "Full file backup before repartitioning or OS reinstall".to_string(),
        ]
    } else {
        vec!["Investigate supported OS / architecture options in Trusted OS Image Catalog".to_string()]
    };

    let mut receipt = PrecisionPreflightReceipt {
        schema: "phoenix_key.precision_preflight.v1",
        highest_completed_stage,
        stages,
        failure_codes,
        compatible: compat_ok,
        recommended_recovery_path,
        alternative_paths,
        required_media_capacity_gb: entry.minimum_media_gb,
        dedicated_media_required: entry.requires_dedicated_media,
        image_inspection,
        driver_readiness,
        can_advance_to_media_write,
        vm_boot_qualified_only,
        physical_boot_qualified: req.physical_boot_verified,
        destructive_actions_performed: false,
        warnings,
        plan_sha256: String::new(),
    };

    let encoded = serde_json::to_vec(&receipt)
        .map_err(|e| format!("cannot serialize precision preflight receipt: {e}"))?;
    receipt.plan_sha256 = format!("{:x}", Sha256::digest(encoded));
    Ok(receipt)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_minimal_wim_file(name: &str) -> (std::path::PathBuf, String) {
        let dir = std::env::temp_dir().join(format!(
            "phoenix-preflight-{}-{}",
            std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join(name);
        let mut hdr = vec![0u8; 256];
        hdr[0..8].copy_from_slice(b"MSWIM\0\0\0");
        hdr[8..12].copy_from_slice(&208u32.to_le_bytes());
        hdr[12..16].copy_from_slice(&0x0001_0D00u32.to_le_bytes());
        fs::write(&path, &hdr).unwrap();
        let sha = format!("{:x}", Sha256::digest(&hdr));
        (dir, sha)
    }

    #[test]
    fn blocks_apple_silicon_native_windows_bootcamp_and_protected_disk() {
        let req = PrecisionPreflightRequest {
            target_model: "MacBookPro18,1".to_string(),
            target_arch: "arm64".to_string(),
            apple_silicon: true,
            problem_category: "os_install".to_string(),
            catalog_entry_id: "windows-11".to_string(),
            media_target: Some(MediaTargetInput {
                drive_path: Some("/dev/disk0".to_string()),
                capacity_bytes: Some(64_000_000_000),
                is_system: true,
                is_eligible: false,
                stable_id: Some("sys-disk".to_string()),
                disconnected: false,
                authorization_present: true,
            }),
            ..Default::default()
        };
        let receipt = evaluate_precision_preflight(&req).unwrap();
        assert!(!receipt.compatible);
        assert!(receipt.failure_codes.contains(&"unsupported_hardware".to_string()));
        assert!(receipt.failure_codes.contains(&"protected_disk".to_string()));
        assert!(!receipt.can_advance_to_media_write);
        assert!(!receipt.destructive_actions_performed);
        assert_eq!(receipt.plan_sha256.len(), 64);
    }

    #[test]
    fn advances_with_verified_wim_and_distinguishes_vm_vs_physical_boot() {
        let (dir, sha) = make_minimal_wim_file("install.wim");
        let path_str = dir.join("install.wim").to_string_lossy().to_string();

        let bad_hash = evaluate_precision_preflight(&PrecisionPreflightRequest {
            target_model: "ThinkPad X1".to_string(),
            target_arch: "x86_64".to_string(),
            problem_category: "reinstall".to_string(),
            catalog_entry_id: "windows-11".to_string(),
            image_path: Some(path_str.clone()),
            expected_sha256: Some("0".repeat(64)),
            ..Default::default()
        })
        .unwrap();
        assert!(bad_hash.failure_codes.contains(&"image_corruption".to_string()));
        assert!(!bad_hash.can_advance_to_media_write);

        let ok = evaluate_precision_preflight(&PrecisionPreflightRequest {
            target_model: "ThinkPad X1".to_string(),
            target_arch: "x86_64".to_string(),
            problem_category: "reinstall".to_string(),
            catalog_entry_id: "windows-11".to_string(),
            image_path: Some(path_str),
            expected_sha256: Some(sha),
            media_target: Some(MediaTargetInput {
                drive_path: Some("/dev/disk4".to_string()),
                capacity_bytes: Some(32_000_000_000),
                is_system: false,
                is_eligible: true,
                stable_id: Some("usb-serial-123".to_string()),
                disconnected: false,
                authorization_present: true,
            }),
            media_prepared: true,
            readback_verified: true,
            qemu_vm_boot_verified: true,
            physical_boot_verified: false,
            ..Default::default()
        })
        .unwrap();
        assert!(ok.compatible);
        assert!(ok.can_advance_to_media_write);
        assert_eq!(ok.highest_completed_stage.as_deref(), Some("BOOT_QUALIFIED"));
        assert!(ok.vm_boot_qualified_only);
        assert!(!ok.physical_boot_qualified);

        fs::remove_dir_all(&dir).unwrap();
    }
}
