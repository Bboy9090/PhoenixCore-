import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";

interface PartitionRow {
  path: string;
  number: number;
  size_bytes: number;
  description: string;
  mounted: boolean;
  mount_points: string[];
}

const size = (n: number) => (n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : `${(n / 1e6).toFixed(0)} MB`);

// Lists the selected drive's partitions (read-only) and captures one of them.
// Mounted partitions are shown but cannot be chosen; the capture helper also
// refuses them and any partition that is not on this drive.
export default function PartitionPicker({ drivePath, busy, onCapture }: { drivePath: string; busy: boolean; onCapture: (partitionPath: string) => void }) {
  const [rows, setRows] = useState<PartitionRow[] | null>(null);
  const [chosen, setChosen] = useState("");
  const [error, setError] = useState("");
  // The drive the newest request was for; an answer for another drive is dropped.
  const current = useRef(drivePath);

  useEffect(() => {
    current.current = drivePath;
    setRows(null);
    setChosen("");
    setError("");
  }, [drivePath]);

  async function load() {
    setError("");
    const asked = drivePath;
    try {
      const result = await invoke<{ partitions: PartitionRow[] }>("list_drive_partitions", { targetDrive: asked });
      if (current.current !== asked) return;
      setRows(result.partitions);
      // A choice that is no longer listed, or is now mounted, is dropped.
      setChosen((current) => (result.partitions.some((p) => p.path === current && !p.mounted) ? current : ""));
    } catch (e) {
      if (current.current === asked) setError(String(e));
    }
  }

  return <div className="recommendation">
    <strong>Capture one partition instead</strong>
    {rows === null ? <button className="suite-secondary" disabled={busy} onClick={load}>Show Partitions</button> : rows.length === 0 ? <p className="suite-muted">No partitions found on this drive.</p> : <>
      {rows.map((row) => <label className="acknowledgement" key={row.path}>
        <input type="radio" name={`partition-${drivePath}`} disabled={row.mounted || busy} checked={chosen === row.path} onChange={() => setChosen(row.path)} />
        <span>#{row.number} · {size(row.size_bytes)} · {row.description}{row.mounted ? ` · in use (${row.mount_points.join(", ")}): unmount it first` : ""}</span>
      </label>)}
      <button className="suite-secondary" disabled={busy || !chosen} onClick={() => onCapture(chosen)}>Capture Selected Partition</button>
      <button className="suite-secondary" disabled={busy} onClick={load}>Refresh Partitions</button>
      <p className="suite-muted">A partition image has no partition table, so it can be inspected or restored to a partition later, but Media Builder will not write it over a whole drive.</p>
    </>}
    {error && <p className="suite-muted">{error}</p>}
  </div>;
}
