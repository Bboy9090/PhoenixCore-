import { useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";
import { open } from "@tauri-apps/api/dialog";

interface Inspection {
  approved: boolean;
  problems: string[];
  manifest_checked: boolean;
  packages: { inf: string; approved: boolean; catalogs: { file: string; status: string | null; signer: string | null }[] }[];
}
interface Injection { output_wim: string; output_sha256: string; published_drivers_added: string[]; index: number }

const isWindowsHost = typeof navigator !== "undefined" && /Win/i.test(navigator.platform || navigator.userAgent);

// Checks a driver package and adds it to a copy of a Windows image. Never
// touches a disk; the original WIM is never changed; unsigned drivers are refused.
export default function DriverInjector() {
  const [folder, setFolder] = useState("");
  const [manifest, setManifest] = useState("");
  const [wim, setWim] = useState("");
  const [index, setIndex] = useState("1");
  const [inspection, setInspection] = useState<Inspection | null>(null);
  const [result, setResult] = useState<Injection | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("Add network, storage or chipset drivers to Windows installation media. Every driver catalog must carry a valid signature; the original image is never changed.");

  const pick = async (directory: boolean, set: (v: string) => void) => {
    const chosen = await open({ directory, multiple: false });
    if (typeof chosen === "string") set(chosen);
  };

  async function check() {
    setBusy(true);
    setResult(null);
    try {
      const report = await invoke<Inspection>("inspect_driver_folder", { folder, manifestPath: manifest || null });
      setInspection(report);
      setMessage(report.approved ? "Every driver package is signed and approved." : "Some drivers cannot be added. See the problems below.");
    } catch (e) {
      setMessage(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function inject() {
    setBusy(true);
    setMessage("Adding drivers to a copy of the image with DISM. This can take several minutes.");
    try {
      const receipt = await invoke<Injection>("inject_windows_drivers", { wimPath: wim, index: Number(index), driversFolder: folder, manifestPath: manifest || null });
      setResult(receipt);
      setMessage(`Added ${receipt.published_drivers_added.length} driver package(s). The new image is ready; the original was not changed.`);
    } catch (e) {
      setMessage(String(e));
    } finally {
      setBusy(false);
    }
  }

  return <section className="details panel">
    <div className="panel-heading"><div><p className="eyebrow">WINDOWS DRIVERS</p><h3>Add drivers to a Windows image</h3></div></div>
    <div className="detail-body">
      <p>{message}</p>
      <label className="path-field"><span>Driver package folder (.inf + .cat)</span><input value={folder} onChange={(e) => { setFolder(e.target.value); setInspection(null); }} /></label>
      <button className="suite-secondary" disabled={busy} onClick={() => pick(true, (v) => { setFolder(v); setInspection(null); })}>Choose Folder</button>
      <label className="path-field"><span>Approved driver manifest (optional, JSON)</span><input value={manifest} onChange={(e) => { setManifest(e.target.value); setInspection(null); }} /></label>
      <button className="suite-secondary" disabled={busy || !folder.trim()} onClick={check}>Check Drivers</button>
      {inspection && <>
        {inspection.problems.map((p) => <div className="warning-box" key={p}><strong>Refused</strong><p>{p}</p></div>)}
        {inspection.packages.map((pkg) => <p key={pkg.inf} className="suite-muted">{pkg.approved ? "✓" : "✗"} {pkg.inf} · {pkg.catalogs.map((c) => `${c.file}: ${c.status ?? "?"}${c.signer ? ` (${c.signer})` : ""}`).join(", ")}</p>)}
      </>}
      {!isWindowsHost ? <p className="suite-muted">Adding drivers uses Windows DISM, so it runs only on a Windows PC. Checking works everywhere, but signatures can only be confirmed on Windows.</p> : <>
        <label className="path-field"><span>Windows image (install.wim or boot.wim)</span><input value={wim} onChange={(e) => setWim(e.target.value)} /></label>
        <button className="suite-secondary" disabled={busy} onClick={() => pick(false, setWim)}>Choose Image</button>
        <label className="path-field"><span>Image index</span><input value={index} inputMode="numeric" onChange={(e) => setIndex(e.target.value.replace(/\D/g, ""))} /></label>
        <button className="suite-secondary" disabled={busy || !inspection?.approved || !wim.trim() || !index} onClick={inject}>Add Drivers To A Copy</button>
      </>}
      {result && <div className="recommendation">
        <strong>New image · index {result.index}</strong>
        <p style={{ wordBreak: "break-all" }}>{result.output_wim}</p>
        <p className="suite-muted" style={{ wordBreak: "break-all" }}>SHA-256 {result.output_sha256} · added {result.published_drivers_added.join(", ")}</p>
      </div>}
    </div>
  </section>;
}
