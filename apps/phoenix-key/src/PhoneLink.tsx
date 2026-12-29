import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";

export interface PhoneProposal {
  id: string;
  kind: string;
  catalog_entry_id: string | null;
  target_drive_path: string | null;
  target_model: string | null;
  target_arch: string | null;
  note: string | null;
  received_at_unix: number;
}

interface PairingInfo {
  session_id: string;
  hosts: string[];
  port: number;
  expires_at_unix: number;
  verification_code: string;
  pairing_code: string;
  qr_svg: string;
  allowed_scopes: string[];
}

interface BridgeStatus {
  active: boolean;
  session_id: string | null;
  expires_at_unix: number | null;
  phone_seen: boolean;
  accepted_requests: number;
  rejected_requests: number;
  proposals: PhoneProposal[];
  activity: { at_unix: number; accepted: boolean; method: string; path: string; note: string }[];
}

const isDesktopRuntime = () => "__TAURI__" in window;

function remaining(expiresAt: number | null | undefined, now: number) {
  if (!expiresAt) return "—";
  const left = Math.max(0, expiresAt - now);
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

export default function PhoneLink({ onUseProposal }: { onUseProposal: (proposal: PhoneProposal) => void }) {
  const [pairing, setPairing] = useState<PairingInfo | null>(null);
  const [status, setStatus] = useState<BridgeStatus | null>(null);
  const [message, setMessage] = useState("Start a phone link to pair ARCWYRE Drive Mobile on the same Wi-Fi network.");
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(Math.floor(Date.now() / 1000));
  const [showCode, setShowCode] = useState(false);

  useEffect(() => {
    if (!isDesktopRuntime()) return;
    const refresh = () => {
      setNow(Math.floor(Date.now() / 1000));
      invoke<BridgeStatus>("companion_bridge_status").then(setStatus).catch(() => undefined);
    };
    refresh();
    const timer = window.setInterval(refresh, 1500);
    return () => window.clearInterval(timer);
  }, []);

  async function start() {
    setBusy(true);
    try {
      const info = await invoke<PairingInfo>("start_companion_bridge", { ttlSeconds: 600 });
      setPairing(info);
      setShowCode(false);
      setMessage("Scan the code with ARCWYRE Drive Mobile, then check that both screens show the same verification number.");
    } catch (error) {
      setMessage(`Phone link could not start: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    setBusy(true);
    try {
      setStatus(await invoke<BridgeStatus>("stop_companion_bridge"));
      setPairing(null);
      setMessage("Phone link stopped. The pairing secret is discarded; the phone must pair again.");
    } finally {
      setBusy(false);
    }
  }

  const active = status?.active === true;
  if (!isDesktopRuntime()) {
    return <section className="panel"><div className="detail-body"><p>The phone link needs the ARCWYRE Drive desktop engine.</p></div></section>;
  }

  return <div className="content-grid">
    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">ARCWYRE DRIVE MOBILE</p><h3>Pair a phone</h3></div></div>
      <div className="detail-body">
        <p>{message}</p>
        <ul className="suite-muted">
          <li>Read and propose only: the phone can see drives, catalog entries and guides, and send a plan to this desktop.</li>
          <li>Erasing or writing a drive always happens here, after a fresh scan and the typed authorization phrase.</li>
          <li>The link closes automatically after 10 minutes, or when you stop it.</li>
        </ul>
        {!active && <button className="scan-button" onClick={start} disabled={busy}>{busy ? "Starting…" : "Start Phone Link"}</button>}
        {active && pairing && <div className="phone-link-pairing">
          <img alt="Pairing QR code for ARCWYRE Drive Mobile" width={232} height={232} src={`data:image/svg+xml;utf8,${encodeURIComponent(pairing.qr_svg)}`} />
          <dl>
            <div><dt>Verification number</dt><dd><strong className="phone-link-code">{pairing.verification_code.slice(0, 3)} {pairing.verification_code.slice(3)}</strong></dd></div>
            <div><dt>Address</dt><dd>{pairing.hosts.map(host => `${host}:${pairing.port}`).join(" · ")}</dd></div>
            <div><dt>Closes in</dt><dd>{remaining(status?.expires_at_unix, now)}</dd></div>
            <div><dt>Phone</dt><dd>{status?.phone_seen ? "Connected" : "Waiting for the phone…"}</dd></div>
          </dl>
          <button className="suite-secondary" onClick={() => setShowCode(!showCode)}>{showCode ? "Hide pairing code" : "No camera? Show pairing code"}</button>
          {showCode && <><p className="suite-muted">Paste this into the phone. Anyone with this code can read drive information until the link closes.</p><code className="plan-output" style={{ wordBreak: "break-all" }}>{pairing.pairing_code}</code></>}
        </div>}
        {active && !pairing && <p>A phone link from earlier is still open until {remaining(status?.expires_at_unix, now)}. Stop it to start a new pairing.</p>}
        {active && <button className="suite-secondary" onClick={stop} disabled={busy}>Stop Phone Link</button>}
      </div>
    </section>
    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">DESKTOP INBOX</p><h3>Proposals from the phone</h3></div></div>
      <div className="detail-body">
        {(status?.proposals.length ?? 0) === 0 ? <p className="suite-muted">No proposals yet. A plan sent from the phone appears here for review.</p> :
          status!.proposals.slice().reverse().map(proposal => <div className="warning-box" key={proposal.id + proposal.received_at_unix}>
            <strong>{proposal.kind === "media_build" ? "Build recovery media" : "Diagnosis note"}</strong>
            {proposal.catalog_entry_id && <p>Image: {proposal.catalog_entry_id}</p>}
            {proposal.target_drive_path && <p>Target drive: {proposal.target_drive_path}</p>}
            {proposal.target_model && <p>Computer: {proposal.target_model}{proposal.target_arch ? ` (${proposal.target_arch})` : ""}</p>}
            {proposal.note && <p>Note: {proposal.note}</p>}
            {proposal.kind === "media_build" && <button className="suite-secondary" onClick={() => onUseProposal(proposal)}>Review in Media Builder</button>}
          </div>)}
        <p className="suite-muted">Requests accepted {status?.accepted_requests ?? 0} · refused {status?.rejected_requests ?? 0}</p>
        {(status?.activity.length ?? 0) > 0 && <ul className="suite-muted">{status!.activity.slice(-8).reverse().map(item => <li key={`${item.at_unix}-${item.path}-${item.note}`}>{item.accepted ? "✓" : "✕"} {item.method} {item.path} {item.accepted ? "" : `(${item.note})`}</li>)}</ul>}
      </div>
    </section>
  </div>;
}
