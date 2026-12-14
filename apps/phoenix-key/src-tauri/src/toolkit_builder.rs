use crate::os_catalog::{find_catalog_entry, load_os_image_catalog, OsCatalogEntry};
use serde::Serialize;

const MULTIBOOT_OVERHEAD_GB: u64 = 2;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct ToolkitProfileSpec {
    pub id: &'static str,
    pub name: &'static str,
    pub description: &'static str,
    pub default_entry_ids: Vec<&'static str>,
    pub requires_non_destructive_note: bool,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct MultibootCapabilityEntry {
    pub catalog_entry_id: String,
    pub name: String,
    pub family: String,
    pub minimum_media_gb: u64,
    pub multiboot_supported: bool,
    pub dedicated_media_required: bool,
    pub fat32_single_file_risk: bool,
    pub compatibility_note: String,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct ToolkitPlanReceipt {
    pub schema: &'static str,
    pub profile_id: String,
    pub profile_name: String,
    pub selected_entries: Vec<MultibootCapabilityEntry>,
    pub coexistence_allowed: bool,
    pub dedicated_media_split_recommended: bool,
    pub total_required_gb: u64,
    pub provided_capacity_gb: Option<u64>,
    pub capacity_sufficient: Option<bool>,
    pub warnings: Vec<String>,
    pub third_party_multiboot_license_preserved: bool,
    pub read_only: bool,
    pub bootability_proven: bool,
}

fn predefined_specs() -> Vec<ToolkitProfileSpec> {
    vec![
        ToolkitProfileSpec {
            id: "technician-universal",
            name: "Technician Universal Toolkit",
            description: "Multi-OS installer, live rescue, and diagnostic suite on one compatible multiboot drive.",
            default_entry_ids: vec!["windows-11", "ubuntu-desktop-lts", "systemrescue"],
            requires_non_destructive_note: false,
        },
        ToolkitProfileSpec {
            id: "windows-recovery",
            name: "Windows Recovery Toolkit",
            description: "Official Windows installation media paired with SystemRescue recovery utilities.",
            default_entry_ids: vec!["windows-11", "systemrescue"],
            requires_non_destructive_note: false,
        },
        ToolkitProfileSpec {
            id: "mac-recovery",
            name: "Mac Recovery Toolkit",
            description: "Dedicated model-compatible macOS installer / recovery workflow (Apple-only creation semantics).",
            default_entry_ids: vec!["macos-installer"],
            requires_non_destructive_note: false,
        },
        ToolkitProfileSpec {
            id: "linux-rescue",
            name: "Linux Rescue Toolkit",
            description: "Ubuntu LTS live desktop, Debian Live, and SystemRescue diagnostic images.",
            default_entry_ids: vec!["ubuntu-desktop-lts", "debian-live", "systemrescue"],
            requires_non_destructive_note: false,
        },
        ToolkitProfileSpec {
            id: "chromebook-recovery",
            name: "Chromebook Recovery Toolkit",
            description: "Board-specific official Chromebook recovery media (dedicated raw GPT target).",
            default_entry_ids: vec!["chromeos-recovery"],
            requires_non_destructive_note: false,
        },
        ToolkitProfileSpec {
            id: "legacy-mac",
            name: "Legacy Mac Toolkit",
            description: "Separately qualified legacy Intel Mac compatibility and upstream resource planning alongside SystemRescue.",
            default_entry_ids: vec!["macos-installer", "systemrescue"],
            requires_non_destructive_note: true,
        },
        ToolkitProfileSpec {
            id: "portable-workspace",
            name: "Portable Workspace Toolkit",
            description: "External OS testing workspace (Linux live verified; external Windows carries hardware/update limits).",
            default_entry_ids: vec!["windows-11", "ubuntu-desktop-lts"],
            requires_non_destructive_note: true,
        },
        ToolkitProfileSpec {
            id: "data-rescue",
            name: "Data Rescue Toolkit",
            description: "Non-destructive live rescue and pre-reinstall file backup utilities.",
            default_entry_ids: vec!["systemrescue", "ubuntu-desktop-lts"],
            requires_non_destructive_note: true,
        },
        ToolkitProfileSpec {
            id: "custom",
            name: "Custom Toolkit",
            description: "Operator-selected verified catalog entries with explicit coexistence and capacity checks.",
            default_entry_ids: Vec::new(),
            requires_non_destructive_note: false,
        },
    ]
}

pub fn list_toolkit_profiles() -> Vec<ToolkitProfileSpec> {
    predefined_specs()
}

fn capability_for_entry(entry: &OsCatalogEntry) -> MultibootCapabilityEntry {
    let dedicated = entry.requires_dedicated_media;
    let note = if dedicated {
        format!(
            "{} requires dedicated media/layout and cannot reliably share a generic Ventoy/multiboot drive.",
            entry.name
        )
    } else if entry.fat32_single_file_risk {
        "Supported on compatible multiboot layouts (exFAT/UEFI-NTFS or split-WIM needed when install.wim > 4 GiB).".to_string()
    } else {
        "Compatible with reviewed hybrid UEFI/BIOS multiboot staging; verify per-target Secure Boot policy.".to_string()
    };

    MultibootCapabilityEntry {
        catalog_entry_id: entry.id.clone(),
        name: entry.name.clone(),
        family: entry.family.clone(),
        minimum_media_gb: entry.minimum_media_gb,
        multiboot_supported: !dedicated,
        dedicated_media_required: dedicated,
        fat32_single_file_risk: entry.fat32_single_file_risk,
        compatibility_note: note,
    }
}

pub fn plan_toolkit_profile(
    profile_id: &str,
    custom_entry_ids: &[String],
    media_capacity_gb: Option<u64>,
) -> Result<ToolkitPlanReceipt, String> {
    let specs = predefined_specs();
    let spec = specs
        .iter()
        .find(|item| item.id == profile_id.trim())
        .ok_or_else(|| format!("unknown toolkit profile '{}'", profile_id.trim()))?;

    let catalog = load_os_image_catalog()?;
    let requested_ids: Vec<String> = if spec.id == "custom" {
        custom_entry_ids
            .iter()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect()
    } else if !custom_entry_ids.is_empty() {
        custom_entry_ids
            .iter()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect()
    } else {
        spec.default_entry_ids
            .iter()
            .map(|s| (*s).to_string())
            .collect()
    };

    if requested_ids.is_empty() {
        return Err("toolkit profile requires at least one verified OS catalog entry".to_string());
    }

    let mut unique_ids = Vec::new();
    for id in requested_ids {
        if !unique_ids.contains(&id) {
            unique_ids.push(id);
        }
    }

    let mut selected_entries = Vec::with_capacity(unique_ids.len());
    let mut warnings = Vec::new();
    let mut base_sum_gb = 0u64;
    let mut any_dedicated = false;

    for entry_id in &unique_ids {
        let entry = find_catalog_entry(&catalog, entry_id)
            .ok_or_else(|| format!("unknown OS catalog entry '{entry_id}'"))?;
        if entry.requires_dedicated_media {
            any_dedicated = true;
        }
        if let Some(ref eol) = entry.eol_warning {
            warnings.push(eol.clone());
        }
        if entry.fat32_single_file_risk {
            warnings.push(format!(
                "{}: install.wim/esd may exceed 4 GiB FAT32 single-file limit.",
                entry.name
            ));
        }
        base_sum_gb = base_sum_gb.saturating_add(entry.minimum_media_gb);
        selected_entries.push(capability_for_entry(entry));
    }

    let multi_entry = selected_entries.len() > 1;
    let coexistence_allowed = !multi_entry || !any_dedicated;
    let dedicated_media_split_recommended = multi_entry && any_dedicated;

    if dedicated_media_split_recommended {
        warnings.push(
            "One or more selected items (e.g., macOS Installer or ChromeOS Recovery/Flex) require dedicated media; split onto separate USB drives rather than forcing multiboot coexistence."
                .to_string(),
        );
    }
    if spec.id == "portable-workspace" {
        warnings.push(
            "Microsoft discontinued Windows To Go; an external Windows installation is NOT universally portable across host hardware and requires physical boot qualification."
                .to_string(),
        );
    }
    if spec.id == "legacy-mac" {
        warnings.push(
            "Legacy Mac compatibility reviews upstream OpenCore Legacy Patcher requirements without automatically modifying EFI partitions or bypassing Apple security controls."
                .to_string(),
        );
    }
    if spec.id == "data-rescue" {
        warnings.push(
            "Back up accessible user files first (e.g., via BobClone); never modify internal partitions prematurely."
                .to_string(),
        );
    }

    let total_required_gb = if multi_entry && coexistence_allowed {
        base_sum_gb.saturating_add(MULTIBOOT_OVERHEAD_GB)
    } else {
        base_sum_gb
    };

    let capacity_sufficient = media_capacity_gb.map(|cap| cap >= total_required_gb);
    if capacity_sufficient == Some(false) {
        warnings.push(format!(
            "Target media capacity ({} GB) is below required capacity ({} GB).",
            media_capacity_gb.unwrap_or(0),
            total_required_gb
        ));
    }

    Ok(ToolkitPlanReceipt {
        schema: "phoenix_key.toolkit_plan.v1",
        profile_id: spec.id.to_string(),
        profile_name: spec.name.to_string(),
        selected_entries,
        coexistence_allowed,
        dedicated_media_split_recommended,
        total_required_gb,
        provided_capacity_gb: media_capacity_gb,
        capacity_sufficient,
        warnings,
        third_party_multiboot_license_preserved: true,
        read_only: true,
        bootability_proven: false,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exposes_all_nine_profiles_and_computes_exact_capacity() {
        let profiles = list_toolkit_profiles();
        assert_eq!(profiles.len(), 9);

        let tech = plan_toolkit_profile("technician-universal", &[], Some(32)).unwrap();
        assert!(tech.coexistence_allowed);
        assert!(!tech.dedicated_media_split_recommended);
        // windows-11 (8) + ubuntu (8) + systemrescue (2) + multiboot overhead (2) = 20 GB
        assert_eq!(tech.total_required_gb, 20);
        assert_eq!(tech.capacity_sufficient, Some(true));
        assert!(tech.read_only);
        assert!(!tech.bootability_proven);

        let too_small = plan_toolkit_profile("technician-universal", &[], Some(16)).unwrap();
        assert_eq!(too_small.capacity_sufficient, Some(false));
    }

    #[test]
    fn blocks_multiboot_coexistence_when_dedicated_media_image_included() {
        let legacy = plan_toolkit_profile("legacy-mac", &[], Some(64)).unwrap();
        assert!(!legacy.coexistence_allowed);
        assert!(legacy.dedicated_media_split_recommended);

        let custom_conflict = plan_toolkit_profile(
            "custom",
            &["windows-11".to_string(), "chromeos-recovery".to_string()],
            Some(64),
        )
        .unwrap();
        assert!(!custom_conflict.coexistence_allowed);
        assert!(custom_conflict.dedicated_media_split_recommended);

        assert!(plan_toolkit_profile("custom", &[], None).is_err());
    }
}
