use crate::image_inspector::ImageInspectionReceipt;
use serde::{Deserialize, Serialize};

pub(crate) const EMBEDDED_CATALOG_JSON: &str = include_str!("../../../../catalog/os_image_catalog.json");

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct OsImageCatalog {
    pub schema_version: String,
    pub last_verified_utc: String,
    pub authority_notes: Vec<String>,
    pub entries: Vec<OsCatalogEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct OsCatalogEntry {
    pub id: String,
    pub name: String,
    pub family: String,
    pub version: String,
    pub supported_architectures: Vec<String>,
    pub publisher: String,
    pub source_url: String,
    pub official_checksum_source_url: String,
    pub checksum_verification_mode: String,
    pub published_sha256: Option<String>,
    pub image_type: String,
    pub expected_container_types: Vec<String>,
    pub expected_size_gb_range: [f64; 2],
    pub licensing_requirements: String,
    pub redistribution_permitted: bool,
    pub release_status: String,
    pub eol_warning: Option<String>,
    pub hardware_compatibility: String,
    pub boot_requirements: String,
    pub minimum_media_gb: u64,
    pub requires_dedicated_media: bool,
    pub fat32_single_file_risk: bool,
    pub known_limitations: Vec<String>,
    pub last_verified_utc: String,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct CatalogMatchAssessment {
    pub matched_entry_ids: Vec<String>,
    pub container_compatible: bool,
    pub warnings: Vec<String>,
    pub publisher_authenticity_proven: bool,
    pub bootability_proven: bool,
}

pub fn load_os_image_catalog() -> Result<OsImageCatalog, String> {
    let catalog: OsImageCatalog = serde_json::from_str(EMBEDDED_CATALOG_JSON)
        .map_err(|error| format!("cannot parse embedded OS image catalog: {error}"))?;
    if catalog.schema_version != "bws.phoenix-os-image-catalog/v1" {
        return Err("unexpected OS image catalog schema version".to_string());
    }
    if catalog.entries.is_empty() {
        return Err("OS image catalog contains no entries".to_string());
    }
    Ok(catalog)
}

pub fn find_catalog_entry<'a>(catalog: &'a OsImageCatalog, id: &str) -> Option<&'a OsCatalogEntry> {
    let target = id.trim();
    catalog.entries.iter().find(|entry| entry.id == target)
}

pub fn match_inspected_image(
    inspection: &ImageInspectionReceipt,
    catalog: &OsImageCatalog,
    selected_entry_id: Option<&str>,
) -> CatalogMatchAssessment {
    let mut matched = Vec::new();
    let mut warnings = Vec::new();
    let windows_markers = inspection.windows_media.has_boot_wim
        || inspection.windows_media.has_install_wim
        || inspection.windows_media.has_install_esd
        || inspection.windows_media.has_split_wim;
    let linux_markers = !inspection.boot_artifacts.linux_kernel_paths.is_empty()
        || !inspection.boot_artifacts.linux_initrd_paths.is_empty();

    for entry in &catalog.entries {
        if !entry
            .expected_container_types
            .iter()
            .any(|kind| kind == &inspection.container_type)
        {
            continue;
        }
        let family_ok = match entry.family.as_str() {
            "windows" => windows_markers || matches!(inspection.container_type.as_str(), "WIM" | "ESD"),
            "linux" | "rescue" => linux_markers && !windows_markers,
            "macos" => inspection.container_type == "DMG" || inspection.boot_artifacts.macos_boot_efi,
            "chromeos" => {
                inspection.container_type == "IMG" && inspection.partition_layout.has_gpt && !windows_markers
            }
            _ => false,
        };
        if family_ok {
            matched.push(entry.id.clone());
        }
    }

    let container_compatible = if let Some(selected_id) = selected_entry_id.map(str::trim).filter(|s| !s.is_empty()) {
        if let Some(entry) = find_catalog_entry(catalog, selected_id) {
            let allowed = entry
                .expected_container_types
                .iter()
                .any(|kind| kind == &inspection.container_type);
            if !allowed {
                warnings.push(format!(
                    "Inspected container '{}' does not match expected containers {:?} for catalog entry '{}'.",
                    inspection.container_type, entry.expected_container_types, entry.id
                ));
            }
            if entry.family == "windows" && inspection.windows_media.fat32_single_file_limit_exceeded {
                warnings.push(
                    "Windows image exceeds 4 GiB FAT32 single-file limit; split-WIM or supported multi-partition staging required.".to_string(),
                );
            }
            if let Some(ref eol) = entry.eol_warning {
                warnings.push(eol.clone());
            }
            allowed
        } else {
            warnings.push(format!("Unknown OS catalog entry: '{selected_id}'."));
            false
        }
    } else {
        !matched.is_empty()
    };

    if inspection.container_type == "UNKNOWN" {
        warnings.push("Container format was not recognized; structural match against official OS catalog is not possible.".to_string());
    }

    CatalogMatchAssessment {
        matched_entry_ids: matched,
        container_compatible,
        warnings,
        publisher_authenticity_proven: false,
        bootability_proven: false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::image_inspector::{
        BootArtifactsSummary, ImageInspectionReceipt, PartitionLayoutSummary, WindowsMediaSummary,
    };

    fn sample_receipt(container: &str, boot_wim: bool, linux_kernel: bool) -> ImageInspectionReceipt {
        ImageInspectionReceipt {
            schema: "phoenix_key.image_inspection.v1",
            canonical_path: "/tmp/sample.iso".to_string(),
            size_bytes: 5_000_000_000,
            sha256: "a".repeat(64),
            container_type: container.to_string(),
            extension_hint: Some("iso".to_string()),
            is_hybrid_iso: false,
            partition_layout: PartitionLayoutSummary {
                scheme: "EL_TORITO".to_string(),
                has_mbr: false,
                mbr_boot_code_present: false,
                mbr_protective_only: false,
                has_gpt: false,
                has_el_torito: true,
                has_udf_anchor: false,
                has_efi_system_partition: false,
                partitions: Vec::new(),
                el_torito_entries: Vec::new(),
            },
            boot_artifacts: BootArtifactsSummary {
                efi_boot_x64: true,
                efi_boot_aa64: false,
                linux_kernel_paths: if linux_kernel {
                    vec!["/boot/vmlinuz".to_string()]
                } else {
                    Vec::new()
                },
                linux_initrd_paths: Vec::new(),
                macos_boot_efi: false,
                observed_boot_paths: Vec::new(),
            },
            windows_media: WindowsMediaSummary {
                has_boot_wim: boot_wim,
                has_install_wim: boot_wim,
                has_install_esd: false,
                has_split_wim: false,
                fat32_single_file_limit_exceeded: false,
                wim_headers: Vec::new(),
            },
            read_only: true,
            static_inspection_only: true,
            bootability_proven: false,
            warnings: Vec::new(),
        }
    }

    #[test]
    fn loads_embedded_catalog_without_fabricated_hashes() {
        let catalog = load_os_image_catalog().unwrap();
        assert!(catalog.entries.len() >= 10);
        for entry in &catalog.entries {
            assert!(entry.source_url.starts_with("https://"));
            assert!(!entry.known_limitations.is_empty());
            assert!(entry.published_sha256.is_none());
        }
        let win10 = find_catalog_entry(&catalog, "windows-10").unwrap();
        assert_eq!(win10.release_status, "eol_warning");
        assert!(win10.eol_warning.is_some());
    }

    #[test]
    fn matches_windows_and_linux_containers_without_claiming_authenticity() {
        let catalog = load_os_image_catalog().unwrap();
        let win_iso = sample_receipt("ISO", true, false);
        let win_match = match_inspected_image(&win_iso, &catalog, Some("windows-11"));
        assert!(win_match.container_compatible);
        assert!(win_match.matched_entry_ids.contains(&"windows-11".to_string()));
        assert!(!win_match.publisher_authenticity_proven);
        assert!(!win_match.bootability_proven);

        let unknown_iso = sample_receipt("UNKNOWN", false, false);
        let bad_match = match_inspected_image(&unknown_iso, &catalog, Some("ubuntu-desktop-lts"));
        assert!(!bad_match.container_compatible);
        assert!(bad_match.matched_entry_ids.is_empty());
    }
}
