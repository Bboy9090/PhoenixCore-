import { useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";

interface MacInstallerReceipt {
  image_path: string;
  image_size_bytes: number;
  installer: string;
  macos_version: string;
  target_mac: string;
  boot_steps: string[];
  bootability_claim: string;
}

const isMacHost = typeof navigator !== "undefined" && /Mac/i.test(navigator.platform || navigator.userAgent);

export default function MacInstallerBuilder({ onUseImage }: { onUseImage?: (imagePath: string) => void }) {
  const [installerPath, setInstallerPath] = useState("/Applications/Install macOS Sequoia.app");
  const [targetMac, setTargetMac] = useState<"apple-silicon" | "intel">("apple-silicon");
  const [receipt, setReceipt] = useState<MacInstallerReceipt | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("Builds a bootable macOS installer image with Apple's own createinstallmedia. Nothing is written to a drive here; Media Builder writes the image after you authorize it.");

  if (!isMacHost) {
    return <section className="details panel"><div className="panel-heading"><div><p className="eyebrow">MACOS INSTALLER</p><h3>macOS installer USB</h3></div></div>
      <div className="detail-body"><p className="suite-muted">macOS installer media needs a Mac: Apple's createinstallmedia and hdiutil only run on macOS. Open ARCWYRE Drive on a Mac with the installer app downloaded from the App Store.</p></div></section>;
  }

  async function build() {
    setBusy(true);
    setReceipt(null);
    setMessage("Building the installer image. macOS will ask for your administrator password; this takes 10 to 30 minutes.");
    try {
      const result = await invoke<MacInstallerReceipt>("build_macos_installer_image", { installerPath, targetMac });
      setReceipt(result);
      setMessage(`Built the macOS ${result.installer} ${result.macos_version} installer image.`);
    } catch (error) {
      setMessage(String(error));
    } finally {
      setBusy(false);
    }
  }

  return <section className="details panel">
    <div className="panel-heading"><div><p className="eyebrow">MACOS INSTALLER</p><h3>macOS installer USB</h3></div></div>
    <div className="detail-body">
      <p>{message}</p>
      <label className="path-field"><span>Installer app (from the App Store or softwareupdate --fetch-full-installer)</span><input value={installerPath} onChange={(e) => setInstallerPath(e.target.value)} /></label>
      <label className="path-field"><span>Mac it will boot</span>
        <select value={targetMac} onChange={(e) => setTargetMac(e.target.value as "apple-silicon" | "intel")}>
          <option value="apple-silicon">Apple silicon (M-series)</option>
          <option value="intel">Intel Mac</option>
        </select>
      </label>
      <button className="suite-secondary" disabled={busy || !installerPath.trim()} onClick={build}>Build macOS Installer Image</button>
      {receipt && <div className="recommendation">
        <strong>{receipt.installer} {receipt.macos_version} · {(receipt.image_size_bytes / 1e9).toFixed(1)} GB</strong>
        <ol>{receipt.boot_steps.map((step) => <li key={step}>{step}</li>)}</ol>
        <p className="suite-muted">This app has not checked that your Mac model supports this macOS version. Check Apple's compatibility list before installing.</p>
        {onUseImage && <button className="suite-secondary" disabled={busy} onClick={() => onUseImage(receipt.image_path)}>Write With Media Builder</button>}
      </div>}
    </div>
  </section>;
}
