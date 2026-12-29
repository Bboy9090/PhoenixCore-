import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";

interface PartitionRow { path: string; number: number; size_bytes: number; description: string; mounted: boolean; mount_points: string[] }
interface Preparation { partition: string; drive: string; image_sha256: string; image_size_bytes: number; authorization_phrase: string }
interface Receipt { target_partition: string; bytes_written: number; readback_verified: boolean; image_sha256: string }

const size = (n: number) => (n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : `${(n / 1e6).toFixed(0)} MB`);

// Overwrite ONE partition of the selected drive with a raw partition image.
// Fresh scan + typed phrase bound to drive identity, partition and image hash;
// the helper refuses mounted partitions, whole disks and oversized images, and
// reads the partition back to verify.
export default function PartitionRestore({ drivePath, imagePath }: { drivePath: string; imagePath: string }) {
  const [rows, setRows] = useState<PartitionRow[] | null>(null);
  const [chosen, setChosen] = useState("");
  const [prep, setPrep] = useState<Preparation | null>(null);
  const [typed, setTyped] = useState("");
  const [ack, setAck] = useState(false);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  useEffect(() => { setRows(null); setChosen(""); setPrep(null); setTyped(""); setAck(false); setReceipt(null); setMessage(""); }, [drivePath, imagePath]);

  const run = async (work: () => Promise<void>) => { setBusy(true); try { await work(); } catch (e) { setMessage(String(e)); } finally { setBusy(false); } };

  return <div className="recommendation">
    <strong>Restore this image into one partition</strong>
    <p className="suite-muted">For partition images captured by ARCWYRE Drive. Only the chosen partition is overwritten; the rest of the drive is not touched.</p>
    {rows === null
      ? <button className="suite-secondary" disabled={busy} onClick={() => run(async () => setRows((await invoke<{ partitions: PartitionRow[] }>("list_drive_partitions", { targetDrive: drivePath })).partitions))}>Choose Target Partition</button>
      : rows.map((row) => <label className="acknowledgement" key={row.path}>
          <input type="radio" name={`restore-${drivePath}`} disabled={row.mounted || busy} checked={chosen === row.path} onChange={() => { setChosen(row.path); setPrep(null); setTyped(""); setAck(false); setReceipt(null); }} />
          <span>#{row.number} · {size(row.size_bytes)} · {row.description}{row.mounted ? ` · in use (${row.mount_points.join(", ")}): unmount it first` : ""}</span>
        </label>)}
    {chosen && !prep && <button className="prepare-button" disabled={busy} onClick={() => run(async () => { setPrep(await invoke<Preparation>("prepare_partition_restore", { targetDrive: drivePath, partition: chosen, imagePath })); setMessage(""); })}>Prepare Partition Restore</button>}
    {prep && !receipt && <div className="write-gate">
      <strong>Permanent erasure warning</strong>
      <p>Partition {prep.partition} on {prep.drive} will be overwritten with {size(prep.image_size_bytes)} (SHA-256 {prep.image_sha256.slice(0, 16)}…).</p>
      <code>{prep.authorization_phrase}</code>
      <label className="path-field"><span>Type the exact authorization phrase</span><input value={typed} onChange={(e) => setTyped(e.target.value)} /></label>
      <label className="acknowledgement"><input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} /><span>I understand everything on this partition will be destroyed.</span></label>
      <button className="write-button" disabled={busy || typed !== prep.authorization_phrase || !ack} onClick={() => run(async () => {
        setMessage("Writing the partition and reading it back…");
        setReceipt(await invoke<Receipt>("execute_partition_restore", { targetDrive: drivePath, partition: prep.partition, imagePath, authorization: typed, destructiveAcknowledgement: ack }));
        setMessage("");
      })}>Overwrite Partition and Verify</button>
    </div>}
    {receipt && <p><strong>Restored {receipt.target_partition}</strong> · {size(receipt.bytes_written)} written · read-back {receipt.readback_verified ? "matches the image" : "FAILED"}</p>}
    {message && <p className="suite-muted">{message}</p>}
  </div>;
}
