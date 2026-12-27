import { useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";
import FirmwareInspector from "./FirmwareInspector";

interface Disk {
  device: string;
  model: string | null;
  serial: string | null;
  size_bytes: number | null;
  transport: string | null;
  rotational: boolean | null;
  removable: boolean | null;
  verdict: "healthy" | "attention" | "failing" | "unknown";
  verdict_reasons: string[];
  health: Record<string, unknown> | null;
  smart_error?: string | null;
}

interface Report {
  schema: string;
  collected_at: string;
  platform: string;
  host: Record<string, string | number | null>;
  disks: Disk[];
  drive_scan_error?: string | null;
  batteries: { name: string; charge_percent: number | null; cycle_count: number | null; health_percent: number | null; status: string | null }[];
  tools_missing: string[];
  serials_included: boolean;
  report_sha256: string;
}

const isDesktopRuntime = () => "__TAURI__" in window;
const size = (bytes: number | null | undefined) => bytes == null ? "—" : bytes >= 1e12 ? `${(bytes / 1e12).toFixed(2)} TB` : `${(bytes / 1e9).toFixed(1)} GB`;
const VERDICT: Record<Disk["verdict"], { label: string; className: string }> = {
  healthy: { label: "Healthy", className: "good" },
  attention: { label: "Needs attention", className: "blocked" },
  failing: { label: "Failing", className: "blocked" },
  unknown: { label: "Unknown", className: "" },
};

export default function DiagnosticsDesk() {
  const [report, setReport] = useState<Report | null>(null);
  const [busy, setBusy] = useState(false);
  const [elevated, setElevated] = useState(false);
  const [includeSerials, setIncludeSerials] = useState(false);
  const [message, setMessage] = useState("Check this computer's hardware, drive health and battery. Nothing is changed.");

  async function run() {
    setBusy(true);
    setMessage(elevated ? "Collecting diagnostics. Your system asks for an administrator password so drive health can be read." : "Collecting diagnostics…");
    try {
      const result = await invoke<Report>("run_host_diagnostics", { elevated, includeSerials });
      setReport(result);
      const failing = result.disks.filter((d) => d.verdict === "failing").length;
      const attention = result.disks.filter((d) => d.verdict === "attention").length;
      const smartFailed = result.disks.filter((d) => d.smart_error).length;
      const incomplete = smartFailed ? ` The detailed SMART check failed for ${smartFailed} drive${smartFailed > 1 ? "s" : ""}; see each drive below.` : "";
      setMessage((result.drive_scan_error ? `The drive list could not be read (${result.drive_scan_error}), so drive health was not checked.` : failing ? `${failing} drive${failing > 1 ? "s report" : " reports"} failure. Back up its files now and stop using it.` : attention ? `${attention} drive${attention > 1 ? "s need" : " needs"} attention.` : "No drive reported a problem.") + incomplete);
    } catch (error) {
      setMessage(`Diagnostics did not complete: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function exportReport() {
    if (!report) return;
    try {
      const path = await invoke<string>("export_host_diagnostics", { report });
      setMessage(`Report saved: ${path}`);
    } catch (error) {
      setMessage(`Report could not be saved: ${String(error)}`);
    }
  }

  if (!isDesktopRuntime()) return <section className="panel"><div className="detail-body"><p>Diagnostics need the ARCWYRE Drive desktop engine.</p></div></section>;

  return <div className="content-grid">
    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">THIS COMPUTER</p><h3>Hardware and health</h3></div></div>
      <div className="detail-body">
        <p>{message}</p>
        <label className="acknowledgement"><input type="checkbox" checked={elevated} onChange={(e) => setElevated(e.target.checked)} /><span>Include drive health (SMART). Linux and macOS ask for an administrator password.</span></label>
        <label className="acknowledgement"><input type="checkbox" checked={includeSerials} onChange={(e) => setIncludeSerials(e.target.checked)} /><span>Include serial numbers in the report (otherwise each is replaced by a short fingerprint).</span></label>
        <button className="scan-button" onClick={run} disabled={busy}>{busy ? "Checking…" : "Run Diagnostics"}</button>
        {report && <>
          <dl>
            {(["manufacturer", "model", "os", "cpu", "logical_cpus", "memory_bytes", "firmware_version"] as const).map((key) => report.host[key] != null && <div key={key}><dt>{key.replace(/_/g, " ")}</dt><dd>{key === "memory_bytes" ? size(report.host[key] as number) : String(report.host[key])}</dd></div>)}
          </dl>
          {report.batteries.map((b) => <p key={b.name}>Battery {b.name}: {b.charge_percent ?? "?"}% charged{b.health_percent != null ? ` · ${b.health_percent}% of design capacity` : ""}{b.cycle_count != null ? ` · ${b.cycle_count} cycles` : ""}</p>)}
          {report.tools_missing.map((t) => <p className="suite-muted" key={t}>Not available: {t}</p>)}
          <button className="suite-secondary" onClick={exportReport} disabled={busy}>Save Report</button>
          <p className="suite-muted" style={{ wordBreak: "break-all" }}>Report SHA-256 {report.report_sha256} · collected {report.collected_at}</p>
        </>}
      </div>
    </section>
    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">DRIVES</p><h3>{report?.drive_scan_error ? "Drive scan failed" : report ? `${report.disks.length} drive${report.disks.length === 1 ? "" : "s"}` : "Run diagnostics to list drives"}</h3></div></div>
      <div className="detail-body">
        {report?.disks.map((disk) => <div className={disk.verdict === "failing" || disk.verdict === "attention" ? "warning-box" : "recommendation"} key={disk.device}>
          <strong>{disk.model ?? disk.device} · <b className={VERDICT[disk.verdict].className}>{VERDICT[disk.verdict].label}</b></strong>
          <p>{disk.device} · {size(disk.size_bytes)} · {disk.transport ?? "unknown bus"}{disk.rotational === true ? " · spinning disk" : disk.rotational === false ? " · solid state" : ""}{disk.removable ? " · removable" : ""}</p>
          {disk.verdict_reasons.map((r) => <p key={r}>{r}</p>)}
          {disk.health && <p className="suite-muted">{Object.entries(disk.health).filter(([k, v]) => k !== "source" && k !== "messages" && v != null).map(([k, v]) => `${k.replace(/_/g, " ")}: ${String(v)}`).join(" · ")}</p>}
          {Array.isArray(disk.health?.messages) && (disk.health!.messages as string[]).map((m) => <p className="suite-muted" key={m}>{m}</p>)}
        </div>)}
        <p className="suite-muted">Health comes from each drive's own SMART data or the operating system. It can show a drive is failing; a healthy result is not a guarantee.</p>
      </div>
    </section>
    <FirmwareInspector />
  </div>;
}
