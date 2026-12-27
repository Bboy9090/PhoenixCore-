//! Desktop side of the ARCWYRE Drive image library (scripts/hardware/image_library.py).
//!
//! The library lives in the per-user app data folder. Downloads run as one
//! background job at a time so the UI stays responsive; progress is read from
//! the helper's progress file. Only images whose status is `verified` are
//! offered to Media Builder.

use serde_json::{json, Value};
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

const LIBRARY_SOURCE: &str = include_str!("../../../../scripts/hardware/image_library.py");
const VERIFIER_SOURCE: &str = include_str!("../../../../scripts/hardware/verify_os_image.py");
const SIGNATURE_SOURCE: &str = include_str!("../../../../scripts/hardware/verify_manifest_signature.py");
const APP_FOLDER: &str = "com.bobbysworld.phoenixkey";
const MEDIA_BUILDER_SOURCE: &str = include_str!("../../../../scripts/hardware/build_fat32_media_image.py");
const MULTIBOOT_SOURCE: &str = include_str!("../../../../scripts/hardware/build_multiboot_image.py");
const PERSISTENCE_SOURCE: &str = include_str!("../../../../scripts/hardware/add_linux_persistence.py");
const FILECOPY_SOURCE: &str = include_str!("../../../../scripts/hardware/build_iso_filecopy_image.py");
const WINDOWS_BIOS_SOURCE: &str = include_str!("../../../../scripts/hardware/add_windows_bios_boot.py");
const MEDIA_PLAN_SOURCE: &str = include_str!("../../../../scripts/hardware/plan_fat32_windows_media.py");

struct DownloadJob {
    child: Child,
    lock_token: String,
    staging: PathBuf,
    progress: PathBuf,
    catalog_entry_id: String,
    url: String,
}

static JOB: Mutex<Option<DownloadJob>> = Mutex::new(None);
/// The last finished download's status, kept until the next download starts
/// so every view polling it (Image Library, a running recipe) sees the same
/// outcome; reading it never consumes it.
static LAST_FINISHED: Mutex<Option<Value>> = Mutex::new(None);

/// Per-user data folder, following each platform's convention.
pub fn library_root() -> Result<PathBuf, String> {
    let base = if cfg!(windows) {
        std::env::var_os("LOCALAPPDATA").map(PathBuf::from)
    } else if cfg!(target_os = "macos") {
        std::env::var_os("HOME").map(|home| PathBuf::from(home).join("Library/Application Support"))
    } else {
        std::env::var_os("XDG_DATA_HOME")
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".local/share")))
    }
    .ok_or_else(|| "cannot find the user data folder for the image library".to_string())?;
    let root = base.join(APP_FOLDER).join("image-library");
    fs::create_dir_all(&root).map_err(|e| format!("cannot create the image library folder: {e}"))?;
    Ok(root)
}

fn stage() -> Result<PathBuf, String> {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let dir = std::env::temp_dir().join(format!("arcwyre-library-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&dir).map_err(|e| format!("cannot stage the image library helper: {e}"))?;
    fs::write(dir.join("image_library.py"), LIBRARY_SOURCE).map_err(|e| e.to_string())?;
    fs::write(dir.join("verify_os_image.py"), VERIFIER_SOURCE).map_err(|e| e.to_string())?;
    fs::write(dir.join("verify_manifest_signature.py"), SIGNATURE_SOURCE).map_err(|e| e.to_string())?;
    fs::write(dir.join("os_image_catalog.json"), crate::os_catalog::EMBEDDED_CATALOG_JSON).map_err(|e| e.to_string())?;
    Ok(dir)
}

fn command_for(staging: &Path, args: &[String]) -> Result<Command, String> {
    let python = crate::python_candidates()
        .iter()
        .find(|candidate| {
            let mut probe = Command::new(candidate);
            if **candidate == "py" {
                probe.arg("-3");
            }
            probe.arg("--version").stdout(Stdio::null()).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false)
        })
        .ok_or_else(|| "Python 3 is required for the image library".to_string())?;
    let mut command = Command::new(python);
    if *python == "py" {
        command.arg("-3");
    }
    command
        .arg(staging.join("image_library.py"))
        .arg("--catalog")
        .arg(staging.join("os_image_catalog.json"))
        .args(args);
    Ok(command)
}

fn last_json_line(stdout: &str) -> Result<Value, String> {
    stdout
        .lines()
        .rev()
        .find(|line| line.trim_start().starts_with('{'))
        .ok_or_else(|| format!("image library helper returned no result: {}", stdout.trim()))
        .and_then(|line| serde_json::from_str(line).map_err(|e| format!("image library helper returned invalid JSON: {e}")))
}

fn run(args: Vec<String>) -> Result<Value, String> {
    let staging = stage()?;
    let result = (|| {
        let output = command_for(&staging, &args)?
            .output()
            .map_err(|e| format!("cannot run the image library helper: {e}"))?;
        let value = last_json_line(&String::from_utf8_lossy(&output.stdout)).map_err(|e| {
            format!("{e} {}", String::from_utf8_lossy(&output.stderr).trim())
        })?;
        if value.get("ok") == Some(&Value::Bool(false)) {
            return Err(value.get("detail").and_then(Value::as_str).unwrap_or("image library request failed").to_string());
        }
        Ok(value)
    })();
    let _ = fs::remove_dir_all(&staging);
    result
}

fn opt(args: &mut Vec<String>, flag: &str, value: &Option<String>) {
    if let Some(v) = value.as_ref().map(|v| v.trim()).filter(|v| !v.is_empty()) {
        args.push(flag.to_string());
        args.push(v.to_string());
    }
}

pub fn list() -> Result<Value, String> {
    let root = library_root()?;
    run(vec!["list".into(), "--library".into(), root.to_string_lossy().into()])
}

pub fn verify(item_id: &str, sha256: Option<String>, manifest_path: Option<String>, board: Option<String>) -> Result<Value, String> {
    let root = library_root()?;
    let mut args = vec!["verify".into(), "--library".into(), root.to_string_lossy().into(), "--item".into(), item_id.trim().to_string()];
    opt(&mut args, "--sha256", &sha256);
    opt(&mut args, "--manifest", &manifest_path);
    opt(&mut args, "--board", &board);
    run(args)
}

/// Trust a publisher's OpenPGP public key for checking signed checksum
/// manifests. The person must type "TRUST <fingerprint>".
pub fn trust_publisher_key(key_path: &str, label: &str, confirmation: &str) -> Result<Value, String> {
    let root = library_root()?;
    run(vec![
        "trust-key".into(), "--library".into(), root.to_string_lossy().into(),
        "--key".into(), key_path.trim().to_string(), "--label".into(), label.trim().to_string(), "--confirm".into(), confirmation.trim().to_string(),
    ])
}

pub fn publisher_keys() -> Result<Value, String> {
    let root = library_root()?;
    run(vec!["list-keys".into(), "--library".into(), root.to_string_lossy().into()])
}

pub fn remove_publisher_key(fingerprint: &str) -> Result<Value, String> {
    if fingerprint.len() > 64 || !fingerprint.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("a key fingerprint is hexadecimal".to_string());
    }
    let root = library_root()?;
    run(vec!["remove-key".into(), "--library".into(), root.to_string_lossy().into(), "--fingerprint".into(), fingerprint.to_string()])
}

pub fn remove(item_id: &str) -> Result<Value, String> {
    let root = library_root()?;
    run(vec!["remove".into(), "--library".into(), root.to_string_lossy().into(), "--item".into(), item_id.trim().to_string()])
}

pub fn start_download(
    catalog_entry_id: &str,
    url: &str,
    manifest_url: Option<String>,
    signature_url: Option<String>,
    sha256: Option<String>,
    board: Option<String>,
) -> Result<Value, String> {
    let mut slot = JOB.lock().map_err(|_| "download state unavailable".to_string())?;
    if let Some(job) = slot.as_mut() {
        if job.child.try_wait().map(|s| s.is_none()).unwrap_or(false) {
            return Err("A download is already running. Wait for it or cancel it first.".to_string());
        }
    }
    if let Some(old) = slot.take() {
        let _ = fs::remove_dir_all(&old.staging);
    }
    let root = library_root()?;
    let staging = stage()?;
    let progress = staging.join("progress.json");
    let mut args = vec![
        "download".into(),
        "--library".into(),
        root.to_string_lossy().into(),
        "--catalog-entry".into(),
        catalog_entry_id.trim().to_string(),
        "--url".into(),
        url.trim().to_string(),
        "--progress-file".into(),
        progress.to_string_lossy().into(),
    ];
    opt(&mut args, "--manifest-url", &manifest_url);
    opt(&mut args, "--signature-url", &signature_url);
    opt(&mut args, "--sha256", &sha256);
    opt(&mut args, "--board", &board);
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let lock_token = format!("download-{}-{nanos}", std::process::id());
    let child = command_for(&staging, &args)?
        .env("ARCWYRE_LIBRARY_LOCK_TOKEN", &lock_token)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("cannot start the download: {e}"))?;
    if let Ok(mut last) = LAST_FINISHED.lock() {
        *last = None;
    }
    let job_id = lock_token.clone();
    *slot = Some(DownloadJob {
        child,
        lock_token,
        staging,
        progress,
        catalog_entry_id: catalog_entry_id.trim().to_string(),
        url: url.trim().to_string(),
    });
    Ok(json!({ "started": true, "job_id": job_id }))
}

pub fn download_status() -> Result<Value, String> {
    let mut slot = JOB.lock().map_err(|_| "download state unavailable".to_string())?;
    let Some(job) = slot.as_mut() else {
        let last = LAST_FINISHED.lock().ok().and_then(|l| l.clone());
        return Ok(last.unwrap_or_else(|| json!({ "active": false })));
    };
    let progress: Value = fs::read_to_string(&job.progress)
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or(Value::Null);
    let finished = job.child.try_wait().map_err(|e| e.to_string())?;
    if finished.is_none() {
        return Ok(json!({ "active": true, "job_id": job.lock_token, "catalog_entry_id": job.catalog_entry_id, "url": job.url, "progress": progress }));
    }
    let mut stdout = String::new();
    if let Some(mut out) = job.child.stdout.take() {
        let _ = out.read_to_string(&mut stdout);
    }
    let result = last_json_line(&stdout).unwrap_or_else(|e| json!({ "ok": false, "detail": e }));
    let status = json!({ "active": false, "finished": true, "job_id": job.lock_token, "progress": progress, "result": result });
    if let Some(done) = slot.take() {
        let _ = fs::remove_dir_all(&done.staging);
    }
    if let Ok(mut last) = LAST_FINISHED.lock() {
        *last = Some(status.clone());
    }
    Ok(status)
}

pub fn cancel_download() -> Result<Value, String> {
    let mut slot = JOB.lock().map_err(|_| "download state unavailable".to_string())?;
    if let Some(mut job) = slot.take() {
        let _ = job.child.kill();
        let _ = job.child.wait();
        // Killing the helper skips its lock cleanup. Remove the library lock if,
        // and only if, it is the one this download took.
        if let Ok(root) = library_root() {
            release_lock_if_owned(&root.join(".lock"), &job.lock_token);
        }
        let _ = fs::remove_dir_all(&job.staging);
        return Ok(json!({ "cancelled": true, "resumable": true }));
    }
    Ok(json!({ "cancelled": false }))
}

fn release_lock_if_owned(lock: &Path, token: &str) {
    let owned = fs::read_to_string(lock)
        .map(|text| !token.is_empty() && text.split_whitespace().nth(1) == Some(token))
        .unwrap_or(false);
    if owned {
        let _ = fs::remove_file(lock);
    }
}

/// Media Builder may only use library images that verified and are unchanged.
pub fn verified_image_path(item_id: &str) -> Result<String, String> {
    let listing = list()?;
    let item = listing
        .get("items")
        .and_then(Value::as_array)
        .and_then(|items| items.iter().find(|i| i.get("id").and_then(Value::as_str) == Some(item_id.trim())))
        .ok_or_else(|| "unknown library image".to_string())?;
    if item.get("status").and_then(Value::as_str) != Some("verified") {
        return Err("This library image is not verified; verify it before building media.".to_string());
    }
    item.get("absolute_path")
        .and_then(Value::as_str)
        .map(str::to_string)
        .ok_or_else(|| "library image file is missing".to_string())
}

/// Lay prepared Windows (or other UEFI) media out as a GPT + FAT32 image in the
/// library's built-media folder. The image is written to a USB drive only by
/// Media Builder's guarded writer, after its own scan and authorization.
pub fn build_media_image(staging_directory: &str, prepared_manifest_json: &str, legacy_bios: bool) -> Result<Value, String> {
    if legacy_bios {
        require_linux_host("Legacy BIOS boot for Windows installation USB images")?;
    }
    let staged = PathBuf::from(staging_directory.trim());
    if !staged.is_dir() {
        return Err("prepared media folder not found".to_string());
    }
    let manifest: Value = serde_json::from_str(prepared_manifest_json)
        .map_err(|e| format!("prepared manifest is not valid JSON: {e}"))?;
    if !manifest.is_object() {
        return Err("prepared manifest must be an object".to_string());
    }
    let out_dir = library_root()?.join("built-media");
    fs::create_dir_all(&out_dir).map_err(|e| format!("cannot create built-media folder: {e}"))?;
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let output = out_dir.join(format!("windows-install-media-{nanos}.img"));

    let nanos_full = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let staging = std::env::temp_dir().join(format!("arcwyre-mediaimg-{}-{nanos_full}", std::process::id()));
    fs::create_dir_all(&staging).map_err(|e| e.to_string())?;
    let result = (|| {
        fs::write(staging.join("build_fat32_media_image.py"), MEDIA_BUILDER_SOURCE).map_err(|e| e.to_string())?;
        fs::write(staging.join("plan_fat32_windows_media.py"), MEDIA_PLAN_SOURCE).map_err(|e| e.to_string())?;
        let manifest_path = staging.join("prepared-manifest.json");
        fs::write(&manifest_path, serde_json::to_vec(&manifest).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
        let python = crate::python_candidates()
            .iter()
            .find(|c| Command::new(c).arg("--version").stdout(Stdio::null()).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false))
            .ok_or_else(|| "Python 3 is required to build media images".to_string())?;
        let mut command = Command::new(python);
        if *python == "py" {
            command.arg("-3");
        }
        let output_run = command
            .arg(staging.join("build_fat32_media_image.py"))
            .arg("--staged-root")
            .arg(&staged)
            .arg("--output")
            .arg(&output)
            .arg("--label")
            .arg("ARCWYRE")
            .arg("--expected-manifest")
            .arg(&manifest_path)
            .output()
            .map_err(|e| format!("cannot run the media image builder: {e}"))?;
        let value = last_json_line(&String::from_utf8_lossy(&output_run.stdout))
            .map_err(|e| format!("{e} {}", String::from_utf8_lossy(&output_run.stderr).trim()))?;
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("media image build failed").to_string());
        }
        let mut receipt = value["receipt"].clone();
        if legacy_bios {
            // BIOS boot code goes outside the FAT32 files, so the manifest binding holds.
            fs::write(staging.join("build_multiboot_image.py"), MULTIBOOT_SOURCE).map_err(|e| e.to_string())?;
            fs::write(staging.join("add_windows_bios_boot.py"), WINDOWS_BIOS_SOURCE).map_err(|e| e.to_string())?;
            let mut bios = Command::new(python);
            if *python == "py" {
                bios.arg("-3");
            }
            let media_receipt = staging.join("media-receipt.json");
            fs::write(&media_receipt, serde_json::to_vec(&receipt).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
            let run = bios.arg(staging.join("add_windows_bios_boot.py")).arg("--image").arg(&output)
                .arg("--media-receipt").arg(&media_receipt).output()
                .map_err(|e| format!("cannot run the BIOS boot step: {e}"))?;
            let bios_value = last_json_line(&String::from_utf8_lossy(&run.stdout))
                .map_err(|e| format!("{e} {}", String::from_utf8_lossy(&run.stderr).trim()))?;
            if bios_value.get("ok") != Some(&Value::Bool(true)) {
                let _ = fs::remove_file(&output);
                return Err(format!("legacy BIOS boot could not be added, so the image was deleted: {}",
                    bios_value.get("error").and_then(Value::as_str).unwrap_or("unknown error")));
            }
            // The helper returns the media receipt with the BIOS step added and
            // receipt_sha256 recomputed over all of it.
            if !bios_value["media_receipt"].is_object() {
                let _ = fs::remove_file(&output);
                return Err("the BIOS boot step returned no combined receipt, so the image was deleted".to_string());
            }
            receipt = bios_value["media_receipt"].clone();
        }
        Ok(receipt)
    })();
    let _ = fs::remove_dir_all(&staging);
    result
}

/// Persistent copy of a verified hybrid Linux ISO from the library (casper or
/// live-boot), written as a new image for Media Builder. Needs mkfs.ext4.
pub fn build_persistent_image(item_id: &str, size_mb: u64) -> Result<Value, String> {
    require_linux_host("Persistent Linux USB images")?;
    let iso = verified_image_path(item_id)?;
    let out_dir = library_root()?.join("built-media");
    fs::create_dir_all(&out_dir).map_err(|e| format!("cannot create built-media folder: {e}"))?;
    let secs = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let output = out_dir.join(format!("persistent-{}-{secs}.img", item_id.trim()));
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let staging = std::env::temp_dir().join(format!("arcwyre-persist-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&staging).map_err(|e| e.to_string())?;
    let result = (|| {
        let script = staging.join("add_linux_persistence.py");
        fs::write(&script, PERSISTENCE_SOURCE).map_err(|e| e.to_string())?;
        let python = crate::python_candidates()
            .iter()
            .find(|c| Command::new(c).arg("--version").stdout(Stdio::null()).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false))
            .ok_or_else(|| "Python 3 is required to build persistence images".to_string())?;
        let mut command = Command::new(python);
        if *python == "py" {
            command.arg("-3");
        }
        let run = command
            .arg(&script)
            .arg("--iso")
            .arg(&iso)
            .arg("--output")
            .arg(&output)
            .arg("--size-mb")
            .arg(size_mb.to_string())
            .output()
            .map_err(|e| format!("cannot run the persistence builder: {e}"))?;
        let value = last_json_line(&String::from_utf8_lossy(&run.stdout))
            .map_err(|e| format!("{e} {}", String::from_utf8_lossy(&run.stderr).trim()))?;
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("persistence build failed").to_string());
        }
        Ok(value["receipt"].clone())
    })();
    let _ = fs::remove_dir_all(&staging);
    result
}

/// Refuse an image builder that needs Linux-only tools on Mac and Windows.
pub fn require_linux_host(what: &str) -> Result<(), String> {
    if cfg!(target_os = "linux") {
        Ok(())
    } else {
        Err(format!("{what} needs a Linux computer (GRUB and e2fsprogs tools); it is not available on this Mac or Windows PC"))
    }
}

fn on_path(tool: &str) -> bool {
    std::env::var_os("PATH")
        .map(|paths| std::env::split_paths(&paths).any(|dir| dir.join(tool).is_file()))
        .unwrap_or(false)
}

/// Which Linux image tools this host has, so the UI can offer only the
/// options that will work (Linux only).
pub fn linux_media_tools() -> Value {
    let grub_efi = on_path("grub-mkstandalone") && Path::new("/usr/lib/grub/x86_64-efi").is_dir();
    let grub_pc = on_path("grub-mkimage") && Path::new("/usr/lib/grub/i386-pc/boot.img").is_file();
    let e2fs = ["mkfs.ext4", "debugfs", "e2fsck"].iter().all(|t| on_path(t) || Path::new("/usr/sbin").join(t).is_file() || Path::new("/sbin").join(t).is_file());
    let signed = (Path::new("/usr/lib/shim/shimx64.efi.signed").exists() || Path::new("/usr/lib/shim/shimx64.efi.signed.latest").is_file())
        && Path::new("/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed").is_file();
    json!({
        "multiboot_uefi": grub_efi,
        "legacy_bios": grub_pc,
        "ext4": e2fs,
        "secure_boot": signed,
        "packages": {"multiboot_uefi": "grub-efi-amd64-bin", "legacy_bios": "grub-pc-bin", "ext4": "e2fsprogs", "secure_boot": "shim-signed grub-efi-amd64-signed"},
    })
}

/// GRUB multiboot image from several verified library ISOs. Needs
/// grub-mkstandalone with x86_64-efi modules on the host (Linux); ISOs of
/// 4 GiB or more also need e2fsprogs for the second (ext4) partition, and
/// legacy BIOS boot needs GRUB's i386-pc modules (grub-pc-bin). Secure Boot
/// media copies the host's signed shim and GRUB (shim-signed,
/// grub-efi-amd64-signed) unchanged.
pub fn build_multiboot_image(items: &[(String, String)], legacy_bios: bool, secure_boot: bool) -> Result<Value, String> {
    require_linux_host("Multiboot USB images")?;
    if items.is_empty() || items.len() > 16 {
        return Err("choose between 1 and 16 verified images".to_string());
    }
    let mut iso_args = Vec::new();
    for (item_id, title) in items {
        let path = verified_image_path(item_id)?;
        let clean: String = title.chars().filter(|c| c.is_ascii_alphanumeric() || " ._()+-".contains(*c)).take(60).collect();
        iso_args.push(format!("{path}={}", if clean.trim().is_empty() { item_id.clone() } else { clean }));
    }
    let out_dir = library_root()?.join("built-media");
    fs::create_dir_all(&out_dir).map_err(|e| format!("cannot create built-media folder: {e}"))?;
    let secs = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let output = out_dir.join(format!("multiboot-{secs}.img"));
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let staging = std::env::temp_dir().join(format!("arcwyre-multiboot-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&staging).map_err(|e| e.to_string())?;
    let result = (|| {
        fs::write(staging.join("build_multiboot_image.py"), MULTIBOOT_SOURCE).map_err(|e| e.to_string())?;
        fs::write(staging.join("build_fat32_media_image.py"), MEDIA_BUILDER_SOURCE).map_err(|e| e.to_string())?;
        fs::write(staging.join("plan_fat32_windows_media.py"), MEDIA_PLAN_SOURCE).map_err(|e| e.to_string())?;
        let python = crate::python_candidates()
            .iter()
            .find(|c| Command::new(c).arg("--version").stdout(Stdio::null()).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false))
            .ok_or_else(|| "Python 3 is required to build multiboot images".to_string())?;
        let mut command = Command::new(python);
        if *python == "py" {
            command.arg("-3");
        }
        command.arg(staging.join("build_multiboot_image.py")).arg("--output").arg(&output);
        if legacy_bios {
            command.arg("--legacy-bios");
        }
        if secure_boot {
            command.arg("--secure-boot");
        }
        for iso in &iso_args {
            command.arg("--iso").arg(iso);
        }
        let run = command.output().map_err(|e| format!("cannot run the multiboot builder: {e}"))?;
        let value = last_json_line(&String::from_utf8_lossy(&run.stdout))
            .map_err(|e| format!("{e} {}", String::from_utf8_lossy(&run.stderr).trim()))?;
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("multiboot build failed").to_string());
        }
        Ok(value["receipt"].clone())
    })();
    let _ = fs::remove_dir_all(&staging);
    result
}

/// Copy a verified (non-hybrid) ISO's files onto a new GPT + FAT32 image for
/// the guarded writer. Nothing is written to a drive. `legacy_bios` adds
/// GRUB for legacy BIOS PCs that opens the ISO's own GRUB menu (grub-pc-bin).
pub fn build_filecopy_image(item_id: &str, legacy_bios: bool) -> Result<Value, String> {
    if legacy_bios {
        require_linux_host("Legacy BIOS boot for copied-files USB images")?;
    }
    let iso = verified_image_path(item_id)?;
    let out_dir = library_root()?.join("built-media");
    fs::create_dir_all(&out_dir).map_err(|e| format!("cannot create built-media folder: {e}"))?;
    let secs = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let output = out_dir.join(format!("filecopy-{item_id}-{secs}.img"));
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let staging = std::env::temp_dir().join(format!("arcwyre-filecopy-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&staging).map_err(|e| e.to_string())?;
    let result = (|| {
        fs::write(staging.join("build_iso_filecopy_image.py"), FILECOPY_SOURCE).map_err(|e| e.to_string())?;
        fs::write(staging.join("build_multiboot_image.py"), MULTIBOOT_SOURCE).map_err(|e| e.to_string())?;
        fs::write(staging.join("build_fat32_media_image.py"), MEDIA_BUILDER_SOURCE).map_err(|e| e.to_string())?;
        fs::write(staging.join("plan_fat32_windows_media.py"), MEDIA_PLAN_SOURCE).map_err(|e| e.to_string())?;
        let python = crate::python_candidates()
            .iter()
            .find(|c| Command::new(c).arg("--version").stdout(Stdio::null()).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false))
            .ok_or_else(|| "Python 3 is required to build file-copy images".to_string())?;
        let mut command = Command::new(python);
        if *python == "py" {
            command.arg("-3");
        }
        command.arg(staging.join("build_iso_filecopy_image.py")).arg("--iso").arg(&iso).arg("--output").arg(&output);
        if legacy_bios {
            command.arg("--legacy-bios");
        }
        let run = command.output().map_err(|e| format!("cannot run the file-copy builder: {e}"))?;
        let value = last_json_line(&String::from_utf8_lossy(&run.stdout))
            .map_err(|e| format!("{e} {}", String::from_utf8_lossy(&run.stderr).trim()))?;
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("file-copy build failed").to_string());
        }
        Ok(value["receipt"].clone())
    })();
    let _ = fs::remove_dir_all(&staging);
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cancel_removes_only_the_lock_this_download_took() {
        let dir = std::env::temp_dir().join(format!("arcwyre-lock-test-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let lock = dir.join(".lock");
        fs::write(&lock, "123 other-token").unwrap();
        release_lock_if_owned(&lock, "download-1");
        assert!(lock.exists());
        fs::write(&lock, "123").unwrap();
        release_lock_if_owned(&lock, "");
        assert!(lock.exists());
        fs::write(&lock, "123 download-1").unwrap();
        release_lock_if_owned(&lock, "download-1");
        assert!(!lock.exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn parses_last_json_line_after_noise() {
        let value = last_json_line("warning\n{\"ok\":true,\"n\":1}\n").unwrap();
        assert_eq!(value["n"], 1);
        assert!(last_json_line("no json here").is_err());
    }
}
