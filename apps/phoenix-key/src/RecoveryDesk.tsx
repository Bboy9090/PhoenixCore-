import React, { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";
import { open } from "@tauri-apps/api/dialog";

interface UsbRecord {
  bus_number: number; address: number; vendor_id: number; product_id: number;
  product_name?: string | null; manufacturer?: string | null;
  vendor_name?: string | null; serial_number?: string | null;
  platform: string; transport: string; mode: string;
}
interface FileIdentity {
  schema: string; canonical_path: string; source_kind: string;
  size_bytes: number; sha256: string; complete: boolean; scan_limited: boolean;
}
interface PartitionRecord {
  source: string; index: number; type_code_or_guid: string; name?: string | null;
  start_lba: number; size_bytes: number; is_efi_system: boolean;
}
interface ElToritoEntry {
  platform_id: number; platform_label: string; bootable: boolean;
  media_type: number; load_rba: number; sector_count: number;
}
interface WimImageEntry {
  index: number; name?: string | null; architecture_code?: number | null;
  architecture_label?: string | null; edition_version?: string | null;
}
interface WimHeaderMetadata {
  source_path: string; magic: string; header_size: number; version_raw: number;
  version_label: string; flags: number; part_number: number; total_parts: number;
  image_count: number; boot_index: number; is_solid_esd: boolean;
  xml_status: string; images: WimImageEntry[];
}
interface ImageInspectionReceipt {
  schema: string; canonical_path: string; size_bytes: number; sha256: string;
  container_type: string; extension_hint?: string | null; is_hybrid_iso: boolean;
  partition_layout: {
    scheme: string; has_mbr: boolean; has_gpt: boolean; has_el_torito: boolean;
    has_udf_anchor: boolean; has_efi_system_partition: boolean;
    partitions: PartitionRecord[]; el_torito_entries: ElToritoEntry[];
  };
  boot_artifacts: {
    efi_boot_x64: boolean; efi_boot_aa64: boolean;
    linux_kernel_paths: string[]; linux_initrd_paths: string[];
    macos_boot_efi: boolean; observed_boot_paths: string[];
  };
  windows_media: {
    has_boot_wim: boolean; has_install_wim: boolean; has_install_esd: boolean;
    has_split_wim: boolean; fat32_single_file_limit_exceeded: boolean;
    wim_headers: WimHeaderMetadata[];
  };
  read_only: boolean; static_inspection_only: boolean; bootability_proven: boolean;
  warnings: string[];
}
interface OsCatalogEntry {
  id: string; name: string; family: string; version: string;
  supported_architectures: string[]; publisher: string; source_url: string;
  official_checksum_source_url: string; checksum_verification_mode: string;
  published_sha256?: string | null; image_type: string;
  expected_container_types: string[]; expected_size_gb_range: number[];
  licensing_requirements: string; redistribution_permitted: boolean;
  release_status: string; eol_warning?: string | null;
  hardware_compatibility: string; boot_requirements: string;
  minimum_media_gb: number; requires_dedicated_media: boolean;
  fat32_single_file_risk: boolean; known_limitations: string[];
  last_verified_utc: string;
}
interface OsImageVerificationReceipt {
  schema_version: string; catalog_entry_id: string; catalog_entry_name: string;
  checksum_verification_mode: string; image_path: string; image_sha256: string | null;
  verified: boolean; method: string; trust_note: string; container_warning: string | null;
  authenticity_claim: string; bootability_claim: string; feed_file?: string;
}

interface OsImageCatalog {
  schema_version: string; last_verified_utc: string;
  authority_notes: string[]; entries: OsCatalogEntry[];
}
interface DriverMatchCandidate {
  hardware_id_queried: string; matched_id: string; match_tier: string;
  evidence_class: string; provenance_state: string; catalog_present: boolean;
  notes: string;
  package: {
    inf_path: string; inf_file_name: string; inf_sha256: string;
    class_name?: string | null; provider?: string | null;
    driver_version?: string | null; catalog_file?: string | null;
  };
}
interface DriverReadinessReceipt {
  schema: string; omnidriver_source_commit: string; repository_path: string;
  target_os: string; target_arch: string; queried_hardware_ids: string[];
  packages_indexed: number; scan_limited: boolean;
  matches: DriverMatchCandidate[]; unmatched_hardware_ids: string[];
  read_only: boolean; installed: boolean; working_verified: boolean;
  heuristic_is_not_verified_probability: boolean; warnings: string[];
}
interface StageTransitionRecord {
  stage: string; status: string; detail: string;
}
interface PrecisionPreflightReceipt {
  schema: string; highest_completed_stage?: string | null;
  stages: StageTransitionRecord[]; failure_codes: string[];
  compatible: boolean; recommended_recovery_path: string;
  alternative_paths: string[]; required_media_capacity_gb: number;
  dedicated_media_required: boolean; can_advance_to_media_write: boolean;
  vm_boot_qualified_only: boolean; physical_boot_qualified: boolean;
  destructive_actions_performed: boolean; warnings: string[]; plan_sha256: string;
}
interface ToolkitProfileSpec {
  id: string; name: string; description: string; default_entry_ids: string[];
}
interface ToolkitPlanReceipt {
  schema: string; profile_id: string; profile_name: string;
  coexistence_allowed: boolean; dedicated_media_split_recommended: boolean;
  total_required_gb: number; warnings: string[];
  selected_entries: { catalog_entry_id: string; name: string; multiboot_supported: boolean; minimum_media_gb: number }[];
}
interface MobilePairingSession {
  schema: string; session_id: string; approval_code: string; expires_at_unix: number;
  allowed_scopes: string[]; desktop_write_confirmation_mandatory: boolean; qr_payload_json: string;
}
interface OfflineRecoveryGuide {
  schema: string; target_model: string; os_name: string; official_download_url: string;
  boot_selection_guidance: string[]; recovery_steps: string[]; guide_sha256: string;
}
interface OsStudioPlanReceipt {
  schema: string; studio_kind: string; status: string; recommended_layout: string;
  minimum_media_gb: number; dedicated_media_required: boolean; persistence_status?: string | null;
  host_capability_ok: boolean; blocked_reasons: string[]; warnings: string[]; receipt_sha256: string;
}
interface BootItBackPlanReceipt {
  schema: string; recommended_path: string; destructive_reinstall_recommended: boolean;
  backup_required_before_reinstall: boolean; bobclone_raw_disk_writes_prohibited: boolean;
  steps: string[]; limitations: string[]; receipt_sha256: string;
}
interface InstallItVerificationReceipt {
  schema: string; verification_status: string; evidence_class: string;
  blockers: string[]; next_steps: string[]; receipt_sha256: string;
}

const hex = (v: number) => v.toString(16).padStart(4, "0").toUpperCase();
const label = (d: UsbRecord) => d.product_name || d.vendor_name || "USB endpoint";
const isDesktopRuntime = () => typeof window !== "undefined" && "__TAURI__" in window;
type ScanState = "idle" | "reading" | "complete" | "failed";

/** Success headings say what was actually compared: only methods that check
 *  an official reference (Google's feed, Apple's signature, a publisher list
 *  whose signature was verified) may claim an official match. */
function verificationHeading(r: { verified: boolean; method?: string; manifest_signature_verified?: boolean | null }): string {
  if (!r.verified) return "Not verified";
  switch (r.method) {
    case "operator_supplied_sha256": return "Matches the SHA-256 you entered (not an official reference)";
    case "publisher_manifest_sha256": return r.manifest_signature_verified === true
      ? "Verified: matches the publisher's signed checksum list"
      : "Matches the checksum file you supplied (its signature was not checked)";
    case "chromeos_feed_zip_sha1_and_size": return "Verified: matches Google's published SHA-1 and size";
    default: return "Verified: matches the official reference";
  }
}

export default function RecoveryDesk({ available }: { available: boolean }) {
  const [devices, setDevices] = useState<UsbRecord[]>([]);
  const [phase, setPhase] = useState<ScanState>("idle");
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState<number | null>(null);
  const [filePath, setFilePath] = useState("");
  const [expected, setExpected] = useState("");
  const [identity, setIdentity] = useState<FileIdentity | null>(null);
  const [imageReport, setImageReport] = useState<ImageInspectionReceipt | null>(null);
  const [hashing, setHashing] = useState(false);
  const [inspectingImage, setInspectingImage] = useState(false);
  const [fileError, setFileError] = useState("");
  const [choosing, setChoosing] = useState(false);

  const [mode, setMode] = useState<"beginner" | "professional">("beginner");
  const [catalog, setCatalog] = useState<OsImageCatalog | null>(null);
  const [selectedCatalogId, setSelectedCatalogId] = useState("windows-11");
  const [targetModel, setTargetModel] = useState("");
  const [targetArch, setTargetArch] = useState("x86_64");
  const [appleSilicon, setAppleSilicon] = useState(false);
  const [problemCategory, setProblemCategory] = useState("os_reinstall");
  const [driverRepoPath, setDriverRepoPath] = useState("");
  const [hardwareIdsInput, setHardwareIdsInput] = useState("");
  const [driverReceipt, setDriverReceipt] = useState<DriverReadinessReceipt | null>(null);
  const [preflight, setPreflight] = useState<PrecisionPreflightReceipt | null>(null);
  const [preflightBusy, setPreflightBusy] = useState(false);
  const [preflightError, setPreflightError] = useState("");
  const [toolkitProfiles, setToolkitProfiles] = useState<ToolkitProfileSpec[]>([]);
  const [selectedToolkitId, setSelectedToolkitId] = useState("technician-universal");
  const [toolkitPlan, setToolkitPlan] = useState<ToolkitPlanReceipt | null>(null);
  const [pairingSession, setPairingSession] = useState<MobilePairingSession | null>(null);
  const [offlineGuide, setOfflineGuide] = useState<OfflineRecoveryGuide | null>(null);
  const [studioKind, setStudioKind] = useState("windows_media");
  const [studioPlan, setStudioPlan] = useState<OsStudioPlanReceipt | null>(null);
  const [bootItBackPlan, setBootItBackPlan] = useState<BootItBackPlanReceipt | null>(null);
  const [installItReport, setInstallItReport] = useState<InstallItVerificationReceipt | null>(null);
  const [catalogVerification, setCatalogVerification] = useState<OsImageVerificationReceipt | null>(null);
  // The inputs a receipt was produced for. A receipt is shown only while the
  // current selection still matches them, so an old "Verified" never sits
  // under a different file, checksum, board or catalog entry.
  const [catalogVerificationInputs, setCatalogVerificationInputs] = useState("");
  const [verifyBoard, setVerifyBoard] = useState("");
  const [verifyManifest, setVerifyManifest] = useState("");
  const [verifying, setVerifying] = useState(false);

  const inspectAvailable = available || isDesktopRuntime();
  const activeBusy = hashing || inspectingImage || choosing || preflightBusy || verifying;
  const expectedValid = !expected.trim() || /^[a-f0-9]{64}$/i.test(expected.trim());
  const observedDigest = imageReport?.sha256 ?? identity?.sha256 ?? null;
  const checksum = observedDigest && expectedValid && expected.trim()
    ? (observedDigest.toLowerCase() === expected.trim().toLowerCase() ? "match" : "mismatch")
    : null;
  const selectedDevice = selected === null ? null : devices[selected] || null;
  const activeCatalogEntry = catalog?.entries.find(e => e.id === selectedCatalogId) ?? null;
  const visible = devices.map((device, index) => ({device, index})).filter(({device}) =>
    [label(device), device.manufacturer, device.mode, device.transport, hex(device.vendor_id)+":"+hex(device.product_id)]
      .filter(Boolean).join(" ").toLowerCase().includes(filter.trim().toLowerCase())
  );

  useEffect(() => {
    if (!isDesktopRuntime()) return;
    invoke<OsImageCatalog>("load_os_image_catalog")
      .then((loaded) => {
        setCatalog(loaded);
        if (loaded.entries.length && !loaded.entries.some(e => e.id === selectedCatalogId)) {
          setSelectedCatalogId(loaded.entries[0].id);
        }
      })
      .catch(() => setCatalog(null));
    invoke<ToolkitProfileSpec[]>("list_toolkit_profiles")
      .then((profiles) => setToolkitProfiles(profiles))
      .catch(() => setToolkitProfiles([]));
  }, []);

  async function scan() {
    if (!available || phase === "reading") return;
    setPhase("reading"); setDevices([]); setSelected(null); setError("");
    try {
      const result = await invoke<UsbRecord[]>("scan_bootforge_inventory");
      if (!Array.isArray(result)) throw new Error("Invalid inventory response");
      setDevices(result); setPhase("complete");
    } catch (e) { setDevices([]); setPhase("failed"); setError(String(e)); }
  }

  async function chooseFile() {
    if (!inspectAvailable || activeBusy) return;
    setChoosing(true); setFileError("");
    try {
      const path = await open({ multiple: false, directory: false });
      if (typeof path === "string") { setFilePath(path); setIdentity(null); setImageReport(null); }
    } catch (e) { setFileError(String(e)); }
    finally { setChoosing(false); }
  }

  async function inspect() {
    if (!available || activeBusy || !filePath.trim() || !expectedValid) return;
    setHashing(true); setIdentity(null); setFileError("");
    try {
      const result = await invoke<FileIdentity>("inspect_bootforge_file", { filePath: filePath.trim() });
      if (result.schema !== "phoenix_key.recovery_source_identity.v1" ||
          result.source_kind !== "file_sha256" || !result.complete || result.scan_limited ||
          !/^[a-f0-9]{64}$/i.test(result.sha256) || !Number.isSafeInteger(result.size_bytes) || result.size_bytes < 0)
        throw new Error("Incomplete or invalid file identity receipt");
      setIdentity(result);
    } catch (e) { setFileError(String(e)); }
    finally { setHashing(false); }
  }

  async function inspectImageStructure() {
    if (!inspectAvailable || activeBusy || !filePath.trim() || !expectedValid) return;
    setInspectingImage(true); setImageReport(null); setFileError("");
    try {
      const result = await invoke<ImageInspectionReceipt>("inspect_image_artifact", { filePath: filePath.trim() });
      if (result.schema !== "phoenix_key.image_inspection.v1" || !result.read_only ||
          !result.static_inspection_only || result.bootability_proven !== false ||
          !/^[a-f0-9]{64}$/i.test(result.sha256) || !Number.isSafeInteger(result.size_bytes) || result.size_bytes < 0)
        throw new Error("Incomplete or invalid InspectIt receipt");
      setImageReport(result);
    } catch (e) { setFileError(String(e)); }
    finally { setInspectingImage(false); }
  }

  const currentVerificationInputs = JSON.stringify([selectedCatalogId, filePath.trim(), expected.trim(), verifyManifest.trim(), verifyBoard.trim()]);
  const shownVerification = catalogVerification && catalogVerificationInputs === currentVerificationInputs ? catalogVerification : null;

  async function verifyAgainstCatalog() {
    if (!available || activeBusy || !filePath.trim() || !expectedValid || !activeCatalogEntry) return;
    setVerifying(true); setCatalogVerification(null); setFileError("");
    try {
      const result = await invoke<OsImageVerificationReceipt>("verify_os_image", {
        catalogEntryId: activeCatalogEntry.id,
        imagePath: filePath.trim(),
        sha256: expected.trim() || null,
        manifestPath: verifyManifest.trim() || null,
        board: verifyBoard.trim() || null,
      });
      if (result.schema_version !== "bws.os-image-verification/v1" || result.bootability_claim !== "none" ||
          typeof result.verified !== "boolean" || result.catalog_entry_id !== activeCatalogEntry.id)
        throw new Error("Incomplete or invalid image verification receipt");
      setCatalogVerificationInputs(JSON.stringify([activeCatalogEntry.id, filePath.trim(), expected.trim(), verifyManifest.trim(), verifyBoard.trim()]));
      setCatalogVerification(result);
    } catch (e) { setFileError(String(e)); }
    finally { setVerifying(false); }
  }

  async function assessDrivers() {
    if (!inspectAvailable || activeBusy || !driverRepoPath.trim()) return;
    setPreflightBusy(true); setPreflightError(""); setDriverReceipt(null);
    try {
      const hardwareIds = hardwareIdsInput.split(",").map(s => s.trim()).filter(Boolean);
      const res = await invoke<DriverReadinessReceipt>("assess_driver_readiness", {
        repositoryPath: driverRepoPath.trim(),
        hardwareIds,
        targetOs: activeCatalogEntry?.family ?? "windows",
        targetArch,
      });
      setDriverReceipt(res);
    } catch (e) { setPreflightError(String(e)); }
    finally { setPreflightBusy(false); }
  }

  async function evaluatePreflight() {
    if (!inspectAvailable || activeBusy || !expectedValid) return;
    setPreflightBusy(true); setPreflightError(""); setPreflight(null);
    try {
      const hardwareIds = hardwareIdsInput.split(",").map(s => s.trim()).filter(Boolean);
      const res = await invoke<PrecisionPreflightReceipt>("evaluate_precision_preflight", {
        request: {
          target_model: targetModel,
          target_arch: targetArch,
          apple_silicon: appleSilicon,
          problem_category: problemCategory,
          catalog_entry_id: selectedCatalogId,
          image_path: filePath.trim() || null,
          expected_sha256: expected.trim() || null,
          driver_repo_path: driverRepoPath.trim() || null,
          hardware_ids: hardwareIds,
          require_offline_drivers: false,
          media_target: null,
          media_prepared: false,
          readback_verified: false,
          qemu_vm_boot_verified: false,
          physical_boot_verified: false,
          installation_guided: false,
          post_install_verified: false,
        },
      });
      setPreflight(res);
    } catch (e) { setPreflightError(String(e)); }
    finally { setPreflightBusy(false); }
  }

  async function buildToolkitPlan() {
    if (!inspectAvailable || activeBusy) return;
    setPreflightBusy(true); setPreflightError(""); setToolkitPlan(null);
    try {
      const customIds = selectedToolkitId === "custom" ? [selectedCatalogId] : [];
      const res = await invoke<ToolkitPlanReceipt>("plan_toolkit_profile", {
        profileId: selectedToolkitId, customEntryIds: customIds, mediaCapacityGb: null,
      });
      setToolkitPlan(res);
    } catch (e) { setPreflightError(String(e)); }
    finally { setPreflightBusy(false); }
  }

  async function createPairingAndGuide() {
    if (!inspectAvailable || activeBusy) return;
    setPreflightBusy(true); setPreflightError("");
    try {
      const session = await invoke<MobilePairingSession>("create_mobile_pairing_preview", {
        desktopHostId: "phoenix-key-desktop", ttlSeconds: 300,
      });
      setPairingSession(session);
      const guide = await invoke<OfflineRecoveryGuide>("generate_offline_recovery_guide", {
        targetModel: targetModel.trim() || "Target PC / Mac",
        targetArch,
        catalogEntryId: selectedCatalogId,
        planSha256: preflight?.plan_sha256 ?? null,
      });
      setOfflineGuide(guide);
    } catch (e) { setPreflightError(String(e)); }
    finally { setPreflightBusy(false); }
  }

  async function runOsStudioPlanner() {
    if (!inspectAvailable || activeBusy) return;
    setPreflightBusy(true); setPreflightError(""); setStudioPlan(null);
    try {
      const res = await invoke<OsStudioPlanReceipt>("plan_os_studio_workflow", {
        request: {
          studio_kind: studioKind,
          host_os: "",
          target_arch: appleSilicon ? "arm64" : targetArch,
          firmware_mode: "uefi_gpt",
          distro_or_edition: selectedCatalogId,
          install_wim_size_bytes: imageReport?.size_bytes ?? null,
          media_capacity_gb: studioKind === "windows_portable" ? 64 : 16,
          persistence_requested: studioKind === "linux_live",
          chromebook_board_id: null,
          managed_device: false,
          bypass_requested: false,
          external_ssd_usb3: studioKind === "windows_portable",
        },
      });
      setStudioPlan(res);
    } catch (e) { setPreflightError(String(e)); }
    finally { setPreflightBusy(false); }
  }

  async function runBootItBackAndInstallIt() {
    if (!inspectAvailable || activeBusy) return;
    setPreflightBusy(true); setPreflightError("");
    try {
      const bib = await invoke<BootItBackPlanReceipt>("plan_bootitback_recovery", {
        request: {
          target_model: targetModel.trim() || "Target Computer",
          installed_os: activeCatalogEntry?.name ?? "Windows 11",
          symptom: problemCategory === "will_not_boot" ? "wont_boot" : problemCategory === "data_rescue" ? "data_rescue_first" : "os_reinstall_requested",
          has_accessible_user_data: true,
          encrypted_volume_detected: false,
          smart_or_io_failure_evidence: false,
          bobclone_backup_verified: false,
        },
      });
      setBootItBackPlan(bib);
      const inst = await invoke<InstallItVerificationReceipt>("evaluate_installit_verification", {
        input: {
          target_model: targetModel.trim() || "Target Computer",
          target_os: activeCatalogEntry?.name ?? "Windows 11",
          expected_os_version: activeCatalogEntry?.version ?? "24H2",
          media_created: Boolean(preflight?.can_advance_to_media_write),
          media_readback_verified: Boolean(imageReport),
          boot_qualified: Boolean(preflight?.vm_boot_qualified_only),
          installer_loaded: false,
          os_booted_without_usb: false,
          observed_os_version: null,
          hardware_recognized: false,
          storage_available: false,
          network_ready: false,
          required_drivers_verified: false,
          critical_errors: [],
          unattended_requested: false,
          contains_embedded_credentials: false,
        },
      });
      setInstallItReport(inst);
    } catch (e) { setPreflightError(String(e)); }
    finally { setPreflightBusy(false); }
  }

  return <section className="bib-desk" aria-label="Boot It Back inspection">
    <div className="bib-intro">
      <div><p className="eyebrow">BOOT IT BACK · READ-ONLY OBSERVER</p><h2>See the evidence. Preserve the source.</h2><p>Inspect USB endpoints, image container headers, official OS catalog compatibility, OmniDriver readiness, and the 13-stage Precision USB pre-flight state machine.</p></div>
      <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
        <button className="suite-secondary" type="button" onClick={() => setMode(mode === "beginner" ? "professional" : "beginner")}>Mode: {mode === "beginner" ? "Beginner" : "Professional"}</button>
        <span className="suite-tag">Read-only</span>
      </div>
    </div>
    {!available && <p className="suite-notice" role="status">Live USB bus scanning requires a direct desktop distribution with hardware scanning enabled. Read-only InspectIt, OS Catalog, OmniDriver INF readiness, and Precision Pre-Flight remain available on desktop.</p>}
    <div className="bib-grid">
      <section className="panel bib-panel">
        <div className="panel-heading"><div><p className="eyebrow">HARDWARE SIGNAL</p><h3>USB bus inventory</h3></div><button className="scan-button" disabled={!available || phase==="reading"} onClick={scan}>{phase==="reading"?"Reading…":"Scan bus"}</button></div>
        <div className="bib-inner">
          <div className="bib-scan-status" role="status">{phase==="idle"?"Not scanned":phase==="reading"?"Reading connected endpoints…":phase==="failed"?"Scan failed":devices.length+" endpoints observed"}</div>
          {error && <p className="suite-error" role="alert">{error}</p>}
          <label className="path-field"><span>Filter observed endpoints</span><input value={filter} onChange={e=>setFilter(e.target.value)} placeholder="Name, VID:PID, mode" /></label>
          {phase==="complete" && visible.length===0 && <p className="suite-muted">{devices.length?"No endpoints match the filter.":"No USB endpoints returned by the scanner."}</p>}
          <div className="bib-list">{visible.map(({device:d,index})=><button key={d.bus_number+":"+d.address+":"+index} aria-pressed={selected===index} className={"item-row "+(selected===index?"selected":"")} onClick={()=>setSelected(index)}><span className="device-orb" aria-hidden="true">U</span><span><strong>{label(d)}</strong><small>{hex(d.vendor_id)}:{hex(d.product_id)} · {d.bus_number}/{d.address}</small></span><b>{d.mode}</b></button>)}</div>
          {selectedDevice && <dl className="bib-details"><div><dt>Manufacturer</dt><dd>{selectedDevice.manufacturer || "Not exposed"}</dd></div><div><dt>Transport</dt><dd>{selectedDevice.transport || "Unknown"}</dd></div><div><dt>Platform</dt><dd>{selectedDevice.platform || "Unknown"}</dd></div><div><dt>Serial</dt><dd>{selectedDevice.serial_number || "Not exposed"}</dd></div></dl>}
          <p className="suite-muted">An observed USB descriptor does not establish device health, ownership or bootability.</p>
        </div>
      </section>
      <section className="panel bib-panel">
        <div className="panel-heading"><div><p className="eyebrow">INSPECTIT · CONTENT IDENTITY</p><h3>Image &amp; structure inspection</h3></div><span>ISO/WIM</span></div>
        <div className="bib-inner">
          <p className="suite-muted">Stream SHA-256 and parse ISO-9660/El Torito, GPT/MBR, FAT ESP, DMG, and Windows WIM/ESD metadata over a regular local file.</p>
          <label className="path-field"><span>Local file path</span><input disabled={activeBusy} value={filePath} onChange={e=>{setFilePath(e.target.value);setIdentity(null);setImageReport(null);setFileError("");}} placeholder="Select an ISO, IMG, DMG, WIM or ESD" /></label>
          <button className="suite-secondary" onClick={chooseFile} disabled={!inspectAvailable||activeBusy}>Browse local files</button>
          <label className="path-field"><span>Expected SHA-256 (optional)</span><input disabled={activeBusy} value={expected} onChange={e=>setExpected(e.target.value)} aria-invalid={!expectedValid} placeholder="64 hexadecimal characters" /></label>
          {!expectedValid && <p className="suite-error" role="alert">Enter a complete 64-character hexadecimal digest.</p>}
          <button className="plan-button" disabled={!inspectAvailable||activeBusy||!filePath.trim()||!expectedValid} onClick={inspectImageStructure}>{inspectingImage?"Inspecting image…":"Inspect image structure (InspectIt)"}</button>
          <button className="suite-secondary" disabled={!available||activeBusy||!filePath.trim()||!expectedValid} onClick={inspect}>{hashing?"Reading file…":"Calculate SHA-256"}</button>
          {activeCatalogEntry && <div className="bib-receipt">
            <strong>Verify against the catalog: {activeCatalogEntry.name}</strong>
            {activeCatalogEntry.checksum_verification_mode === "chromeos_recovery_manifest" && activeCatalogEntry.id !== "chromeos-flex" &&
              <label className="path-field"><span>Exact Chromebook board (e.g. hatch, dedede)</span><input disabled={activeBusy} value={verifyBoard} onChange={e=>{setVerifyBoard(e.target.value);setCatalogVerification(null);}} placeholder="board name" /></label>}
            {activeCatalogEntry.checksum_verification_mode === "official_publisher_manifest_or_user_supplied" &&
              <label className="path-field"><span>Publisher checksum file (SHA256SUMS), or use the expected SHA-256 above</span><input disabled={activeBusy} value={verifyManifest} onChange={e=>{setVerifyManifest(e.target.value);setCatalogVerification(null);}} placeholder="/path/to/SHA256SUMS" /></label>}
            {activeCatalogEntry.checksum_verification_mode === "apple_signed_installer_bundle" &&
              <p className="suite-muted">Checks Apple's own signature on a .pkg, .app or .dmg with the macOS tools. Runs on a Mac only.</p>}
            <button className="suite-secondary" disabled={!available||activeBusy||!filePath.trim()||!expectedValid} onClick={verifyAgainstCatalog}>{verifying?"Verifying…":"Verify image"}</button>
            {shownVerification && <div role="status">
              <strong className={shownVerification.verified?"suite-match":"suite-error"}>{verificationHeading(shownVerification)}</strong>
              <p>{shownVerification.trust_note}</p>
              {shownVerification.container_warning && <p className="suite-error">{shownVerification.container_warning}</p>}
              <p className="suite-muted">Method: {shownVerification.method}{shownVerification.feed_file ? " · " + shownVerification.feed_file : ""}. A verified checksum does not prove the image boots on your hardware.</p>
            </div>}
          </div>}
          {(hashing || inspectingImage || verifying) && <p className="suite-muted" role="status">Reading source bytes. Completion depends on file size and storage speed.</p>}
          {fileError && <p className="suite-error" role="alert">{fileError}</p>}
          {imageReport && <div className="bib-receipt" role="status">
            <strong className={checksum==="mismatch"?"suite-error":checksum==="match"?"suite-match":""}>{checksum==="match"?"Digest matches supplied reference":checksum==="mismatch"?"Digest mismatch":"InspectIt static summary — digest computed"}</strong>
            <p>{imageReport.container_type} · Scheme {imageReport.partition_layout.scheme} · {imageReport.size_bytes.toLocaleString()} bytes</p>
            <code>{imageReport.sha256}</code>
            <dl className="bib-details">
              <div><dt>UEFI x64 / AA64</dt><dd>{imageReport.boot_artifacts.efi_boot_x64 ? "BOOTX64.EFI" : "No"} / {imageReport.boot_artifacts.efi_boot_aa64 ? "BOOTAA64.EFI" : "No"}</dd></div>
              <div><dt>Linux / macOS</dt><dd>{imageReport.boot_artifacts.linux_kernel_paths.length} kernel(s) · {imageReport.boot_artifacts.macos_boot_efi ? "boot.efi" : "No macOS"}</dd></div>
              <div><dt>Windows WIM/ESD</dt><dd>{[imageReport.windows_media.has_boot_wim && "boot.wim", imageReport.windows_media.has_install_wim && "install.wim", imageReport.windows_media.has_install_esd && "install.esd", imageReport.windows_media.has_split_wim && "install*.swm"].filter(Boolean).join(", ") || "None detected"}</dd></div>
              <div><dt>El Torito / ESP</dt><dd>{imageReport.partition_layout.el_torito_entries.length} El Torito · {imageReport.partition_layout.has_efi_system_partition ? "GPT/MBR ESP" : "No ESP"}</dd></div>
            </dl>
            {imageReport.windows_media.wim_headers.map(wim => <p key={wim.source_path} className="suite-muted">{wim.source_path}: {wim.magic} v{wim.version_label} · {wim.image_count} image(s) · {wim.xml_status}{wim.images.length ? " ("+wim.images.map(i=>`#${i.index} ${i.name||"Unnamed"} [${i.architecture_label||"?"}]`).join("; ")+")" : ""}</p>)}
            {imageReport.warnings.map(w => <p key={w} className="suite-error">{w}</p>)}
            <p className="suite-muted">Static structure inspection only — does not prove physical or VM bootability.</p>
          </div>}
          {!imageReport && identity && <div className="bib-receipt" role="status"><strong className={checksum==="mismatch"?"suite-error":checksum==="match"?"suite-match":""}>{checksum==="match"?"Digest matches supplied reference":checksum==="mismatch"?"Digest mismatch":"Digest calculated — no reference verified"}</strong><p>{identity.size_bytes.toLocaleString()} bytes read</p><code>{identity.sha256}</code><p className="suite-muted">{identity.canonical_path}</p><p className="suite-muted">Digest equality does not certify publisher authenticity or bootability.</p></div>}
        </div>
      </section>
      <section className="panel bib-panel">
        <div className="panel-heading"><div><p className="eyebrow">TRUSTED CATALOG &amp; OMNIDRIVER</p><h3>Precision USB pre-flight plan</h3></div><span>13 STATES</span></div>
        <div className="bib-inner">
          <label className="path-field"><span>Target OS Catalog Entry</span>
            <select disabled={activeBusy} value={selectedCatalogId} onChange={e=>setSelectedCatalogId(e.target.value)}>
              {(catalog?.entries ?? [{id:"windows-11",name:"Windows 11"} as OsCatalogEntry]).map(entry=><option key={entry.id} value={entry.id}>{entry.name} {entry.release_status==="eol_warning"?"(EOL Warning)":""}</option>)}
            </select>
          </label>
          {activeCatalogEntry && <div className="bib-receipt">
            <strong>{activeCatalogEntry.publisher} · min {activeCatalogEntry.minimum_media_gb} GB{activeCatalogEntry.requires_dedicated_media ? " · Dedicated USB required" : ""}</strong>
            <p className="suite-muted">Official URL: {activeCatalogEntry.source_url}</p>
            {activeCatalogEntry.eol_warning && <p className="suite-error">{activeCatalogEntry.eol_warning}</p>}
            {mode === "professional" && <p className="suite-muted">{activeCatalogEntry.boot_requirements} · {activeCatalogEntry.licensing_requirements}</p>}
          </div>}
          <label className="path-field"><span>Target computer model</span><input disabled={activeBusy} value={targetModel} onChange={e=>setTargetModel(e.target.value)} placeholder="e.g. ThinkPad X1 or MacBookPro16,1" /></label>
          <label className="path-field"><span>Target architecture</span><select disabled={activeBusy} value={targetArch} onChange={e=>setTargetArch(e.target.value)}><option value="x86_64">x86_64</option><option value="arm64">arm64</option><option value="x86">x86</option></select></label>
          <label className="path-field"><span>Problem category</span><select disabled={activeBusy} value={problemCategory} onChange={e=>setProblemCategory(e.target.value)}><option value="os_reinstall">OS Reinstall</option><option value="will_not_boot">Computer Will Not Boot</option><option value="data_rescue">Data Rescue First</option><option value="bootcamp_windows">Boot Camp Windows (Intel Mac)</option><option value="missing_driver">Missing Storage / Network Driver</option><option value="chromebook_recovery">Chromebook Recovery</option></select></label>
          <label className="acknowledgement"><input type="checkbox" checked={appleSilicon} onChange={e=>setAppleSilicon(e.target.checked)} /><span>Target is Apple Silicon (blocks native x86_64 Windows / Boot Camp)</span></label>
          <label className="path-field"><span>Offline driver repository (optional .INF folder)</span><input disabled={activeBusy} value={driverRepoPath} onChange={e=>setDriverRepoPath(e.target.value)} placeholder="/path/to/driver-inf-folder" /></label>
          <label className="path-field"><span>Hardware IDs (comma-separated, optional)</span><input disabled={activeBusy} value={hardwareIdsInput} onChange={e=>setHardwareIdsInput(e.target.value)} placeholder="HID\VID_05AC&PID_0340&MI_02, PCI\VEN_8086&DEV_09AB" /></label>
          <button className="suite-secondary" disabled={!inspectAvailable||activeBusy||!driverRepoPath.trim()} onClick={assessDrivers}>Inspect OmniDriver INF Readiness</button>
          <button className="plan-button" disabled={!inspectAvailable||activeBusy||!expectedValid} onClick={evaluatePreflight}>{preflightBusy?"Evaluating pre-flight…":"Evaluate Precision Pre-Flight Plan"}</button>
          {preflightError && <p className="suite-error" role="alert">{preflightError}</p>}
          {driverReceipt && <div className="bib-receipt" role="status">
            <strong>OmniDriver: {driverReceipt.packages_indexed} .INF indexed · {driverReceipt.matches.length} candidate(s)</strong>
            <p className="suite-muted">Read-only assessment · Installed: {String(driverReceipt.installed)} · Working verified: {String(driverReceipt.working_verified)}</p>
            {mode === "professional" && driverReceipt.matches.map((m, idx)=><p key={idx} className="suite-muted">[{m.provenance_state}] {m.evidence_class} ({m.match_tier}) → {m.package.inf_file_name}</p>)}
          </div>}
          {preflight && <div className="bib-receipt" role="status">
            <strong className={preflight.failure_codes.length?"suite-error":"suite-match"}>{preflight.recommended_recovery_path}</strong>
            <p>Highest completed stage: {preflight.highest_completed_stage || "None"} · Write ready: {preflight.can_advance_to_media_write ? "Yes" : "Locked"}</p>
            {preflight.failure_codes.length > 0 && <p className="suite-error">Blocking codes: {preflight.failure_codes.join(", ")}</p>}
            {preflight.warnings.map(w => <p key={w} className="suite-error">{w}</p>)}
            {mode === "professional" && <><code>plan_sha256: {preflight.plan_sha256}</code><div className="bib-list">{preflight.stages.map(s=><p key={s.stage} className="suite-muted">[{s.status}] {s.stage}</p>)}</div></>}
          </div>}
        </div>
      </section>
      <section className="panel bib-panel">
        <div className="panel-heading"><div><p className="eyebrow">MULTIBOOT TOOLKIT &amp; MOBILE PAIRING</p><h3>Toolkits &amp; offline manual</h3></div><span>9 PROFILES</span></div>
        <div className="bib-inner">
          <label className="path-field"><span>Toolkit profile</span>
            <select disabled={activeBusy} value={selectedToolkitId} onChange={e=>setSelectedToolkitId(e.target.value)}>
              {(toolkitProfiles.length ? toolkitProfiles : [{id:"technician-universal",name:"Technician Universal Toolkit"} as ToolkitProfileSpec]).map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </label>
          <button className="suite-secondary" disabled={!inspectAvailable||activeBusy} onClick={buildToolkitPlan}>Plan Toolkit Capacity &amp; Multiboot Matrix</button>
          {toolkitPlan && <div className="bib-receipt" role="status">
            <strong>{toolkitPlan.profile_name} · min {toolkitPlan.total_required_gb} GB</strong>
            <p className={toolkitPlan.coexistence_allowed ? "suite-match" : "suite-error"}>{toolkitPlan.coexistence_allowed ? "Multiboot coexistence supported for selected items" : "Dedicated USB split recommended — cannot coexist on one generic drive"}</p>
            {toolkitPlan.warnings.map(w => <p key={w} className="suite-error">{w}</p>)}
          </div>}
          <button className="suite-secondary" disabled={!inspectAvailable||activeBusy} onClick={createPairingAndGuide}>Create Short-TTL QR Pairing &amp; Offline Guide</button>
          {pairingSession && <div className="bib-receipt" role="status">
            <strong>Pairing {pairingSession.session_id} · PIN {pairingSession.approval_code}</strong>
            <p className="suite-muted">Read/propose scopes only ({pairingSession.allowed_scopes.join(", ")}) · Desktop write confirmation mandatory</p>
            {mode === "professional" && <code>{pairingSession.qr_payload_json}</code>}
          </div>}
          {offlineGuide && <div className="bib-receipt" role="status">
            <strong>Offline Guide: {offlineGuide.os_name}</strong>
            <p className="suite-muted">{offlineGuide.boot_selection_guidance[offlineGuide.boot_selection_guidance.length - 1]}</p>
            {mode === "professional" && <code>guide_sha256: {offlineGuide.guide_sha256}</code>}
          </div>}
        </div>
      </section>
      <section className="panel bib-panel">
        <div className="panel-heading"><div><p className="eyebrow">OS STUDIOS · BOOTITBACK · INSTALLIT</p><h3>Media studios &amp; install check</h3></div><span>W10-16 · 20 · 22</span></div>
        <div className="bib-inner">
          <label className="path-field"><span>OS Studio Adapter</span>
            <select disabled={activeBusy} value={studioKind} onChange={e=>setStudioKind(e.target.value)}>
              <option value="windows_media">Windows Media Studio (FAT32 / WIM)</option>
              <option value="linux_live">Linux Live &amp; Persistence Studio</option>
              <option value="macos_installer">macOS createinstallmedia Studio</option>
              <option value="chromebook_recovery">Chromebook / ChromeOS Recovery</option>
              <option value="windows_portable">Windows Portable Workspace (SSD)</option>
            </select>
          </label>
          <button className="suite-secondary" disabled={!inspectAvailable||activeBusy} onClick={runOsStudioPlanner}>Evaluate OS Studio Layout</button>
          {studioPlan && <div className="bib-receipt" role="status">
            <strong className={studioPlan.status==="ready_for_guided_media_prep"?"suite-match":"suite-error"}>{studioPlan.studio_kind} · {studioPlan.status}</strong>
            <p className="suite-muted">Layout: {studioPlan.recommended_layout} · min {studioPlan.minimum_media_gb} GB{studioPlan.persistence_status ? " · Persistence: "+studioPlan.persistence_status : ""}</p>
            {studioPlan.blocked_reasons.map(b => <p key={b} className="suite-error">{b}</p>)}
            {mode === "professional" && studioPlan.warnings.slice(0, 2).map(w => <p key={w} className="suite-muted">{w}</p>)}
          </div>}
          <button className="suite-secondary" disabled={!inspectAvailable||activeBusy} onClick={runBootItBackAndInstallIt}>Evaluate BootItBack &amp; InstallIt Check</button>
          {bootItBackPlan && <div className="bib-receipt" role="status">
            <strong>BootItBack: {bootItBackPlan.recommended_path}</strong>
            <p className="suite-muted">Backup required first: {String(bootItBackPlan.backup_required_before_reinstall)} · BobClone raw writes blocked: {String(bootItBackPlan.bobclone_raw_disk_writes_prohibited)}</p>
          </div>}
          {installItReport && <div className="bib-receipt" role="status">
            <strong className={installItReport.verification_status==="verified_complete"?"suite-match":"suite-error"}>InstallIt: {installItReport.verification_status}</strong>
            <p className="suite-muted">{installItReport.evidence_class}</p>
            {mode === "professional" && <code>receipt_sha256: {installItReport.receipt_sha256}</code>}
          </div>}
        </div>
      </section>
    </div>
  </section>;
}
