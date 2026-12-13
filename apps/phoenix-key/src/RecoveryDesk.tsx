import React, { useState } from "react";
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

const hex = (v: number) => v.toString(16).padStart(4, "0").toUpperCase();
const label = (d: UsbRecord) => d.product_name || d.vendor_name || "USB endpoint";
const isDesktopRuntime = () => typeof window !== "undefined" && "__TAURI__" in window;
type ScanState = "idle" | "reading" | "complete" | "failed";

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

  const inspectAvailable = available || isDesktopRuntime();
  const activeBusy = hashing || inspectingImage || choosing;
  const expectedValid = !expected.trim() || /^[a-f0-9]{64}$/i.test(expected.trim());
  const observedDigest = imageReport?.sha256 ?? identity?.sha256 ?? null;
  const checksum = observedDigest && expectedValid && expected.trim()
    ? (observedDigest.toLowerCase() === expected.trim().toLowerCase() ? "match" : "mismatch")
    : null;
  const selectedDevice = selected === null ? null : devices[selected] || null;
  const visible = devices.map((device, index) => ({device, index})).filter(({device}) =>
    [label(device), device.manufacturer, device.mode, device.transport, hex(device.vendor_id)+":"+hex(device.product_id)]
      .filter(Boolean).join(" ").toLowerCase().includes(filter.trim().toLowerCase())
  );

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

  return <section className="bib-desk" aria-label="Boot It Back inspection">
    <div className="bib-intro"><div><p className="eyebrow">BOOT IT BACK · READ-ONLY OBSERVER</p><h2>See the evidence. Preserve the source.</h2><p>Inspect USB endpoints, image container headers, EFI/WIM layouts, and SHA-256 digests without modifying attached devices.</p></div><span className="suite-tag">Read-only</span></div>
    {!available && <p className="suite-notice" role="status">Live USB bus scanning requires a direct desktop distribution with hardware scanning enabled. Read-only InspectIt image inspection remains available on desktop.</p>}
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
          {(hashing || inspectingImage) && <p className="suite-muted" role="status">Reading source bytes. Completion depends on file size and storage speed.</p>}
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
    </div>
  </section>;
}
