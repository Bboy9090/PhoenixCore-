import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";
import { open } from "@tauri-apps/api/dialog";
import type { CommandManifest } from "./featureGates";

interface StepPlan { index: number; action: string; command: string; capability: string; summary: string; params: Record<string, unknown> }
interface RecipeInput { name: string; kind: "library_item" | "folder" | "file" | "int" | "bool" | "string"; label?: string }
interface RecipeReport {
  valid: boolean;
  runnable: boolean;
  trust: "built_in" | "signed" | "untrusted" | "unsigned";
  signer_key_id: string | null;
  id: string | null;
  version: string | null;
  title: string | null;
  description: string | null;
  capabilities: string[];
  inputs: RecipeInput[];
  steps: StepPlan[];
  recipe_sha256: string | null;
  errors: string[];
  warnings: string[];
}
interface TrustedKey { key_id: string; public_key_hex: string; label: string; added_at_unix: number }
interface LibraryItem { id: string; file_name: string; status: string; catalog_entry_name?: string | null }
interface StepResult { index: number; action: string; status: "ok" | "failed"; detail: string; result?: unknown }

const TRUST_LABEL: Record<RecipeReport["trust"], string> = {
  built_in: "Built into ARCWYRE Drive",
  signed: "Signed by a key you trust",
  untrusted: "Signed by a key you have not trusted: preview only",
  unsigned: "Unsigned: preview only",
};
const CAPABILITY_LABEL: Record<string, string> = {
  read: "reads this computer and files",
  network: "downloads from the internet",
  build_image: "builds image files",
  propose_write: "opens an image in Media Builder (you still authorize any write)",
};

function resolve(value: unknown, inputs: Record<string, string>, results: StepResult[]): unknown {
  if (Array.isArray(value)) return value.map((v) => resolve(v, inputs, results));
  if (typeof value !== "string") return value;
  const m = value.match(/^\$\{(inputs|steps)\.([a-z_0-9]+)(?:\.([a-z_0-9]+))?\}$/);
  if (!m) return value;
  if (m[1] === "inputs") return inputs[m[2]];
  const step = results[Number(m[2])];
  const field = m[3];
  const data = step?.result as Record<string, unknown> | undefined;
  const found = field && data ? (data[field] ?? (data.receipt as Record<string, unknown> | undefined)?.[field]) : undefined;
  if (found === undefined) throw new Error(`step ${m[2]} did not produce '${field}'`);
  return found;
}

// A field a step returned, at the top level or inside its receipt.
function outputField(result: unknown, field: string): unknown {
  const data = result as Record<string, unknown> | undefined;
  if (!data || typeof data !== "object") return undefined;
  return data[field] ?? (data.receipt as Record<string, unknown> | undefined)?.[field];
}

// What it takes to start an image a step built: persistence boot options and
// Secure Boot requirements. Kept with the image so they reach the user.
function bootRequirements(result: unknown): string[] {
  return ["boot_note", "secure_boot"]
    .map((key) => outputField(result, key))
    .filter((v): v is string => typeof v === "string" && v.length > 0);
}

export default function RecipesDesk({ manifest, onProposeImage }: { manifest: CommandManifest; onProposeImage: (path: string, note: string) => void }) {
  const [catalog, setCatalog] = useState<RecipeReport[]>([]);
  const [selected, setSelected] = useState<RecipeReport | null>(null);
  const [inputs, setInputs] = useState<Record<string, string>>({});
  const [library, setLibrary] = useState<LibraryItem[]>([]);
  const [results, setResults] = useState<StepResult[]>([]);
  const [keys, setKeys] = useState<TrustedKey[]>([]);
  const [newKey, setNewKey] = useState({ hex: "", label: "", confirmation: "" });
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("Recipes chain ARCWYRE Drive actions you already trust. They never write a drive: at most they open an image in Media Builder for you to authorize.");

  const refreshKeys = () => invoke<TrustedKey[]>("recipe_trusted_keys").then(setKeys).catch((e) => setMessage(String(e)));
  useEffect(() => {
    invoke<RecipeReport[]>("recipe_catalog").then(setCatalog).catch((e) => setMessage(String(e)));
    refreshKeys();
    if (manifest.has("library_list")) invoke<{ items: LibraryItem[] }>("library_list").then((l) => setLibrary(l.items.filter((i) => i.status === "verified"))).catch(() => undefined);
  }, []);

  function choose(report: RecipeReport) {
    setSelected(report);
    setResults([]);
    setInputs({});
  }

  async function openFile() {
    try {
      const path = await open({ multiple: false, title: "Open a recipe", filters: [{ name: "ARCWYRE Drive recipe", extensions: ["json"] }] });
      if (typeof path !== "string") return;
      choose(await invoke<RecipeReport>("inspect_recipe_file", { path }));
    } catch (e) {
      setMessage(String(e));
    }
  }

  const missingCommands = selected ? selected.steps.filter((s) => s.command && !manifest.has(s.command)).map((s) => s.action) : [];
  const missingInputs = selected ? selected.inputs.filter((i) => !(inputs[i.name] ?? "").trim()).map((i) => i.label ?? i.name) : [];

  async function runStep(step: StepPlan, done: StepResult[]): Promise<unknown> {
    const p = Object.fromEntries(Object.entries(step.params).map(([k, v]) => [k, resolve(v, inputs, done)])) as Record<string, any>;
    const num = (v: unknown) => Number(v);
    // Inputs arrive as text; a requested check must never be skipped because
    // "true" was typed rather than passed as a boolean.
    const bool = (v: unknown) => v === true || (typeof v === "string" && v.trim().toLowerCase() === "true");
    // Firmware checks report problems in the result instead of failing.
    const inspected = <T extends { valid: boolean; errors: string[] }>(report: T): T => {
      if (!report.valid) throw new Error(`problems found: ${report.errors.join("; ") || "see the firmware check"}`);
      return report;
    };
    switch (step.action) {
      case "diagnostics.run": return invoke("run_host_diagnostics", { elevated: false, includeSerials: bool(p.include_serials) });
      case "library.list": return invoke("library_list");
      case "library.verify": {
        const verified = await invoke<{ item?: { status?: string } }>("library_verify", { itemId: p.item_id, sha256: null, manifestPath: null, board: null });
        if (verified.item?.status !== "verified") throw new Error(`the image did not verify (status: ${verified.item?.status ?? "unknown"})`);
        return verified;
      }
      case "library.download": {
        const started = await invoke<{ job_id?: string }>("library_start_download", { catalogEntryId: p.catalog_entry_id, url: p.url, manifestUrl: p.manifest_url ?? null, signatureUrl: p.signature_url ?? null, sha256: p.sha256 ?? null, board: p.board ?? null });
        for (;;) {
          await new Promise((r) => setTimeout(r, 1500));
          const status = await invoke<{ active: boolean; finished?: boolean; job_id?: string; result?: { ok?: boolean; error?: string; detail?: string; item?: { id?: string; status?: string; verification?: { error?: string } } } }>("library_download_status");
          // The outcome is kept for every view, but it must be this run's job.
          if (started.job_id && status.job_id && status.job_id !== started.job_id) throw new Error("another download replaced this one");
          if (!status.active) {
            // The outcome is inside the result envelope; an inactive job without
            // one was cancelled or lost, which is not a finished download.
            if (!status.finished || !status.result) throw new Error("the download stopped before it finished");
            if (status.result.ok !== true) throw new Error(status.result.detail || status.result.error || "the download failed");
            // A finished download that did not verify is not usable.
            const item = status.result.item;
            if (item?.status !== "verified") throw new Error(`the download did not verify (status: ${item?.status ?? "unknown"}${item?.verification?.error ? `: ${item.verification.error}` : ""})`);
            if (!item.id) throw new Error("the download finished without a library item id");
            // Later steps refer to the new image as ${steps.N.item_id} (or .id).
            return { item_id: item.id, id: item.id, item, status: item.status };
          }
        }
      }
      case "image.persistent": return invoke("library_build_persistent_image", { itemId: p.item_id, sizeMb: num(p.size_mb) });
      case "image.multiboot": {
        const items = (p.items as string[]).map((id) => [id, library.find((i) => i.id === id)?.catalog_entry_name ?? library.find((i) => i.id === id)?.file_name ?? id]);
        return invoke("library_build_multiboot_image", { items, legacyBios: bool(p.legacy_bios), secureBoot: bool(p.secure_boot) });
      }
      case "firmware.samsung": return inspected(await invoke<{ valid: boolean; errors: string[]; warnings: string[] }>("inspect_samsung_firmware", { paths: [p.folder], verifyMd5: bool(p.verify_md5) }));
      case "firmware.fastboot": return inspected(await invoke<{ valid: boolean; errors: string[]; warnings: string[] }>("inspect_fastboot_factory", { folder: p.folder, computeHashes: bool(p.compute_hashes) }));
      case "drivers.inspect": {
        const report = await invoke<{ approved: boolean; problems: string[] }>("inspect_driver_folder", { folder: p.folder, manifestPath: null });
        if (!report.approved) throw new Error(`drivers not approved: ${report.problems.slice(0, 3).join("; ")}`);
        return report;
      }
      case "drivers.inject": return invoke("inject_windows_drivers", { wimPath: p.wim, index: num(p.index), driversFolder: p.folder, manifestPath: null });
      case "media.propose_write": {
        const path = String(p.image_from_step);
        // Boot instructions from the step that built this image travel with it,
        // so a persistent image is never booted without its boot option.
        const source = done.find((d) => outputField(d.result, "image_path") === path);
        const requirements = source ? bootRequirements(source.result) : [];
        const bootText = requirements.length ? ` To start it: ${requirements.join("; ")}.` : "";
        onProposeImage(path, `Recipe "${selected?.title}" prepared ${path}.${bootText} Scan media targets, pick the drive and authorize the write yourself.`);
        return { proposed_image: path, boot_requirements: requirements };
      }
      default: throw new Error(`unknown action ${step.action}`);
    }
  }

  async function run() {
    if (!selected?.runnable || !selected.recipe_sha256) return;
    setBusy(true);
    const done: StepResult[] = [];
    setResults([]);
    let outcome: "completed" | "failed" = "completed";
    for (const step of selected.steps) {
      setMessage(`Step ${step.index + 1} of ${selected.steps.length}: ${step.summary}…`);
      try {
        const result = await runStep(step, done);
        // Warnings (for example, that a firmware set erases the phone) are kept
        // in the step detail and the run receipt, not dropped.
        const { warnings, wipes_userdata, disks, drive_scan_error, tools_missing } = (result ?? {}) as {
          warnings?: unknown; wipes_userdata?: boolean; drive_scan_error?: string | null; tools_missing?: unknown;
          disks?: { device?: string; model?: string | null; verdict?: string; verdict_reasons?: string[] }[];
        };
        // A diagnostics report that collected fine can still describe failing
        // hardware or checks that could not run; those are findings, not "done".
        const diskNotes = (Array.isArray(disks) ? disks : [])
          .filter((d) => d.verdict === "failing" || d.verdict === "attention")
          .map((d) => `${d.model ?? d.device}: ${d.verdict}${d.verdict_reasons?.length ? ` (${d.verdict_reasons.join(", ")})` : ""}`);
        // Files a step produced are named in its detail and the run receipt,
        // so they can be found without searching the app's storage folder.
        const produced = (["output_wim", "image_path"] as const)
          .map((key) => outputField(result, key))
          .filter((v): v is string => typeof v === "string" && v.length > 0);
        const notes = [
          ...bootRequirements(result).map((r) => `to start this image: ${r}`),
          ...(wipes_userdata ? ["this firmware set erases the phone's data"] : []),
          ...(drive_scan_error ? [`drive list could not be read (${drive_scan_error}); drive health was not checked`] : []),
          ...diskNotes,
          ...(Array.isArray(tools_missing) ? tools_missing.map((t) => `not available: ${String(t)}`) : []),
          ...(Array.isArray(warnings) ? warnings.map(String) : []),
        ];
        const saved = produced.length ? `; saved ${produced.join(", ")}` : "";
        const detail = `done${saved}${notes.length ? `; warnings: ${notes.join("; ")}` : ""}`;
        done.push({ index: step.index, action: step.action, status: "ok", detail, result });
      } catch (e) {
        done.push({ index: step.index, action: step.action, status: "failed", detail: String(e) });
        outcome = "failed";
      }
      setResults([...done]);
      if (outcome === "failed") break;
    }
    try {
      const receipt = await invoke<string>("record_recipe_run", {
        recipeSha256: selected.recipe_sha256, recipeId: selected.id ?? "recipe", version: selected.version ?? "0.0.0", outcome,
        results: done.map(({ index, action, status, detail }) => ({ index, action, status, detail })),
      });
      setMessage(`${outcome === "completed" ? "Recipe finished" : "Recipe stopped at a failed step"}. Run receipt: ${receipt}`);
    } catch (e) {
      setMessage(`Recipe ${outcome}; the run receipt could not be saved: ${String(e)}`);
    }
    setBusy(false);
  }

  async function trustKey() {
    try {
      await invoke("trust_recipe_key", { publicKeyHex: newKey.hex, label: newKey.label, confirmation: newKey.confirmation });
      setNewKey({ hex: "", label: "", confirmation: "" });
      setMessage("Key trusted. Recipes it signs can now run; reopen the recipe file to re-check it.");
      refreshKeys();
    } catch (e) {
      setMessage(String(e));
    }
  }

  return <div className="content-grid">
    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">RECIPES</p><h3>Guided recipes</h3></div></div>
      <div className="detail-body">
        <p>{message}</p>
        {catalog.map((r) => <button key={r.id ?? r.title} className={`suite-secondary ${selected?.id === r.id ? "active" : ""}`} disabled={busy} onClick={() => choose(r)}>{r.title}</button>)}
        <button className="suite-secondary" disabled={busy} onClick={openFile}>Open Recipe File…</button>
        <p className="suite-muted">Recipe packs are data only. ARCWYRE Drive does not run third-party code.</p>
      </div>
    </section>

    {selected && <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">{selected.id} · v{selected.version}</p><h3>{selected.title}</h3></div></div>
      <div className="detail-body">
        <div className={selected.runnable ? "recommendation" : "warning-box"}><strong>{TRUST_LABEL[selected.trust]}{selected.signer_key_id ? ` (key ${selected.signer_key_id})` : ""}</strong>{selected.description && <p>{selected.description}</p>}</div>
        {selected.errors.map((e) => <div className="warning-box" key={e}><strong>Refused</strong><p>{e}</p></div>)}
        {selected.warnings.map((w) => <p className="suite-muted" key={w}>⚠ {w}</p>)}
        <p><strong>This recipe:</strong> {selected.capabilities.map((c) => CAPABILITY_LABEL[c] ?? c).join("; ")}</p>
        <ol>{selected.steps.map((s) => <li key={s.index}>{s.summary}{s.command && !manifest.has(s.command) ? " (not in this edition)" : ""}{results[s.index] ? ` · ${results[s.index].status === "ok" ? results[s.index].detail : `failed: ${results[s.index].detail}`}` : ""}</li>)}</ol>
        {selected.inputs.map((input) => <label className="path-field" key={input.name}><span>{input.label ?? input.name}</span>
          {input.kind === "library_item"
            ? <select value={inputs[input.name] ?? ""} onChange={(e) => setInputs({ ...inputs, [input.name]: e.target.value })}><option value="">Choose a verified image…</option>{library.map((i) => <option key={i.id} value={i.id}>{i.catalog_entry_name ?? i.file_name}</option>)}</select>
            : input.kind === "file"
              ? <span><input value={inputs[input.name] ?? ""} onChange={(e) => setInputs({ ...inputs, [input.name]: e.target.value })} /><button className="suite-secondary" onClick={async () => { const f = await open({ multiple: false }); if (typeof f === "string") setInputs({ ...inputs, [input.name]: f }); }}>Choose…</button></span>
            : input.kind === "folder"
              ? <span><input value={inputs[input.name] ?? ""} onChange={(e) => setInputs({ ...inputs, [input.name]: e.target.value })} /><button className="suite-secondary" onClick={async () => { const f = await open({ directory: true, multiple: false }); if (typeof f === "string") setInputs({ ...inputs, [input.name]: f }); }}>Choose…</button></span>
              : <input value={inputs[input.name] ?? ""} inputMode={input.kind === "int" ? "numeric" : undefined} onChange={(e) => setInputs({ ...inputs, [input.name]: e.target.value })} />}
        </label>)}
        {missingCommands.length > 0 && <p className="suite-muted">Not available in this edition: {missingCommands.join(", ")}.</p>}
        <button className="suite-secondary" disabled={busy || !selected.runnable || missingCommands.length > 0 || missingInputs.length > 0} onClick={run}>Run Recipe</button>
        {!selected.runnable && selected.valid && <p className="suite-muted">To run a signed recipe, trust its author's public key below.</p>}
      </div>
    </section>}

    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">TRUSTED AUTHORS</p><h3>Recipe signing keys</h3></div></div>
      <div className="detail-body">
        {keys.length === 0 ? <p className="suite-muted">No keys trusted. Only built-in recipes can run.</p> : keys.map((k) => <div className="recommendation" key={k.key_id}><strong>{k.label} · {k.key_id}</strong><button className="suite-secondary" disabled={busy} onClick={() => invoke("remove_recipe_key", { keyId: k.key_id }).then(() => {
          refreshKeys();
          // A signed recipe that was checked against the old key list must be
          // checked again before it can run.
          if (selected && selected.trust !== "built_in") {
            setSelected(null);
            setResults([]);
            setMessage("Key removed. Open the recipe again to check its signature against the keys you still trust.");
          }
        }).catch((e) => setMessage(String(e)))}>Remove</button></div>)}
        <label className="path-field"><span>Author's public key (64 hex characters)</span><input value={newKey.hex} onChange={(e) => setNewKey({ ...newKey, hex: e.target.value.trim() })} /></label>
        <label className="path-field"><span>Name for this author</span><input value={newKey.label} onChange={(e) => setNewKey({ ...newKey, label: e.target.value })} /></label>
        <label className="path-field"><span>Type TRUST followed by the key id to confirm</span><input value={newKey.confirmation} onChange={(e) => setNewKey({ ...newKey, confirmation: e.target.value })} /></label>
        <button className="suite-secondary" disabled={busy || newKey.hex.length !== 64} onClick={trustKey}>Trust This Key</button>
        <p className="suite-muted">Only trust keys you received from the author directly. A trusted key lets that author's recipes download images and build image files on this computer.</p>
      </div>
    </section>
  </div>;
}
