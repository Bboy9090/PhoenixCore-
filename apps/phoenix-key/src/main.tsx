import React, { useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { invoke } from "@tauri-apps/api/tauri";
import RecoveryCenter from "./RecoveryCenter";
import PhoneLink, { type PhoneProposal } from "./PhoneLink";
import ImageLibrary, { type LibraryItem } from "./ImageLibrary";
import FeatureGate from "./FeatureGate";
import PartitionPicker from "./PartitionPicker";
import RecipesDesk from "./RecipesDesk";
import DriverInjector from "./DriverInjector";
import PartitionRestore from "./PartitionRestore";
import FirmwareInspector from "./FirmwareInspector";
import { useCommandManifest } from "./featureGates";
import MacInstallerBuilder from "./MacInstallerBuilder";
import DiagnosticsDesk from "./DiagnosticsDesk";
import RecoveryDesk from "./RecoveryDesk";
import BootStudio from "./BootStudio";
import "./styles.css";
import "./unified-shell.css";
import StudioPalette from "./StudioPalette";
import "./obsidian-studio.css";

type View = "overview" | "devices" | "media" | "recovery" | "inspection" | "opencore" | "portable" | "phone" | "library" | "diagnostics" | "recipes";
type DeviceMode = "Normal" | "Recovery" | "Dfu" | "Bootloader" | "Fastboot" | "Adb" | "MassStorage" | "Unknown";

interface DeviceInfo {
  bus_number: number;
  address: number;
  vendor_id: number;
  product_id: number;
  vendor_name?: string | null;
  manufacturer?: string | null;
  product_name?: string | null;
  serial_number?: string | null;
  platform: string;
  transport: string;
  mode: DeviceMode;
  recommended_workflow?: string;
}

interface MediaTarget {
  drive_path: string;
  display_name: string;
  stable_id?: string | null;
  serial?: string | null;
  size_human: string;
  is_removable: boolean;
  is_external: boolean;
  is_fixed: boolean;
  is_system: boolean;
  bus_protocol?: string | null;
  confidence: string;
  is_eligible: boolean;
  warnings: string[];
  block_reasons: string[];
}

interface MediaScan {
  schema: string;
  device_count: number;
  devices: MediaTarget[];
  scan_warnings?: string[];
}

interface DistributionProfile {
  schema: string;
  channel: string;
  host_os?: string;
  store_safe: boolean;
  hardware_scan: boolean;
  media_planning: boolean;
  physical_media_write: boolean;
  external_helper_execution: boolean;
  cloud_acquisition: boolean;
  native_recovery_analysis: boolean;
}

interface WritePreparation {
  schema: string;
  target: string;
  target_identity_sha256: string;
  target_size_bytes: number;
  image_path: string;
  image_size_bytes: number;
  authorization_phrase: string;
  write_candidate: boolean;
  raw_write_assessment: RawWriteAssessment;
}

interface RawWriteAssessment {
  container_type: string;
  scheme: string;
  raw_write_allowed: boolean;
  media_family: string;
  bios_boot_structures: string[];
  uefi_boot_structures: string[];
  efi_loaders_observed: string[];
  optical_el_torito_platforms: string[];
  linux_kernel_observed: boolean;
  notes: string[];
  bootability_claim: string;
}

const hex = (value: number) => value.toString(16).padStart(4, "0").toUpperCase();
const isDesktopRuntime = () => "__TAURI__" in window;

function App() {
  const [view, setView] = useState<View>("overview");
  const [theme, setTheme] = useState<"obsidian" | "arctic" | "titanium">("obsidian");
  const [devices, setDevices] = useState<DeviceInfo[]>([]);
  const [media, setMedia] = useState<MediaTarget[]>([]);
  const [selectedDevice, setSelectedDevice] = useState<number | null>(null);
  const [selectedMedia, setSelectedMedia] = useState<number | null>(null);
  const [phoneProposal, setPhoneProposal] = useState<PhoneProposal | null>(null);
  const [libraryImages, setLibraryImages] = useState<LibraryItem[]>([]);
  const [captureReceipt, setCaptureReceipt] = useState<{ image_path: string; image_sha256: string; source_size_bytes: number; source: string; image_format?: string; sparse_bytes_skipped?: number; compressed?: { format: string; size_bytes: number } | null } | null>(null);
  const [captureFormat, setCaptureFormat] = useState<"raw" | "gz" | "xz">("raw");

  const [imagePath, setImagePath] = useState("");
  const [driveEvidence, setDriveEvidence] = useState<Record<string, unknown> | null>(null);
  const [plan, setPlan] = useState<Record<string, unknown> | null>(null);
  const [writePreparation, setWritePreparation] = useState<WritePreparation | null>(null);
  const [authorization, setAuthorization] = useState("");
  const [destructiveAcknowledgement, setDestructiveAcknowledgement] = useState(false);
  const [writeReceipt, setWriteReceipt] = useState<Record<string, unknown> | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("Desktop engine required for live hardware results.");
  const [distributionProfile, setDistributionProfile] = useState<DistributionProfile | null>(null);
  const manifest = useCommandManifest();
  const libraryAvailable = manifest.has("library_list");
  useEffect(() => {
    if (view !== "media" || !libraryAvailable) return;
    invoke<{ items: LibraryItem[] }>("library_list").then((listing) => setLibraryImages(listing.items.filter((item) => item.status === "verified"))).catch(() => setLibraryImages([]));
  }, [view, libraryAvailable]);

  async function restoreFromCapture(receipt: NonNullable<typeof captureReceipt>) {
    let path = receipt.image_path;
    if (receipt.compressed) {
      setBusy(true);
      setMessage("Expanding the compressed capture and checking it against the capture receipt…");
      try {
        const expanded = await invoke<{ image_path: string }>("expand_capture_image", { imagePath: receipt.image_path, expectedSha256: receipt.image_sha256 });
        path = expanded.image_path;
      } catch (error) {
        setMessage(`The compressed capture could not be expanded: ${String(error)}. Nothing was selected.`);
        setBusy(false);
        return;
      }
      setBusy(false);
    }
    setImagePath(path); setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null);
    setMessage("Captured image selected. To restore it, pick the destination drive and complete the normal plan and authorization.");
  }

  async function captureDrive(drivePath: string, partitionPath?: string) {
    const windows = distributionProfile?.host_os === "windows";
    setBusy(true);
    setCaptureReceipt(null);
    setMessage(windows
      ? "Capturing the whole drive to an image, read-only. Remove its drive letters first; ARCWYRE Drive must be running as administrator."
      : "Capturing the whole drive to an image, read-only. Your system asks for an administrator password; unmount the drive's volumes first.");
    try {
      const receipt = await invoke<NonNullable<typeof captureReceipt>>("capture_drive_image", { targetDrive: drivePath, verifySource: true, compress: captureFormat === "raw" ? null : captureFormat, partition: partitionPath ?? null });
      setCaptureReceipt(receipt);
      setMessage(`${partitionPath ? "Partition" : "Drive"} captured and verified against a second read. Nothing was written to it.`);
    } catch (error) {
      setMessage(`Capture did not complete: ${String(error)}. Run it again to resume.`);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!isDesktopRuntime()) return;
    invoke<DistributionProfile>("distribution_profile")
      .then((profile) => {
        setDistributionProfile(profile);
        if (profile.store_safe) {
          setView("recovery");
          setMessage(
            "Store-safe edition: native recovery analysis is available; hardware scans, media writing, and external helpers are disabled.",
          );
        }
      })
      .catch(() => setDistributionProfile(null));
  }, []);

  const activeDevice = selectedDevice === null ? undefined : devices[selectedDevice];
  const activeMedia = selectedMedia === null ? undefined : media[selectedMedia];
  const specialModes = useMemo(
    () => devices.filter((device) => device.mode !== "Normal" && device.mode !== "Unknown").length,
    [devices],
  );

  async function scanDevices() {
    if (isDesktopRuntime() && distributionProfile?.hardware_scan !== true) {
      setMessage("Hardware scanning is disabled in this store-safe distribution.");
      return;
    }
    if (!isDesktopRuntime()) {
      setMessage("Live USB scanning is unavailable in a browser. Open ARCWYRE Drive Desktop.");
      return;
    }
    setBusy(true);
    setMessage("BootForge is reading connected USB endpoints…");
    try {
      const result = await invoke<DeviceInfo[]>("scan_connected_devices");
      setDevices(result);
      setSelectedDevice(result.length ? 0 : null);
      setMessage(result.length
        ? `${result.length} actionable service device${result.length === 1 ? "" : "s"} detected.`
        : "No actionable phones, recovery devices, or service-mode hardware detected.");
    } catch (error) {
      setDevices([]);
      setSelectedDevice(null);
      setMessage(`Peripheral scan failed: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function scanMedia() {
    if (isDesktopRuntime() && distributionProfile?.media_planning !== true) {
      setMessage("Media planning is disabled in this store-safe distribution.");
      return;
    }
    if (!isDesktopRuntime()) {
      setMessage("Live media scanning is unavailable in a browser. Open ARCWYRE Drive Desktop.");
      return;
    }
    setBusy(true);
    setDriveEvidence(null);
    setPlan(null);
    setWritePreparation(null);
    setWriteReceipt(null);
    setMessage("PhoenixCore is identifying removable media targets…");
    try {
      const result = await invoke<MediaScan>("scan_media_targets");
      setMedia(result.devices);
      setSelectedMedia(null); // Operator must explicitly choose a physical target.
      setMessage(`${result.device_count} storage target${result.device_count === 1 ? "" : "s"} inspected.`);
    } catch (error) {
      setMedia([]);
      setSelectedMedia(null);
      setMessage(`Media scan failed: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function inspectDriveEvidence() {
    if (!activeMedia || !isDesktopRuntime()) return;
    const hostOs = distributionProfile?.host_os;
    const cmd =
      hostOs === "macos"
        ? "inspect_macos_media_target"
        : hostOs === "linux"
          ? "inspect_linux_media_target"
          : null;
    if (!cmd) return;
    setBusy(true);
    setDriveEvidence(null);
    setMessage("Capturing read-only whole-disk evidence…");
    try {
      const result = await invoke<Record<string, unknown>>(cmd, {
        targetDrive: activeMedia.drive_path,
      });
      setDriveEvidence(result);
      setMessage("Read-only whole-disk evidence captured. No bytes were written.");
    } catch (error) {
      setDriveEvidence(null);
      setMessage(`Drive evidence inspection failed: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function buildPlan() {
    if (!activeMedia || !imagePath.trim()) return;
    setBusy(true);
    setMessage("PhoenixCore is validating a non-destructive build plan…");
    try {
      const result = await invoke<Record<string, unknown>>("plan_media_build", {
        targetDrive: activeMedia.drive_path,
        imagePath: imagePath.trim(),
      });
      setPlan(result);
      setWritePreparation(null);
      setAuthorization("");
      setDestructiveAcknowledgement(false);
      setWriteReceipt(null);
      setMessage("Dry-run plan generated. No bytes were written.");
    } catch (error) {
      setPlan(null);
      setMessage(`Plan validation failed: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function prepareWrite() {
    if (distributionProfile?.physical_media_write !== true) {
      setMessage(
        distributionProfile?.store_safe
          ? "Physical media writing is disabled in this store-safe distribution."
          : "Physical media writing is not available on this host platform.",
      );
      return;
    }
    if (!activeMedia || !imagePath.trim()) return;
    setBusy(true);
    setAuthorization("");
    setDestructiveAcknowledgement(false);
    setWriteReceipt(null);
    setMessage("Re-scanning the physical drive and building an identity-bound authorization…");
    try {
      const result = await invoke<WritePreparation>("prepare_media_write", {
        targetDrive: activeMedia.drive_path,
        imagePath: imagePath.trim(),
      });
      setWritePreparation(result);
      setMessage("Safe-device gate passed. Review the identity and type the exact authorization phrase.");
    } catch (error) {
      setWritePreparation(null);
      setMessage(`Write preparation blocked: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  async function executeWrite() {
    if (distributionProfile?.physical_media_write !== true) {
      setMessage(
        distributionProfile?.store_safe
          ? "Physical media writing is disabled in this store-safe distribution."
          : "Physical media writing is not available on this host platform.",
      );
      return;
    }
    if (!activeMedia || !writePreparation || !destructiveAcknowledgement) return;
    setBusy(true);
    setWriteReceipt(null);
    setMessage("Writing and verifying the selected removable device. Do not disconnect it…");
    try {
      const result = await invoke<Record<string, unknown>>("execute_media_write", {
        targetDrive: activeMedia.drive_path,
        imagePath: imagePath.trim(),
        authorization,
        destructiveAcknowledgement,
      });
      setWriteReceipt(result);
      setMessage("Write completed and full SHA-256 readback verification passed.");
    } catch (error) {
      setMessage(`Physical write blocked or failed: ${String(error)}`);
    } finally {
      setBusy(false);
    }
  }

  const heading = view === "overview"
    ? { eyebrow: "UNIFIED RECOVERY WORKSPACE", title: "Recover with confidence." }
    : view === "opencore" ? { eyebrow: "OPENCORE STUDIO", title: "Target-specific EFI evidence." }
    : view === "portable" ? { eyebrow: "PORTABLE WINDOWS", title: "Inspect the existing boot chain." }
    : view === "inspection"
      ? { eyebrow: "BOOT IT BACK", title: "Hardware signals and image integrity." }
      : view === "devices"
    ? { eyebrow: "CONNECTED DEVICE FORGE", title: "Know what is connected before a tool acts." }
    : view === "media"
      ? { eyebrow: "PHOENIX MEDIA BUILDER", title: "Prove the target and image before a byte moves." }
    : view === "phone"
      ? { eyebrow: "PHONE LINK", title: "Diagnose from the phone. Write from the desk." }
    : view === "library"
      ? { eyebrow: "IMAGE LIBRARY", title: "Download once. Verify before it is used." }
    : view === "diagnostics"
      ? { eyebrow: "DIAGNOSTICS", title: "Know the machine before you fix it." }
    : view === "recipes"
      ? { eyebrow: "RECIPES", title: "Chain trusted steps. Authorize every write yourself." }
      : { eyebrow: "WINDOWS RECOVERY FORGE", title: "Understand the backup before recovery changes anything." };

  return (
    <main className="app-shell flagship-shell" data-theme={theme}>
      <aside className="sidebar">
        <div className="brand-mark" aria-hidden="true"><svg viewBox="0 0 48 48" width="34" height="34"><path d="M24 4C29 15 38 17 37 28C36 38 29 43 24 44C10 39 8 29 14 21C14 27 18 30 21 30C16 18 23 13 24 4Z" fill="currentColor"/><path d="M24 25C31 32 28 37 24 39C19 37 18 32 24 25Z" fill="#ffe2b0"/></svg></div>
        <div className="brand-copy"><span>ARCWYRE Drive</span><small>Boot It Back · powered by BootForge</small></div>
        <nav aria-label="Primary">
          <p className="nav-section-label">WORKSPACES</p>
          <button aria-current={view === "overview" ? "page" : undefined} className={`nav-item ${view === "overview" ? "active" : ""}`} onClick={() => setView("overview")} disabled={busy}><span>▦</span> Command Center</button>
          <button aria-current={view === "inspection" ? "page" : undefined} className={`nav-item ${view === "inspection" ? "active" : ""}`} onClick={() => setView("inspection")} disabled={busy}><span>◎</span> Boot It Back</button>
          <button className={`nav-item ${view === "devices" ? "active" : ""}`} onClick={() => setView("devices")} disabled={busy || (isDesktopRuntime() && distributionProfile?.hardware_scan !== true)}><span>⌁</span> Device Forge</button>
          <button className={`nav-item ${view === "media" ? "active" : ""}`} onClick={() => setView("media")} disabled={busy || (isDesktopRuntime() && distributionProfile?.media_planning !== true)}><span>◇</span> Media Builder</button>
          {(!manifest.desktop || manifest.has("library_list")) && <button className={`nav-item ${view === "library" ? "active" : ""}`} onClick={() => setView("library")} disabled={busy}><span>▤</span> Image Library</button>}
          {(!manifest.desktop || manifest.has("run_host_diagnostics") || manifest.has("inspect_samsung_firmware")) && <button className={`nav-item ${view === "diagnostics" ? "active" : ""}`} onClick={() => setView("diagnostics")} disabled={busy}><span>♥</span> Diagnostics</button>}
          {(!manifest.desktop || manifest.has("recipe_catalog")) && <button className={`nav-item ${view === "recipes" ? "active" : ""}`} onClick={() => setView("recipes")} disabled={busy}><span>☰</span> Recipes</button>}
          <button className={`nav-item ${view === "recovery" ? "active" : ""}`} onClick={() => setView("recovery")} disabled={busy}><span>↻</span> Recovery Center</button>
          {(!manifest.desktop || manifest.has("start_companion_bridge")) && <button className={`nav-item ${view === "phone" ? "active" : ""}`} onClick={() => setView("phone")} disabled={busy}><span>◫</span> Phone Link</button>}
          <p className="nav-section-label nav-roadmap-label">BOOT SPECIALISTS</p>
          <button className={`nav-item ${view === "opencore" ? "active" : ""}`} onClick={() => setView("opencore")} disabled={busy || (isDesktopRuntime() && distributionProfile?.hardware_scan !== true)}>OpenCore Studio</button>
          <button className={`nav-item ${view === "portable" ? "active" : ""}`} onClick={() => setView("portable")} disabled={busy || (isDesktopRuntime() && distributionProfile?.hardware_scan !== true)}>Portable Windows</button>
          <div className="suite-roadmap-label">Boot Doctor · planning only</div>
        </nav>
        <div className="studio-preferences">
          <label htmlFor="studio-theme">Appearance</label>
          <select id="studio-theme" value={theme} onChange={e=>setTheme(e.target.value as typeof theme)}>
            <option value="obsidian">Obsidian</option><option value="arctic">Arctic</option><option value="titanium">Titanium</option>
          </select>
        </div>
        <div className="safety-card">
          <strong>{distributionProfile?.store_safe ? "Store-safe recovery inspector" : "Safe-device writer"}</strong>
          <p>
            {distributionProfile?.store_safe
              ? "This distribution is read-only by design: no hardware scanning, external helper execution, cloud acquisition, or physical media writing."
              : "Only live-verified external USB, SD, or MMC targets can write. Boot, system, internal, ambiguous, or changed devices remain blocked."}
          </p>
        </div>
        <footer>Reignite · Rebuild · Reboot</footer>
      </aside>

      <section className="workspace">
        <header className="topbar">
          <div><p className="eyebrow">{heading.eyebrow}</p><h1>{heading.title}</h1></div>
          <div className="studio-toolbar"><StudioPalette busy={busy} current={view} navigate={setView} hardwareAvailable={distributionProfile?.hardware_scan === true || !isDesktopRuntime()} mediaAvailable={distributionProfile?.media_planning === true || !isDesktopRuntime()} diagnosticsAvailable={distributionProfile?.store_safe !== true} />
          <div className="runtime-pill">
            <i className={isDesktopRuntime() && distributionProfile ? "online" : ""} />
            {distributionProfile?.store_safe
              ? "Store-safe desktop"
              : isDesktopRuntime()
                ? distributionProfile ? "Desktop profile loaded" : "Desktop profile unavailable"
                : "Browser shell only"}
          </div></div>
        </header>

        {(view === "devices" || view === "media") && (
          <div className="hero-panel">
            <div role="status"><span className="status-label">SYSTEM STATUS</span><h2>{busy ? "Reading the signal…" : "ARCWYRE Drive is standing by."}</h2><p>{message}</p></div>
            <button className="scan-button" onClick={view === "devices" ? scanDevices : scanMedia} disabled={busy}>{busy ? "Scanning…" : view === "devices" ? "Scan Connected Devices" : "Scan Media Targets"}</button>
          </div>
        )}

        {view === "overview" ? (
          <CommandCenter navigate={setView} hardwareAvailable={distributionProfile?.hardware_scan === true || !isDesktopRuntime()} mediaAvailable={distributionProfile?.media_planning === true || !isDesktopRuntime()} />
        ) : view === "opencore" || view === "portable" ? (
          <BootStudio key={view} mode={view} available={isDesktopRuntime() && distributionProfile?.hardware_scan === true} />
        ) : view === "recipes" ? (
          <FeatureGate manifest={manifest} requiredCommand="recipe_catalog" feature="Recipes">
            <RecipesDesk manifest={manifest} onProposeImage={(path, note) => { setImagePath(path); setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null); setView("media"); setMessage(note); }} />
          </FeatureGate>
        ) : view === "diagnostics" ? (
          <>
            <FeatureGate manifest={manifest} requiredCommand="run_host_diagnostics" feature="Host diagnostics" unavailableMessage="Drive health and host checks need system tools that this edition does not run. Firmware checks below still work.">
              <DiagnosticsDesk />
            </FeatureGate>
            <FeatureGate manifest={manifest} requiredCommand="inspect_samsung_firmware" feature="Firmware bundle check">
              <FirmwareInspector />
            </FeatureGate>
          </>
        ) : view === "library" ? (
          <>
          <FeatureGate manifest={manifest} requiredCommand="library_list" feature="Image Library">
          <ImageLibrary onUseImage={(path) => { setImagePath(path); setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null); setView("media"); setMessage("Image loaded from the library. Scan media targets, pick the USB drive, generate the plan and authorize the write."); }} />
          </FeatureGate>
          <FeatureGate manifest={manifest} requiredCommand="inspect_driver_folder" feature="Windows driver tools">
          <DriverInjector />
          </FeatureGate>
          <FeatureGate manifest={manifest} requiredCommand="build_macos_installer_image" feature="macOS installer builder">
          <MacInstallerBuilder onUseImage={(path) => { setImagePath(path); setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null); setView("media"); setMessage("Image loaded from the library. Scan media targets, pick the USB drive, generate the plan and authorize the write."); }} />
          </FeatureGate></>
        ) : view === "phone" ? (
          <FeatureGate manifest={manifest} requiredCommand="start_companion_bridge" feature="Phone Link">
          <PhoneLink onUseProposal={(proposal) => {
            setPhoneProposal(proposal);
            const match = media.findIndex((item) => item.drive_path === proposal.target_drive_path);
            setSelectedMedia(match >= 0 ? match : null);
            // Evidence from inspecting another drive must never sit under the
            // proposed target.
            setDriveEvidence(null);
            setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null);
            setView("media");
          }} />
          </FeatureGate>
        ) : view === "inspection" ? (
          <RecoveryDesk available={isDesktopRuntime() && distributionProfile?.hardware_scan === true} />
        ) : view === "devices" ? (
          <>
            <div className="metric-grid"><Metric label="Actionable" value={devices.length.toString()} detail="phones and service devices" /><Metric label="Special modes" value={specialModes.toString()} detail="recovery, DFU, ADB or fastboot" /><Metric label="Engine" value="BOOTFORGE" detail="low-level detection boundary" accent /></div>
            <div className="content-grid">
              <Inventory title="Service-device inventory" count={devices.length} empty="No actionable device is connected. Mouse, keyboard, receivers, hubs, host controllers, and internal USB endpoints are intentionally hidden.">
                {devices.map((device, index) => <button className={`item-row ${selectedDevice === index ? "selected" : ""}`} key={`${device.bus_number}-${device.address}-${device.vendor_id}-${device.product_id}`} onClick={() => setSelectedDevice(index)}><span className="device-orb">{device.platform === "Apple" ? "A" : "U"}</span><span><strong>{device.product_name || "USB Device"}</strong><small>{hex(device.vendor_id)}:{hex(device.product_id)}</small></span><b>{device.mode}</b></button>)}
              </Inventory>
              <section className="details panel"><PanelHeading eyebrow="SIGNAL REPORT" title="Device details" />{activeDevice ? <div className="detail-body"><div className="device-title"><span className="device-orb large">{activeDevice.platform === "Apple" ? "A" : "U"}</span><div><h4>{activeDevice.product_name || "USB Device"}</h4><p>{activeDevice.manufacturer || activeDevice.vendor_name || "Unknown manufacturer"}</p></div></div><dl><Detail label="Hardware ID" value={`${hex(activeDevice.vendor_id)}:${hex(activeDevice.product_id)}`} /><Detail label="Mode" value={activeDevice.mode} /><Detail label="Platform" value={activeDevice.platform} /><Detail label="Transport" value={activeDevice.transport} /><Detail label="Bus / Address" value={`${activeDevice.bus_number} / ${activeDevice.address}`} /><Detail label="Serial" value={activeDevice.serial_number || "Not exposed"} /></dl><div className="recommendation"><span>APPROVED NEXT ROUTE</span><strong>{activeDevice.recommended_workflow || "Standard inspection"}</strong><p>PhoenixCore may route verified, owner-authorized work to a governed tool adapter.</p></div></div> : <Empty text="Select a detected device to open its signal report." />}</section>
            </div>
          </>
        ) : view === "media" ? (
          <>
            {phoneProposal && <div className="warning-box" role="status"><strong>Proposal from ARCWYRE Drive Mobile</strong><p>{phoneProposal.catalog_entry_id ? `Image: ${phoneProposal.catalog_entry_id}. ` : ""}{phoneProposal.target_drive_path ? `Target drive: ${phoneProposal.target_drive_path}. ` : ""}{phoneProposal.target_drive_path && !media.some((item) => item.drive_path === phoneProposal.target_drive_path) ? "Scan media targets to find this drive. " : ""}Choose the image file, generate the plan and complete the authorization here; the phone cannot write.</p><button className="suite-secondary" onClick={() => setPhoneProposal(null)}>Dismiss</button></div>}
            <div className="metric-grid"><Metric label="Targets" value={media.length.toString()} detail="storage devices inspected" /><Metric label="Eligible" value={media.filter((item) => item.is_eligible).length.toString()} detail="removable, non-system targets" /><Metric label="Write mode" value="GUARDED" detail="safe external devices only" accent /></div>
            <div className="content-grid">
              <Inventory title="Media targets" count={media.length} empty="Connect a removable USB drive, then scan media targets.">
                {media.map((item, index) => <button className={`item-row ${selectedMedia === index ? "selected" : ""}`} key={item.drive_path} onClick={() => { setSelectedMedia(index); setDriveEvidence(null); setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null); }}><span className="device-orb">M</span><span><strong>{item.display_name}</strong><small>{item.drive_path} · {item.size_human}</small></span><b className={item.is_eligible ? "good" : "blocked"}>{item.is_eligible ? "Eligible" : "Blocked"}</b></button>)}
              </Inventory>
              <section className="details panel"><PanelHeading eyebrow="BUILD CONTRACT" title="Verified media writer" />{activeMedia ? <div className="detail-body"><dl><Detail label="Target" value={activeMedia.drive_path} /><Detail label="Capacity" value={activeMedia.size_human} /><Detail label="Confidence" value={activeMedia.confidence} /><Detail label="Protocol" value={activeMedia.bus_protocol || "Unknown"} /><Detail label="Stable ID" value={activeMedia.stable_id || "Not exposed"} /></dl>{activeMedia.warnings.length > 0 && <div className="warning-box"><strong>Target warnings</strong>{activeMedia.warnings.map(warning => <p key={warning}>{warning}</p>)}</div>}{activeMedia.block_reasons.length > 0 && <div className="warning-box"><strong>Target blocked</strong>{activeMedia.block_reasons.map(reason => <p key={reason}>{reason}</p>)}</div>}{(distributionProfile?.host_os === "macos" || distributionProfile?.host_os === "linux") && activeMedia.drive_path.startsWith("/dev/") && <><button className="suite-secondary" onClick={inspectDriveEvidence} disabled={busy}>Inspect Drive Evidence</button><label className="path-field"><span>Capture format</span><select value={captureFormat} onChange={(e) => setCaptureFormat(e.target.value as "raw" | "gz" | "xz")} disabled={busy}><option value="raw">Raw image (empty space skipped)</option><option value="gz">Compressed, gzip (faster)</option><option value="xz">Compressed, xz (smaller, slower)</option></select></label><button className="suite-secondary" disabled={busy} onClick={() => captureDrive(activeMedia.drive_path)}>Capture This Drive To An Image</button><PartitionPicker drivePath={activeMedia.drive_path} busy={busy} onCapture={(partitionPath) => captureDrive(activeMedia.drive_path, partitionPath)} />{captureReceipt && <div className="recommendation"><strong>Captured {captureReceipt.source}</strong><p style={{ wordBreak: "break-all" }}>{captureReceipt.image_path}</p><p style={{ wordBreak: "break-all" }}>SHA-256 {captureReceipt.image_sha256}</p><p className="suite-muted">{captureReceipt.compressed ? `Compressed (${captureReceipt.compressed.format}) to ${(captureReceipt.compressed.size_bytes / 1e9).toFixed(2)} GB from ${(captureReceipt.source_size_bytes / 1e9).toFixed(2)} GB; expanded and re-checked before any restore.` : `Raw image${captureReceipt.sparse_bytes_skipped ? `, ${(captureReceipt.sparse_bytes_skipped / 1e9).toFixed(2)} GB of empty space left as holes` : ""}.`}</p><button className="suite-secondary" disabled={busy} onClick={() => restoreFromCapture(captureReceipt)}>Use As The Image To Write</button></div>}{driveEvidence && <pre className="plan-output">{JSON.stringify(driveEvidence, null, 2)}</pre>}</>}{distributionProfile?.host_os === "windows" && /^\\\\\.\\PHYSICALDRIVE\d+$/i.test(activeMedia.drive_path) && <><label className="path-field"><span>Capture format</span><select value={captureFormat} onChange={(e) => setCaptureFormat(e.target.value as "raw" | "gz" | "xz")} disabled={busy}><option value="raw">Raw image (empty space skipped)</option><option value="gz">Compressed, gzip (faster)</option><option value="xz">Compressed, xz (smaller, slower)</option></select></label><button className="suite-secondary" disabled={busy} onClick={() => captureDrive(activeMedia.drive_path)}>Capture This Drive To An Image</button><PartitionPicker drivePath={activeMedia.drive_path} busy={busy} onCapture={(partitionPath) => captureDrive(activeMedia.drive_path, partitionPath)} /><p className="suite-muted">Windows: ARCWYRE Drive must be running as administrator, and the drive must have no drive letters (remove them in Disk Management first). The boot/system disk is refused.</p>{captureReceipt && <div className="recommendation"><strong>Captured {captureReceipt.source}</strong><p style={{ wordBreak: "break-all" }}>{captureReceipt.image_path}</p><p style={{ wordBreak: "break-all" }}>SHA-256 {captureReceipt.image_sha256}</p><p className="suite-muted">{captureReceipt.compressed ? `Compressed (${captureReceipt.compressed.format}) to ${(captureReceipt.compressed.size_bytes / 1e9).toFixed(2)} GB from ${(captureReceipt.source_size_bytes / 1e9).toFixed(2)} GB; expanded and re-checked before any restore.` : `Raw image${captureReceipt.sparse_bytes_skipped ? `, ${(captureReceipt.sparse_bytes_skipped / 1e9).toFixed(2)} GB of empty space left as holes` : ""}.`}</p><button className="suite-secondary" disabled={busy} onClick={() => restoreFromCapture(captureReceipt)}>Use As The Image To Write</button></div>}</>}{libraryImages.length > 0 && <label className="path-field"><span>Verified library image</span><select value="" onChange={async (event) => { const id = event.target.value; if (!id) return; try { const path = await invoke<string>("library_image_path", { itemId: id }); setImagePath(path); setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null); } catch (error) { setMessage(String(error)); } }}><option value="">Choose a verified image…</option>{libraryImages.map((item) => <option key={item.id} value={item.id}>{item.catalog_entry_name ?? item.catalog_entry_id} · {item.file_name}</option>)}</select></label>}<label className="path-field"><span>Image path</span><input value={imagePath} onChange={(event) => { setImagePath(event.target.value); setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null); }} placeholder={distributionProfile?.host_os === "windows" ? "C:\\images\\phoenix.iso" : "/path/to/phoenix.iso"} /></label><button className="plan-button" onClick={buildPlan} disabled={busy || !activeMedia.is_eligible || !imagePath.trim()}>Generate Dry-Run Plan</button>{imagePath.trim() && manifest.has("prepare_partition_restore") && <PartitionRestore drivePath={activeMedia.drive_path} imagePath={imagePath.trim()} />}{plan && <><pre className="plan-output">{JSON.stringify(plan, null, 2)}</pre><button className="prepare-button" onClick={prepareWrite} disabled={busy || distributionProfile?.physical_media_write !== true}>Prepare Safe-Device Write</button></>}{writePreparation && <div className="write-gate"><strong>Permanent erasure warning</strong><p>ARCWYRE Drive will overwrite {writePreparation.target}. Identity: {writePreparation.target_identity_sha256}</p><dl><Detail label="Image layout" value={`${writePreparation.raw_write_assessment.container_type} · ${writePreparation.raw_write_assessment.scheme} · ${writePreparation.raw_write_assessment.media_family}`} /><Detail label="USB BIOS start" value={writePreparation.raw_write_assessment.bios_boot_structures.join("; ") || "Not observed"} /><Detail label="USB UEFI start" value={writePreparation.raw_write_assessment.uefi_boot_structures.join("; ") || "Not observed"} /><Detail label="EFI loaders" value={writePreparation.raw_write_assessment.efi_loaders_observed.join(", ") || "None read"} /></dl>{writePreparation.raw_write_assessment.notes.map(note => <p key={note}>{note}</p>)}<p>Layout check only: it does not prove the drive will boot.</p>{(distributionProfile?.host_os === "macos" || distributionProfile?.host_os === "linux") && <p>Your system will ask for an administrator password before writing. Unmount every volume on this drive first (Disk Utility or <code>diskutil unmountDisk</code> on macOS, <code>umount</code> on Linux); ARCWYRE Drive never unmounts it for you and refuses a mounted drive.</p>}<code>{writePreparation.authorization_phrase}</code><label className="path-field"><span>Type the exact authorization phrase</span><input value={authorization} onChange={(event) => setAuthorization(event.target.value)} /></label><label className="acknowledgement"><input type="checkbox" checked={destructiveAcknowledgement} onChange={(event) => setDestructiveAcknowledgement(event.target.checked)} /><span>I confirm this is the selected removable test device and understand all existing data will be destroyed.</span></label><button className="write-button" onClick={executeWrite} disabled={busy || distributionProfile?.physical_media_write !== true || authorization !== writePreparation.authorization_phrase || !destructiveAcknowledgement}>Erase, Write and Verify</button></div>}{writeReceipt && <pre className="receipt-output">{JSON.stringify(writeReceipt, null, 2)}</pre>}</div> : <Empty text="Select a scanned removable target to prepare a verified media write." />}</section>
            </div>
          </>
        ) : (
          <RecoveryCenter distributionProfile={distributionProfile} onUseMediaImage={(path) => { setImagePath(path); setPlan(null); setWritePreparation(null); setAuthorization(""); setDestructiveAcknowledgement(false); setWriteReceipt(null); setView("media"); setMessage("Windows installation image loaded. Scan media targets, pick the USB drive, generate the plan and authorize the write."); }} />
        )}
      </section>
    </main>
  );
}

function CommandCenter({ navigate, hardwareAvailable, mediaAvailable }: { navigate: (view: View) => void; hardwareAvailable: boolean; mediaAvailable: boolean }) {
  const stations: { view: View; title: string; label: string; detail: string; icon: string; enabled: boolean }[] = [
    { view: "inspection", title: "Boot It Back", label: "INSPECT & VERIFY", detail: "USB bus inventory, InspectIt image inspection, and local SHA-256 evidence.", icon: "◎", enabled: true },
    { view: "devices", title: "Device Forge", label: "HARDWARE DISCOVERY", detail: "Identify service devices and inspect actual hardware signals.", icon: "⌁", enabled: hardwareAvailable },
    { view: "media", title: "Media Builder", label: "GUARDED DEPLOYMENT", detail: "Inspect removable media, plan and explicitly authorize qualified writes.", icon: "◇", enabled: mediaAvailable },
    { view: "opencore", title: "OpenCore Studio", label: "TARGET MODEL & EFI", detail: "Select a pinned upstream model and inspect mounted EFI headers.", icon: "◇", enabled: hardwareAvailable },
    { view: "portable", title: "Portable Windows", label: "OFFLINE BOOT EVIDENCE", detail: "Inspect existing EFI and Windows system markers without modifying files.", icon: "↻", enabled: hardwareAvailable },
    { view: "recovery", title: "Recovery Center", label: "PRESERVE BEFORE REPAIR", detail: "Inspect Windows recovery sources, rollback requirements and repair plans.", icon: "↻", enabled: true },
  ];
  return <section className="command-center" aria-label="Recovery command center">
    <div className="command-hero">
      <div className="command-copy"><p className="eyebrow">REIGNITE / REBUILD / REBOOT</p><h2>Recovery, reimagined.<br/><em>Precision at every step.</em></h2><p>Choose a workspace to inspect evidence, prepare recovery media or plan a repair. Physical operations require the native engine and its existing authorization gates.</p><button className="scan-button" onClick={()=>navigate("recovery")}>Open Recovery Center <span aria-hidden="true">→</span></button></div>
      <div className="command-orbit" aria-hidden="true"><svg className="studio-reticle" viewBox="0 0 280 280"><circle cx="140" cy="140" r="132" fill="none" stroke="currentColor" strokeDasharray="1 8"/><path d="M140 0v20M140 260v20M0 140h20M260 140h20M43 43l12 12m170 170 12 12m0-194-12 12M55 225l-12 12" stroke="currentColor" fill="none"/><circle cx="140" cy="140" r="111" fill="none" stroke="currentColor" strokeOpacity=".22"/></svg><div className="orbit-ring orbit-outer"/><div className="orbit-ring orbit-middle"/><div className="orbit-ring orbit-inner"/><div className="orbit-core"><svg viewBox="0 0 100 100"><path d="M50 8C60 30 78 34 76 56C74 77 63 88 50 92C24 83 18 62 29 44C29 56 39 62 43 61C33 42 48 27 50 8Z" fill="currentColor"/><path d="M50 53C64 67 57 77 50 81C39 76 40 65 50 53Z" fill="#ffe0a3"/></svg></div></div>
    </div>
    <div className="suite-section-heading"><p className="eyebrow">OPERATIONAL WORKSPACES</p><h3>Select your mission</h3><p>Available interfaces; execution depends on the installed distribution and actual evidence.</p></div>
    <div className="station-grid">{stations.map(s=><button key={s.view} className="station-card" disabled={!s.enabled} onClick={()=>navigate(s.view)}><span className="station-icon" aria-hidden="true">{s.icon}</span><span className="station-label">{s.label}</span><strong>{s.title}</strong><p>{s.detail}</p><span className="station-link">{s.enabled?"Open workspace →":"Unavailable in this distribution"}</span></button>)}</div>
    <div className="suite-section-heading"><p className="eyebrow">FUTURE CAPABILITY LEDGER</p><h3>Under development</h3><p>These are roadmap entries, not executable tools.</p></div>
    <div className="roadmap-grid">{[["OpenCore execution","Build, validate, install and rollback EFI"],["Portable Windows execution","Create or repair with verified offline tools"],["Boot Doctor","Non-reinstall boot-chain repair"],["Recovery Vault","Disk imaging, cloning and backup restoration"]].map(([title,detail])=><div className="roadmap-card" key={title}><span>PLANNED</span><strong>{title}</strong><p>{detail}</p></div>)}</div>
  </section>;
}

function Metric({ label, value, detail, accent = false }: { label: string; value: string; detail: string; accent?: boolean }) { return <article className={`metric ${accent ? "accent" : ""}`}><span>{label}</span><strong>{value}</strong><p>{detail}</p></article>; }
function PanelHeading({ eyebrow, title }: { eyebrow: string; title: string }) { return <div className="panel-heading"><div><p className="eyebrow">{eyebrow}</p><h3>{title}</h3></div></div>; }
function Inventory({ title, count, empty, children }: { title: string; count: number; empty: string; children: React.ReactNode }) { return <section className="inventory panel"><div className="panel-heading"><div><p className="eyebrow">LIVE HARDWARE</p><h3>{title}</h3></div><span>{count}</span></div>{count === 0 ? <Empty text={empty} /> : <div className="item-rows">{children}</div>}</section>; }
function Empty({ text }: { text: string }) { return <div className="empty-state"><div className="port-icon">⌁</div><p>{text}</p></div>; }
function Detail({ label, value }: { label: string; value: string }) { return <div><dt>{label}</dt><dd>{value}</dd></div>; }

createRoot(document.getElementById("root")!).render(<React.StrictMode><App /></React.StrictMode>);
