use crate::source_identity::capture_source_identity;
use serde::Serialize;
use std::collections::{HashSet, VecDeque};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

const MAX_READ_BYTES: usize = 64 * 1024 * 1024;
const MAX_TREE_DEPTH: usize = 8;
const MAX_TREE_ENTRIES: usize = 4096;
const MAX_FAT_CHAIN_STEPS: usize = 1024;
const MAX_WIM_XML_BYTES: u64 = 2 * 1024 * 1024;
const FAT32_SINGLE_FILE_LIMIT_BYTES: u64 = 4_294_967_295;
const WIM_HEADER_SIZE: u64 = 208;
const ESP_GUID: &str = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B";

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct ImageInspectionReceipt {
    pub schema: &'static str,
    pub canonical_path: String,
    pub size_bytes: u64,
    pub sha256: String,
    pub container_type: String,
    pub extension_hint: Option<String>,
    pub is_hybrid_iso: bool,
    pub partition_layout: PartitionLayoutSummary,
    pub boot_artifacts: BootArtifactsSummary,
    pub windows_media: WindowsMediaSummary,
    pub read_only: bool,
    pub static_inspection_only: bool,
    pub bootability_proven: bool,
    pub warnings: Vec<String>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct PartitionLayoutSummary {
    pub scheme: String,
    pub has_mbr: bool,
    pub mbr_boot_code_present: bool,
    pub mbr_protective_only: bool,
    pub has_gpt: bool,
    pub has_el_torito: bool,
    pub has_udf_anchor: bool,
    pub has_efi_system_partition: bool,
    pub partitions: Vec<PartitionRecord>,
    pub el_torito_entries: Vec<ElToritoEntry>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct PartitionRecord {
    pub source: &'static str,
    pub index: usize,
    pub type_code_or_guid: String,
    pub name: Option<String>,
    pub start_lba: u64,
    pub size_bytes: u64,
    pub is_efi_system: bool,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct ElToritoEntry {
    pub platform_id: u8,
    pub platform_label: String,
    pub bootable: bool,
    pub media_type: u8,
    pub load_rba: u32,
    pub sector_count: u16,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct BootArtifactsSummary {
    pub efi_boot_x64: bool,
    pub efi_boot_aa64: bool,
    pub linux_kernel_paths: Vec<String>,
    pub linux_initrd_paths: Vec<String>,
    pub macos_boot_efi: bool,
    pub observed_boot_paths: Vec<String>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct WindowsMediaSummary {
    pub has_boot_wim: bool,
    pub has_install_wim: bool,
    pub has_install_esd: bool,
    pub has_split_wim: bool,
    pub fat32_single_file_limit_exceeded: bool,
    pub wim_headers: Vec<WimHeaderMetadata>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct WimHeaderMetadata {
    pub source_path: String,
    pub magic: String,
    pub header_size: u32,
    pub version_raw: u32,
    pub version_label: String,
    pub flags: u32,
    pub part_number: u16,
    pub total_parts: u16,
    pub image_count: u32,
    pub boot_index: u32,
    pub is_solid_esd: bool,
    pub xml_status: String,
    pub images: Vec<WimImageEntry>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct WimImageEntry {
    pub index: u32,
    pub name: Option<String>,
    pub architecture_code: Option<u32>,
    pub architecture_label: Option<String>,
    pub edition_version: Option<String>,
}

#[derive(Debug, Clone)]
struct ObservedFile {
    normalized_path: String,
    byte_offset: u64,
    byte_size: u64,
}

fn push_unique(items: &mut Vec<String>, value: String) {
    if !items.iter().any(|existing| existing == &value) {
        items.push(value);
    }
}

fn read_at_bounded(file: &mut File, offset: u64, len: usize, file_size: u64) -> Result<Vec<u8>, String> {
    if len > MAX_READ_BYTES {
        return Err(format!("read request exceeds bounded buffer ({len} bytes)"));
    }
    if offset >= file_size || len == 0 {
        return Ok(Vec::new());
    }
    let available = (file_size - offset).min(len as u64) as usize;
    file.seek(SeekFrom::Start(offset))
        .map_err(|e| format!("cannot seek image at offset {offset}: {e}"))?;
    let mut buf = vec![0u8; available];
    let mut read_total = 0usize;
    while read_total < available {
        let n = file
            .read(&mut buf[read_total..])
            .map_err(|e| format!("cannot read image at offset {}: {e}", offset + read_total as u64))?;
        if n == 0 {
            break;
        }
        read_total += n;
    }
    buf.truncate(read_total);
    Ok(buf)
}

fn read_le_u16(bytes: &[u8], offset: usize) -> Option<u16> {
    bytes.get(offset..offset + 2)?.try_into().ok().map(u16::from_le_bytes)
}

fn read_le_u32(bytes: &[u8], offset: usize) -> Option<u32> {
    bytes.get(offset..offset + 4)?.try_into().ok().map(u32::from_le_bytes)
}

fn read_le_u64(bytes: &[u8], offset: usize) -> Option<u64> {
    bytes.get(offset..offset + 8)?.try_into().ok().map(u64::from_le_bytes)
}

fn format_gpt_guid(bytes: &[u8]) -> Option<String> {
    if bytes.len() < 16 {
        return None;
    }
    let d1 = u32::from_le_bytes(bytes[0..4].try_into().ok()?);
    let d2 = u16::from_le_bytes(bytes[4..6].try_into().ok()?);
    let d3 = u16::from_le_bytes(bytes[6..8].try_into().ok()?);
    Some(format!(
        "{d1:08X}-{d2:04X}-{d3:04X}-{:02X}{:02X}-{:02X}{:02X}{:02X}{:02X}{:02X}{:02X}",
        bytes[8], bytes[9], bytes[10], bytes[11], bytes[12], bytes[13], bytes[14], bytes[15]
    ))
}

fn decode_utf16_le(bytes: &[u8]) -> String {
    let mut units = Vec::with_capacity(bytes.len() / 2);
    for pair in bytes.chunks_exact(2) {
        let u = u16::from_le_bytes([pair[0], pair[1]]);
        if u == 0 {
            break;
        }
        units.push(u);
    }
    String::from_utf16_lossy(&units)
}

fn decode_utf16_be(bytes: &[u8]) -> String {
    let mut units = Vec::with_capacity(bytes.len() / 2);
    for pair in bytes.chunks_exact(2) {
        let u = u16::from_be_bytes([pair[0], pair[1]]);
        units.push(u);
    }
    String::from_utf16_lossy(&units)
}

fn parse_mbr_partitions(mbr: &[u8], file_size: u64) -> (bool, bool, Vec<PartitionRecord>) {
    if mbr.len() < 512 || mbr[510] != 0x55 || mbr[511] != 0xAA {
        return (false, false, Vec::new());
    }
    let mut records = Vec::new();
    let mut has_protective_ee = false;
    for idx in 0..4 {
        let base = 446 + idx * 16;
        let part_type = mbr[base + 4];
        if part_type == 0 {
            continue;
        }
        let start_lba = read_le_u32(mbr, base + 8).unwrap_or(0) as u64;
        let sectors = read_le_u32(mbr, base + 12).unwrap_or(0) as u64;
        if sectors == 0 && start_lba == 0 {
            continue;
        }
        if part_type == 0xEE {
            has_protective_ee = true;
        }
        let byte_size = sectors.saturating_mul(512).min(file_size.saturating_sub(start_lba.saturating_mul(512)));
        records.push(PartitionRecord {
            source: "MBR",
            index: idx + 1,
            type_code_or_guid: format!("0x{part_type:02X}"),
            name: None,
            start_lba,
            size_bytes: byte_size,
            is_efi_system: part_type == 0xEF,
        });
    }
    let has_mbr = !records.is_empty();
    (has_mbr, has_protective_ee, records)
}

fn parse_gpt_partitions(file: &mut File, file_size: u64) -> Result<(bool, Vec<PartitionRecord>), String> {
    for sector_size in [512u64, 4096u64] {
        if file_size < sector_size * 2 {
            continue;
        }
        let hdr = read_at_bounded(file, sector_size, 92, file_size)?;
        if hdr.len() < 92 || &hdr[0..8] != b"EFI PART" {
            continue;
        }
        let entries_lba = read_le_u64(&hdr, 72).unwrap_or(2);
        let num_entries = read_le_u32(&hdr, 80).unwrap_or(0).min(256) as usize;
        let entry_size = read_le_u32(&hdr, 84).unwrap_or(128) as usize;
        if entry_size < 128 || entry_size > 512 || num_entries == 0 {
            return Ok((true, Vec::new()));
        }
        let table_offset = entries_lba.saturating_mul(sector_size);
        let table_bytes = read_at_bounded(file, table_offset, num_entries * entry_size, file_size)?;
        let mut records = Vec::new();
        for idx in 0..num_entries {
            let off = idx * entry_size;
            let Some(entry) = table_bytes.get(off..off + entry_size) else {
                break;
            };
            if entry[0..16].iter().all(|&b| b == 0) {
                continue;
            }
            let type_guid = format_gpt_guid(&entry[0..16]).unwrap_or_default();
            let first_lba = read_le_u64(entry, 32).unwrap_or(0);
            let last_lba = read_le_u64(entry, 40).unwrap_or(0);
            if last_lba < first_lba {
                continue;
            }
            let size_bytes = last_lba
                .saturating_sub(first_lba)
                .saturating_add(1)
                .saturating_mul(sector_size);
            let raw_name = decode_utf16_le(&entry[56..128.min(entry_size)]).trim().to_string();
            records.push(PartitionRecord {
                source: "GPT",
                index: idx + 1,
                is_efi_system: type_guid.eq_ignore_ascii_case(ESP_GUID),
                type_code_or_guid: type_guid,
                name: if raw_name.is_empty() { None } else { Some(raw_name) },
                start_lba: first_lba,
                size_bytes,
            });
        }
        return Ok((true, records));
    }
    Ok((false, Vec::new()))
}

struct FatBpb {
    bytes_per_sector: u64,
    sectors_per_cluster: u64,
    reserved_sectors: u64,
    root_entry_count: u64,
    root_dir_start_sector: u64,
    data_start_sector: u64,
    fat_bits: u8,
    root_cluster: u32,
    total_clusters: u32,
}

fn parse_fat_bpb(boot: &[u8]) -> Option<FatBpb> {
    if boot.len() < 512 || boot[510] != 0x55 || boot[511] != 0xAA {
        return None;
    }
    let bps = read_le_u16(boot, 11)? as u64;
    if !matches!(bps, 512 | 1024 | 2048 | 4096) {
        return None;
    }
    let spc = boot[13] as u64;
    if spc == 0 || !spc.is_power_of_two() {
        return None;
    }
    let reserved = read_le_u16(boot, 14)? as u64;
    let num_fats = boot[16] as u64;
    if reserved == 0 || num_fats == 0 || num_fats > 4 {
        return None;
    }
    let root_entries = read_le_u16(boot, 17)? as u64;
    let total16 = read_le_u16(boot, 19)? as u64;
    let total32 = read_le_u32(boot, 32)? as u64;
    let total_sectors = if total16 != 0 { total16 } else { total32 };
    let fat16 = read_le_u16(boot, 22)? as u64;
    let fat32 = read_le_u32(boot, 36)? as u64;
    let spf = if fat16 != 0 { fat16 } else { fat32 };
    if spf == 0 {
        return None;
    }
    let root_dir_sectors = (root_entries * 32).div_ceil(bps);
    let root_dir_start_sector = reserved + num_fats * spf;
    let data_start_sector = root_dir_start_sector + root_dir_sectors;
    if total_sectors <= data_start_sector {
        return None;
    }
    let data_sectors = total_sectors - data_start_sector;
    let total_clusters = (data_sectors / spc) as u32;
    if total_clusters == 0 {
        return None;
    }
    let fat_bits = if fat16 == 0 && root_entries == 0 {
        32
    } else if total_clusters < 4085 {
        12
    } else if total_clusters < 65525 {
        16
    } else {
        32
    };
    let root_cluster = if fat_bits == 32 {
        read_le_u32(boot, 44).unwrap_or(2)
    } else {
        0
    };
    Some(FatBpb {
        bytes_per_sector: bps,
        sectors_per_cluster: spc,
        reserved_sectors: reserved,
        root_entry_count: root_entries,
        root_dir_start_sector,
        data_start_sector,
        fat_bits,
        root_cluster,
        total_clusters,
    })
}

fn fat_next_cluster(
    file: &mut File,
    base_offset: u64,
    file_size: u64,
    bpb: &FatBpb,
    cluster: u32,
) -> Option<u32> {
    if cluster < 2 || cluster >= bpb.total_clusters.saturating_add(2) {
        return None;
    }
    let fat_start = base_offset.saturating_add(bpb.reserved_sectors * bpb.bytes_per_sector);
    match bpb.fat_bits {
        32 => {
            let off = fat_start.saturating_add((cluster as u64) * 4);
            let bytes = read_at_bounded(file, off, 4, file_size).ok()?;
            let val = read_le_u32(&bytes, 0)? & 0x0FFF_FFFF;
            if val >= 0x0FFF_FFF8 || val < 2 { None } else { Some(val) }
        }
        16 => {
            let off = fat_start.saturating_add((cluster as u64) * 2);
            let bytes = read_at_bounded(file, off, 2, file_size).ok()?;
            let val = read_le_u16(&bytes, 0)? as u32;
            if val >= 0xFFF8 || val < 2 { None } else { Some(val) }
        }
        12 => {
            let byte_idx = (cluster as u64) + ((cluster as u64) / 2);
            let off = fat_start.saturating_add(byte_idx);
            let bytes = read_at_bounded(file, off, 2, file_size).ok()?;
            let raw = read_le_u16(&bytes, 0)? as u32;
            let val = if cluster & 1 == 1 { raw >> 4 } else { raw & 0x0FFF };
            if val >= 0x0FF8 || val < 2 { None } else { Some(val) }
        }
        _ => None,
    }
}

fn fat_read_cluster_chain(
    file: &mut File,
    base_offset: u64,
    file_size: u64,
    bpb: &FatBpb,
    start_cluster: u32,
    max_bytes: usize,
) -> Vec<u8> {
    let cluster_bytes = (bpb.sectors_per_cluster * bpb.bytes_per_sector) as usize;
    let mut out = Vec::new();
    let mut visited = HashSet::new();
    let mut current = Some(start_cluster);
    for _ in 0..MAX_FAT_CHAIN_STEPS {
        let Some(cl) = current else {
            break;
        };
        if cl < 2 || !visited.insert(cl) || out.len() >= max_bytes {
            break;
        }
        let sector = bpb.data_start_sector + (cl as u64 - 2) * bpb.sectors_per_cluster;
        let off = base_offset.saturating_add(sector * bpb.bytes_per_sector);
        let to_read = cluster_bytes.min(max_bytes - out.len());
        let Ok(chunk) = read_at_bounded(file, off, to_read, file_size) else {
            break;
        };
        if chunk.is_empty() {
            break;
        }
        out.extend_from_slice(&chunk);
        current = fat_next_cluster(file, base_offset, file_size, bpb, cl);
    }
    out
}

fn extract_lfn_fragment(entry: &[u8]) -> String {
    let mut units = Vec::with_capacity(13);
    for range in [1..11usize, 14..26usize, 28..32usize] {
        for pair in entry[range].chunks_exact(2) {
            let ch = u16::from_le_bytes([pair[0], pair[1]]);
            if ch == 0x0000 || ch == 0xFFFF {
                return String::from_utf16_lossy(&units);
            }
            units.push(ch);
        }
    }
    String::from_utf16_lossy(&units)
}

fn decode_short_83_name(entry: &[u8]) -> String {
    let stem = String::from_utf8_lossy(&entry[0..8]).trim_end().to_string();
    let ext = String::from_utf8_lossy(&entry[8..11]).trim_end().to_string();
    if ext.is_empty() {
        stem
    } else {
        format!("{stem}.{ext}")
    }
}

fn collect_fat_entries(
    file: &mut File,
    base_offset: u64,
    file_size: u64,
    observed: &mut Vec<ObservedFile>,
) -> bool {
    let Ok(boot) = read_at_bounded(file, base_offset, 512, file_size) else {
        return false;
    };
    let Some(bpb) = parse_fat_bpb(&boot) else {
        return false;
    };
    let mut queue: VecDeque<(String, u32, bool, usize)> = VecDeque::new();
    if bpb.fat_bits == 32 {
        queue.push_back((String::new(), bpb.root_cluster, false, 0));
    } else {
        queue.push_back((String::new(), 0, true, 0));
    }

    let mut visited_dirs = HashSet::new();
    let mut seen_count = 0usize;
    while let Some((prefix, start_cl, is_fixed_root, depth)) = queue.pop_front() {
        if depth > MAX_TREE_DEPTH || seen_count >= MAX_TREE_ENTRIES {
            break;
        }
        let dir_key = if is_fixed_root { u32::MAX } else { start_cl };
        if !visited_dirs.insert(dir_key) {
            continue;
        }
        let dir_bytes = if is_fixed_root {
            let root_off = base_offset.saturating_add(bpb.root_dir_start_sector * bpb.bytes_per_sector);
            let root_len = ((bpb.root_entry_count * 32) as usize).min(2 * 1024 * 1024);
            read_at_bounded(file, root_off, root_len, file_size).unwrap_or_default()
        } else {
            fat_read_cluster_chain(file, base_offset, file_size, &bpb, start_cl, 2 * 1024 * 1024)
        };

        let mut lfn_parts: Vec<(u8, String)> = Vec::new();
        for rec in dir_bytes.chunks_exact(32) {
            let first = rec[0];
            if first == 0x00 {
                break;
            }
            if first == 0xE5 {
                lfn_parts.clear();
                continue;
            }
            let attr = rec[11];
            if attr == 0x0F {
                let ord = first & 0x1F;
                lfn_parts.push((ord, extract_lfn_fragment(rec)));
                continue;
            }
            if attr & 0x08 != 0 {
                lfn_parts.clear();
                continue;
            }
            let name = if lfn_parts.is_empty() {
                decode_short_83_name(rec)
            } else {
                lfn_parts.sort_by_key(|(ord, _)| *ord);
                let joined: String = lfn_parts.iter().map(|(_, s)| s.as_str()).collect();
                lfn_parts.clear();
                joined
            };
            if name == "." || name == ".." || name.is_empty() {
                continue;
            }
            let full_path = if prefix.is_empty() {
                format!("/{name}")
            } else {
                format!("{prefix}/{name}")
            };
            let hi = read_le_u16(rec, 20).unwrap_or(0) as u32;
            let lo = read_le_u16(rec, 26).unwrap_or(0) as u32;
            let cluster = (hi << 16) | lo;
            let size = read_le_u32(rec, 28).unwrap_or(0) as u64;
            seen_count += 1;
            if attr & 0x10 != 0 {
                if cluster >= 2 && depth < MAX_TREE_DEPTH {
                    queue.push_back((full_path, cluster, false, depth + 1));
                }
            } else if cluster >= 2 || size == 0 {
                let byte_offset = if cluster >= 2 {
                    let sector = bpb.data_start_sector + (cluster as u64 - 2) * bpb.sectors_per_cluster;
                    base_offset.saturating_add(sector * bpb.bytes_per_sector)
                } else {
                    0
                };
                observed.push(ObservedFile {
                    normalized_path: full_path,
                    byte_offset,
                    byte_size: size,
                });
            }
            if seen_count >= MAX_TREE_ENTRIES {
                break;
            }
        }
    }
    true
}

fn decode_iso_name(raw: &[u8], joliet: bool) -> String {
    let mut decoded = if joliet {
        decode_utf16_be(raw)
    } else {
        String::from_utf8_lossy(raw).to_string()
    };
    if let Some(pos) = decoded.rfind(';') {
        if decoded[pos + 1..].chars().all(|c| c.is_ascii_digit()) {
            decoded.truncate(pos);
        }
    }
    decoded.trim_end_matches('.').to_string()
}

fn traverse_iso_tree(
    file: &mut File,
    file_size: u64,
    root_lba: u32,
    root_len: u32,
    joliet: bool,
    observed: &mut Vec<ObservedFile>,
) {
    let mut queue = VecDeque::from([(String::new(), root_lba, root_len, 0usize)]);
    let mut visited = HashSet::new();
    let mut count = 0usize;
    while let Some((prefix, lba, len, depth)) = queue.pop_front() {
        if depth > MAX_TREE_DEPTH || count >= MAX_TREE_ENTRIES || len == 0 {
            break;
        }
        if !visited.insert((lba, len)) {
            continue;
        }
        let read_len = (len as usize).min(4 * 1024 * 1024);
        let Ok(dir_bytes) = read_at_bounded(file, (lba as u64) * 2048, read_len, file_size) else {
            continue;
        };
        let mut pos = 0usize;
        while pos < dir_bytes.len() {
            let rec_len = dir_bytes[pos] as usize;
            if rec_len == 0 {
                let next_sector = ((pos / 2048) + 1) * 2048;
                if next_sector >= dir_bytes.len() {
                    break;
                }
                pos = next_sector;
                continue;
            }
            if rec_len < 34 || pos + rec_len > dir_bytes.len() {
                break;
            }
            let rec = &dir_bytes[pos..pos + rec_len];
            let ext_lba = read_le_u32(rec, 2).unwrap_or(0);
            let data_len = read_le_u32(rec, 10).unwrap_or(0);
            let flags = rec[25];
            let id_len = rec[32] as usize;
            if 33 + id_len <= rec.len() {
                let id_raw = &rec[33..33 + id_len];
                if id_raw != [0] && id_raw != [1] {
                    let name = decode_iso_name(id_raw, joliet);
                    if !name.is_empty() {
                        let full_path = if prefix.is_empty() {
                            format!("/{name}")
                        } else {
                            format!("{prefix}/{name}")
                        };
                        count += 1;
                        if flags & 0x02 != 0 {
                            if depth < MAX_TREE_DEPTH {
                                queue.push_back((full_path, ext_lba, data_len, depth + 1));
                            }
                        } else {
                            observed.push(ObservedFile {
                                normalized_path: full_path,
                                byte_offset: (ext_lba as u64) * 2048,
                                byte_size: data_len as u64,
                            });
                        }
                    }
                }
            }
            pos += rec_len;
            if count >= MAX_TREE_ENTRIES {
                break;
            }
        }
    }
}

fn platform_label(id: u8) -> &'static str {
    match id {
        0x00 => "BIOS-x86",
        0x01 => "PowerPC",
        0x02 => "Mac",
        0xEF => "UEFI",
        _ => "Unknown",
    }
}

fn parse_el_torito_catalog(
    file: &mut File,
    file_size: u64,
    catalog_lba: u32,
) -> Vec<ElToritoEntry> {
    let Ok(cat) = read_at_bounded(file, (catalog_lba as u64) * 2048, 2048, file_size) else {
        return Vec::new();
    };
    if cat.len() < 64 || cat[0] != 0x01 || cat[30] != 0x55 || cat[31] != 0xAA {
        return Vec::new();
    }
    let mut entries = Vec::new();
    let initial_platform = cat[1];
    entries.push(ElToritoEntry {
        platform_id: initial_platform,
        platform_label: platform_label(initial_platform).to_string(),
        bootable: cat[32] == 0x88,
        media_type: cat[33] & 0x0F,
        sector_count: read_le_u16(&cat, 38).unwrap_or(0),
        load_rba: read_le_u32(&cat, 40).unwrap_or(0),
    });

    let mut pos = 64usize;
    while pos + 32 <= cat.len() {
        let header_id = cat[pos];
        if header_id == 0x90 || header_id == 0x91 {
            let current_platform = cat[pos + 1];
            let sec_entries = read_le_u16(&cat, pos + 2).unwrap_or(0) as usize;
            pos += 32;
            for _ in 0..sec_entries {
                if pos + 32 > cat.len() {
                    break;
                }
                let e = &cat[pos..pos + 32];
                if e[0] == 0x88 || e[0] == 0x00 {
                    entries.push(ElToritoEntry {
                        platform_id: current_platform,
                        platform_label: platform_label(current_platform).to_string(),
                        bootable: e[0] == 0x88,
                        media_type: e[1] & 0x0F,
                        sector_count: read_le_u16(e, 6).unwrap_or(0),
                        load_rba: read_le_u32(e, 8).unwrap_or(0),
                    });
                }
                pos += 32;
            }
            if header_id == 0x91 {
                break;
            }
        } else {
            break;
        }
    }
    entries
}

fn inspect_iso_structures(
    file: &mut File,
    file_size: u64,
    observed: &mut Vec<ObservedFile>,
) -> (bool, bool, Vec<ElToritoEntry>) {
    if file_size < 17 * 2048 {
        return (false, false, Vec::new());
    }
    let mut has_iso9660 = false;
    let mut has_udf_anchor = false;
    let mut el_torito_entries = Vec::new();
    let mut pvd_root: Option<(u32, u32)> = None;
    let mut joliet_root: Option<(u32, u32)> = None;

    for sector in 16u64..=63u64 {
        let off = sector * 2048;
        let Ok(sec) = read_at_bounded(file, off, 2048, file_size) else {
            break;
        };
        if sec.len() < 2048 {
            break;
        }
        if &sec[1..6] == b"BEA01" || &sec[1..6] == b"NSR02" || &sec[1..6] == b"NSR03" {
            has_udf_anchor = true;
            continue;
        }
        if &sec[1..7] != b"CD001\x01" {
            if has_iso9660 {
                continue;
            }
            continue;
        }
        has_iso9660 = true;
        match sec[0] {
            0x00 => {
                if sec.get(7..30) == Some(b"EL TORITO SPECIFICATION") {
                    if let Some(cat_lba) = read_le_u32(&sec, 71) {
                        el_torito_entries.extend(parse_el_torito_catalog(file, file_size, cat_lba));
                    }
                }
            }
            0x01 => {
                if pvd_root.is_none() {
                    if let (Some(lba), Some(len)) = (read_le_u32(&sec, 158), read_le_u32(&sec, 166)) {
                        pvd_root = Some((lba, len));
                    }
                }
            }
            0x02 => {
                let esc = &sec[88..91];
                if esc == b"%/@" || esc == b"%/C" || esc == b"%/E" {
                    if let (Some(lba), Some(len)) = (read_le_u32(&sec, 158), read_le_u32(&sec, 166)) {
                        joliet_root = Some((lba, len));
                    }
                }
            }
            0xFF => break,
            _ => {}
        }
    }

    if let Some((lba, len)) = pvd_root {
        traverse_iso_tree(file, file_size, lba, len, false, observed);
    }
    if let Some((lba, len)) = joliet_root {
        traverse_iso_tree(file, file_size, lba, len, true, observed);
    }
    for entry in &el_torito_entries {
        if entry.platform_id == 0xEF && entry.load_rba > 0 {
            let efi_off = (entry.load_rba as u64) * 2048;
            if efi_off + 512 <= file_size {
                collect_fat_entries(file, efi_off, file_size, observed);
            }
        }
    }
    (has_iso9660, has_udf_anchor, el_torito_entries)
}

fn wim_arch_label(code: u32) -> &'static str {
    match code {
        0 => "x86",
        5 => "arm",
        6 => "ia64",
        9 => "x86_64",
        12 => "arm64",
        _ => "unknown",
    }
}

fn extract_xml_tag(block: &str, tag: &str) -> Option<String> {
    let open = format!("<{tag}>");
    let close = format!("</{tag}>");
    let start = block.find(&open)? + open.len();
    let end = block[start..].find(&close)? + start;
    let val = block[start..end].trim();
    if val.is_empty() { None } else { Some(val.to_string()) }
}

fn parse_wim_xml_entries(xml: &str) -> Vec<WimImageEntry> {
    let mut images = Vec::new();
    let mut cursor = 0usize;
    while let Some(rel_start) = xml[cursor..].find("<IMAGE") {
        let tag_start = cursor + rel_start;
        let Some(gt_rel) = xml[tag_start..].find('>') else {
            break;
        };
        let header_end = tag_start + gt_rel;
        let header = &xml[tag_start..header_end];
        let index_val = header
            .find("INDEX=\"")
            .and_then(|pos| {
                let s = &header[pos + 7..];
                s.find('"').and_then(|end| s[..end].parse::<u32>().ok())
            })
            .unwrap_or((images.len() + 1) as u32);
        let Some(end_rel) = xml[header_end..].find("</IMAGE>") else {
            break;
        };
        let block = &xml[header_end + 1..header_end + end_rel];
        let name = extract_xml_tag(block, "NAME");
        let arch_code = extract_xml_tag(block, "ARCH").and_then(|s| s.parse::<u32>().ok());
        let arch_label = arch_code.map(|c| wim_arch_label(c).to_string());
        let version = match (
            extract_xml_tag(block, "MAJOR"),
            extract_xml_tag(block, "MINOR"),
            extract_xml_tag(block, "BUILD"),
        ) {
            (Some(maj), Some(min), Some(bld)) => Some(format!("{maj}.{min}.{bld}")),
            _ => None,
        };
        images.push(WimImageEntry {
            index: index_val,
            name,
            architecture_code: arch_code,
            architecture_label: arch_label,
            edition_version: version,
        });
        cursor = header_end + end_rel + 8;
    }
    images
}

fn inspect_wim_at(
    file: &mut File,
    base_offset: u64,
    entry_size: u64,
    file_size: u64,
    source_path: &str,
) -> Option<WimHeaderMetadata> {
    let bound = base_offset.saturating_add(entry_size).min(file_size);
    if bound.saturating_sub(base_offset) < WIM_HEADER_SIZE {
        return None;
    }
    let hdr = read_at_bounded(file, base_offset, WIM_HEADER_SIZE as usize, bound).ok()?;
    if hdr.len() < WIM_HEADER_SIZE as usize {
        return None;
    }
    if !hdr.starts_with(b"MSWIM\0\0\0") && !hdr.starts_with(b"WLPWM\0\0\0") {
        return None;
    }
    let magic = String::from_utf8_lossy(&hdr[0..8]).trim_end_matches('\0').to_string();
    let header_size = read_le_u32(&hdr, 8).unwrap_or(0);
    let version_raw = read_le_u32(&hdr, 12).unwrap_or(0);
    let flags = read_le_u32(&hdr, 16).unwrap_or(0);
    let part_number = read_le_u16(&hdr, 40).unwrap_or(0);
    let total_parts = read_le_u16(&hdr, 42).unwrap_or(0);
    let image_count = read_le_u32(&hdr, 44).unwrap_or(0);
    let boot_index = read_le_u32(&hdr, 120).unwrap_or(0);
    let major = (version_raw >> 16) & 0xFFFF;
    let minor = (version_raw >> 8) & 0xFF;
    let version_label = format!("{major}.{minor}");
    let is_solid_esd = source_path.to_ascii_lowercase().ends_with(".esd")
        || version_raw == 0x0000_0E00
        || (flags & 0x2000_0000) != 0;

    let xml_size_flags = read_le_u64(&hdr, 72).unwrap_or(0);
    let xml_size = xml_size_flags & 0x00FF_FFFF_FFFF_FFFF;
    let xml_offset = read_le_u64(&hdr, 80).unwrap_or(0);
    let xml_orig_size = read_le_u64(&hdr, 88).unwrap_or(0);

    let (xml_status, images) = if xml_size == 0 || xml_offset == 0 {
        ("xml_absent".to_string(), Vec::new())
    } else if xml_size > MAX_WIM_XML_BYTES {
        ("xml_exceeds_read_cap".to_string(), Vec::new())
    } else if xml_offset.saturating_add(xml_size) > entry_size {
        ("xml_out_of_bounds_or_truncated".to_string(), Vec::new())
    } else if xml_orig_size != 0 && xml_orig_size != xml_size {
        ("xml_compressed_not_decoded".to_string(), Vec::new())
    } else {
        let abs_xml = base_offset.saturating_add(xml_offset);
        match read_at_bounded(file, abs_xml, xml_size as usize, bound) {
            Ok(raw_xml) if raw_xml.len() >= 2 => {
                let slice = if raw_xml.starts_with(&[0xFF, 0xFE]) {
                    &raw_xml[2..]
                } else {
                    &raw_xml[..]
                };
                let xml_text = decode_utf16_le(slice);
                if xml_text.contains("<WIM>") {
                    let parsed = parse_wim_xml_entries(&xml_text);
                    ("parsed_utf16le".to_string(), parsed)
                } else {
                    ("xml_unrecognized_encoding".to_string(), Vec::new())
                }
            }
            _ => ("xml_read_error".to_string(), Vec::new()),
        }
    };

    Some(WimHeaderMetadata {
        source_path: source_path.to_string(),
        magic,
        header_size,
        version_raw,
        version_label,
        flags,
        part_number,
        total_parts,
        image_count,
        boot_index,
        is_solid_esd,
        xml_status,
        images,
    })
}

fn check_dmg_koly(file: &mut File, file_size: u64) -> bool {
    if file_size < 512 {
        return false;
    }
    read_at_bounded(file, file_size - 512, 4, file_size)
        .is_ok_and(|bytes| bytes == b"koly")
}

pub fn inspect_image_artifact(path: impl AsRef<Path>) -> Result<ImageInspectionReceipt, String> {
    let path = path.as_ref();
    let identity = capture_source_identity(path)?;
    if identity.source_kind != "file_sha256" {
        return Err("InspectIt image inspection requires a regular non-symlink file".to_string());
    }

    let size_bytes = identity.size_bytes;
    let extension_hint = path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase());

    let mut file =
        File::open(&identity.canonical_path).map_err(|e| format!("cannot open image file: {e}"))?;

    let mut warnings = Vec::new();
    let mut observed_files: Vec<ObservedFile> = Vec::new();

    let head512 = read_at_bounded(&mut file, 0, 512, size_bytes)?;
    let (has_mbr, has_protective_ee, mbr_parts) = parse_mbr_partitions(&head512, size_bytes);
    let mbr_protective_only =
        has_mbr && mbr_parts.iter().all(|part| part.type_code_or_guid == "0xEE");
    let (has_gpt, gpt_parts) = parse_gpt_partitions(&mut file, size_bytes)?;
    let (has_iso9660, has_udf_anchor, el_torito_entries) =
        inspect_iso_structures(&mut file, size_bytes, &mut observed_files);
    let has_dmg_koly = check_dmg_koly(&mut file, size_bytes);
    let standalone_label = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("/");
    let standalone_wim = inspect_wim_at(&mut file, 0, size_bytes, size_bytes, standalone_label);

    let mut partitions = Vec::new();
    partitions.extend(gpt_parts);
    if !has_gpt || !has_protective_ee {
        partitions.extend(mbr_parts);
    } else {
        for p in mbr_parts {
            if p.type_code_or_guid != "0xEE" {
                partitions.push(p);
            }
        }
    }

    let mut raw_fat_found = false;
    if partitions.is_empty() && !has_iso9660 {
        raw_fat_found = collect_fat_entries(&mut file, 0, size_bytes, &mut observed_files);
    } else {
        for part in &partitions {
            let upper_type = part.type_code_or_guid.to_ascii_uppercase();
            let fat_candidate = part.is_efi_system
                || matches!(
                    upper_type.as_str(),
                    "0X01" | "0X04" | "0X06" | "0X0B" | "0X0C" | "0X0E" | "0XEF" | "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
                );
            if fat_candidate && part.start_lba > 0 {
                let offset = part.start_lba.saturating_mul(512);
                collect_fat_entries(&mut file, offset, size_bytes, &mut observed_files);
            }
        }
    }

    let container_type = if has_iso9660 || has_udf_anchor {
        "ISO"
    } else if has_dmg_koly {
        "DMG"
    } else if let Some(ref wim) = standalone_wim {
        if wim.is_solid_esd { "ESD" } else { "WIM" }
    } else if has_gpt || has_mbr || raw_fat_found {
        "IMG"
    } else {
        "UNKNOWN"
    };

    let is_hybrid_iso = has_iso9660 && (has_gpt || has_mbr);
    let mbr_boot_code_present = head512.len() >= 512
        && head512[510] == 0x55
        && head512[511] == 0xAA
        && head512[..440].iter().any(|byte| *byte != 0);

    let has_el_torito = !el_torito_entries.is_empty();
    let has_efi_system_partition = partitions.iter().any(|p| p.is_efi_system);
    let scheme = match (has_iso9660 || has_udf_anchor, has_gpt, has_mbr, has_el_torito, raw_fat_found) {
        (true, true, _, _, _) => "GPT_HYBRID_ISO",
        (true, false, true, _, _) => "MBR_HYBRID_ISO",
        (true, false, false, true, _) => "EL_TORITO",
        (true, false, false, false, _) => if has_udf_anchor { "UDF" } else { "ISO9660" },
        (false, true, _, _, _) => "GPT",
        (false, false, true, _, _) => "MBR",
        (false, false, false, _, true) => "RAW_FAT",
        _ => "NONE",
    };

    let mut efi_boot_x64 = false;
    let mut efi_boot_aa64 = false;
    let mut macos_boot_efi = false;
    let mut linux_kernel_paths = Vec::new();
    let mut linux_initrd_paths = Vec::new();
    let mut observed_boot_paths = Vec::new();
    let mut has_boot_wim = false;
    let mut has_install_wim = false;
    let mut has_install_esd = false;
    let mut has_split_wim = false;
    let mut fat32_single_file_limit_exceeded = false;
    let mut wim_headers = Vec::new();
    if let Some(wim) = standalone_wim {
        wim_headers.push(wim);
    }

    for obs in &observed_files {
        let lower = obs.normalized_path.to_ascii_lowercase();
        let file_name = lower.rsplit('/').next().unwrap_or("");
        if lower == "/efi/boot/bootx64.efi" {
            efi_boot_x64 = true;
            push_unique(&mut observed_boot_paths, obs.normalized_path.clone());
        } else if lower == "/efi/boot/bootaa64.efi" {
            efi_boot_aa64 = true;
            push_unique(&mut observed_boot_paths, obs.normalized_path.clone());
        } else if lower == "/system/library/coreservices/boot.efi" {
            macos_boot_efi = true;
            push_unique(&mut observed_boot_paths, obs.normalized_path.clone());
        } else if file_name.starts_with("vmlinuz") || file_name.starts_with("bzimage") {
            push_unique(&mut linux_kernel_paths, obs.normalized_path.clone());
            push_unique(&mut observed_boot_paths, obs.normalized_path.clone());
        } else if file_name.starts_with("initrd") || file_name.starts_with("initramfs") {
            push_unique(&mut linux_initrd_paths, obs.normalized_path.clone());
            push_unique(&mut observed_boot_paths, obs.normalized_path.clone());
        } else if lower == "/efi/microsoft/boot/bootmgfw.efi" || lower == "/efi/microsoft/boot/bcd" {
            push_unique(&mut observed_boot_paths, obs.normalized_path.clone());
        }

        if lower == "/sources/boot.wim" {
            has_boot_wim = true;
            if let Some(meta) = inspect_wim_at(&mut file, obs.byte_offset, obs.byte_size, size_bytes, &obs.normalized_path) {
                wim_headers.push(meta);
            }
        } else if lower == "/sources/install.wim" {
            has_install_wim = true;
            if obs.byte_size > FAT32_SINGLE_FILE_LIMIT_BYTES {
                fat32_single_file_limit_exceeded = true;
            }
            if let Some(meta) = inspect_wim_at(&mut file, obs.byte_offset, obs.byte_size, size_bytes, &obs.normalized_path) {
                wim_headers.push(meta);
            }
        } else if lower == "/sources/install.esd" {
            has_install_esd = true;
            if obs.byte_size > FAT32_SINGLE_FILE_LIMIT_BYTES {
                fat32_single_file_limit_exceeded = true;
            }
            if let Some(meta) = inspect_wim_at(&mut file, obs.byte_offset, obs.byte_size, size_bytes, &obs.normalized_path) {
                wim_headers.push(meta);
            }
        } else if lower.starts_with("/sources/install") && lower.ends_with(".swm") {
            has_split_wim = true;
        }
    }

    if has_udf_anchor && !has_iso9660 {
        warnings.push("Pure UDF filesystem detected without an ISO-9660 bridge tree; embedded payload listing requires a UDF reader.".to_string());
    }
    if fat32_single_file_limit_exceeded {
        warnings.push("install.wim/install.esd exceeds the 4 GiB FAT32 single-file limit; split-WIM, exFAT, or NTFS staging is required for FAT32 targets.".to_string());
    }
    if container_type == "UNKNOWN" {
        warnings.push("No ISO-9660, El Torito, GPT, MBR, FAT, DMG koly, or MSWIM container header was recognized.".to_string());
    }

    Ok(ImageInspectionReceipt {
        schema: "phoenix_key.image_inspection.v1",
        canonical_path: identity.canonical_path,
        size_bytes,
        sha256: identity.sha256,
        container_type: container_type.to_string(),
        extension_hint,
        is_hybrid_iso,
        partition_layout: PartitionLayoutSummary {
            scheme: scheme.to_string(),
            has_mbr,
            mbr_boot_code_present,
            mbr_protective_only,
            has_gpt,
            has_el_torito,
            has_udf_anchor,
            has_efi_system_partition,
            partitions,
            el_torito_entries,
        },
        boot_artifacts: BootArtifactsSummary {
            efi_boot_x64,
            efi_boot_aa64,
            linux_kernel_paths,
            linux_initrd_paths,
            macos_boot_efi,
            observed_boot_paths,
        },
        windows_media: WindowsMediaSummary {
            has_boot_wim,
            has_install_wim,
            has_install_esd,
            has_split_wim,
            fat32_single_file_limit_exceeded,
            wim_headers,
        },
        read_only: true,
        static_inspection_only: true,
        bootability_proven: false,
        warnings,
    })
}


/// Whether a byte-for-byte copy of an inspected image onto a whole USB drive
/// has the on-disk structures firmware looks for. This is a static layout
/// check only: it never claims the resulting drive will boot.
#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct RawWriteAssessment {
    pub schema: &'static str,
    pub container_type: String,
    pub scheme: String,
    pub raw_write_allowed: bool,
    pub media_family: &'static str,
    pub bios_boot_structures: Vec<String>,
    pub uefi_boot_structures: Vec<String>,
    pub efi_loaders_observed: Vec<String>,
    pub optical_el_torito_platforms: Vec<String>,
    pub linux_kernel_observed: bool,
    pub refusal_reason: Option<String>,
    pub notes: Vec<String>,
    pub bootability_claim: &'static str,
}

pub fn assess_raw_write_compatibility(report: &ImageInspectionReceipt) -> RawWriteAssessment {
    let layout = &report.partition_layout;
    let artifacts = &report.boot_artifacts;
    let windows = &report.windows_media;

    // USB firmware reads LBA 0 and the partition table. El Torito entries
    // only matter for optical media, so they are reported as context.
    let mut bios = Vec::new();
    if layout.mbr_boot_code_present && !layout.mbr_protective_only && layout.has_mbr {
        bios.push("MBR boot code with a non-protective partition table at LBA 0".to_string());
    } else if layout.mbr_boot_code_present {
        bios.push("MBR boot code at LBA 0".to_string());
    }

    let mut uefi = Vec::new();
    if layout.has_efi_system_partition {
        uefi.push("EFI system partition in the partition table".to_string());
    }
    let mut optical_el_torito = Vec::new();
    for entry in layout.el_torito_entries.iter().filter(|entry| entry.bootable) {
        push_unique(&mut optical_el_torito, entry.platform_label.clone());
    }
    let mut efi_loaders = Vec::new();
    if artifacts.efi_boot_x64 {
        efi_loaders.push("/EFI/BOOT/BOOTX64.EFI".to_string());
    }
    if artifacts.efi_boot_aa64 {
        efi_loaders.push("/EFI/BOOT/BOOTAA64.EFI".to_string());
    }

    // In a plain disk image (no ISO-9660 tree) a loader can only have been read
    // from a FAT partition, which UEFI firmware starts via the removable-media
    // fallback path even when the partition is not typed as an ESP.
    if uefi.is_empty() && report.container_type == "IMG" && !efi_loaders.is_empty() {
        uefi.push("FAT partition with the removable-media /EFI/BOOT loader".to_string());
    }

    let linux_kernel_observed = !artifacts.linux_kernel_paths.is_empty();
    let is_windows_media = windows.has_boot_wim
        || windows.has_install_wim
        || windows.has_install_esd
        || windows.has_split_wim;
    let media_family = if is_windows_media {
        "windows_installer"
    } else if artifacts.macos_boot_efi {
        "macos"
    } else if linux_kernel_observed {
        "linux"
    } else {
        "unclassified"
    };

    let has_partition_table = layout.has_mbr || layout.has_gpt;
    let mut notes = Vec::new();
    let refusal_reason = match report.container_type.as_str() {
        "ISO" if !has_partition_table => Some(if is_windows_media {
            "This is a Windows installer ISO without a USB partition table. A raw copy will not start from USB; use Windows installation media creation instead.".to_string()
        } else {
            "This ISO has no MBR or GPT partition table (it is not a hybrid ISO). Firmware does not boot a raw copy of it from USB.".to_string()
        }),
        "ISO" | "IMG" => None,
        "DMG" => Some(
            "Apple disk images are not raw disk images. Use the macOS installer workflow instead.".to_string(),
        ),
        "WIM" | "ESD" => Some(
            "A standalone Windows image file is not a bootable disk image.".to_string(),
        ),
        _ => Some(
            "No ISO-9660, MBR or GPT structures were found, so this is not a disk image.".to_string(),
        ),
    };
    let raw_write_allowed = refusal_reason.is_none();
    if raw_write_allowed {
        if bios.is_empty() && uefi.is_empty() {
            notes.push(
                "No BIOS or UEFI boot structure was observed. The copy is allowed but may only be useful as a data image."
                    .to_string(),
            );
        } else if uefi.is_empty() {
            notes.push("No EFI system partition was observed; expect legacy BIOS start only.".to_string());
        } else if bios.is_empty() {
            notes.push("No MBR boot code was observed; expect UEFI start only.".to_string());
        }
        if !uefi.is_empty() && efi_loaders.is_empty() {
            notes.push(
                "An EFI system partition exists but no /EFI/BOOT fallback loader was read from it."
                    .to_string(),
            );
        }
        if is_windows_media && report.container_type == "ISO" {
            notes.push(
                "Windows installer content was detected. A raw copy keeps the image's own layout; Windows installation media creation is the supported path."
                    .to_string(),
            );
        }
    }

    RawWriteAssessment {
        schema: "bws.raw-write-compatibility/v1",
        container_type: report.container_type.clone(),
        scheme: layout.scheme.clone(),
        raw_write_allowed,
        media_family,
        bios_boot_structures: bios,
        uefi_boot_structures: uefi,
        efi_loaders_observed: efi_loaders,
        optical_el_torito_platforms: optical_el_torito,
        linux_kernel_observed,
        refusal_reason,
        notes,
        bootability_claim: "none",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};


    fn receipt_for_assessment(
        container: &str,
        has_mbr: bool,
        has_gpt: bool,
        el_torito: &[u8],
    ) -> ImageInspectionReceipt {
        ImageInspectionReceipt {
            schema: "test",
            canonical_path: "/x.iso".to_string(),
            size_bytes: 4096,
            sha256: "0".repeat(64),
            container_type: container.to_string(),
            extension_hint: None,
            is_hybrid_iso: container == "ISO" && (has_mbr || has_gpt),
            partition_layout: PartitionLayoutSummary {
                scheme: "TEST".to_string(),
                has_mbr,
                mbr_boot_code_present: has_mbr,
                mbr_protective_only: false,
                has_gpt,
                has_el_torito: !el_torito.is_empty(),
                has_udf_anchor: false,
                has_efi_system_partition: false,
                partitions: Vec::new(),
                el_torito_entries: el_torito
                    .iter()
                    .map(|platform| ElToritoEntry {
                        platform_id: *platform,
                        platform_label: platform_label(*platform).to_string(),
                        bootable: true,
                        media_type: 0,
                        load_rba: 20,
                        sector_count: 4,
                    })
                    .collect(),
            },
            boot_artifacts: BootArtifactsSummary {
                efi_boot_x64: false,
                efi_boot_aa64: false,
                linux_kernel_paths: Vec::new(),
                linux_initrd_paths: Vec::new(),
                macos_boot_efi: false,
                observed_boot_paths: Vec::new(),
            },
            windows_media: WindowsMediaSummary {
                has_boot_wim: false,
                has_install_wim: false,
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
    fn raw_write_allows_hybrid_linux_iso_with_bios_and_uefi() {
        let mut report = receipt_for_assessment("ISO", true, false, &[0x00, 0xEF]);
        report.partition_layout.has_efi_system_partition = true;
        report.boot_artifacts.linux_kernel_paths.push("/casper/vmlinuz".to_string());
        report.boot_artifacts.efi_boot_x64 = true;
        let assessment = assess_raw_write_compatibility(&report);
        assert!(assessment.raw_write_allowed);
        assert_eq!(assessment.media_family, "linux");
        assert_eq!(assessment.bios_boot_structures.len(), 1);
        assert_eq!(assessment.uefi_boot_structures.len(), 1);
        assert_eq!(assessment.efi_loaders_observed, vec!["/EFI/BOOT/BOOTX64.EFI".to_string()]);
        assert_eq!(assessment.optical_el_torito_platforms, vec!["BIOS-x86", "UEFI"]);
        assert!(assessment.notes.is_empty(), "{:?}", assessment.notes);
        assert_eq!(assessment.bootability_claim, "none");
    }

    #[test]
    fn raw_write_refuses_el_torito_only_iso() {
        let report = receipt_for_assessment("ISO", false, false, &[0x00, 0xEF]);
        let assessment = assess_raw_write_compatibility(&report);
        assert!(!assessment.raw_write_allowed);
        assert!(assessment.refusal_reason.unwrap().contains("not a hybrid ISO"));
    }

    #[test]
    fn raw_write_refuses_windows_installer_iso_and_points_to_media_creation() {
        let mut report = receipt_for_assessment("ISO", false, false, &[0x00, 0xEF]);
        report.windows_media.has_install_wim = true;
        let assessment = assess_raw_write_compatibility(&report);
        assert!(!assessment.raw_write_allowed);
        assert_eq!(assessment.media_family, "windows_installer");
        assert!(assessment
            .refusal_reason
            .unwrap()
            .contains("Windows installation media creation"));
    }

    #[test]
    fn raw_write_refuses_dmg_wim_and_unknown() {
        for container in ["DMG", "WIM", "ESD", "UNKNOWN"] {
            let report = receipt_for_assessment(container, false, false, &[]);
            assert!(
                !assess_raw_write_compatibility(&report).raw_write_allowed,
                "{container} must be refused"
            );
        }
    }

    #[test]
    fn raw_write_counts_fat_loader_in_plain_disk_image_as_uefi() {
        let mut report = receipt_for_assessment("IMG", true, true, &[]);
        report.partition_layout.mbr_boot_code_present = false;
        report.partition_layout.mbr_protective_only = true;
        report.boot_artifacts.efi_boot_x64 = true;
        report.windows_media.has_boot_wim = true;
        let assessment = assess_raw_write_compatibility(&report);
        assert!(assessment.raw_write_allowed);
        assert_eq!(assessment.uefi_boot_structures.len(), 1);
        assert_eq!(assessment.media_family, "windows_installer");
        assert_eq!(assessment.notes, vec!["No MBR boot code was observed; expect UEFI start only.".to_string()]);
    }

    #[test]
    fn raw_write_notes_missing_firmware_paths() {
        let gpt_only = receipt_for_assessment("IMG", false, true, &[]);
        let assessment = assess_raw_write_compatibility(&gpt_only);
        assert!(assessment.raw_write_allowed);
        assert!(assessment.notes[0].contains("No BIOS or UEFI boot structure"));

        let bios_only = receipt_for_assessment("ISO", true, false, &[0x00]);
        let assessment = assess_raw_write_compatibility(&bios_only);
        assert!(assessment.notes[0].contains("legacy BIOS start only"));

        let mut protective = receipt_for_assessment("ISO", true, true, &[0xEF]);
        protective.partition_layout.mbr_boot_code_present = false;
        protective.partition_layout.mbr_protective_only = true;
        protective.partition_layout.has_efi_system_partition = true;
        let assessment = assess_raw_write_compatibility(&protective);
        assert!(assessment.bios_boot_structures.is_empty());
        assert!(assessment.notes.iter().any(|note| note.contains("UEFI start only")));
    }

    fn temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "phoenix-inspectit-{label}-{}-{}",
            std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn build_synthetic_wim(image_name: &str, arch_code: u32) -> Vec<u8> {
        let xml_text = format!(
            "<WIM><IMAGE INDEX=\"1\"><NAME>{image_name}</NAME><WINDOWS><ARCH>{arch_code}</ARCH><VERSION><MAJOR>10</MAJOR><MINOR>0</MINOR><BUILD>26100</BUILD></VERSION></WINDOWS></IMAGE></WIM>"
        );
        let mut xml_bytes: Vec<u8> = Vec::with_capacity(2 + xml_text.len() * 2);
        xml_bytes.extend_from_slice(&[0xFF, 0xFE]);
        for u in xml_text.encode_utf16() {
            xml_bytes.extend_from_slice(&u.to_le_bytes());
        }
        let xml_offset = 208u64;
        let xml_size = xml_bytes.len() as u64;

        let mut hdr = vec![0u8; 208 + xml_bytes.len()];
        hdr[0..8].copy_from_slice(b"MSWIM\0\0\0");
        hdr[8..12].copy_from_slice(&208u32.to_le_bytes());
        hdr[12..16].copy_from_slice(&0x0001_0D00u32.to_le_bytes());
        hdr[16..20].copy_from_slice(&0x0004_0000u32.to_le_bytes());
        hdr[40..42].copy_from_slice(&1u16.to_le_bytes());
        hdr[42..44].copy_from_slice(&1u16.to_le_bytes());
        hdr[44..48].copy_from_slice(&1u32.to_le_bytes());
        hdr[72..80].copy_from_slice(&xml_size.to_le_bytes());
        hdr[80..88].copy_from_slice(&xml_offset.to_le_bytes());
        hdr[88..96].copy_from_slice(&xml_size.to_le_bytes());
        hdr[120..124].copy_from_slice(&1u32.to_le_bytes());
        hdr[208..].copy_from_slice(&xml_bytes);
        hdr
    }

    fn push_iso_dir_record(
        buf: &mut Vec<u8>,
        name: &[u8],
        extent_lba: u32,
        data_len: u32,
        is_dir: bool,
    ) {
        let len = 33 + name.len() + if name.len() % 2 == 0 { 1 } else { 0 };
        let start = buf.len();
        buf.resize(start + len, 0);
        let rec = &mut buf[start..start + len];
        rec[0] = len as u8;
        rec[2..6].copy_from_slice(&extent_lba.to_le_bytes());
        rec[6..10].copy_from_slice(&extent_lba.to_be_bytes());
        rec[10..14].copy_from_slice(&data_len.to_le_bytes());
        rec[14..18].copy_from_slice(&data_len.to_be_bytes());
        rec[25] = if is_dir { 0x02 } else { 0x00 };
        rec[32] = name.len() as u8;
        rec[33..33 + name.len()].copy_from_slice(name);
    }

    fn write_iso_root_record(slot: &mut [u8], extent_lba: u32, data_len: u32) {
        slot[0] = 34;
        slot[2..6].copy_from_slice(&extent_lba.to_le_bytes());
        slot[6..10].copy_from_slice(&extent_lba.to_be_bytes());
        slot[10..14].copy_from_slice(&data_len.to_le_bytes());
        slot[14..18].copy_from_slice(&data_len.to_be_bytes());
        slot[25] = 0x02;
        slot[32] = 1;
        slot[33] = 0;
    }

    #[test]
    fn inspects_synthetic_iso_with_el_torito_efi_and_wim_metadata() {
        let dir = temp_dir("iso-wim");
        let iso_path = dir.join("win11_synthetic.iso");
        let wim = build_synthetic_wim("Windows 11 Pro", 9);

        // Layout in 2048-byte sectors:
        // 16: PVD, 17: El Torito BR, 18: Terminator, 19: El Torito Catalog
        // 20: Root dir, 21: /EFI dir, 22: /EFI/BOOT dir, 23: BOOTX64.EFI
        // 24: /sources dir, 25..26: install.wim
        let total_sectors = 28usize;
        let mut img = vec![0u8; total_sectors * 2048];

        // PVD @ 16
        let pvd = &mut img[16 * 2048..17 * 2048];
        pvd[0] = 0x01;
        pvd[1..7].copy_from_slice(b"CD001\x01");
        write_iso_root_record(&mut pvd[156..190], 20, 2048);

        // El Torito Boot Record @ 17
        let br = &mut img[17 * 2048..18 * 2048];
        br[0] = 0x00;
        br[1..7].copy_from_slice(b"CD001\x01");
        br[7..30].copy_from_slice(b"EL TORITO SPECIFICATION");
        br[71..75].copy_from_slice(&19u32.to_le_bytes());

        // Terminator @ 18
        let term = &mut img[18 * 2048..19 * 2048];
        term[0] = 0xFF;
        term[1..7].copy_from_slice(b"CD001\x01");

        // Boot catalog @ 19 (BIOS default + UEFI section)
        let cat = &mut img[19 * 2048..20 * 2048];
        cat[0] = 0x01;
        cat[1] = 0x00;
        cat[30] = 0x55;
        cat[31] = 0xAA;
        cat[32] = 0x88;
        cat[38..40].copy_from_slice(&4u16.to_le_bytes());
        cat[40..44].copy_from_slice(&10u32.to_le_bytes());
        cat[64] = 0x91;
        cat[65] = 0xEF;
        cat[66..68].copy_from_slice(&1u16.to_le_bytes());
        cat[96] = 0x88;
        cat[102..104].copy_from_slice(&8u16.to_le_bytes());
        cat[104..108].copy_from_slice(&23u32.to_le_bytes());

        let mut root_dir = Vec::new();
        push_iso_dir_record(&mut root_dir, &[0], 20, 2048, true);
        push_iso_dir_record(&mut root_dir, b"EFI", 21, 2048, true);
        push_iso_dir_record(&mut root_dir, b"sources", 24, 2048, true);
        img[20 * 2048..20 * 2048 + root_dir.len()].copy_from_slice(&root_dir);

        let mut efi_dir = Vec::new();
        push_iso_dir_record(&mut efi_dir, &[0], 21, 2048, true);
        push_iso_dir_record(&mut efi_dir, b"BOOT", 22, 2048, true);
        img[21 * 2048..21 * 2048 + efi_dir.len()].copy_from_slice(&efi_dir);

        let mut boot_dir = Vec::new();
        push_iso_dir_record(&mut boot_dir, &[0], 22, 2048, true);
        push_iso_dir_record(&mut boot_dir, b"BOOTX64.EFI;1", 23, 64, false);
        img[22 * 2048..22 * 2048 + boot_dir.len()].copy_from_slice(&boot_dir);

        let mut src_dir = Vec::new();
        push_iso_dir_record(&mut src_dir, &[0], 24, 2048, true);
        push_iso_dir_record(&mut src_dir, b"install.wim;1", 25, wim.len() as u32, false);
        img[24 * 2048..24 * 2048 + src_dir.len()].copy_from_slice(&src_dir);
        img[25 * 2048..25 * 2048 + wim.len()].copy_from_slice(&wim);

        fs::write(&iso_path, &img).unwrap();
        let receipt = inspect_image_artifact(&iso_path).unwrap();

        assert_eq!(receipt.schema, "phoenix_key.image_inspection.v1");
        assert_eq!(receipt.container_type, "ISO");
        assert_eq!(receipt.partition_layout.scheme, "EL_TORITO");
        assert!(receipt.partition_layout.has_el_torito);
        assert_eq!(receipt.partition_layout.el_torito_entries.len(), 2);
        assert!(receipt.boot_artifacts.efi_boot_x64);
        assert!(receipt.windows_media.has_install_wim);
        assert_eq!(receipt.windows_media.wim_headers.len(), 1);
        assert_eq!(receipt.windows_media.wim_headers[0].image_count, 1);
        assert_eq!(
            receipt.windows_media.wim_headers[0].images[0].name.as_deref(),
            Some("Windows 11 Pro")
        );
        assert_eq!(
            receipt.windows_media.wim_headers[0].images[0]
                .architecture_label
                .as_deref(),
            Some("x86_64")
        );
        assert!(receipt.read_only);
        assert!(receipt.static_inspection_only);
        assert!(!receipt.bootability_proven);

        fs::remove_dir_all(&dir).unwrap();
    }

    fn write_fat_dir_entry(
        slot: &mut [u8],
        name83: &[u8; 11],
        attr: u8,
        cluster: u32,
        size: u32,
    ) {
        slot[0..11].copy_from_slice(name83);
        slot[11] = attr;
        slot[20..22].copy_from_slice(&((cluster >> 16) as u16).to_le_bytes());
        slot[26..28].copy_from_slice(&(cluster as u16).to_le_bytes());
        slot[28..32].copy_from_slice(&size.to_le_bytes());
    }

    #[test]
    fn inspects_synthetic_gpt_fat32_esp_with_efi_linux_and_macos_markers() {
        let dir = temp_dir("gpt-fat");
        let img_path = dir.join("disk.img");

        // 128 sectors (64 KiB) raw image:
        // LBA 0: protective MBR
        // LBA 1: GPT header (entries @ LBA 2)
        // LBA 2..33: GPT entries -> partition 1 starts LBA 34..127 (94 sectors)
        let mut disk = vec![0u8; 128 * 512];
        // Protective MBR
        disk[446 + 4] = 0xEE;
        disk[446 + 8..446 + 12].copy_from_slice(&1u32.to_le_bytes());
        disk[446 + 12..446 + 16].copy_from_slice(&127u32.to_le_bytes());
        disk[510] = 0x55;
        disk[511] = 0xAA;

        // GPT Header @ LBA 1
        let gpt = &mut disk[512..1024];
        gpt[0..8].copy_from_slice(b"EFI PART");
        gpt[72..80].copy_from_slice(&2u64.to_le_bytes());
        gpt[80..84].copy_from_slice(&4u32.to_le_bytes());
        gpt[84..88].copy_from_slice(&128u32.to_le_bytes());

        // GPT Entry 0 @ LBA 2: ESP GUID C12A7328-F81F-11D2-BA4B-00A0C93EC93B
        let ent = &mut disk[1024..1152];
        ent[0..16].copy_from_slice(&[
            0x28, 0x73, 0x2A, 0xC1, 0x1F, 0xF8, 0xD2, 0x11,
            0xBA, 0x4B, 0x00, 0xA0, 0xC9, 0x3E, 0xC9, 0x3B,
        ]);
        ent[32..40].copy_from_slice(&34u64.to_le_bytes());
        ent[40..48].copy_from_slice(&127u64.to_le_bytes());

        // Minimal FAT12 filesystem inside partition starting at LBA 34 (offset 34*512)
        // Reserved = 1, NumFATs = 1, SectorsPerFat = 1, RootEntries = 32 (2 sectors), Data start = sec 4 (rel)
        let pbase = 34 * 512;
        let bpb = &mut disk[pbase..pbase + 512];
        bpb[11..13].copy_from_slice(&512u16.to_le_bytes());
        bpb[13] = 1; // 1 sector per cluster
        bpb[14..16].copy_from_slice(&1u16.to_le_bytes());
        bpb[16] = 1;
        bpb[17..19].copy_from_slice(&32u16.to_le_bytes());
        bpb[19..21].copy_from_slice(&94u16.to_le_bytes());
        bpb[22..24].copy_from_slice(&1u16.to_le_bytes());
        bpb[510] = 0x55;
        bpb[511] = 0xAA;

        // Root dir @ pbase + 2*512 (sec 2): EFI (cl 2), boot (cl 4), System (cl 5)
        let root = &mut disk[pbase + 2 * 512..pbase + 3 * 512];
        write_fat_dir_entry(&mut root[0..32], b"EFI        ", 0x10, 2, 0);
        write_fat_dir_entry(&mut root[32..64], b"BOOT       ", 0x10, 4, 0);
        write_fat_dir_entry(&mut root[64..96], b"SYSTEM     ", 0x10, 5, 0);

        // Data start = rel sec 4 => cluster C is at rel sec 4 + (C - 2)
        // cl 2 (sec 4): BOOT -> cl 3
        write_fat_dir_entry(
            &mut disk[pbase + 4 * 512..pbase + 4 * 512 + 32],
            b"BOOT       ",
            0x10,
            3,
            0,
        );
        // cl 3 (sec 5): BOOTX64.EFI + BOOTAA64.EFI
        write_fat_dir_entry(
            &mut disk[pbase + 5 * 512..pbase + 5 * 512 + 32],
            b"BOOTX64 EFI",
            0x20,
            8,
            16,
        );
        write_fat_dir_entry(
            &mut disk[pbase + 5 * 512 + 32..pbase + 5 * 512 + 64],
            b"BOOTAA64EFI",
            0x20,
            8,
            16,
        );
        // cl 4 (sec 6): vmlinuz + initrd.img
        write_fat_dir_entry(
            &mut disk[pbase + 6 * 512..pbase + 6 * 512 + 32],
            b"VMLINUZ    ",
            0x20,
            8,
            16,
        );
        write_fat_dir_entry(
            &mut disk[pbase + 6 * 512 + 32..pbase + 6 * 512 + 64],
            b"INITRD  IMG",
            0x20,
            8,
            16,
        );
        // cl 5 (sec 7): Library -> cl 6 -> CoreServices -> cl 7 -> boot.efi
        write_fat_dir_entry(
            &mut disk[pbase + 7 * 512..pbase + 7 * 512 + 32],
            b"LIBRARY    ",
            0x10,
            6,
            0,
        );
        write_fat_dir_entry(
            &mut disk[pbase + 8 * 512..pbase + 8 * 512 + 32],
            b"CORESERVICE",
            0x10,
            7,
            0,
        );
        write_fat_dir_entry(
            &mut disk[pbase + 9 * 512..pbase + 9 * 512 + 32],
            b"BOOT    EFI",
            0x20,
            8,
            16,
        );

        // Make sure CORESERVICES uses LFN so exact "/System/Library/CoreServices/boot.efi" is tested cleanly!
        // LFN entry for "CoreServices" at sec 8 before short entry:
        let mut sec8 = vec![0u8; 512];
        sec8[0] = 0x41; // last LFN seq=1
        let name_utf16: Vec<u16> = "CoreServices".encode_utf16().collect();
        let mut padded = [0xFFFFu16; 13];
        for (i, &c) in name_utf16.iter().enumerate() {
            padded[i] = c;
        }
        padded[name_utf16.len()] = 0x0000;
        let offsets = [1usize, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30];
        for (i, &off) in offsets.iter().enumerate() {
            sec8[off..off + 2].copy_from_slice(&padded[i].to_le_bytes());
        }
        sec8[11] = 0x0F;
        write_fat_dir_entry(&mut sec8[32..64], b"CORESERVICE", 0x10, 7, 0);
        disk[pbase + 8 * 512..pbase + 9 * 512].copy_from_slice(&sec8);

        fs::write(&img_path, &disk).unwrap();
        let receipt = inspect_image_artifact(&img_path).unwrap();

        assert_eq!(receipt.container_type, "IMG");
        assert_eq!(receipt.partition_layout.scheme, "GPT");
        assert!(receipt.partition_layout.has_gpt);
        assert!(receipt.partition_layout.has_efi_system_partition);
        assert!(receipt.boot_artifacts.efi_boot_x64);
        assert!(receipt.boot_artifacts.efi_boot_aa64);
        assert_eq!(receipt.boot_artifacts.linux_kernel_paths.len(), 1);
        assert_eq!(receipt.boot_artifacts.linux_initrd_paths.len(), 1);
        assert!(receipt.boot_artifacts.macos_boot_efi);
        assert!(!receipt.bootability_proven);

        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn inspects_dmg_koly_and_rejects_directories_missing_and_symlinks() {
        let dir = temp_dir("dmg-neg");
        let dmg_path = dir.join("macos.dmg");
        let mut dmg = vec![0u8; 1024];
        dmg[512..516].copy_from_slice(b"koly");
        fs::write(&dmg_path, &dmg).unwrap();

        let receipt = inspect_image_artifact(&dmg_path).unwrap();
        assert_eq!(receipt.container_type, "DMG");
        assert!(!receipt.bootability_proven);

        let bad_path = dir.join("garbage.iso");
        fs::write(&bad_path, b"not an iso").unwrap();
        let bad = inspect_image_artifact(&bad_path).unwrap();
        assert_eq!(bad.container_type, "UNKNOWN");
        assert_eq!(bad.extension_hint.as_deref(), Some("iso"));
        assert!(!bad.bootability_proven);
        assert!(!bad.warnings.is_empty());

        assert!(inspect_image_artifact(&dir).is_err());
        assert!(inspect_image_artifact(dir.join("missing.iso")).is_err());

        #[cfg(unix)]
        {
            let link = dir.join("sym.dmg");
            std::os::unix::fs::symlink(&dmg_path, &link).unwrap();
            assert!(inspect_image_artifact(&link).is_err());
        }

        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn handles_truncated_or_compressed_wim_xml_truthfully() {
        let dir = temp_dir("wim-trunc");
        let esd_path = dir.join("install.esd");
        let mut esd = build_synthetic_wim("Windows 11", 12);
        // Set real solid ESD version (0x00000E00), solid flag, and mismatched original XML size
        esd[12..16].copy_from_slice(&0x0000_0E00u32.to_le_bytes());
        esd[16..20].copy_from_slice(&0x2000_0000u32.to_le_bytes());
        esd[88..96].copy_from_slice(&999_999u64.to_le_bytes());
        fs::write(&esd_path, &esd).unwrap();

        let receipt = inspect_image_artifact(&esd_path).unwrap();
        assert_eq!(receipt.container_type, "ESD");
        assert_eq!(receipt.windows_media.wim_headers.len(), 1);
        assert_eq!(receipt.windows_media.wim_headers[0].xml_status, "xml_compressed_not_decoded");
        assert!(receipt.windows_media.wim_headers[0].images.is_empty());

        fs::remove_dir_all(&dir).unwrap();
    }
}
