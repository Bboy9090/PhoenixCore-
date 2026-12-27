//! Read-only inspection of phone firmware bundles: Samsung Odin packages
//! (`BL_/AP_/CP_/CSC_/HOME_CSC_*.tar.md5`, `.pit`) and Google-style Fastboot
//! factory images (`bootloader-*.img`, `radio-*.img`, `image-*.zip`,
//! `android-info.txt`).
//!
//! Migrated from Bobby's Workshop (`samsung_bundle.rs`, `fastboot_factory.rs`)
//! and hardened: TAR header checksums are verified, GNU base-256 sizes and long
//! names are read, the ustar prefix is only used on POSIX ustar headers, MD5
//! status is explicit (never "verified" unless a digest matched), and the
//! Fastboot reader looks inside the nested image zip (zip64 aware) for
//! `android-info.txt` and the partition list.
//!
//! Nothing here talks to a device or writes anything. The ordered steps are a
//! preview of what the vendor tool would do, for the person to check.

use flate2::read::DeflateDecoder;
use md5::Md5;
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

const MAX_TAR_ENTRIES: usize = 20_000;
const MAX_ZIP_ENTRIES: usize = 20_000;
const MAX_ANDROID_INFO_BYTES: u64 = 64 * 1024;

// ---------------------------------------------------------------- Samsung

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum OdinSlot {
    Bl,
    Ap,
    Cp,
    Csc,
    HomeCsc,
    Pit,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Md5Status {
    /// The streamed MD5 of the TAR payload matched the footer.
    Verified,
    /// The streamed MD5 did not match the footer.
    Mismatch,
    /// A footer exists but the digest was not computed (verify_md5 = false).
    NotChecked,
    /// No `.tar.md5` footer; integrity cannot be checked from the file alone.
    NoFooter,
    /// Standalone PIT files carry no checksum.
    NotApplicable,
}

#[derive(Debug, Clone, Serialize)]
pub struct TarEntryInfo {
    pub name: String,
    pub size_bytes: u64,
    pub data_offset_bytes: u64,
    pub is_sparse_ext4: bool,
    pub is_lz4: bool,
    pub is_pit: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct SamsungSlotPackage {
    pub slot: OdinSlot,
    pub file_path: String,
    pub file_name: String,
    pub total_size_bytes: u64,
    pub md5_status: Md5Status,
    pub expected_md5: Option<String>,
    pub computed_md5: Option<String>,
    pub tar_payload_bytes: u64,
    pub entries: Vec<TarEntryInfo>,
    pub contains_pit: bool,
    pub wipes_userdata: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct SamsungBundleReport {
    pub schema: &'static str,
    pub valid: bool,
    pub inspection_only: bool,
    pub model_hint: Option<String>,
    pub build_hint: Option<String>,
    pub wipes_userdata: bool,
    pub has_pit: bool,
    pub slots: BTreeMap<OdinSlot, SamsungSlotPackage>,
    pub ignored_files: Vec<String>,
    pub errors: Vec<String>,
    pub warnings: Vec<String>,
}

pub fn classify_samsung_slot(file_name: &str) -> Option<OdinSlot> {
    let upper = file_name.to_ascii_uppercase();
    if upper.ends_with(".PIT") {
        return Some(OdinSlot::Pit);
    }
    if !(upper.ends_with(".TAR.MD5") || upper.ends_with(".TAR")) {
        return None;
    }
    if upper.starts_with("HOME_CSC_") {
        Some(OdinSlot::HomeCsc)
    } else if upper.starts_with("CSC_") {
        Some(OdinSlot::Csc)
    } else if upper.starts_with("BL_") {
        Some(OdinSlot::Bl)
    } else if upper.starts_with("AP_") {
        Some(OdinSlot::Ap)
    } else if upper.starts_with("CP_") {
        Some(OdinSlot::Cp)
    } else {
        None
    }
}

/// `AP_S918U1UEU2BWK4_...tar.md5` -> (model prefix "S918U1", build "S918U1UEU2BWK4").
/// CSC names (`CSC_OYM_...`) carry a short region code in that position and give no hint.
fn naming_hints(file_name: &str) -> (Option<String>, Option<String>) {
    let lower = file_name.to_ascii_lowercase();
    let stem_len = if lower.ends_with(".tar.md5") {
        file_name.len() - 8
    } else if lower.ends_with(".tar") {
        file_name.len() - 4
    } else {
        file_name.len()
    };
    let parts: Vec<&str> = file_name[..stem_len].split('_').collect();
    match parts.get(1) {
        Some(build) if build.len() >= 8 && build.chars().all(|c| c.is_ascii_alphanumeric()) => {
            (Some(build.chars().take(6).collect()), Some(build.to_string()))
        }
        _ => (None, None),
    }
}

/// Finds the trailing `<32 hex> <name>\n` footer of a `.tar.md5` file.
/// Returns (length of the TAR payload, expected md5).
fn locate_md5_footer(file: &mut File, total_len: u64) -> Result<(u64, Option<String>), String> {
    if total_len < 1024 {
        return Err("archive is smaller than one 1024-byte TAR end marker".to_string());
    }
    let window = total_len.min(512);
    file.seek(SeekFrom::End(-(window as i64))).map_err(|e| format!("seek failed: {e}"))?;
    let mut tail = vec![0u8; window as usize];
    file.read_exact(&mut tail).map_err(|e| format!("read failed: {e}"))?;
    let end = tail.iter().rposition(|&b| b != b'\n' && b != b'\r' && b != 0).map(|i| i + 1).unwrap_or(0);
    if end < 34 {
        return Ok((total_len, None));
    }
    let start = tail[..end].iter().rposition(|&b| b == 0 || b == b'\n').map(|i| i + 1).unwrap_or(0);
    if let Ok(line) = std::str::from_utf8(&tail[start..end]) {
        let mut tokens = line.split_whitespace();
        if let (Some(hash), Some(_name)) = (tokens.next(), tokens.next()) {
            if hash.len() == 32 && hash.chars().all(|c| c.is_ascii_hexdigit()) {
                let footer = (tail.len() - start) as u64;
                return Ok((total_len - footer, Some(hash.to_ascii_lowercase())));
            }
        }
    }
    Ok((total_len, None))
}

fn stream_md5(file: &mut File, len: u64) -> Result<String, String> {
    file.seek(SeekFrom::Start(0)).map_err(|e| format!("seek failed: {e}"))?;
    let mut reader = BufReader::with_capacity(1 << 20, file.take(len));
    let mut hasher = Md5::new();
    let mut buf = vec![0u8; 1 << 16];
    loop {
        let n = reader.read(&mut buf).map_err(|e| format!("read failed during MD5: {e}"))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

fn tar_field_str(raw: &[u8]) -> String {
    let end = raw.iter().position(|&b| b == 0).unwrap_or(raw.len());
    String::from_utf8_lossy(&raw[..end]).to_string()
}

/// Octal numeric field, or GNU base-256 when the high bit of the first byte is set.
fn tar_number(raw: &[u8]) -> Option<u64> {
    if raw.first().map(|b| b & 0x80 != 0).unwrap_or(false) {
        if raw[0] & 0x40 != 0 {
            return None; // negative
        }
        let mut value: u64 = (raw[0] & 0x3f) as u64;
        for &b in &raw[1..] {
            value = value.checked_mul(256)?.checked_add(b as u64)?;
        }
        return Some(value);
    }
    let text = String::from_utf8_lossy(raw);
    let trimmed = text.trim_matches(|c: char| c == '\0' || c.is_ascii_whitespace());
    if trimmed.is_empty() {
        return Some(0);
    }
    u64::from_str_radix(trimmed, 8).ok()
}

fn tar_checksum_ok(header: &[u8; 512]) -> bool {
    let Some(stored) = tar_number(&header[148..156]) else { return false };
    let mut unsigned: u64 = 0;
    let mut signed: i64 = 0;
    for (i, &b) in header.iter().enumerate() {
        let v = if (148..156).contains(&i) { b' ' } else { b };
        unsigned += v as u64;
        signed += (v as i8) as i64;
    }
    stored == unsigned || stored as i64 == signed
}

fn parse_tar_entries(file: &mut File, payload: u64) -> Result<Vec<TarEntryInfo>, String> {
    let mut entries = Vec::new();
    let mut offset: u64 = 0;
    let mut header = [0u8; 512];
    let mut pending_long_name: Option<String> = None;
    let mut pending_pax_path: Option<String> = None;

    while offset + 512 <= payload {
        file.seek(SeekFrom::Start(offset)).map_err(|e| format!("TAR seek failed at {offset}: {e}"))?;
        file.read_exact(&mut header).map_err(|e| format!("TAR header read failed at {offset}: {e}"))?;
        if header.iter().all(|&b| b == 0) {
            break;
        }
        if !tar_checksum_ok(&header) {
            return Err(format!("TAR header checksum mismatch at byte {offset}; the archive is damaged or not a TAR"));
        }
        let size = tar_number(&header[124..136]).ok_or_else(|| format!("invalid TAR size field at byte {offset}"))?;
        let data_offset = offset + 512;
        let data_end = data_offset.checked_add(size).ok_or("TAR size overflow")?;
        if data_end > payload {
            return Err(format!("truncated TAR entry at byte {offset}: ends at {data_end}, payload is {payload}"));
        }
        let typeflag = header[156];
        let padded = size.div_ceil(512).checked_mul(512).ok_or("TAR size overflow")?;
        let next = data_offset.checked_add(padded).ok_or("TAR size overflow")?;

        match typeflag {
            b'L' => {
                let mut name = vec![0u8; size.min(4096) as usize];
                file.seek(SeekFrom::Start(data_offset)).map_err(|e| e.to_string())?;
                file.read_exact(&mut name).map_err(|e| e.to_string())?;
                pending_long_name = Some(tar_field_str(&name));
            }
            b'x' => {
                let mut records = vec![0u8; size.min(64 * 1024) as usize];
                file.seek(SeekFrom::Start(data_offset)).map_err(|e| e.to_string())?;
                file.read_exact(&mut records).map_err(|e| e.to_string())?;
                for record in String::from_utf8_lossy(&records).lines() {
                    if let Some((_, kv)) = record.split_once(' ') {
                        if let Some(path) = kv.strip_prefix("path=") {
                            pending_pax_path = Some(path.to_string());
                        }
                    }
                }
            }
            b'0' | 0 | b'7' => {
                let mut name = tar_field_str(&header[0..100]);
                // The prefix field exists only in POSIX ustar headers; GNU headers
                // keep access/change times in those bytes.
                if &header[257..263] == b"ustar\0" {
                    let prefix = tar_field_str(&header[345..500]);
                    if !prefix.is_empty() {
                        name = format!("{prefix}/{name}");
                    }
                }
                if let Some(long) = pending_long_name.take() {
                    name = long;
                }
                if let Some(path) = pending_pax_path.take() {
                    name = path;
                }
                let mut magic = [0u8; 4];
                if size >= 4 {
                    file.seek(SeekFrom::Start(data_offset)).map_err(|e| e.to_string())?;
                    file.read_exact(&mut magic).map_err(|e| e.to_string())?;
                }
                if !name.is_empty() {
                    entries.push(TarEntryInfo {
                        is_sparse_ext4: magic == [0x3A, 0xFF, 0x26, 0xED],
                        is_lz4: magic == [0x04, 0x22, 0x4D, 0x18],
                        is_pit: name.to_ascii_lowercase().ends_with(".pit") || magic == [0x76, 0x98, 0x34, 0x12],
                        name,
                        size_bytes: size,
                        data_offset_bytes: data_offset,
                    });
                    if entries.len() > MAX_TAR_ENTRIES {
                        return Err("too many TAR entries for a firmware package".to_string());
                    }
                }
            }
            _ => {
                pending_long_name = None;
                pending_pax_path = None;
            }
        }
        offset = next;
    }
    Ok(entries)
}

pub fn inspect_samsung_file(path: &Path, verify_md5: bool) -> Result<SamsungSlotPackage, String> {
    let file_name = path.file_name().and_then(|n| n.to_str()).ok_or("file name is not UTF-8")?.to_string();
    let slot = classify_samsung_slot(&file_name).ok_or_else(|| format!("'{file_name}' is not a BL_, AP_, CP_, CSC_, HOME_CSC_ or .pit file"))?;
    let mut file = File::open(path).map_err(|e| format!("cannot open '{file_name}': {e}"))?;
    let total = file.metadata().map_err(|e| format!("cannot stat '{file_name}': {e}"))?.len();

    if slot == OdinSlot::Pit {
        let mut magic = [0u8; 4];
        let has_magic = total >= 4 && file.read_exact(&mut magic).is_ok() && magic == [0x76, 0x98, 0x34, 0x12];
        if !has_magic {
            return Err(format!("'{file_name}' does not start with the PIT magic 0x12349876"));
        }
        return Ok(SamsungSlotPackage {
            slot,
            file_path: path.to_string_lossy().to_string(),
            file_name: file_name.clone(),
            total_size_bytes: total,
            md5_status: Md5Status::NotApplicable,
            expected_md5: None,
            computed_md5: None,
            tar_payload_bytes: 0,
            entries: vec![TarEntryInfo { name: file_name, size_bytes: total, data_offset_bytes: 0, is_sparse_ext4: false, is_lz4: false, is_pit: true }],
            contains_pit: true,
            wipes_userdata: true,
        });
    }

    let (payload, expected_md5) = locate_md5_footer(&mut file, total)?;
    let (computed_md5, md5_status) = match (&expected_md5, verify_md5) {
        (None, _) => (None, Md5Status::NoFooter),
        (Some(_), false) => (None, Md5Status::NotChecked),
        (Some(expected), true) => {
            let actual = stream_md5(&mut file, payload)?;
            let status = if &actual == expected { Md5Status::Verified } else { Md5Status::Mismatch };
            (Some(actual), status)
        }
    };
    let entries = parse_tar_entries(&mut file, payload)?;
    let contains_pit = entries.iter().any(|e| e.is_pit);
    Ok(SamsungSlotPackage {
        slot,
        file_path: path.to_string_lossy().to_string(),
        file_name,
        total_size_bytes: total,
        md5_status,
        expected_md5,
        computed_md5,
        tar_payload_bytes: payload,
        entries,
        contains_pit,
        wipes_userdata: slot == OdinSlot::Csc || contains_pit,
    })
}

pub fn inspect_samsung_bundle(paths: &[PathBuf], verify_md5: bool) -> SamsungBundleReport {
    let mut slots: BTreeMap<OdinSlot, SamsungSlotPackage> = BTreeMap::new();
    let mut errors = Vec::new();
    let mut warnings = Vec::new();
    let mut ignored_files = Vec::new();
    let mut model_hint: Option<String> = None;
    let mut build_hint: Option<String> = None;

    let mut sorted = paths.to_vec();
    sorted.sort();
    for path in &sorted {
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else { continue };
        let Some(slot) = classify_samsung_slot(name) else {
            ignored_files.push(name.to_string());
            continue;
        };
        if slots.contains_key(&slot) {
            errors.push(format!("two files for the {slot:?} slot; keep only one ('{name}')"));
            continue;
        }
        match inspect_samsung_file(path, verify_md5) {
            Ok(pkg) => {
                match pkg.md5_status {
                    Md5Status::Mismatch => errors.push(format!(
                        "MD5 mismatch in '{}': footer {}, computed {}",
                        pkg.file_name,
                        pkg.expected_md5.as_deref().unwrap_or("?"),
                        pkg.computed_md5.as_deref().unwrap_or("?")
                    )),
                    Md5Status::NoFooter => warnings.push(format!("'{}' has no .tar.md5 footer; its integrity cannot be checked from the file", pkg.file_name)),
                    Md5Status::NotChecked => warnings.push(format!("'{}' MD5 footer was not checked", pkg.file_name)),
                    _ => {}
                }
                if pkg.entries.is_empty() {
                    errors.push(format!("'{}' contains no files", pkg.file_name));
                }
                for entry in pkg.entries.iter().filter(|e| e.size_bytes == 0) {
                    errors.push(format!("'{}' in '{}' is empty; download the firmware again", entry.name, pkg.file_name));
                }
                let (model, build) = naming_hints(&pkg.file_name);
                if let Some(model) = model {
                    match &model_hint {
                        Some(existing) if existing != &model => errors.push(format!(
                            "'{}' is for model {model}, but another file is for {existing}; do not mix firmware from different models",
                            pkg.file_name
                        )),
                        None => model_hint = Some(model),
                        _ => {}
                    }
                }
                if slot == OdinSlot::Ap && build.is_some() {
                    build_hint = build;
                }
                slots.insert(slot, pkg);
            }
            Err(error) => errors.push(error),
        }
    }

    if slots.contains_key(&OdinSlot::Csc) && slots.contains_key(&OdinSlot::HomeCsc) {
        errors.push("both CSC (factory wipe and repartition) and HOME_CSC (keeps user data) were given; choose one".to_string());
    }
    if !slots.is_empty() && !slots.contains_key(&OdinSlot::Ap) {
        warnings.push("no AP file: this is a partial package, not a full firmware set".to_string());
    }
    if slots.is_empty() {
        errors.push("no Samsung firmware files (BL_, AP_, CP_, CSC_, HOME_CSC_, .pit) were found".to_string());
    }
    let has_pit = slots.values().any(|s| s.contains_pit);
    let wipes_userdata = slots.values().any(|s| s.wipes_userdata);
    if wipes_userdata {
        warnings.push("the CSC or PIT in this set repartitions the phone and erases user data".to_string());
    }

    SamsungBundleReport {
        schema: "arcwyre-drive.samsung-firmware-inspection.v1",
        valid: errors.is_empty(),
        inspection_only: true,
        model_hint,
        build_hint,
        wipes_userdata,
        has_pit,
        slots,
        ignored_files,
        errors,
        warnings,
    }
}

// ---------------------------------------------------------------- zip (read-only, zip64 aware)

#[derive(Debug, Clone, Serialize)]
pub struct ZipEntryInfo {
    pub name: String,
    pub compressed_bytes: u64,
    pub uncompressed_bytes: u64,
    pub method: u16,
    #[serde(skip)]
    crc32: u32,
    #[serde(skip)]
    local_header_offset: u64,
}

fn le16(b: &[u8], at: usize) -> u16 {
    u16::from_le_bytes([b[at], b[at + 1]])
}
fn le32(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes([b[at], b[at + 1], b[at + 2], b[at + 3]])
}
fn le64(b: &[u8], at: usize) -> u64 {
    let mut a = [0u8; 8];
    a.copy_from_slice(&b[at..at + 8]);
    u64::from_le_bytes(a)
}

pub fn list_zip(path: &Path) -> Result<Vec<ZipEntryInfo>, String> {
    let mut file = File::open(path).map_err(|e| format!("cannot open zip: {e}"))?;
    let len = file.metadata().map_err(|e| e.to_string())?.len();
    if len < 22 {
        return Err("file is too small to be a zip".to_string());
    }
    let window = len.min(22 + 65_535 + 20);
    file.seek(SeekFrom::Start(len - window)).map_err(|e| e.to_string())?;
    let mut tail = vec![0u8; window as usize];
    file.read_exact(&mut tail).map_err(|e| e.to_string())?;
    let eocd = (0..=tail.len() - 22).rev().find(|&i| le32(&tail, i) == 0x0605_4b50).ok_or("zip end-of-directory record not found")?;
    let mut count = le16(&tail, eocd + 10) as u64;
    let mut cd_size = le32(&tail, eocd + 12) as u64;
    let mut cd_offset = le32(&tail, eocd + 16) as u64;

    if (count == 0xFFFF || cd_size == 0xFFFF_FFFF || cd_offset == 0xFFFF_FFFF) && eocd >= 20 && le32(&tail, eocd - 20) == 0x0706_4b50 {
        let z64_offset = le64(&tail, eocd - 20 + 8);
        let mut rec = [0u8; 56];
        file.seek(SeekFrom::Start(z64_offset)).map_err(|e| e.to_string())?;
        file.read_exact(&mut rec).map_err(|e| e.to_string())?;
        if le32(&rec, 0) != 0x0606_4b50 {
            return Err("zip64 end-of-directory record is damaged".to_string());
        }
        count = le64(&rec, 32);
        cd_size = le64(&rec, 40);
        cd_offset = le64(&rec, 48);
    }
    if count as usize > MAX_ZIP_ENTRIES || cd_size > 64 * 1024 * 1024 || cd_offset.saturating_add(cd_size) > len {
        return Err("zip central directory is implausible".to_string());
    }
    let mut cd = vec![0u8; cd_size as usize];
    file.seek(SeekFrom::Start(cd_offset)).map_err(|e| e.to_string())?;
    file.read_exact(&mut cd).map_err(|e| e.to_string())?;

    let mut entries = Vec::new();
    let mut at = 0usize;
    for _ in 0..count {
        if at + 46 > cd.len() || le32(&cd, at) != 0x0201_4b50 {
            return Err("zip central directory entry is damaged".to_string());
        }
        let method = le16(&cd, at + 10);
        let crc32 = le32(&cd, at + 16);
        let mut compressed = le32(&cd, at + 20) as u64;
        let mut uncompressed = le32(&cd, at + 24) as u64;
        let name_len = le16(&cd, at + 28) as usize;
        let extra_len = le16(&cd, at + 30) as usize;
        let comment_len = le16(&cd, at + 32) as usize;
        let mut local = le32(&cd, at + 42) as u64;
        let name_end = at + 46 + name_len;
        let extra_end = name_end + extra_len;
        if extra_end + comment_len > cd.len() {
            return Err("zip central directory entry is truncated".to_string());
        }
        let name = String::from_utf8_lossy(&cd[at + 46..name_end]).to_string();
        let mut x = name_end;
        while x + 4 <= extra_end {
            let id = le16(&cd, x);
            let size = le16(&cd, x + 2) as usize;
            let body = x + 4;
            if body + size > extra_end {
                break;
            }
            if id == 0x0001 {
                let mut p = body;
                if uncompressed == 0xFFFF_FFFF && p + 8 <= body + size {
                    uncompressed = le64(&cd, p);
                    p += 8;
                }
                if compressed == 0xFFFF_FFFF && p + 8 <= body + size {
                    compressed = le64(&cd, p);
                    p += 8;
                }
                if local == 0xFFFF_FFFF && p + 8 <= body + size {
                    local = le64(&cd, p);
                }
            }
            x = body + size;
        }
        entries.push(ZipEntryInfo { name, compressed_bytes: compressed, uncompressed_bytes: uncompressed, method, crc32, local_header_offset: local });
        at = extra_end + comment_len;
    }
    Ok(entries)
}

/// Reads one small zip member (stored or deflated), capped at `limit` bytes.
pub fn read_zip_member(path: &Path, entry: &ZipEntryInfo, limit: u64) -> Result<Vec<u8>, String> {
    if entry.uncompressed_bytes > limit {
        return Err(format!("'{}' is larger than {limit} bytes", entry.name));
    }
    let mut file = File::open(path).map_err(|e| e.to_string())?;
    let mut local = [0u8; 30];
    file.seek(SeekFrom::Start(entry.local_header_offset)).map_err(|e| e.to_string())?;
    file.read_exact(&mut local).map_err(|e| e.to_string())?;
    if le32(&local, 0) != 0x0403_4b50 {
        return Err("zip local header is damaged".to_string());
    }
    let skip = le16(&local, 26) as u64 + le16(&local, 28) as u64;
    file.seek(SeekFrom::Start(entry.local_header_offset + 30 + skip)).map_err(|e| e.to_string())?;
    let raw = file.take(entry.compressed_bytes);
    let mut out = Vec::new();
    match entry.method {
        0 => {
            raw.take(limit + 1).read_to_end(&mut out).map_err(|e| e.to_string())?;
        }
        8 => {
            DeflateDecoder::new(raw).take(limit + 1).read_to_end(&mut out).map_err(|e| format!("cannot inflate '{}': {e}", entry.name))?;
        }
        other => return Err(format!("'{}' uses unsupported zip method {other}", entry.name)),
    }
    if out.len() as u64 > limit {
        return Err(format!("'{}' expands past {limit} bytes", entry.name));
    }
    // Contents used for decisions (board, bootloader requirements) must match
    // the archive's own record, not just be readable.
    if out.len() as u64 != entry.uncompressed_bytes {
        return Err(format!("'{}' expands to {} bytes, not the recorded {}", entry.name, out.len(), entry.uncompressed_bytes));
    }
    let mut crc = flate2::Crc::new();
    crc.update(&out);
    if crc.sum() != entry.crc32 {
        return Err(format!("'{}' does not match its recorded CRC-32; the zip is damaged", entry.name));
    }
    Ok(out)
}

/// Checks that a member's local header is intact and its payload lies inside
/// the archive, without reading the payload. The central directory alone can
/// survive damage to the data it points at.
pub fn check_zip_member(path: &Path, entry: &ZipEntryInfo) -> Result<(), String> {
    if entry.uncompressed_bytes == 0 {
        return Err(format!("'{}' is empty", entry.name));
    }
    if entry.method != 0 && entry.method != 8 {
        return Err(format!("'{}' uses unsupported zip method {}", entry.name, entry.method));
    }
    let mut file = File::open(path).map_err(|e| e.to_string())?;
    let len = file.metadata().map_err(|e| e.to_string())?.len();
    let mut local = [0u8; 30];
    file.seek(SeekFrom::Start(entry.local_header_offset)).map_err(|e| e.to_string())?;
    file.read_exact(&mut local).map_err(|_| format!("'{}' has no local header inside the zip", entry.name))?;
    if le32(&local, 0) != 0x0403_4b50 {
        return Err(format!("the local header of '{}' is damaged", entry.name));
    }
    let data_start = entry.local_header_offset + 30 + le16(&local, 26) as u64 + le16(&local, 28) as u64;
    if data_start.saturating_add(entry.compressed_bytes) > len {
        return Err(format!("the data of '{}' runs past the end of the zip", entry.name));
    }
    // Read the whole payload and compare it with the archive's own record:
    // a damaged image with intact headers must not pass as a good one.
    file.seek(SeekFrom::Start(data_start)).map_err(|e| e.to_string())?;
    let raw = BufReader::new(file).take(entry.compressed_bytes);
    let mut reader: Box<dyn Read> = if entry.method == 8 { Box::new(DeflateDecoder::new(raw)) } else { Box::new(raw) };
    let mut crc = flate2::Crc::new();
    let mut total: u64 = 0;
    let mut buf = vec![0u8; 1024 * 1024];
    loop {
        let n = reader.read(&mut buf).map_err(|e| format!("the data of '{}' cannot be decompressed: {e}", entry.name))?;
        if n == 0 {
            break;
        }
        total += n as u64;
        if total > entry.uncompressed_bytes {
            return Err(format!("'{}' expands past its recorded size", entry.name));
        }
        crc.update(&buf[..n]);
    }
    if total != entry.uncompressed_bytes {
        return Err(format!("'{}' expands to {total} bytes, not the recorded {}", entry.name, entry.uncompressed_bytes));
    }
    if crc.sum() != entry.crc32 {
        return Err(format!("'{}' does not match its recorded CRC-32; the image zip is damaged", entry.name));
    }
    Ok(())
}

// ---------------------------------------------------------------- Fastboot factory images

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum FastbootStage {
    Bootloader,
    Radio,
    UpdateArchive,
    Partition,
}

#[derive(Debug, Clone, Serialize)]
pub struct FastbootStep {
    pub order: usize,
    pub stage: FastbootStage,
    pub partition: String,
    pub file_name: String,
    pub size_bytes: u64,
    pub sha256: Option<String>,
    /// Name-based hint only. Whether the phone uses A/B slots is known only
    /// from the phone itself (`fastboot getvar slot-count`).
    pub slotted_on_ab_devices: bool,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct AndroidInfo {
    pub board: Option<String>,
    pub version_bootloader: Option<String>,
    pub version_baseband: Option<String>,
    pub requirements: BTreeMap<String, String>,
    pub source: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct FastbootFactoryReport {
    pub schema: &'static str,
    pub valid: bool,
    pub inspection_only: bool,
    pub bundle_dir: String,
    pub android_info: AndroidInfo,
    pub steps: Vec<FastbootStep>,
    pub update_archive_images: Vec<ZipEntryInfo>,
    pub total_payload_bytes: u64,
    pub errors: Vec<String>,
    pub warnings: Vec<String>,
}

pub fn parse_android_info(content: &str) -> AndroidInfo {
    let mut requirements = BTreeMap::new();
    for line in content.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        let body = trimmed.strip_prefix("require ").unwrap_or(trimmed).trim();
        if let Some((key, value)) = body.split_once('=') {
            requirements.insert(key.trim().to_ascii_lowercase(), value.trim().to_string());
        }
    }
    AndroidInfo {
        board: requirements.get("board").cloned(),
        version_bootloader: requirements.get("version-bootloader").cloned(),
        version_baseband: requirements.get("version-baseband").cloned(),
        requirements,
        source: None,
    }
}

fn slotted_on_ab_devices(partition: &str) -> bool {
    matches!(
        partition,
        "bootloader" | "radio" | "modem" | "boot" | "init_boot" | "vendor_boot" | "vendor_kernel_boot" | "dtbo" | "vbmeta" | "vbmeta_system" | "vbmeta_vendor" | "pvmfw" | "system" | "system_ext" | "vendor" | "vendor_dlkm" | "product" | "odm"
    )
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let file = File::open(path).map_err(|e| format!("cannot open '{}': {e}", path.display()))?;
    let mut reader = BufReader::with_capacity(1 << 20, file);
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1 << 16];
    loop {
        let n = reader.read(&mut buf).map_err(|e| format!("read failed on '{}': {e}", path.display()))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

fn files_in(dir: &Path) -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = fs::read_dir(dir).map(|rd| rd.flatten().map(|e| e.path()).collect()).unwrap_or_default();
    out.sort();
    out
}

fn is_flashable_name(lower: &str) -> bool {
    lower.ends_with(".img") || (lower.starts_with("image-") && lower.ends_with(".zip"))
}

pub fn inspect_fastboot_factory(dir: &Path, compute_hashes: bool) -> FastbootFactoryReport {
    let mut errors = Vec::new();
    let mut warnings = Vec::new();
    fn report(dir: &Path, errors: Vec<String>, warnings: Vec<String>, info: AndroidInfo, steps: Vec<FastbootStep>, images: Vec<ZipEntryInfo>) -> FastbootFactoryReport {
        let total = steps.iter().map(|s| s.size_bytes).sum();
        FastbootFactoryReport {
            schema: "arcwyre-drive.fastboot-factory-inspection.v1",
            valid: errors.is_empty(),
            inspection_only: true,
            bundle_dir: dir.to_string_lossy().to_string(),
            android_info: info,
            steps,
            update_archive_images: images,
            total_payload_bytes: total,
            errors,
            warnings,
        }
    }
    if !dir.is_dir() {
        return report(dir, vec![format!("folder not found: {}", dir.display())], warnings, AndroidInfo::default(), Vec::new(), Vec::new());
    }

    // Factory zips extract to one folder (e.g. panther-tq3a.230901.001/). Step into it.
    let mut root = dir.to_path_buf();
    let top = files_in(&root);
    let has_flashable = top.iter().any(|p| p.is_file() && p.file_name().and_then(|n| n.to_str()).map(|n| is_flashable_name(&n.to_ascii_lowercase())).unwrap_or(false));
    let subdirs: Vec<&PathBuf> = top.iter().filter(|p| p.is_dir()).collect();
    if !has_flashable && subdirs.len() == 1 {
        root = subdirs[0].clone();
    }

    let mut info = AndroidInfo::default();
    let root_info = root.join("android-info.txt");
    if root_info.is_file() {
        match fs::read_to_string(&root_info) {
            Ok(text) => {
                info = parse_android_info(&text);
                info.source = Some("android-info.txt".to_string());
            }
            Err(e) => warnings.push(format!("cannot read android-info.txt: {e}")),
        }
    }

    let mut staged: Vec<(u8, FastbootStage, String, PathBuf)> = Vec::new();
    let mut update_archive: Option<PathBuf> = None;
    for path in files_in(&root).into_iter().filter(|p| p.is_file()) {
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else { continue };
        let lower = name.to_ascii_lowercase();
        if lower.starts_with("bootloader-") && lower.ends_with(".img") {
            staged.push((10, FastbootStage::Bootloader, "bootloader".into(), path));
        } else if lower.starts_with("radio-") && lower.ends_with(".img") {
            staged.push((20, FastbootStage::Radio, "radio".into(), path));
        } else if lower.starts_with("image-") && lower.ends_with(".zip") {
            if update_archive.is_some() {
                errors.push(format!("more than one image-*.zip ('{name}'); keep only the one for this phone"));
                continue;
            }
            update_archive = Some(path.clone());
            staged.push((90, FastbootStage::UpdateArchive, "update".into(), path));
        } else if lower.ends_with(".img") {
            let part = lower.trim_end_matches(".img").to_string();
            let priority = match part.as_str() {
                "vbmeta" | "vbmeta_system" | "vbmeta_vendor" => 40,
                "boot" | "init_boot" | "vendor_boot" | "dtbo" => 50,
                "super_empty" | "super" => 60,
                _ => 70,
            };
            staged.push((priority, FastbootStage::Partition, part, path));
        }
    }
    staged.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.2.cmp(&b.2)));

    let mut images = Vec::new();
    if let Some(zip) = &update_archive {
        match list_zip(zip) {
            Ok(entries) => {
                // The archive's own requirements always count: a standalone
                // android-info.txt may be left over from another build.
                if let Some(entry) = entries.iter().find(|e| e.name == "android-info.txt") {
                    match read_zip_member(zip, entry, MAX_ANDROID_INFO_BYTES).map(|b| String::from_utf8_lossy(&b).to_string()) {
                        Ok(text) => {
                            let mut archived = parse_android_info(&text);
                            archived.source = Some(format!("{}!/android-info.txt", zip.file_name().and_then(|n| n.to_str()).unwrap_or("image.zip")));
                            if info.source.is_some()
                                && (info.board != archived.board
                                    || info.version_bootloader != archived.version_bootloader
                                    || info.version_baseband != archived.version_baseband
                                    || info.requirements != archived.requirements)
                            {
                                errors.push(format!(
                                    "the android-info.txt beside the image zip (board {}) disagrees with the one inside it (board {}); remove the one that does not belong to this build",
                                    info.board.as_deref().unwrap_or("not set"),
                                    archived.board.as_deref().unwrap_or("not set")
                                ));
                            }
                            info = archived;
                        }
                        Err(e) => errors.push(format!("image zip: cannot use android-info.txt: {e}")),
                    }
                }
                images = entries.into_iter().filter(|e| e.name.to_ascii_lowercase().ends_with(".img")).collect();
                if images.is_empty() {
                    errors.push("the image zip contains no partition images".to_string());
                }
                for image in &images {
                    if let Err(e) = check_zip_member(zip, image) {
                        errors.push(format!("image zip: {e}"));
                    }
                }
            }
            Err(e) => errors.push(format!("cannot read the image zip: {e}")),
        }
    }
    if info.source.is_none() {
        warnings.push("no android-info.txt found; the target board cannot be checked before use".to_string());
    }

    if let (Some(board), Some((_, _, _, path))) = (&info.board, staged.iter().find(|s| s.1 == FastbootStage::Bootloader)) {
        let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("").to_ascii_lowercase();
        let boards: Vec<String> = board.split('|').map(|b| b.trim().to_ascii_lowercase()).collect();
        if !boards.iter().any(|b| name.contains(&format!("-{b}-"))) {
            warnings.push(format!("bootloader file '{name}' does not name the required board '{board}'"));
        }
    }

    let mut steps = Vec::new();
    for (index, (_, stage, partition, path)) in staged.into_iter().enumerate() {
        let file_name = path.file_name().and_then(|n| n.to_str()).unwrap_or_default().to_string();
        let size_bytes = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
        if size_bytes == 0 {
            errors.push(format!("'{file_name}' is empty; download it again"));
        }
        let sha256 = if compute_hashes {
            match sha256_file(&path) {
                Ok(h) => Some(h),
                Err(e) => {
                    errors.push(e);
                    None
                }
            }
        } else {
            None
        };
        steps.push(FastbootStep { order: index + 1, stage, slotted_on_ab_devices: slotted_on_ab_devices(&partition), partition, file_name, size_bytes, sha256 });
    }
    if steps.is_empty() {
        errors.push("no Fastboot images (bootloader-*.img, radio-*.img, *.img or image-*.zip) were found".to_string());
    }
    report(&root, errors, warnings, info, steps, images)
}

/// Expands folders (one level) and files into a flat, sorted file list.
pub fn expand_paths(raw: &[String]) -> Result<Vec<PathBuf>, String> {
    let mut out = Vec::new();
    for item in raw {
        let path = PathBuf::from(item);
        if path.is_dir() {
            out.extend(files_in(&path).into_iter().filter(|p| p.is_file()));
        } else if path.is_file() {
            out.push(path);
        } else {
            return Err(format!("not found: {item}"));
        }
    }
    out.sort();
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    struct TempDir(PathBuf);
    impl TempDir {
        fn new(tag: &str) -> Self {
            let mut bytes = [0u8; 8];
            getrandom::getrandom(&mut bytes).unwrap();
            let path = std::env::temp_dir().join(format!("arcwyre-fw-{tag}-{}", bytes.iter().map(|b| format!("{b:02x}")).collect::<String>()));
            fs::create_dir_all(&path).unwrap();
            TempDir(path)
        }
    }
    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn tar_header(name: &str, size: u64, typeflag: u8, gnu: bool) -> [u8; 512] {
        let mut h = [0u8; 512];
        h[..name.len().min(100)].copy_from_slice(&name.as_bytes()[..name.len().min(100)]);
        h[100..108].copy_from_slice(b"0000644\0");
        if size > 0o77777777777 {
            h[124] = 0x80;
            h[128..136].copy_from_slice(&size.to_be_bytes());
        } else {
            h[124..136].copy_from_slice(format!("{size:011o}\0").as_bytes());
        }
        h[156] = typeflag;
        if gnu {
            h[257..265].copy_from_slice(b"ustar  \0");
            // GNU keeps atime here; a ustar reader would mistake it for a path prefix.
            h[345..357].copy_from_slice(b"14727413100\0");
        } else {
            h[257..263].copy_from_slice(b"ustar\0");
            h[263..265].copy_from_slice(b"00");
        }
        h[148..156].copy_from_slice(b"        ");
        let sum: u32 = h.iter().map(|&b| b as u32).sum();
        h[148..156].copy_from_slice(format!("{sum:06o}\0 ").as_bytes());
        h
    }

    fn tar(entries: &[(&str, &[u8])], gnu: bool) -> Vec<u8> {
        let mut out = Vec::new();
        for (name, data) in entries {
            if name.len() > 100 {
                let long = format!("{name}\0");
                out.extend_from_slice(&tar_header("././@LongLink", long.len() as u64, b'L', true));
                out.extend_from_slice(long.as_bytes());
                out.resize(out.len().div_ceil(512) * 512, 0);
            }
            out.extend_from_slice(&tar_header(name, data.len() as u64, b'0', gnu));
            out.extend_from_slice(data);
            out.resize(out.len().div_ceil(512) * 512, 0);
        }
        out.extend(std::iter::repeat(0u8).take(1024));
        out
    }

    fn tar_md5(dir: &Path, name: &str, entries: &[(&str, &[u8])], footer: Option<&str>) -> PathBuf {
        let mut body = tar(entries, false);
        let digest = format!("{:x}", Md5::digest(&body));
        let stem = name.trim_end_matches(".md5");
        match footer {
            Some("valid") => body.extend_from_slice(format!("{digest}  {stem}\n").as_bytes()),
            Some(bad) => body.extend_from_slice(format!("{bad}  {stem}\n").as_bytes()),
            None => {}
        }
        let path = dir.join(name);
        fs::write(&path, body).unwrap();
        path
    }

    const LZ4: &[u8] = &[0x04, 0x22, 0x4D, 0x18, 1, 2, 3];
    const SPARSE: &[u8] = &[0x3A, 0xFF, 0x26, 0xED, 9, 9];
    const PIT: &[u8] = &[0x76, 0x98, 0x34, 0x12, 0, 0, 0, 0];

    #[test]
    fn classifies_slots() {
        assert_eq!(classify_samsung_slot("AP_X.tar.md5"), Some(OdinSlot::Ap));
        assert_eq!(classify_samsung_slot("home_csc_oym_x.tar.md5"), Some(OdinSlot::HomeCsc));
        assert_eq!(classify_samsung_slot("CSC_OYM_x.tar"), Some(OdinSlot::Csc));
        assert_eq!(classify_samsung_slot("Q2Q.pit"), Some(OdinSlot::Pit));
        assert_eq!(classify_samsung_slot("readme.txt"), None);
        assert_eq!(naming_hints("AP_S918U1UEU2BWK4_S918U1OYM2BWK4_MQB1_REV00_user_low_ship.tar.md5").0.as_deref(), Some("S918U1"));
        assert_eq!(naming_hints("CSC_OYM_S918U1OYM2BWK4_MQB1.tar.md5"), (None, None));
    }

    #[test]
    fn verifies_full_samsung_set() {
        let tmp = TempDir::new("samsung");
        tar_md5(&tmp.0, "BL_S918U1UEU2BWK4_CL1_MQB1_REV00_user_low_ship.tar.md5", &[("sboot.bin.lz4", LZ4)], Some("valid"));
        tar_md5(&tmp.0, "AP_S918U1UEU2BWK4_CL1_MQB1_REV00_user_low_ship.tar.md5", &[("boot.img.lz4", LZ4), ("super.img.lz4", LZ4)], Some("valid"));
        tar_md5(&tmp.0, "HOME_CSC_OYM_S918U1OYM2BWK4_MQB1_REV00_user_low_ship.tar.md5", &[("cache.img.lz4", LZ4)], Some("valid"));
        fs::write(tmp.0.join("notes.txt"), b"x").unwrap();
        let files = expand_paths(&[tmp.0.to_string_lossy().to_string()]).unwrap();
        let report = inspect_samsung_bundle(&files, true);
        assert!(report.valid, "{:?}", report.errors);
        assert_eq!(report.model_hint.as_deref(), Some("S918U1"));
        assert_eq!(report.build_hint.as_deref(), Some("S918U1UEU2BWK4"));
        assert!(!report.wipes_userdata);
        assert_eq!(report.ignored_files, vec!["notes.txt".to_string()]);
        let ap = &report.slots[&OdinSlot::Ap];
        assert_eq!(ap.md5_status, Md5Status::Verified);
        assert_eq!(ap.entries.len(), 2);
        assert!(ap.entries.iter().all(|e| e.is_lz4));
    }

    #[test]
    fn reports_mismatch_missing_and_unchecked_md5_honestly() {
        let tmp = TempDir::new("md5");
        let bad = tar_md5(&tmp.0, "AP_S918U1UEU2BWK4_x.tar.md5", &[("boot.img", SPARSE)], Some("00000000000000000000000000000000"));
        let none = tar_md5(&tmp.0, "BL_S918U1UEU2BWK4_x.tar", &[("sboot.bin", LZ4)], None);
        let report = inspect_samsung_bundle(&[bad.clone(), none], true);
        assert!(!report.valid);
        assert_eq!(report.slots[&OdinSlot::Ap].md5_status, Md5Status::Mismatch);
        assert_eq!(report.slots[&OdinSlot::Bl].md5_status, Md5Status::NoFooter);
        assert!(report.slots[&OdinSlot::Ap].entries[0].is_sparse_ext4);
        let unchecked = inspect_samsung_file(&bad, false).unwrap();
        assert_eq!(unchecked.md5_status, Md5Status::NotChecked);
        assert!(unchecked.computed_md5.is_none());
    }

    #[test]
    fn flags_wipes_conflicts_and_cross_model_sets() {
        let tmp = TempDir::new("conflict");
        let ap = tar_md5(&tmp.0, "AP_S918U1UEU2BWK4_x.tar.md5", &[("boot.img", LZ4)], Some("valid"));
        let bl = tar_md5(&tmp.0, "BL_G991BXXU5DVK1_x.tar.md5", &[("sboot.bin", LZ4)], Some("valid"));
        let csc = tar_md5(&tmp.0, "CSC_OYM_S918U1_x.tar.md5", &[("S918U1.pit", PIT)], Some("valid"));
        let home = tar_md5(&tmp.0, "HOME_CSC_OYM_S918U1_x.tar.md5", &[("cache.img", LZ4)], Some("valid"));
        let report = inspect_samsung_bundle(&[ap, bl, csc, home], true);
        assert!(!report.valid);
        assert!(report.wipes_userdata && report.has_pit);
        assert!(report.errors.iter().any(|e| e.contains("different models")));
        assert!(report.errors.iter().any(|e| e.contains("choose one")));
    }

    #[test]
    fn tar_reader_handles_gnu_long_names_and_rejects_damage() {
        let tmp = TempDir::new("tar");
        let long = format!("{}/vendor_boot.img", "d".repeat(120));
        let body = tar(&[(&long, LZ4), ("short.img", SPARSE)], true);
        let path = tmp.0.join("AP_S918U1UEU2BWK4_gnu.tar");
        fs::write(&path, &body).unwrap();
        let pkg = inspect_samsung_file(&path, true).unwrap();
        let names: Vec<&str> = pkg.entries.iter().map(|e| e.name.as_str()).collect();
        assert_eq!(names, vec![long.as_str(), "short.img"]);

        let mut damaged = body.clone();
        damaged[1024 + 10] ^= 0xFF; // inside the header of the long-named entry
        let damaged_path = tmp.0.join("AP_S918U1UEU2BWK4_bad.tar");
        fs::write(&damaged_path, &damaged).unwrap();
        assert!(inspect_samsung_file(&damaged_path, true).unwrap_err().contains("checksum"));

        let truncated = tmp.0.join("AP_S918U1UEU2BWK4_cut.tar");
        let mut f = File::create(&truncated).unwrap();
        f.write_all(&tar_header("boot.img", 1 << 20, b'0', false)).unwrap();
        f.write_all(&[0u8; 2048]).unwrap();
        drop(f);
        assert!(inspect_samsung_file(&truncated, false).unwrap_err().contains("truncated"));
    }

    #[test]
    fn base256_size_and_pit_magic() {
        assert_eq!(tar_number(&[0x80, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0]), Some(2u64 << 32));
        assert_eq!(tar_number(b"00000001750\0"), Some(1000));
        let tmp = TempDir::new("pit");
        let good = tmp.0.join("Q2Q.pit");
        fs::write(&good, PIT).unwrap();
        assert!(inspect_samsung_file(&good, true).unwrap().wipes_userdata);
        let bad = tmp.0.join("fake.pit");
        fs::write(&bad, b"nope").unwrap();
        assert!(inspect_samsung_file(&bad, true).is_err());
    }

    fn zip_with(entries: &[(&str, &[u8], bool)]) -> Vec<u8> {
        use flate2::{write::DeflateEncoder, Compression};
        let mut out = Vec::new();
        let mut central = Vec::new();
        for (name, data, deflate) in entries {
            let crc = {
                let mut c = flate2::Crc::new();
                c.update(data);
                c.sum()
            };
            let payload = if *deflate {
                let mut enc = DeflateEncoder::new(Vec::new(), Compression::default());
                enc.write_all(data).unwrap();
                enc.finish().unwrap()
            } else {
                data.to_vec()
            };
            let offset = out.len() as u32;
            let method: u16 = if *deflate { 8 } else { 0 };
            out.extend_from_slice(&0x0403_4b50u32.to_le_bytes());
            out.extend_from_slice(&[20, 0, 0, 0]);
            out.extend_from_slice(&method.to_le_bytes());
            out.extend_from_slice(&[0, 0, 0, 0]);
            out.extend_from_slice(&crc.to_le_bytes());
            out.extend_from_slice(&(payload.len() as u32).to_le_bytes());
            out.extend_from_slice(&(data.len() as u32).to_le_bytes());
            out.extend_from_slice(&(name.len() as u16).to_le_bytes());
            out.extend_from_slice(&[0, 0]);
            out.extend_from_slice(name.as_bytes());
            out.extend_from_slice(&payload);
            central.extend_from_slice(&0x0201_4b50u32.to_le_bytes());
            central.extend_from_slice(&[20, 0, 20, 0, 0, 0]);
            central.extend_from_slice(&method.to_le_bytes());
            central.extend_from_slice(&[0, 0, 0, 0]);
            central.extend_from_slice(&crc.to_le_bytes());
            central.extend_from_slice(&(payload.len() as u32).to_le_bytes());
            central.extend_from_slice(&(data.len() as u32).to_le_bytes());
            central.extend_from_slice(&(name.len() as u16).to_le_bytes());
            central.extend_from_slice(&[0; 12]);
            central.extend_from_slice(&offset.to_le_bytes());
            central.extend_from_slice(name.as_bytes());
        }
        let cd_offset = out.len() as u32;
        out.extend_from_slice(&central);
        out.extend_from_slice(&0x0605_4b50u32.to_le_bytes());
        out.extend_from_slice(&[0, 0, 0, 0]);
        out.extend_from_slice(&(entries.len() as u16).to_le_bytes());
        out.extend_from_slice(&(entries.len() as u16).to_le_bytes());
        out.extend_from_slice(&(central.len() as u32).to_le_bytes());
        out.extend_from_slice(&cd_offset.to_le_bytes());
        out.extend_from_slice(&[0, 0]);
        out
    }

    #[test]
    fn empty_samsung_payloads_are_problems() {
        let tmp = TempDir::new("samsung-empty");
        tar_md5(&tmp.0, "AP_S918U1UEU2BWK4_x.tar.md5", &[("boot.img.lz4", b""), ("super.img.lz4", LZ4)], Some("valid"));
        let files = expand_paths(&[tmp.0.to_string_lossy().to_string()]).unwrap();
        let report = inspect_samsung_bundle(&files, true);
        assert!(!report.valid);
        assert!(report.errors.iter().any(|e| e.contains("boot.img.lz4") && e.contains("empty")), "{:?}", report.errors);
    }

    #[test]
    fn empty_images_and_damaged_zip_payloads_are_problems() {
        let tmp = TempDir::new("fastboot-bad");
        fs::write(tmp.0.join("bootloader-panther-cloudripper-1.0.img"), b"").unwrap();
        let mut zip = zip_with(&[("boot.img", b"kernel", false)]);
        zip[0] = 0; // break the local header; the central directory still lists boot.img
        fs::write(tmp.0.join("image-panther-x.zip"), zip).unwrap();
        let report = inspect_fastboot_factory(&tmp.0, false);
        assert!(!report.valid);
        assert!(report.errors.iter().any(|e| e.contains("is empty")), "{:?}", report.errors);
        assert!(report.errors.iter().any(|e| e.contains("local header")), "{:?}", report.errors);
    }

    #[test]
    fn a_corrupted_partition_payload_fails_its_crc_check() {
        let tmp = TempDir::new("fastboot-crc");
        fs::write(tmp.0.join("bootloader-panther-cloudripper-1.0.img"), b"bl").unwrap();
        let mut zip = zip_with(&[("boot.img", b"kernel", false)]);
        let at = 30 + "boot.img".len();
        zip[at] ^= 0xFF; // same length, same headers, different bytes
        fs::write(tmp.0.join("image-panther-x.zip"), zip).unwrap();
        let report = inspect_fastboot_factory(&tmp.0, false);
        assert!(!report.valid);
        assert!(report.errors.iter().any(|e| e.contains("CRC-32")), "{:?}", report.errors);
    }

    #[test]
    fn a_corrupted_android_info_is_a_problem_not_requirements() {
        let tmp = TempDir::new("fastboot-info-crc");
        fs::write(tmp.0.join("bootloader-panther-cloudripper-1.0.img"), b"bl").unwrap();
        let info: &[u8] = b"require board=panther\n";
        let mut zip = zip_with(&[("android-info.txt", info, false), ("boot.img", b"kernel", false)]);
        let at = 30 + "android-info.txt".len() + "require board=".len();
        zip[at] = b'X'; // still readable text, same length, wrong board
        fs::write(tmp.0.join("image-panther-x.zip"), zip).unwrap();
        let report = inspect_fastboot_factory(&tmp.0, false);
        assert!(!report.valid, "{:?}", report.android_info.board);
        assert!(report.android_info.board.is_none());
        assert!(report.errors.iter().any(|e| e.contains("android-info.txt") && e.contains("CRC-32")), "{:?} {:?}", report.errors, report.warnings);
    }

    #[test]
    fn a_leftover_android_info_that_disagrees_with_the_archive_is_a_problem() {
        let tmp = TempDir::new("fastboot-info-conflict");
        fs::write(tmp.0.join("bootloader-panther-cloudripper-1.0.img"), b"bl").unwrap();
        fs::write(tmp.0.join("android-info.txt"), "require board=oriole\n").unwrap();
        let zip = zip_with(&[("android-info.txt", b"require board=panther\n", false), ("boot.img", b"kernel", false)]);
        fs::write(tmp.0.join("image-panther-x.zip"), zip).unwrap();
        let report = inspect_fastboot_factory(&tmp.0, false);
        assert!(!report.valid);
        assert!(report.errors.iter().any(|e| e.contains("disagrees")), "{:?}", report.errors);
        assert_eq!(report.android_info.board.as_deref(), Some("panther"));
        assert_eq!(report.android_info.source.as_deref(), Some("image-panther-x.zip!/android-info.txt"));
    }

    #[test]
    fn fastboot_factory_reads_nested_zip_and_orders_steps() {
        let tmp = TempDir::new("fastboot");
        let inner = tmp.0.join("panther-tq3a.230901.001");
        fs::create_dir_all(&inner).unwrap();
        fs::write(inner.join("bootloader-panther-cloudripper-1.0.img"), b"bl").unwrap();
        fs::write(inner.join("radio-panther-g5300q.img"), b"radio").unwrap();
        fs::write(inner.join("flash-all.sh"), b"#!/bin/sh\n").unwrap();
        let zip = zip_with(&[
            ("android-info.txt", b"require board=cloudripper|panther\nrequire version-bootloader=cloudripper-1.0\n", true),
            ("boot.img", b"kernel", false),
            ("vendor_boot.img", b"vk", true),
        ]);
        fs::write(inner.join("image-panther-tq3a.230901.001.zip"), zip).unwrap();

        let report = inspect_fastboot_factory(&tmp.0, true);
        assert!(report.valid, "{:?}", report.errors);
        assert!(report.inspection_only);
        assert!(report.bundle_dir.ends_with("panther-tq3a.230901.001"));
        assert_eq!(report.android_info.board.as_deref(), Some("cloudripper|panther"));
        assert_eq!(report.android_info.source.as_deref(), Some("image-panther-tq3a.230901.001.zip!/android-info.txt"));
        let stages: Vec<FastbootStage> = report.steps.iter().map(|s| s.stage).collect();
        assert_eq!(stages, vec![FastbootStage::Bootloader, FastbootStage::Radio, FastbootStage::UpdateArchive]);
        assert_eq!(report.steps[0].sha256.as_deref().map(str::len), Some(64));
        let names: Vec<&str> = report.update_archive_images.iter().map(|e| e.name.as_str()).collect();
        assert_eq!(names, vec!["boot.img", "vendor_boot.img"]);
        assert!(!report.warnings.iter().any(|w| w.contains("board")), "{:?}", report.warnings);
    }

    #[test]
    fn fastboot_factory_warns_and_refuses() {
        let tmp = TempDir::new("fastboot-bad");
        fs::write(tmp.0.join("bootloader-oriole-slider-1.2.img"), b"bl").unwrap();
        fs::write(tmp.0.join("android-info.txt"), "require board=panther\n").unwrap();
        fs::write(tmp.0.join("image-a.zip"), zip_with(&[("boot.img", b"k", false)])).unwrap();
        fs::write(tmp.0.join("image-b.zip"), zip_with(&[("boot.img", b"k", false)])).unwrap();
        let report = inspect_fastboot_factory(&tmp.0, false);
        assert!(!report.valid);
        assert!(report.errors.iter().any(|e| e.contains("more than one image-*.zip")));
        assert!(report.warnings.iter().any(|w| w.contains("does not name the required board")));

        let empty = TempDir::new("fastboot-empty");
        fs::write(empty.0.join("flash-all.sh"), b"x").unwrap();
        let report = inspect_fastboot_factory(&empty.0, false);
        assert!(!report.valid);
        assert!(report.warnings.iter().any(|w| w.contains("android-info.txt")));
        assert!(!inspect_fastboot_factory(&empty.0.join("missing"), false).valid);
    }

    #[test]
    fn zip_reader_refuses_garbage() {
        let tmp = TempDir::new("zip");
        let p = tmp.0.join("image-x.zip");
        fs::write(&p, vec![0u8; 100]).unwrap();
        assert!(list_zip(&p).is_err());
    }
}
