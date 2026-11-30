import React, { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";
type Catalog = { models: string[]; version: string; revision: string };
type Plan = { target_model: string; upstream_version: string; upstream_revision: string; compatibility_mode: string; proposed_arguments: string[]; host_route: string; executable: boolean; hardware_qualified: boolean };
type Inspection = { kind: string; root: string; observations: {relative_path: string; status: string; bytes: number | null; detail: string}[]; bootability_proven: boolean; executable: boolean };

export default function BootStudio({mode,available}:{mode:"opencore"|"portable";available:boolean}) {
 const [catalog,setCatalog]=useState<Catalog|null>(null), [model,setModel]=useState(""), [compat,setCompat]=useState("Minimal");
 const [plan,setPlan]=useState<Plan|null>(null), [path,setPath]=useState(""), [kind,setKind]=useState(mode==="opencore"?"opencore":"windows-esp");
 const [receipt,setReceipt]=useState<Inspection|null>(null), [busy,setBusy]=useState(false), [error,setError]=useState("");
 useEffect(()=>{let active=true;if(available&&mode==="opencore"){invoke<Catalog>("boot_workspace_catalog").then(c=>{if(active)setCatalog(c)}).catch(e=>{if(active)setError(String(e))});} return()=>{active=false};},[available,mode]);
 async function createPlan(){setBusy(true);setError("");setPlan(null);try{setPlan(await invoke<Plan>("plan_opencore_target",{model,mode:compat}));}catch(e){setError(String(e))}finally{setBusy(false)}}
 async function inspect(){setBusy(true);setError("");setReceipt(null);try{setReceipt(await invoke<Inspection>("inspect_boot_workspace",{path,kind}));}catch(e){setError(String(e))}finally{setBusy(false)}}
 return <section className="boot-studio">
 <div className="bib-intro"><div><p className="eyebrow">{mode==="opencore"?"PINNED UPSTREAM CATALOG":"EXISTING INSTALLATION"}</p><h2>{mode==="opencore"?"Design the target. Protect the original.":"Inspect before repair."}</h2><p>Read-only assessment. Header observations do not establish bootability or authorize a repair.</p></div><span className="suite-tag">No writes</span></div>
 {!available&&<p className="suite-notice">Requires the direct desktop edition. Browser and store-safe editions cannot invoke these commands.</p>}
 {mode==="opencore"&&<section className="panel bib-inner"><h3>Target Mac and compatibility settings</h3><p className="suite-muted">{catalog?catalog.models.length+" exact models in OCLP "+catalog.version:"Catalog not loaded"}. Membership does not establish OS or hardware compatibility.</p>
 <div className="studio-fields"><label>Target model<select disabled={!available||busy||!catalog} value={model} onChange={e=>{setModel(e.target.value);setPlan(null)}}><option value="">Choose target Mac</option>{catalog?.models.map(m=><option key={m}>{m}</option>)}</select></label><label>Upstream compatibility mode<select value={compat} disabled={busy||!available} onChange={e=>{setCompat(e.target.value);setPlan(null)}}>{["Minimal","Moderate","Advanced"].map(m=><option key={m}>{m}</option>)}</select></label></div>
 <button className="scan-button" disabled={!available||busy||!model} onClick={createPlan}>Prepare non-executable plan</button>
 {plan&&<div className="bib-receipt"><strong>{plan.target_model} · {plan.compatibility_mode}</strong><p>Proposed upstream argument vector (not executed)</p><code>{JSON.stringify(plan.proposed_arguments)}</code><p>{plan.host_route.replaceAll("_"," ")}</p><p>Exact OS build, GPU, Wi-Fi, firmware, security and rollback evidence remain required. No serial numbers generated.</p></div>}
 <p className="suite-muted">This product includes software developed by Dortania and OpenCore Legacy Patcher contributors. No endorsement implied.</p></section>}
 <section className="panel bib-inner"><h3>Inspect mounted {mode==="opencore"?"EFI":"Windows partitions"}</h3>
 <div className="studio-fields">{mode==="portable"&&<label>Partition role<select value={kind} disabled={busy||!available} onChange={e=>{setKind(e.target.value);setReceipt(null)}}><option value="windows-esp">EFI system partition</option><option value="windows-system">Windows data partition</option></select></label>}<label>Absolute mounted root path<input value={path} disabled={busy||!available} placeholder="Mounted directory containing EFI or Windows" onChange={e=>{setPath(e.target.value);setReceipt(null)}}/></label></div>
 <button className="scan-button" disabled={!available||busy||!path.trim()} onClick={inspect}>{busy?"Inspecting…":"Inspect boot headers"}</button>
 {receipt&&<div className="bib-receipt" aria-live="polite"><strong>{receipt.root}</strong>{receipt.observations.map(o=><div className="studio-observation" key={o.relative_path}><code>{o.relative_path}</code><span>{o.status.replaceAll("_"," ")}</span><p>{o.bytes!==null?o.bytes+" bytes · ":""}{o.detail}</p></div>)}<p className="suite-notice">Not boot-certified. No configuration parsing, signature verification, partition mapping, repair or installation performed.</p></div>}
 {error&&<p className="suite-error" role="alert">{error}</p>}</section></section>
}
