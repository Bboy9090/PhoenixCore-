import { useCallback, useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";
import { useCommandManifest } from "./featureGates";

type LinuxMediaTools = { multiboot_uefi: boolean; legacy_bios: boolean; ext4: boolean; secure_boot: boolean; packages: Record<string, string> };

export interface LibraryItem {
  id: string;
  catalog_entry_id: string;
  catalog_entry_name?: string;
  file_name: string;
  size_bytes: number;
  sha256: string;
  status: "verified" | "failed" | "unverified" | "missing" | "modified";
  source_url: string;
  final_url?: string;
  downloaded_at: string;
  absolute_path?: string;
  verification?: { method?: string; trust_note?: string; error?: string; verified?: boolean };
}

interface CatalogEntry { id: string; name: string; version: string; family: string; checksum_verification_mode: string; source_url: string; official_checksum_source_url: string }

interface PersistenceReceipt { image_path: string; image_size_bytes: number; flavor: string; filesystem_label: string; persistence_partition_bytes: number; boot_note: string }

interface DownloadStatus {
  active: boolean;
  finished?: boolean;
  job_id?: string;
  url?: string;
  progress?: { state?: string; downloaded_bytes?: number; total_bytes?: number | null; error?: string; file_name?: string } | null;
  result?: { ok: boolean; detail?: string; item?: LibraryItem };
}

const isDesktopRuntime = () => "__TAURI__" in window;
const gb = (bytes?: number | null) => bytes == null ? "?" : bytes >= 1e9 ? `${(bytes / 1e9).toFixed(2)} GB` : `${(bytes / 1e6).toFixed(1)} MB`;
const STATUS_LABEL: Record<LibraryItem["status"], string> = { verified: "Verified", failed: "Not verified", unverified: "Not verified", missing: "File missing", modified: "Changed on disk" };

export default function ImageLibrary({ onUseImage }: { onUseImage?: (imagePath: string) => void }) {
  // Multiboot, persistence and the BIOS / Secure Boot options need Linux tools;
  // Mac and Windows builds do not report those commands, so they stay hidden there.
  const manifest = useCommandManifest();
  const linuxBuilds = manifest.has("linux_media_tools");
  const [tools, setTools] = useState<LinuxMediaTools | null>(null);
  useEffect(() => {
    if (linuxBuilds) invoke<LinuxMediaTools>("linux_media_tools").then(setTools).catch(() => setTools(null));
  }, [linuxBuilds]);
  const missing = (key: keyof Omit<LinuxMediaTools, "packages">) => tools !== null && !tools[key];
  const [persistSize, setPersistSize] = useState<Record<string, string>>({});
  const [persistent, setPersistent] = useState<Record<string, PersistenceReceipt>>({});
  const [filecopy, setFilecopy] = useState<Record<string, { image_path: string; image_size_bytes: number; files_copied: number; fat_label: string; warnings: string[] }>>({});
  const [multiSelect, setMultiSelect] = useState<Record<string, boolean>>({});
  const [multiboot, setMultiboot] = useState<{ image_path: string; image_size_bytes: number; manifest: { entries: { title: string; flavor: string; store?: string }[]; legacy_bios?: boolean }; secure_boot: string } | null>(null);
  const [items, setItems] = useState<LibraryItem[]>([]);
  const [partials, setPartials] = useState<{ url: string; downloaded_bytes: number; total_bytes: number | null }[]>([]);
  const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
  const [entryId, setEntryId] = useState("");
  const [url, setUrl] = useState("");
  const [manifestUrl, setManifestUrl] = useState("");
  const [signatureUrl, setSignatureUrl] = useState("");
  const [keys, setKeys] = useState<{ fingerprint: string; label: string; user_ids: string[] }[]>([]);
  const [keyForm, setKeyForm] = useState({ path: "", label: "", confirm: "" });
  const [sha256, setSha256] = useState("");
  const [board, setBoard] = useState("");
  const [download, setDownload] = useState<DownloadStatus | null>(null);
  const [message, setMessage] = useState("Download OS images from their publishers. An image is offered to Media Builder only after it verifies.");
  const [busy, setBusy] = useState(false);
  const [checkSha, setCheckSha] = useState<Record<string, string>>({});

  const refresh = useCallback(async () => {
    try {
      const listing = await invoke<{ items: LibraryItem[]; partial_downloads: typeof partials }>("library_list");
      setItems(listing.items);
      setPartials(listing.partial_downloads);
    } catch (error) {
      setMessage(`Image library unavailable: ${String(error)}`);
    }
  }, []);

  useEffect(() => {
    if (!isDesktopRuntime()) return;
    refresh();
    invoke<{ entries: CatalogEntry[] }>("load_os_image_catalog").then((c) => setCatalog(c.entries)).catch(() => undefined);
    invoke<{ keys: typeof keys }>("library_publisher_keys").then((k) => setKeys(k.keys)).catch(() => undefined);
  }, [refresh]);

  const handledJob = useRef<string | null>(null);
  useEffect(() => {
    if (!isDesktopRuntime()) return;
    const timer = window.setInterval(async () => {
      try {
        const status = await invoke<DownloadStatus>("library_download_status");
        if (status.active) setDownload(status);
        else if (status.finished) {
          // A finished outcome stays readable until the next download starts;
          // report each one once.
          if (status.job_id && handledJob.current === status.job_id) return;
          handledJob.current = status.job_id ?? null;
          setDownload(status);
          setMessage(status.result?.ok
            ? `${status.result.item?.file_name}: ${STATUS_LABEL[status.result.item!.status]}.${status.result.item?.status === "verified" ? "" : " Add the publisher's SHA-256 or checksum list and verify again."}`
            : `Download stopped: ${status.result?.detail ?? status.progress?.error ?? "unknown error"}${status.progress?.state === "interrupted" ? " Start it again with the same URL to resume." : ""}`);
          refresh();
        } else {
          // No job (cancelled, or the app restarted): stop showing it as active.
          setDownload((current) => (current?.active ? null : current));
        }
      } catch { /* status polling is best effort */ }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const entry = catalog.find((e) => e.id === entryId);
  const mode = entry?.checksum_verification_mode;

  async function start() {
    setBusy(true);
    try {
      await invoke("library_start_download", { catalogEntryId: entryId, url, manifestUrl: manifestUrl || null, signatureUrl: signatureUrl || null, sha256: sha256 || null, board: board || null });
      setDownload({ active: true, url, progress: { state: "starting" } });
      setMessage("Downloading. You can keep working; the download resumes if it is interrupted and started again with the same URL.");
    } catch (error) {
      setMessage(`Download could not start: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function act(command: string, args: Record<string, unknown>, done: string) {
    setBusy(true);
    try {
      await invoke(command, args);
      setMessage(done);
      await refresh();
    } catch (error) {
      setMessage(String(error));
    } finally {
      setBusy(false);
    }
  }

  const [legacyBios, setLegacyBios] = useState(false);
  const [secureBoot, setSecureBoot] = useState(false);

  async function buildMultiboot() {
    const chosen = items.filter((item) => multiSelect[item.id] && item.status === "verified");
    if (chosen.length === 0) return;
    setBusy(true);
    setMultiboot(null);
    setMessage("Building a multiboot USB image: GRUB plus the selected ISOs, unchanged, on a FAT32 partition (ISOs of 4 GiB or more go on a second ext4 partition).");
    try {
      const receipt = await invoke<NonNullable<typeof multiboot>>("library_build_multiboot_image", { items: chosen.map((item) => [item.id, item.catalog_entry_name ?? item.file_name]), legacyBios: legacyBios && !missing("legacy_bios"), secureBoot: secureBoot && !missing("secure_boot") });
      setMultiboot(receipt);
      setMessage(`Multiboot image ready with ${receipt.manifest.entries.length} systems${receipt.manifest.legacy_bios ? ", for UEFI and legacy BIOS" : ", for UEFI"}. ${receipt.secure_boot}.`);
    } catch (error) {
      setMessage(`Multiboot image could not be built: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  const [filecopyBios, setFilecopyBios] = useState(false);

  async function buildFilecopy(item: LibraryItem) {
    setBusy(true);
    setMessage("Copying the ISO's files onto a new FAT32 USB image. The ISO stays unchanged.");
    try {
      const receipt = await invoke<(typeof filecopy)[string]>("library_build_filecopy_image", { itemId: item.id, legacyBios: linuxBuilds && filecopyBios });
      setFilecopy({ ...filecopy, [item.id]: receipt });
      setMessage(`File-copy image ready: ${receipt.files_copied} files, label ${receipt.fat_label}.${receipt.warnings.length ? " Read the warnings before using it." : ""}`);
    } catch (error) {
      setMessage(`File-copy image could not be built: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function buildPersistent(item: LibraryItem) {
    const gbValue = Number(persistSize[item.id] ?? "4");
    if (!Number.isFinite(gbValue) || gbValue < 0.25 || gbValue > 64) {
      setMessage("Choose a persistence size between 0.25 and 64 GB.");
      return;
    }
    setBusy(true);
    setMessage("Building a persistent copy: the ISO is copied and a persistence partition is added to the copy. The original stays unchanged.");
    try {
      const receipt = await invoke<PersistenceReceipt>("library_build_persistent_image", { itemId: item.id, sizeMb: Math.round(gbValue * 1024) });
      setPersistent({ ...persistent, [item.id]: receipt });
      setMessage(`Persistent image ready (${receipt.flavor}). ${receipt.boot_note}`);
    } catch (error) {
      setMessage(`Persistent image could not be built: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  if (!isDesktopRuntime()) return <section className="panel"><div className="detail-body"><p>The image library needs the ARCWYRE Drive desktop engine.</p></div></section>;

  const progress = download?.progress;
  const pct = progress?.total_bytes ? Math.min(100, Math.round(((progress.downloaded_bytes ?? 0) / progress.total_bytes) * 100)) : null;

  return <div className="content-grid">
    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">DOWNLOAD</p><h3>Add an image</h3></div></div>
      <div className="detail-body">
        <p>{message}</p>
        <label className="path-field"><span>Operating system</span>
          <select value={entryId} onChange={(e) => setEntryId(e.target.value)}>
            <option value="">Choose…</option>
            {catalog.map((e) => <option key={e.id} value={e.id}>{e.name} {e.version}</option>)}
          </select>
        </label>
        {entry && <p className="suite-muted">Get the direct download link from {entry.source_url}. {mode === "official_publisher_manifest_or_user_supplied" ? `Checksums: ${entry.official_checksum_source_url}` : mode === "chromeos_recovery_manifest" ? "Checked against Google's recovery feed for the exact board." : "Checked against Apple's installer signature on a Mac."}</p>}
        <label className="path-field"><span>Direct download URL (https)</span><input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…/image.iso" /></label>
        {mode === "official_publisher_manifest_or_user_supplied" && <>
          <label className="path-field"><span>Publisher checksum list URL (SHA256SUMS), optional</span><input value={manifestUrl} onChange={(e) => setManifestUrl(e.target.value)} placeholder="https://…/SHA256SUMS" /></label>
          <label className="path-field"><span>Publisher signature of that list (SHA256SUMS.gpg / .sign), optional</span><input value={signatureUrl} onChange={(e) => setSignatureUrl(e.target.value)} placeholder="https://…/SHA256SUMS.gpg" /></label>
          <label className="path-field"><span>Or the published SHA-256, optional</span><input value={sha256} onChange={(e) => setSha256(e.target.value.trim().toLowerCase())} placeholder="64 hex characters" /></label>
        </>}
        {mode === "chromeos_recovery_manifest" && <label className="path-field"><span>Chromebook board name</span><input value={board} onChange={(e) => setBoard(e.target.value.trim().toLowerCase())} placeholder={entryId === "chromeos-flex" ? "reven" : "e.g. octopus"} /></label>}
        {download?.active ? <>
          <p><strong>{progress?.state === "verifying" ? "Verifying…" : `Downloading ${progress?.file_name ?? ""}`}</strong> {gb(progress?.downloaded_bytes)} of {gb(progress?.total_bytes)}{pct != null ? ` (${pct}%)` : ""}</p>
          {pct != null && <progress max={100} value={pct} style={{ width: "100%" }} />}
          <button className="suite-secondary" onClick={async () => { await act("library_cancel_download", {}, "Download paused. Start it again with the same URL to resume."); setDownload(null); }} disabled={busy}>Pause / cancel</button>
        </> : <button className="scan-button" onClick={start} disabled={busy || !entryId || !url.trim().startsWith("https://")}>Download and verify</button>}
        {partials.length > 0 && !download?.active && <p className="suite-muted">Paused downloads: {partials.map((p) => `${gb(p.downloaded_bytes)} of ${gb(p.total_bytes)}`).join(" · ")}. Start the same URL again to resume.</p>}
      </div>
    </section>
    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">PUBLISHER KEYS</p><h3>Signed checksum lists</h3></div></div>
      <div className="detail-body">
        <p className="suite-muted">Publishers sign their checksum lists. Import a publisher's public key (from the publisher's own website) to check those signatures. No key is trusted until you add it.</p>
        {keys.length === 0 ? <p className="suite-muted">No publisher keys trusted.</p> : keys.map((k) => <div className="recommendation" key={k.fingerprint}><strong>{k.label}</strong><p className="suite-muted" style={{ wordBreak: "break-all" }}>{k.fingerprint} · {k.user_ids.join(", ")}</p><button className="suite-secondary" disabled={busy} onClick={() => invoke("library_remove_publisher_key", { fingerprint: k.fingerprint }).then(() => invoke<{ keys: typeof keys }>("library_publisher_keys")).then((r) => setKeys(r.keys)).catch((e) => setMessage(String(e)))}>Remove</button></div>)}
        <label className="path-field"><span>Public key file (.asc / .gpg)</span><input value={keyForm.path} onChange={(e) => setKeyForm({ ...keyForm, path: e.target.value })} /></label>
        <label className="path-field"><span>Name (e.g. Ubuntu CD image signing)</span><input value={keyForm.label} onChange={(e) => setKeyForm({ ...keyForm, label: e.target.value })} /></label>
        <label className="path-field"><span>Type TRUST and the key's fingerprint (shown after a first try)</span><input value={keyForm.confirm} onChange={(e) => setKeyForm({ ...keyForm, confirm: e.target.value })} /></label>
        <button className="suite-secondary" disabled={busy || !keyForm.path.trim() || !keyForm.label.trim()} onClick={async () => {
          try {
            const result = await invoke<{ ok: boolean; detail?: string }>("library_trust_publisher_key", { keyPath: keyForm.path, label: keyForm.label, confirmation: keyForm.confirm });
            if (result && result.ok === false) { setMessage(result.detail ?? "Key not trusted."); return; }
            setKeyForm({ path: "", label: "", confirm: "" });
            setKeys((await invoke<{ keys: typeof keys }>("library_publisher_keys")).keys);
            setMessage("Publisher key trusted. Verify images again to check their signed checksum lists.");
          } catch (e) { setMessage(String(e)); }
        }}>Trust Publisher Key</button>
        <p className="suite-muted">Compare the fingerprint with the one the publisher lists on its website before you trust it.</p>
      </div>
    </section>
    <section className="details panel">
      <div className="panel-heading"><div><p className="eyebrow">LIBRARY</p><h3>Images on this computer</h3></div></div>
      <div className="detail-body">
        {manifest.has("library_build_multiboot_image") && items.some((item) => item.status === "verified" && catalog.find((e) => e.id === item.catalog_entry_id)?.family === "linux") && <div className="recommendation">
          <strong>Multiboot USB</strong>
          {missing("multiboot_uefi") && <p>Install {tools?.packages.multiboot_uefi} on this computer to build multiboot images.</p>}
          <p>Tick the Linux images below to put them on one USB with a boot menu. ISOs of 4 GB or more go on a second (ext4) partition. Secure Boot must be off on the PC unless you choose the signed loaders below.</p>
          {missing("legacy_bios") ? <p>Legacy BIOS option: install {tools?.packages.legacy_bios} to enable.</p> : <label className="acknowledgement"><input type="checkbox" checked={legacyBios} onChange={(e) => setLegacyBios(e.target.checked)} /><span>Also start on older PCs in legacy BIOS mode</span></label>}
          {missing("secure_boot") ? <p>Secure Boot option: install {tools?.packages.secure_boot} to enable.</p> : <label className="acknowledgement"><input type="checkbox" checked={secureBoot} onChange={(e) => setSecureBoot(e.target.checked)} /><span>Work with Secure Boot on, using the distribution's signed loaders (with Ubuntu's loaders only Ubuntu starts with Secure Boot on)</span></label>}
          <button className="suite-secondary" disabled={busy || !items.some((item) => multiSelect[item.id])} onClick={buildMultiboot}>Build Multiboot USB Image</button>
          {multiboot && <>
            <p>{multiboot.manifest.entries.map((e) => `${e.title} (${e.flavor}${e.store === "ext4" ? ", ext4 partition" : ""})`).join(" · ")} · {gb(multiboot.image_size_bytes)}</p>
            {onUseImage && <button className="suite-secondary" disabled={busy} onClick={() => onUseImage(multiboot.image_path)}>Write Multiboot Image With Media Builder</button>}
          </>}
        </div>}
        {items.length === 0 ? <p className="suite-muted">No images yet.</p> : items.map((item) => <div className={item.status === "verified" ? "recommendation" : "warning-box"} key={item.id}>
          {item.status === "verified" && catalog.find((e) => e.id === item.catalog_entry_id)?.family === "linux" && <label className="acknowledgement"><input type="checkbox" checked={multiSelect[item.id] ?? false} onChange={(e) => setMultiSelect({ ...multiSelect, [item.id]: e.target.checked })} /><span>Include in multiboot USB</span></label>}
          <strong>{item.file_name}</strong>
          <p>{item.catalog_entry_name ?? item.catalog_entry_id} · {gb(item.size_bytes)} · {STATUS_LABEL[item.status]}</p>
          <p className="suite-muted" style={{ wordBreak: "break-all" }}>SHA-256 {item.sha256}</p>
          {item.verification?.trust_note && <p className="suite-muted">{item.verification.trust_note}</p>}
          {item.verification?.error && <p className="suite-muted">{item.verification.error}</p>}
          {item.status !== "verified" && item.status !== "missing" && <>
            <label className="path-field"><span>Published SHA-256 to check against</span><input value={checkSha[item.id] ?? ""} onChange={(e) => setCheckSha({ ...checkSha, [item.id]: e.target.value.trim().toLowerCase() })} /></label>
            <button className="suite-secondary" disabled={busy} onClick={() => act("library_verify", { itemId: item.id, sha256: checkSha[item.id] || null, manifestPath: null, board: null }, "Verification finished.")}>Verify again</button>
          </>}
          {item.status === "verified" && onUseImage && item.absolute_path && <button className="suite-secondary" disabled={busy} onClick={() => onUseImage(item.absolute_path!)}>Write With Media Builder</button>}
          {item.status === "verified" && catalog.find((e) => e.id === item.catalog_entry_id)?.family === "linux" && <>
            {manifest.has("library_build_persistent_image") && !missing("ext4") && <>
              <label className="path-field"><span>Persistence size (GB) for a live USB that keeps changes</span><input value={persistSize[item.id] ?? "4"} onChange={(e) => setPersistSize({ ...persistSize, [item.id]: e.target.value })} /></label>
              <button className="suite-secondary" disabled={busy} onClick={() => buildPersistent(item)}>Make Persistent USB Image</button>
            </>}
            {linuxBuilds && !missing("legacy_bios") && <label className="acknowledgement"><input type="checkbox" checked={filecopyBios} onChange={(e) => setFilecopyBios(e.target.checked)} /><span>Copied-files USB also starts on older PCs in legacy BIOS mode (uses the ISO's own GRUB menu)</span></label>}
            <button className="suite-secondary" disabled={busy} onClick={() => buildFilecopy(item)}>Make USB By Copying Files</button>
            {filecopy[item.id] && <div className={filecopy[item.id].warnings.length ? "warning-box" : "recommendation"}>
              <strong>File-copy image · {filecopy[item.id].files_copied} files · label {filecopy[item.id].fat_label} · {gb(filecopy[item.id].image_size_bytes)}</strong>
              <p className="suite-muted">For ISOs that cannot be written raw. UEFI only; it does not prove the USB will boot.</p>
              {filecopy[item.id].warnings.map((w) => <p key={w}>{w}</p>)}
              {onUseImage && <button className="suite-secondary" disabled={busy} onClick={() => onUseImage(filecopy[item.id].image_path)}>Write File-Copy Image With Media Builder</button>}
            </div>}
            {persistent[item.id] && <div className="recommendation">
              <strong>Persistent image ready · {persistent[item.id].flavor} · {gb(persistent[item.id].persistence_partition_bytes)} "{persistent[item.id].filesystem_label}"</strong>
              <p>{persistent[item.id].boot_note}</p>
              {onUseImage && <button className="suite-secondary" disabled={busy} onClick={() => onUseImage(persistent[item.id].image_path)}>Write Persistent Image With Media Builder</button>}
            </div>}
          </>}
          <button className="suite-secondary" disabled={busy} onClick={() => act("library_remove", { itemId: item.id }, `${item.file_name} removed from the library.`)}>Remove</button>
        </div>)}
        <p className="suite-muted">Verification checks the image against its publisher's checksum, Google's ChromeOS feed or Apple's signature. It does not prove the drive will boot.</p>
      </div>
    </section>
  </div>;
}
