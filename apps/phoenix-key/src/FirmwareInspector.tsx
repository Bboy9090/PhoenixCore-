import { useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";
import { open } from "@tauri-apps/api/dialog";

type Kind = "samsung" | "fastboot";

interface SamsungSlot {
  slot: string;
  file_name: string;
  total_size_bytes: number;
  md5_status: "verified" | "mismatch" | "not_checked" | "no_footer" | "not_applicable";
  entries: { name: string; size_bytes: number; is_lz4: boolean; is_sparse_ext4: boolean; is_pit: boolean }[];
  wipes_userdata: boolean;
}
interface SamsungReport {
  valid: boolean;
  model_hint: string | null;
  build_hint: string | null;
  wipes_userdata: boolean;
  slots: Record<string, SamsungSlot>;
  ignored_files: string[];
  errors: string[];
  warnings: string[];
}
interface FastbootReport {
  valid: boolean;
  bundle_dir: string;
  android_info: { board: string | null; version_bootloader: string | null; version_baseband: string | null; source: string | null };
  steps: { order: number; stage: string; partition: string; file_name: string; size_bytes: number; sha256: string | null; slotted_on_ab_devices: boolean }[];
  update_archive_images: { name: string; uncompressed_bytes: number }[];
  total_payload_bytes: number;
  errors: string[];
  warnings: string[];
}

const MD5_LABEL: Record<SamsungSlot["md5_status"], string> = {
  verified: "MD5 verified",
  mismatch: "MD5 MISMATCH",
  not_checked: "MD5 not checked",
  no_footer: "no MD5 footer",
  not_applicable: "no checksum (PIT)",
};
const gb = (n: number) => (n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : `${(n / 1e6).toFixed(1)} MB`);

export default function FirmwareInspector() {
  const [kind, setKind] = useState<Kind>("samsung");
  const [folder, setFolder] = useState("");
  const [checkHashes, setCheckHashes] = useState(true);
  const [samsung, setSamsung] = useState<SamsungReport | null>(null);
  const [fastboot, setFastboot] = useState<FastbootReport | null>(null);
  const [busy, setBusy] = useState(false);
  // Each inspection gets a number; a reply for an older request, or for a folder
  // or type that has since changed, is dropped rather than shown under the new one.
  const request = useRef(0);
  const [inspected, setInspected] = useState("");
  const [message, setMessage] = useState("Check a phone firmware download before using it: Samsung Odin files (BL, AP, CP, CSC) or a Google Fastboot factory image. Nothing is sent to a phone.");

  function clearResults() {
    request.current += 1;
    setSamsung(null);
    setFastboot(null);
    setInspected("");
  }

  function changeFolder(next: string) {
    if (next !== folder) clearResults();
    setFolder(next);
  }

  async function choose() {
    try {
      const selected = await open({ directory: true, multiple: false, title: "Choose the extracted firmware folder" });
      if (typeof selected === "string") changeFolder(selected);
    } catch (error) {
      setMessage(`Folder picker could not open: ${String(error)}`);
    }
  }

  async function inspect() {
    clearResults();
    const id = request.current;
    const target = folder;
    setBusy(true);
    setMessage(checkHashes ? "Reading and checksumming the firmware. Large files take a few minutes." : "Reading the firmware.");
    try {
      if (kind === "samsung") {
        const report = await invoke<SamsungReport>("inspect_samsung_firmware", { paths: [target], verifyMd5: checkHashes });
        if (id !== request.current) return;
        setSamsung(report);
        setInspected(target);
        setMessage(report.valid ? "No blocking problems found. Read any warnings below: this checks the files, not whether the set is complete for your phone." : "Problems found. Read them before using this firmware.");
      } else {
        const report = await invoke<FastbootReport>("inspect_fastboot_factory", { folder: target, computeHashes: checkHashes });
        if (id !== request.current) return;
        setFastboot(report);
        setInspected(target);
        setMessage(report.valid ? "No blocking problems found. Read any warnings below: this checks the files, not whether the download is complete for your phone." : "Problems found. Read them before using this image.");
      }
    } catch (error) {
      if (id === request.current) setMessage(String(error));
    } finally {
      setBusy(false);
    }
  }

  const issues = (errors: string[], warnings: string[]) => <>
    {errors.map((e) => <div className="warning-box" key={e}><strong>Problem</strong><p>{e}</p></div>)}
    {warnings.map((w) => <p className="suite-muted" key={w}>⚠ {w}</p>)}
  </>;

  return <section className="details panel">
    <div className="panel-heading"><div><p className="eyebrow">PHONE FIRMWARE</p><h3>Firmware bundle check</h3></div></div>
    <div className="detail-body">
      <p>{message}</p>
      <label className="path-field"><span>Firmware type</span>
        <select value={kind} disabled={busy} onChange={(e) => { setKind(e.target.value as Kind); clearResults(); }}>
          <option value="samsung">Samsung (Odin .tar.md5)</option>
          <option value="fastboot">Google / Fastboot factory image</option>
        </select>
      </label>
      <label className="path-field"><span>Extracted firmware folder</span><input value={folder} disabled={busy} onChange={(e) => changeFolder(e.target.value)} /></label>
      <button className="suite-secondary" disabled={busy} onClick={choose}>Choose Folder</button>
      <label className="acknowledgement"><input type="checkbox" checked={checkHashes} onChange={(e) => setCheckHashes(e.target.checked)} /><span>{kind === "samsung" ? "Verify each file's MD5" : "Compute SHA-256 of each image"}</span></label>
      <button className="suite-secondary" disabled={busy || !folder.trim()} onClick={inspect}>Check Firmware</button>

      {inspected && (samsung || fastboot) && <p className="suite-muted">Results for {inspected}</p>}
      {samsung && <>
        <div className={samsung.valid ? "recommendation" : "warning-box"}>
          <strong>{samsung.valid ? "Inspected: no blocking problems" : "Not usable as is"}{samsung.model_hint ? ` · model ${samsung.model_hint}` : ""}{samsung.build_hint ? ` · build ${samsung.build_hint}` : ""}</strong>
          {samsung.wipes_userdata && <p>This set erases the phone's data (CSC or PIT). Use HOME_CSC instead of CSC to keep data.</p>}
        </div>
        {issues(samsung.errors, samsung.warnings)}
        {Object.values(samsung.slots).map((slot) => <div className={slot.md5_status === "mismatch" ? "warning-box" : "recommendation"} key={slot.slot}>
          <strong>{slot.slot} · {slot.file_name}</strong>
          <p>{gb(slot.total_size_bytes)} · {MD5_LABEL[slot.md5_status]} · {slot.entries.length} file{slot.entries.length === 1 ? "" : "s"}</p>
          <p className="suite-muted">{slot.entries.map((e) => `${e.name}${e.is_lz4 ? " (lz4)" : e.is_sparse_ext4 ? " (sparse)" : ""}`).join(" · ")}</p>
        </div>)}
        {samsung.ignored_files.length > 0 && <p className="suite-muted">Not firmware, ignored: {samsung.ignored_files.join(", ")}</p>}
      </>}

      {fastboot && <>
        <div className={fastboot.valid ? "recommendation" : "warning-box"}>
          <strong>{fastboot.valid ? "Inspected: no blocking problems" : "Not usable as is"}{fastboot.android_info.board ? ` · board ${fastboot.android_info.board}` : ""}</strong>
          <p>{gb(fastboot.total_payload_bytes)}{fastboot.android_info.version_bootloader ? ` · needs bootloader ${fastboot.android_info.version_bootloader}` : ""}{fastboot.android_info.version_baseband ? ` · baseband ${fastboot.android_info.version_baseband}` : ""}</p>
        </div>
        {fastboot.valid && fastboot.update_archive_images.length === 0 && <p className="suite-muted">⚠ No system image archive (image-*.zip) was found, so this is not a full factory image.</p>}
        {issues(fastboot.errors, fastboot.warnings)}
        <ol>{fastboot.steps.map((s) => <li key={s.order}><strong>{s.partition}</strong> · {s.file_name} · {gb(s.size_bytes)}{s.sha256 ? <span className="suite-muted" style={{ wordBreak: "break-all" }}> · SHA-256 {s.sha256}</span> : null}</li>)}</ol>
        {fastboot.update_archive_images.length > 0 && <p className="suite-muted">Inside the image zip: {fastboot.update_archive_images.map((i) => i.name).join(", ")}</p>}
      </>}
      <p className="suite-muted">This checks the files only. The order shown is what the vendor's flash tool would do; ARCWYRE Drive does not flash phones. Whether the phone uses A/B slots, and whether this build fits it, can only be confirmed on the phone itself.</p>
    </div>
  </section>;
}
