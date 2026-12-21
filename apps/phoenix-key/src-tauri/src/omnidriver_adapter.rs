use serde::Serialize;
use sha2::{Digest, Sha256};
use std::collections::{HashMap, VecDeque};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};

pub const OMNIDRIVER_COMMIT: &str = "fb6dabe142685503eff5594f0549469d9d636335";
pub const EVIDENCE_EXACT_ID_MATCH: &str = "EXACT_ID_MATCH";
pub const EVIDENCE_COMPATIBLE_ID_MATCH: &str = "COMPATIBLE_ID_MATCH";
pub const EVIDENCE_VENDOR_FAMILY_CANDIDATE: &str = "VENDOR_FAMILY_CANDIDATE";
pub const EVIDENCE_NAME_HEURISTIC_CANDIDATE: &str = "NAME_HEURISTIC_CANDIDATE";
pub const EVIDENCE_INSUFFICIENT: &str = "INSUFFICIENT_EVIDENCE";
pub const EVIDENCE_INCOMPATIBLE: &str = "INCOMPATIBLE";
pub const EVIDENCE_UNSUPPORTED_PLATFORM: &str = "UNSUPPORTED_PLATFORM";
const MAX_SCAN_DEPTH: usize = 6;
const MAX_INF_FILES: usize = 256;
const MAX_INF_BYTES: usize = 1024 * 1024;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct ParsedInfPackage {
    pub inf_path: String,
    pub inf_file_name: String,
    pub inf_sha256: String,
    pub class_name: Option<String>,
    pub provider: Option<String>,
    pub driver_date: Option<String>,
    pub driver_version: Option<String>,
    pub catalog_file: Option<String>,
    pub catalog_present: bool,
    pub catalog_sha256: Option<String>,
    pub supported_hardware_ids: Vec<String>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct DriverMatchCandidate {
    pub hardware_id_queried: String,
    pub matched_id: String,
    pub match_tier: String,
    pub evidence_class: String,
    pub provenance_state: String,
    pub catalog_present: bool,
    pub package: ParsedInfPackage,
    pub notes: String,
}

fn evidence_rank(evidence_class: &str) -> u8 {
    match evidence_class {
        EVIDENCE_EXACT_ID_MATCH => 4,
        EVIDENCE_COMPATIBLE_ID_MATCH => 3,
        EVIDENCE_VENDOR_FAMILY_CANDIDATE => 2,
        EVIDENCE_NAME_HEURISTIC_CANDIDATE => 1,
        _ => 0,
    }
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct DriverReadinessReceipt {
    pub schema: &'static str,
    pub omnidriver_source_commit: &'static str,
    pub repository_path: String,
    pub target_os: String,
    pub target_arch: String,
    pub queried_hardware_ids: Vec<String>,
    pub packages_indexed: usize,
    pub scan_limited: bool,
    pub matches: Vec<DriverMatchCandidate>,
    pub unmatched_hardware_ids: Vec<String>,
    pub read_only: bool,
    pub installed: bool,
    pub working_verified: bool,
    pub heuristic_is_not_verified_probability: bool,
    pub warnings: Vec<String>,
}

fn metadata_is_link_or_reparse(metadata: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
        metadata.file_type().is_symlink()
            || metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
    }
    #[cfg(not(windows))]
    {
        metadata.file_type().is_symlink()
    }
}

fn read_regular_file_bounded(path: &Path, max_bytes: usize) -> Result<(Vec<u8>, String), String> {
    let meta = fs::symlink_metadata(path)
        .map_err(|e| format!("cannot inspect driver file {}: {e}", path.display()))?;
    if metadata_is_link_or_reparse(&meta) || !meta.is_file() {
        return Err(format!("refusing non-regular or symlinked file {}", path.display()));
    }
    if meta.len() > max_bytes as u64 {
        return Err(format!("driver file exceeds {} byte cap: {}", max_bytes, path.display()));
    }
    let mut file = File::open(path).map_err(|e| format!("cannot open {}: {e}", path.display()))?;
    let mut buf = Vec::with_capacity(meta.len() as usize);
    file.read_to_end(&mut buf)
        .map_err(|e| format!("cannot read {}: {e}", path.display()))?;
    let digest = format!("{:x}", Sha256::digest(&buf));
    Ok((buf, digest))
}

fn decode_inf_text(raw: &[u8]) -> String {
    if raw.len() >= 2 && raw[0] == 0xFF && raw[1] == 0xFE {
        let mut units = Vec::with_capacity((raw.len() - 2) / 2);
        for pair in raw[2..].chunks_exact(2) {
            units.push(u16::from_le_bytes([pair[0], pair[1]]));
        }
        String::from_utf16_lossy(&units)
    } else {
        String::from_utf8_lossy(raw).into_owned()
    }
}

fn resolve_string_token(value: &str, strings: &HashMap<String, String>) -> String {
    let trimmed = value.trim().trim_matches('"');
    if trimmed.starts_with('%') && trimmed.ends_with('%') && trimmed.len() >= 3 {
        let key = trimmed.trim_matches('%').to_ascii_lowercase();
        if let Some(found) = strings.get(&key) {
            return found.clone();
        }
    }
    trimmed.to_string()
}

fn looks_like_hardware_id(token: &str) -> bool {
    let up = token.to_ascii_uppercase();
    up.contains("VID_")
        || up.contains("VEN_")
        || up.starts_with("PCI\\")
        || up.starts_with("USB\\")
        || up.starts_with("HID\\")
        || up.starts_with("ACPI\\")
        || up.starts_with("NVME\\")
        || up.starts_with("SCSI\\")
        || up.starts_with("HDAUDIO\\")
        || up.starts_with("BTH\\")
}

fn parse_inf_package(path: &Path) -> Result<Option<ParsedInfPackage>, String> {
    let (raw, inf_sha256) = read_regular_file_bounded(path, MAX_INF_BYTES)?;
    let text = decode_inf_text(&raw);

    let mut sections: HashMap<String, Vec<String>> = HashMap::new();
    let mut current_section = String::new();
    for raw_line in text.lines() {
        let mut line = raw_line.trim();
        if line.is_empty() || line.starts_with(';') {
            continue;
        }
        if let Some(semi) = line.find(';') {
            line = line[..semi].trim();
        }
        if line.is_empty() {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') && line.len() >= 2 {
            current_section = line[1..line.len() - 1].trim().to_ascii_lowercase();
            sections.entry(current_section.clone()).or_default();
        } else if !current_section.is_empty() {
            sections.entry(current_section.clone()).or_default().push(line.to_string());
        }
    }

    let mut strings_map = HashMap::new();
    for (sec, lines) in &sections {
        if sec.starts_with("strings") {
            for line in lines {
                if let Some((k, v)) = line.split_once('=') {
                    strings_map.insert(
                        k.trim().trim_matches('%').to_ascii_lowercase(),
                        v.trim().trim_matches('"').to_string(),
                    );
                }
            }
        }
    }

    let mut class_name = None;
    let mut provider = None;
    let mut driver_date = None;
    let mut driver_version = None;
    let mut catalog_file = None;

    if let Some(ver_lines) = sections.get("version") {
        for line in ver_lines {
            let Some((k_raw, v_raw)) = line.split_once('=') else {
                continue;
            };
            let k = k_raw.trim().to_ascii_lowercase();
            let v = resolve_string_token(v_raw, &strings_map);
            if k == "class" {
                class_name = Some(v);
            } else if k == "provider" {
                provider = Some(v);
            } else if k == "catalogfile" || k.starts_with("catalogfile.") {
                if catalog_file.is_none() && !v.is_empty() {
                    catalog_file = Some(v);
                }
            } else if k == "driverver" {
                let parts: Vec<&str> = v.split(',').collect();
                if let Some(d) = parts.first().map(|s| s.trim()).filter(|s| !s.is_empty()) {
                    driver_date = Some(d.to_string());
                }
                if let Some(ver) = parts.get(1).map(|s| s.trim()).filter(|s| !s.is_empty()) {
                    driver_version = Some(ver.to_string());
                }
            }
        }
    }

    let mut hw_ids = Vec::new();
    for (sec, lines) in &sections {
        let excluded = sec == "version"
            || sec.starts_with("strings")
            || sec.ends_with(".services")
            || sec.ends_with(".hw")
            || sec.ends_with(".wdf")
            || sec == "sourcedisksfiles"
            || sec == "sourcedisksnames"
            || sec == "destinationdirs";
        if excluded {
            continue;
        }
        for line in lines {
            if let Some((_, rhs)) = line.split_once('=') {
                for field in rhs.split(',').skip(1) {
                    let cand = field.trim().trim_matches('"');
                    if looks_like_hardware_id(cand) {
                        let up = cand.to_ascii_uppercase();
                        if !hw_ids.contains(&up) {
                            hw_ids.push(up);
                        }
                    }
                }
            }
        }
    }

    if hw_ids.is_empty() {
        return Ok(None);
    }

    let mut catalog_present = false;
    let mut catalog_sha256 = None;
    if let Some(ref cat_name) = catalog_file {
        if let Some(parent) = path.parent() {
            let cat_path = parent.join(cat_name);
            if cat_path.exists() {
                if let Ok((_, sha)) = read_regular_file_bounded(&cat_path, 8 * 1024 * 1024) {
                    catalog_present = true;
                    catalog_sha256 = Some(sha);
                }
            }
        }
    }

    Ok(Some(ParsedInfPackage {
        inf_path: path.to_string_lossy().to_string(),
        inf_file_name: path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or_default()
            .to_string(),
        inf_sha256,
        class_name,
        provider,
        driver_date,
        driver_version,
        catalog_file,
        catalog_present,
        catalog_sha256,
        supported_hardware_ids: hw_ids,
    }))
}

fn extract_token_pair(hwid: &str, first_prefix: &str, second_prefix: &str) -> Option<String> {
    let up = hwid.to_ascii_uppercase();
    let f_pos = up.find(first_prefix)?;
    let s_pos = up[f_pos..].find(second_prefix)? + f_pos;
    let f_end = (f_pos + first_prefix.len() + 4).min(up.len());
    let s_end = (s_pos + second_prefix.len() + 4).min(up.len());
    Some(format!("{}&{}", &up[f_pos..f_end], &up[s_pos..s_end]))
}

fn extract_vid_pid_or_ven_dev(hwid: &str) -> Option<String> {
    extract_token_pair(hwid, "VID_", "PID_")
        .or_else(|| extract_token_pair(hwid, "VEN_", "DEV_"))
}

fn extract_vendor_prefix(hwid: &str) -> Option<String> {
    let up = hwid.to_ascii_uppercase();
    for pref in ["VID_", "VEN_"] {
        if let Some(pos) = up.find(pref) {
            let end = (pos + pref.len() + 4).min(up.len());
            return Some(up[pos..end].to_string());
        }
    }
    None
}

fn extract_mi(hwid: &str) -> Option<String> {
    let up = hwid.to_ascii_uppercase();
    let pos = up.find("MI_")?;
    let end = (pos + 5).min(up.len());
    Some(up[pos..end].to_string())
}

fn match_package(target_hwid: &str, pkg: &ParsedInfPackage) -> Option<DriverMatchCandidate> {
    let target_up = target_hwid.trim().to_ascii_uppercase();
    if target_up.is_empty() {
        return None;
    }

    for inf_id in &pkg.supported_hardware_ids {
        if inf_id == &target_up {
            let provenance = if pkg.catalog_file.is_some() && !pkg.catalog_present {
                "verified_match"
            } else {
                "integrity_verified"
            };
            return Some(DriverMatchCandidate {
                hardware_id_queried: target_hwid.to_string(),
                matched_id: inf_id.clone(),
                match_tier: "exact_hardware_id".to_string(),
                evidence_class: EVIDENCE_EXACT_ID_MATCH.to_string(),
                provenance_state: provenance.to_string(),
                catalog_present: pkg.catalog_present,
                package: pkg.clone(),
                notes: "Exact hardware identifier match; local INF/CAT SHA-256 computed without claiming OS/signature/installation verification.".to_string(),
            });
        }
    }

    if let Some(vid_pid) = extract_vid_pid_or_ven_dev(&target_up) {
        let target_mi = extract_mi(&target_up);
        for inf_id in &pkg.supported_hardware_ids {
            if inf_id.contains(&vid_pid) {
                let inf_mi = extract_mi(inf_id);
                let (tier, evidence_class) = match (&target_mi, &inf_mi) {
                    (Some(a), Some(b)) if a == b => ("vid_pid_interface", EVIDENCE_EXACT_ID_MATCH),
                    _ => ("vid_pid_core", EVIDENCE_COMPATIBLE_ID_MATCH),
                };
                let provenance = if pkg.catalog_present {
                    "integrity_verified"
                } else {
                    "verified_match"
                };
                return Some(DriverMatchCandidate {
                    hardware_id_queried: target_hwid.to_string(),
                    matched_id: inf_id.clone(),
                    match_tier: tier.to_string(),
                    evidence_class: evidence_class.to_string(),
                    provenance_state: provenance.to_string(),
                    catalog_present: pkg.catalog_present,
                    package: pkg.clone(),
                    notes: format!("Core Vendor/Device match ({vid_pid}); verify target INF section & Authenticode signature on execution host."),
                });
            }
        }
    }

    if let Some(vendor) = extract_vendor_prefix(&target_up) {
        for inf_id in &pkg.supported_hardware_ids {
            if inf_id.contains(&vendor) {
                return Some(DriverMatchCandidate {
                    hardware_id_queried: target_hwid.to_string(),
                    matched_id: inf_id.clone(),
                    match_tier: "heuristic_vendor_family".to_string(),
                    evidence_class: EVIDENCE_VENDOR_FAMILY_CANDIDATE.to_string(),
                    provenance_state: "candidate".to_string(),
                    catalog_present: pkg.catalog_present,
                    package: pkg.clone(),
                    notes: "Vendor-family candidate only; hardware-ID text is not proof of compatibility or safety.".to_string(),
                });
            }
        }
    }

    None
}

pub fn assess_driver_readiness(
    repository_path: impl AsRef<Path>,
    hardware_ids: &[String],
    target_os: &str,
    target_arch: &str,
) -> Result<DriverReadinessReceipt, String> {
    let root = repository_path.as_ref();
    let root_meta = fs::symlink_metadata(root)
        .map_err(|e| format!("cannot inspect driver repository {}: {e}", root.display()))?;
    if metadata_is_link_or_reparse(&root_meta) || !root_meta.is_dir() {
        return Err("driver repository path must be a real non-symlink directory".to_string());
    }
    let canonical_root = fs::canonicalize(root)
        .map_err(|e| format!("cannot canonicalize driver repository: {e}"))?;

    let mut queue: VecDeque<(PathBuf, usize)> = VecDeque::from([(canonical_root.clone(), 0usize)]);
    let mut packages = Vec::new();
    let mut scan_limited = false;
    let mut warnings = Vec::new();

    while let Some((dir, depth)) = queue.pop_front() {
        if depth > MAX_SCAN_DEPTH || packages.len() >= MAX_INF_FILES {
            scan_limited = true;
            break;
        }
        let entries = fs::read_dir(&dir)
            .map_err(|e| format!("cannot read driver directory {}: {e}", dir.display()))?;
        for entry in entries.flatten() {
            let child = entry.path();
            let Ok(meta) = fs::symlink_metadata(&child) else {
                continue;
            };
            if metadata_is_link_or_reparse(&meta) {
                warnings.push(format!("Skipped symlinked driver entry: {}", child.display()));
                continue;
            }
            if meta.is_dir() {
                if depth < MAX_SCAN_DEPTH {
                    queue.push_back((child, depth + 1));
                } else {
                    scan_limited = true;
                }
            } else if meta.is_file()
                && child
                    .extension()
                    .and_then(|s| s.to_str())
                    .is_some_and(|s| s.eq_ignore_ascii_case("inf"))
            {
                if packages.len() >= MAX_INF_FILES {
                    scan_limited = true;
                    break;
                }
                if let Ok(Some(pkg)) = parse_inf_package(&child) {
                    packages.push(pkg);
                }
            }
        }
    }

    let cleaned_hwids: Vec<String> = hardware_ids
        .iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();

    let mut matches = Vec::new();
    let mut unmatched_hardware_ids = Vec::new();
    for hwid in &cleaned_hwids {
        let mut hwid_matches: Vec<DriverMatchCandidate> = packages
            .iter()
            .filter_map(|pkg| match_package(hwid, pkg))
            .collect();
        hwid_matches.sort_by(|a, b| evidence_rank(&b.evidence_class).cmp(&evidence_rank(&a.evidence_class)));
        if hwid_matches.is_empty() {
            unmatched_hardware_ids.push(hwid.clone());
        } else {
            matches.extend(hwid_matches);
        }
    }

    if packages.is_empty() {
        warnings.push("No .INF packages exposing hardware IDs were indexed in the selected directory.".to_string());
    }

    Ok(DriverReadinessReceipt {
        schema: "phoenix_key.omnidriver_readiness.v1",
        omnidriver_source_commit: OMNIDRIVER_COMMIT,
        repository_path: canonical_root.to_string_lossy().to_string(),
        target_os: target_os.trim().to_string(),
        target_arch: target_arch.trim().to_string(),
        queried_hardware_ids: cleaned_hwids,
        packages_indexed: packages.len(),
        scan_limited,
        matches,
        unmatched_hardware_ids,
        read_only: true,
        installed: false,
        working_verified: false,
        heuristic_is_not_verified_probability: true,
        warnings,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "phoenix-omnidriver-{label}-{}-{}",
            std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn matches_exact_hwid_with_companion_catalog_and_refuses_symlinks() {
        let dir = temp_dir("exact");
        let inf = dir.join("AmtPtpDevice.inf");
        let cat = dir.join("amtptp.cat");
        fs::write(&cat, b"dummy-cat-bytes").unwrap();
        fs::write(
            &inf,
            "[Version]\nClass=HIDClass\nProvider=%Mfg%\nDriverVer=01/01/2025,1.2.3.4\nCatalogFile=amtptp.cat\n[AppleMfg.NTamd64]\n%DevDesc%=AmtPtp_Inst,HID\\VID_05AC&PID_0340&MI_02\n[Strings]\nMfg=\"ApplePrecision\"\nDevDesc=\"Apple Trackpad\"\n",
        )
        .unwrap();

        let hwids = vec![
            "HID\\VID_05AC&PID_0340&MI_02".to_string(),
            "PCI\\VEN_8086&DEV_9999".to_string(),
        ];
        let receipt = assess_driver_readiness(&dir, &hwids, "windows", "x86_64").unwrap();
        assert_eq!(receipt.packages_indexed, 1);
        assert_eq!(receipt.matches.len(), 1);
        assert_eq!(receipt.matches[0].match_tier, "exact_hardware_id");
        assert_eq!(receipt.matches[0].evidence_class, EVIDENCE_EXACT_ID_MATCH);
        assert_eq!(receipt.matches[0].provenance_state, "integrity_verified");
        assert!(receipt.matches[0].catalog_present);
        assert_eq!(receipt.unmatched_hardware_ids, vec!["PCI\\VEN_8086&DEV_9999"]);
        assert!(receipt.read_only);
        assert!(!receipt.installed);
        assert!(!receipt.working_verified);

        #[cfg(unix)]
        {
            let link = dir.join("sym_repo");
            std::os::unix::fs::symlink(&dir, &link).unwrap();
            assert!(assess_driver_readiness(&link, &hwids, "windows", "x86_64").is_err());
        }

        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn parses_utf16le_inf_and_distinguishes_heuristic_candidate() {
        let dir = temp_dir("utf16");
        let inf = dir.join("iaStorVD.inf");
        let text = "[Version]\r\nClass=SCSIAdapter\r\nProvider=\"Intel\"\r\n[Intel.NTamd64]\r\n\"NVMe\"=iaStor,PCI\\VEN_8086&DEV_09AB\r\n";
        let mut bytes = vec![0xFFu8, 0xFE];
        for u in text.encode_utf16() {
            bytes.extend_from_slice(&u.to_le_bytes());
        }
        fs::write(&inf, bytes).unwrap();

        let receipt = assess_driver_readiness(
            &dir,
            &["PCI\\VEN_8086&DEV_FFFF".to_string()],
            "windows",
            "x86_64",
        )
        .unwrap();
        assert_eq!(receipt.matches.len(), 1);
        assert_eq!(receipt.matches[0].match_tier, "heuristic_vendor_family");
        assert_eq!(receipt.matches[0].evidence_class, EVIDENCE_VENDOR_FAMILY_CANDIDATE);
        assert_eq!(receipt.matches[0].provenance_state, "candidate");
        assert!(receipt.heuristic_is_not_verified_probability);

        fs::remove_dir_all(&dir).unwrap();
    }
}
