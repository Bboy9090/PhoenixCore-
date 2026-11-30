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

const hex = (v: number) => v.toString(16).padStart(4, "0").toUpperCase();
const label = (d: UsbRecord) => d.product_name || d.vendor_name || "USB endpoint";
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
  const [hashing, setHashing] = useState(false);
  const [fileError, setFileError] = useState("");
  const [choosing, setChoosing] = useState(false);
  const expectedValid = !expected.trim() || /^[a-f0-9]{64}$/i.test(expected.trim());
  const checksum = identity && expectedValid && expected.trim()
    ? (identity.sha256.toLowerCase() === expected.trim().toLowerCase() ? "match" : "mismatch")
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
    if (!available || hashing || choosing) return;
    setChoosing(true); setFileError("");
    try {
      const path = await open({ multiple: false, directory: false });
      if (typeof path === "string") { setFilePath(path); setIdentity(null); }
    } catch (e) { setFileError(String(e)); }
    finally { setChoosing(false); }
  }
  async function inspect() {
    if (!available || hashing || choosing || !filePath.trim() || !expectedValid) return;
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
  return <section className="bib-desk" aria-label="Boot It Back inspection">
    <div className="bib-intro"><div><p className="eyebrow">BOOT IT BACK · READ-ONLY OBSERVER</p><h2>See the evidence. Preserve the source.</h2><p>Inspect USB endpoints and fingerprint local images without modifying attached devices.</p></div><span className="suite-tag">Read-only</span></div>
    {!available && <p className="suite-notice" role="status">Live inspection requires a direct desktop distribution with hardware scanning enabled. No sample data is substituted.</p>}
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
        <div className="panel-heading"><div><p className="eyebrow">CONTENT IDENTITY</p><h3>Image integrity</h3></div><span>SHA</span></div>
        <div className="bib-inner">
          <p className="suite-muted">Stream SHA-256 over a regular local file using the existing source-identity engine. No raw disk or directory hashing.</p>
          <label className="path-field"><span>Local file path</span><input disabled={hashing||choosing} value={filePath} onChange={e=>{setFilePath(e.target.value);setIdentity(null);setFileError("");}} placeholder="Select an ISO, IMG or local file" /></label>
          <button className="suite-secondary" onClick={chooseFile} disabled={!available||hashing||choosing}>Browse local files</button>
          <label className="path-field"><span>Expected SHA-256 (optional)</span><input disabled={hashing} value={expected} onChange={e=>setExpected(e.target.value)} aria-invalid={!expectedValid} placeholder="64 hexadecimal characters" /></label>
          {!expectedValid && <p className="suite-error" role="alert">Enter a complete 64-character hexadecimal digest.</p>}
          <button className="plan-button" disabled={!available||hashing||choosing||!filePath.trim()||!expectedValid} onClick={inspect}>{hashing?"Reading file…":"Calculate SHA-256"}</button>
          {hashing && <p className="suite-muted" role="status">Reading source bytes. Completion depends on file size and storage speed.</p>}
          {fileError && <p className="suite-error" role="alert">{fileError}</p>}
          {identity && <div className="bib-receipt" role="status"><strong className={checksum==="mismatch"?"suite-error":checksum==="match"?"suite-match":""}>{checksum==="match"?"Digest matches supplied reference":checksum==="mismatch"?"Digest mismatch":"Digest calculated — no reference verified"}</strong><p>{identity.size_bytes.toLocaleString()} bytes read</p><code>{identity.sha256}</code><p className="suite-muted">{identity.canonical_path}</p><p className="suite-muted">Digest equality does not certify publisher authenticity or bootability.</p></div>}
        </div>
      </section>
    </div>
  </section>;
}
