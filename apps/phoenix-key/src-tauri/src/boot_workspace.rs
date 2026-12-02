use serde::Serialize;
use std::{fs::{self, File}, io::{Read, Seek, SeekFrom}, path::{Component, Path, PathBuf}};

pub const OCLP_REVISION: &str = "f40057a5292f4804b51bcfe78d5047c7302a6434";
pub const OCLP_VERSION: &str = "2.5.1";
// Derived from SupportedSMBIOS at the pinned upstream revision.
// See docs/third-party/OCLP-2.5.1-LICENSE.txt.
pub const MODELS: &[&str] = &[
    "MacBook5,1",
    "MacBook5,2",
    "MacBook6,1",
    "MacBook7,1",
    "MacBook8,1",
    "MacBook9,1",
    "MacBook10,1",
    "MacBookAir2,1",
    "MacBookAir3,1",
    "MacBookAir3,2",
    "MacBookAir4,1",
    "MacBookAir4,2",
    "MacBookAir5,1",
    "MacBookAir5,2",
    "MacBookAir6,1",
    "MacBookAir6,2",
    "MacBookAir7,1",
    "MacBookAir7,2",
    "MacBookPro4,1",
    "MacBookPro5,1",
    "MacBookPro5,2",
    "MacBookPro5,3",
    "MacBookPro5,4",
    "MacBookPro5,5",
    "MacBookPro6,1",
    "MacBookPro6,2",
    "MacBookPro7,1",
    "MacBookPro8,1",
    "MacBookPro8,2",
    "MacBookPro8,3",
    "MacBookPro9,1",
    "MacBookPro9,2",
    "MacBookPro10,1",
    "MacBookPro10,2",
    "MacBookPro11,1",
    "MacBookPro11,2",
    "MacBookPro11,3",
    "MacBookPro11,4",
    "MacBookPro11,5",
    "MacBookPro12,1",
    "MacBookPro13,1",
    "MacBookPro13,2",
    "MacBookPro13,3",
    "MacBookPro14,1",
    "MacBookPro14,2",
    "MacBookPro14,3",
    "Macmini3,1",
    "Macmini4,1",
    "Macmini5,1",
    "Macmini5,2",
    "Macmini5,3",
    "Macmini6,1",
    "Macmini6,2",
    "Macmini7,1",
    "iMac7,1",
    "iMac8,1",
    "iMac9,1",
    "iMac10,1",
    "iMac11,1",
    "iMac11,2",
    "iMac11,3",
    "iMac12,1",
    "iMac12,2",
    "iMac13,1",
    "iMac13,2",
    "iMac13,3",
    "iMac14,1",
    "iMac14,2",
    "iMac14,3",
    "iMac14,4",
    "iMac15,1",
    "iMac16,1",
    "iMac16,2",
    "iMac17,1",
    "iMac18,1",
    "iMac18,2",
    "iMac18,3",
    "MacPro3,1",
    "MacPro4,1",
    "MacPro5,1",
    "MacPro6,1",
    "Xserve2,1",
    "Xserve3,1",
];

pub fn model_facts() -> Result<serde_json::Value,String> {
    let value: serde_json::Value=serde_json::from_str(include_str!("oclp_model_facts.json")).map_err(|e|e.to_string())?;
    let rows=value.get("rows").and_then(serde_json::Value::as_array).ok_or("Missing upstream facts")?;
    if value.get("revision").and_then(serde_json::Value::as_str)!=Some(OCLP_REVISION) || rows.len()!=MODELS.len() || !MODELS.iter().zip(rows).all(|(model,row)|row.get("model").and_then(serde_json::Value::as_str)==Some(*model)) {
        return Err("Pinned model facts do not match catalog".into());
    }
    Ok(serde_json::Value::Array(rows.clone()))
}

#[derive(Debug, Serialize)]
pub struct BuildPlan {
    pub target_model: String,
    pub upstream_version: &'static str,
    pub upstream_revision: &'static str,
    pub compatibility_mode: String,
    pub requested_os_family: String,
    pub native_maximum_os: String,
    pub assessment: &'static str,
    pub proposed_arguments: Vec<String>,
    pub host_route: &'static str,
    pub executable: bool,
    pub hardware_qualified: bool,
}

pub fn plan(model: &str, mode: &str, host: &str, os_family: &str) -> Result<BuildPlan, String> {
    if !MODELS.contains(&model) {
        return Err("Select an exact model listed by the pinned upstream release; unknown or native-only models are not admitted.".into());
    }
    if !matches!(mode, "Minimal" | "Moderate" | "Advanced") {
        return Err("Select a documented compatibility mode.".into());
    }
    let requested = match os_family {
        "11 Big Sur" => 20,
        "12 Monterey" => 21,
        "13 Ventura" => 22,
        "14 Sonoma" => 23,
        "15 Sequoia" => 24,
        _ => return Err("Requested macOS family is outside the pinned upstream advertised range".into()),
    };
    let facts = model_facts()?;
    let row = facts.as_array().and_then(|rows| rows.iter().find(|row| row["model"].as_str()==Some(model))).ok_or("Model facts missing")?;
    let max = row["max_native_os"].as_str().ok_or("Native OS ceiling missing")?;
    let ceiling = match max {
        "lion" => 11, "el_capitan" => 15, "high_sierra" => 17, "mojave" => 18,
        "catalina" => 19, "big_sur" => 20, "monterey" => 21, "ventura" => 22,
        _ => return Err("Unrecognized upstream native OS ceiling".into()),
    };
    let assessment = if requested == 24 {
        "sequoia_upstream_scope_discrepancy_requires_review"
    } else if requested > ceiling {
        "above_native_os_ceiling_patch_qualification_required"
    } else {
        "at_or_below_native_os_ceiling_not_installability_proof"
    };
    Ok(BuildPlan {
        target_model: model.into(),
        upstream_version: OCLP_VERSION,
        upstream_revision: OCLP_REVISION,
        compatibility_mode: mode.into(),
        requested_os_family: os_family.into(),
        native_maximum_os: max.into(),
        assessment,
        proposed_arguments: vec!["--build".into(), "--model".into(), model.into(), "--smbios_spoof".into(), mode.into()],
        host_route: if host == "macos" { "macos_build_adapter_not_qualified" } else { "macos_build_host_required" },
        executable: false,
        hardware_qualified: false,
    })
}

#[derive(Debug, Serialize)]
pub struct Observation {
    pub relative_path: &'static str,
    pub status: &'static str,
    pub bytes: Option<u64>,
    pub detail: String,
}

fn link_or_reparse(m: &fs::Metadata) -> bool {
    #[cfg(windows)]
    { use std::os::windows::fs::MetadataExt; m.file_type().is_symlink() || m.file_attributes() & 0x400 != 0 }
    #[cfg(not(windows))]
    { m.file_type().is_symlink() }
}

fn check_components(path: &Path) -> Result<(), String> {
    if !path.is_absolute() { return Err("An absolute mounted directory path is required".into()); }
    #[cfg(windows)]
    {
        use std::path::Prefix;
        if !matches!(path.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_))) {
            return Err("Only local DOS drive paths are admitted; device and network namespaces are not supported".into());
        }
    }
    let mut prefix = PathBuf::new();
    for c in path.components() {
        if matches!(c, Component::ParentDir) { return Err("Parent traversal is not admitted".into()); }
        prefix.push(c.as_os_str());
        // A DOS volume root is a namespace anchor, not a child filesystem
        // entry. Windows symlink_metadata may reject the volume-root handle
        // with ERROR_INVALID_FUNCTION. Inspect every subsequent component.
        #[cfg(windows)]
        if matches!(c, Component::Prefix(_) | Component::RootDir) { continue; }
        if !prefix.is_absolute() { continue; }
        let m = fs::symlink_metadata(&prefix).map_err(|e| format!("Cannot inspect selected path {}: {e}", prefix.display()))?;
        if link_or_reparse(&m) { return Err("Symbolic links and reparse points are not admitted".into()); }
    }
    Ok(())
}

fn root(path: &Path) -> Result<PathBuf, String> {
    check_components(path)?;
    // The selected root itself must be a directory. A bare drive root is
    // checked through metadata rather than a reparse-point handle.
    if !fs::metadata(path).map_err(|e| e.to_string())?.is_dir() { return Err("Select an existing mounted directory".into()); }
    fs::canonicalize(path).map_err(|e| e.to_string())
}

// Inspect only bounded header data. This is not signature, executable, or boot validation.
fn pe_header(f: &mut File, size: u64) -> Result<String, String> {
    let mut dos = [0u8; 64];
    f.read_exact(&mut dos).map_err(|e| e.to_string())?;
    if &dos[..2] != b"MZ" { return Err("Missing DOS signature".into()); }
    let offset = u32::from_le_bytes(dos[60..64].try_into().unwrap()) as u64;
    if !(64..=1_048_576).contains(&offset) || offset.checked_add(94).is_none_or(|n| n > size) {
        return Err("PE header offset outside admitted bounds".into());
    }
    f.seek(SeekFrom::Start(offset)).map_err(|e| e.to_string())?;
    let mut pe = [0u8; 94];
    f.read_exact(&mut pe).map_err(|e| e.to_string())?;
    if &pe[..4] != b"PE\0\0" { return Err("Missing PE signature".into()); }
    let machine = u16::from_le_bytes([pe[4],pe[5]]);
    let optional_size = u16::from_le_bytes([pe[20],pe[21]]) as u64;
    if optional_size < 70 || offset.checked_add(24+optional_size).is_none_or(|n| n>size) { return Err("Invalid optional header length".into()); }
    let magic = u16::from_le_bytes([pe[24],pe[25]]);
    let subsystem = u16::from_le_bytes([pe[92],pe[93]]);
    let architecture = match (machine,magic) {
        (0x8664,0x20b) => "x86_64",
        (0xaa64,0x20b) => "arm64",
        (0x14c,0x10b) => "x86",
        _ => return Err("Unrecognized or mismatched PE architecture".into()),
    };
    Ok(format!("PE header: {architecture}; subsystem {subsystem} (header observation only)"))
}

fn inspect_one(root: &Path, relative: &'static str, kind: &str) -> Observation {
    let path = root.join(relative);
    let mut o = Observation { relative_path: relative, status: "unreadable", bytes: None, detail: String::new() };
    // Walk each component, including missing parents. Never follow an alias.
    let mut current = root.to_path_buf();
    for c in Path::new(relative).components() {
        current.push(c.as_os_str());
        match fs::symlink_metadata(&current) {
            Ok(m) if link_or_reparse(&m) => { o.status="blocked"; o.detail="Link or reparse entry refused".into(); return o; }
            Ok(_) => {},
            Err(e) if e.kind()==std::io::ErrorKind::NotFound => { o.status="missing"; o.detail="Entry not present at selected root".into(); return o; }
            Err(e) => { o.detail=e.to_string(); return o; }
        }
    }
    let result = (|| -> Result<String,String> {
        check_components(&path)?;
        let m=fs::symlink_metadata(&path).map_err(|e|e.to_string())?;
        if !m.is_file() { return Err("Regular file required".into()); }
        o.bytes=Some(m.len());
        let mut f=File::open(&path).map_err(|e|e.to_string())?;
        if !f.metadata().map_err(|e|e.to_string())?.is_file() { return Err("Opened entry is not a regular file".into()); }
        if kind=="pe" { return pe_header(&mut f,m.len()); }
        let mut bytes=[0u8;256];
        let n=f.read(&mut bytes).map_err(|e|e.to_string())?;
        let b=&bytes[..n];
        match kind {
            "hive" if b.starts_with(b"regf") => Ok("Registry hive signature observed; contents not parsed".into()),
            "plist" if b.starts_with(b"bplist00") => Ok("Binary plist signature observed; configuration not parsed".into()),
            "plist" if std::str::from_utf8(b).is_ok_and(|s| s.trim_start().starts_with("<?xml") || s.trim_start().starts_with("<plist")) => Ok("XML plist prefix observed; configuration not parsed".into()),
            _ => Err("Expected header not observed".into()),
        }
    })();
    match result { Ok(s)=>{o.status="header_observed";o.detail=s;}, Err(e)=>{o.status="unreadable_or_unrecognized";o.detail=e;} }
    o
}

#[derive(Debug, Serialize)]
pub struct BootInspection {
    pub kind: String,
    pub root: String,
    pub observations: Vec<Observation>,
    pub bootability_proven: bool,
    pub executable: bool,
}
pub fn inspect(path: &Path, kind: &str) -> Result<BootInspection,String> {
    let root=root(path)?;
    let specs: &[(&str,&str)]=match kind {
        "opencore" => &[("EFI/OC/OpenCore.efi","pe"),("EFI/OC/config.plist","plist"),("EFI/BOOT/BOOTx64.efi","pe")],
        "windows-esp" => &[("EFI/Microsoft/Boot/bootmgfw.efi","pe"),("EFI/Microsoft/Boot/BCD","hive"),("EFI/BOOT/BOOTX64.EFI","pe"),("EFI/BOOT/BOOTAA64.EFI","pe")],
        "windows-system" => &[("Windows/System32/winload.efi","pe"),("Windows/System32/config/SYSTEM","hive"),("Windows/System32/config/SOFTWARE","hive")],
        _ => return Err("Unknown inspection type".into()),
    };
    Ok(BootInspection{kind:kind.into(),root:root.to_string_lossy().into_owned(),observations:specs.iter().map(|&(p,k)|inspect_one(&root,p,k)).collect(),bootability_proven:false,executable:false})
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn catalog_and_plan_are_exact_and_nonexecuting() {
        assert_eq!(MODELS.len(), 83);
        let facts=model_facts().unwrap();
        let row=facts.as_array().unwrap().iter().find(|row|row["model"]=="MacBookAir6,1").unwrap();
        assert_eq!(row["max_native_os"],"big_sur");
        assert_eq!(row["cpu_generation"],"haswell");
        let imac=facts.as_array().unwrap().iter().find(|row|row["model"]=="iMac7,1").unwrap();
        assert_eq!(imac["cpu_note"],"Stock models shipped with Conroe");
        let p=plan("MacBookAir6,2","Moderate","windows","14 Sonoma").unwrap();
        assert_eq!(p.proposed_arguments,["--build","--model","MacBookAir6,2","--smbios_spoof","Moderate"]);
        assert_eq!(p.host_route,"macos_build_host_required");
        assert!(!p.executable && !p.hardware_qualified);
        assert_eq!(p.requested_os_family,"14 Sonoma");
        assert_eq!(p.native_maximum_os,"big_sur");
        assert_eq!(p.assessment,"above_native_os_ceiling_patch_qualification_required");
        assert!(plan("MacBookAir6,2","Minimal","macos","26 Tahoe").is_err());
        assert!(plan("MacBookAir6,2","Minimal","macos","").is_err());
        assert_eq!(plan("MacBookAir6,2","Minimal","macos","11 Big Sur").unwrap().assessment,"at_or_below_native_os_ceiling_not_installability_proof");
        assert_eq!(plan("MacBookAir6,2","Minimal","macos","15 Sequoia").unwrap().assessment,"sequoia_upstream_scope_discrepancy_requires_review");
        for m in ["MacBookAir8,1","MacBookPro18,3","MacBookAir6,2 --disk disk0",""] { assert!(plan(m,"Minimal","macos","14 Sonoma").is_err()); }
        assert!(plan("MacBookAir6,2","--disable_sip","macos","14 Sonoma").is_err());
    }
    #[test]
    fn windows_markers_do_not_establish_bootability() {
        let dir=std::env::temp_dir().join(format!("phoenix-windows-fixture-{}-{}",std::process::id(),std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir(&dir).unwrap();
        let dir=fs::canonicalize(dir).unwrap();
        fs::create_dir_all(dir.join("EFI/Microsoft/Boot")).unwrap();
        fs::write(dir.join("EFI/Microsoft/Boot/BCD"),b"regf").unwrap();
        let a=inspect(&dir,"windows-esp").unwrap();
        assert_eq!(a.observations[0].status,"missing");
        assert_eq!(a.observations[1].status,"header_observed");
        assert!(!a.bootability_proven && !a.executable);
        let b=inspect(&dir,"windows-system").unwrap();
        assert!(b.observations.iter().all(|o|o.status=="missing"));
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(dir.join("EFI/Microsoft/Boot/BCD"),dir.join("EFI/Microsoft/Boot/bootmgfw.efi")).unwrap();
            assert_eq!(inspect(&dir,"windows-esp").unwrap().observations[0].status,"blocked");
        }
        fs::remove_dir_all(&dir).unwrap();
    }
    #[test]
    fn inspect_missing_and_real_fixture_headers() {
        let dir=std::env::temp_dir().join(format!("phoenix-boot-fixture-{}-{}",std::process::id(),std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir(&dir).unwrap();
        let dir=fs::canonicalize(dir).unwrap();
        fs::create_dir_all(dir.join("EFI/OC")).unwrap();
        let mut pe=vec![0u8;512];
        pe[..2].copy_from_slice(b"MZ");pe[60..64].copy_from_slice(&64u32.to_le_bytes());pe[64..68].copy_from_slice(b"PE\0\0");pe[68..70].copy_from_slice(&0x8664u16.to_le_bytes());pe[84..86].copy_from_slice(&240u16.to_le_bytes());pe[88..90].copy_from_slice(&0x20bu16.to_le_bytes());pe[156..158].copy_from_slice(&10u16.to_le_bytes());
        let f=dir.join("EFI/OC/OpenCore.efi");fs::write(&f,&pe).unwrap();
        fs::write(dir.join("EFI/OC/config.plist"),b"<?xml version=\"1.0\"?><plist/>").unwrap();
        let a=inspect(&dir,"opencore").unwrap();
        assert_eq!(a.observations[0].status,"header_observed");assert!(a.observations[0].detail.contains("x86_64"));
        assert_eq!(a.observations[1].status,"header_observed");assert_eq!(a.observations[2].status,"missing");
        assert!(!a.bootability_proven && !a.executable);assert_eq!(fs::read(&f).unwrap(),pe);
        pe[60..64].copy_from_slice(&u32::MAX.to_le_bytes());fs::write(&f,&pe).unwrap();
        assert_eq!(inspect(&dir,"opencore").unwrap().observations[0].status,"unreadable_or_unrecognized");
        assert!(inspect(&dir,"invalid").is_err());fs::remove_dir_all(&dir).unwrap();
    }
}
