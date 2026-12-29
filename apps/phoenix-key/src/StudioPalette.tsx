import React, {useEffect,useRef,useState} from "react";
type View = "overview" | "devices" | "media" | "recovery" | "inspection" | "opencore" | "portable" | "phone" | "library" | "diagnostics" | "recipes";
type Props = {busy:boolean; current:View; navigate:(v:View)=>void; hardwareAvailable:boolean; mediaAvailable:boolean; diagnosticsAvailable:boolean};
export default function StudioPalette({busy,current,navigate,hardwareAvailable,mediaAvailable,diagnosticsAvailable}:Props) {
 const dialog=useRef<HTMLDialogElement>(null);
 const trigger=useRef<HTMLButtonElement>(null);
 const search=useRef<HTMLInputElement>(null);
 const [query,setQuery]=useState("");
 function open(){
   if(busy||!dialog.current||dialog.current.open)return;
   setQuery("");
   if(typeof dialog.current.showModal==="function"){dialog.current.showModal();search.current?.focus();}
   else trigger.current?.focus();
 }
 useEffect(()=>{
   function keyboard(e:KeyboardEvent){if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="k"&&!e.repeat&&!busy){e.preventDefault();open();}}
   window.addEventListener("keydown",keyboard);return()=>window.removeEventListener("keydown",keyboard);
 },[busy]);
 const items:{id:View;label:string;detail:string;allowed:boolean}[]=[
  {id:"overview",label:"Command Center",detail:"All workspaces",allowed:true},
  {id:"inspection",label:"Boot It Back",detail:"Hardware and image inspection",allowed:true},
  {id:"devices",label:"Device Forge",detail:"Connected device inventory",allowed:hardwareAvailable},
  {id:"media",label:"Media Builder",detail:"Guarded media planning",allowed:mediaAvailable},
  {id:"recovery",label:"Recovery Center",detail:"Backup and recovery evidence",allowed:true},
  {id:"phone",label:"Phone Link",detail:"Pair ARCWYRE Drive Mobile (read and propose only)",allowed:true},
  {id:"library",label:"Image Library",detail:"Download and verify OS images",allowed:mediaAvailable},
  {id:"diagnostics",label:"Diagnostics",detail:"Hardware profile, drive health and battery",allowed:diagnosticsAvailable},
  {id:"recipes",label:"Recipes",detail:"Guided, signed recipes that chain ARCWYRE Drive actions",allowed:true},
  {id:"opencore",label:"OpenCore Studio",detail:"Mac compatibility and EFI inspection",allowed:hardwareAvailable},
  {id:"portable",label:"Portable Windows",detail:"Offline boot structure inspection",allowed:hardwareAvailable},
 ];
 const results=items.filter(i=>(i.label+" "+i.detail).toLowerCase().includes(query.trim().toLowerCase()));
 return <><button ref={trigger} type="button" className="studio-palette-trigger" disabled={busy} onClick={open} aria-haspopup="dialog"><span aria-hidden="true">⌕</span> Jump to… <kbd>Ctrl / ⌘ K</kbd></button>
 <dialog className="studio-dialog" ref={dialog} aria-labelledby="studio-palette-title" onClose={()=>trigger.current?.focus()}>
  <div className="studio-dialog-heading"><h2 id="studio-palette-title">Go to workspace</h2><button type="button" onClick={()=>dialog.current?.close()} aria-label="Close command palette">Esc</button></div>
  <input ref={search} aria-label="Search workspaces" placeholder="Search recovery workspaces…" value={query} onChange={e=>setQuery(e.target.value)}/>
  <div className="studio-palette-list">{results.map(i=><button type="button" key={i.id} disabled={busy||!i.allowed} onClick={()=>{if(!busy&&i.allowed){dialog.current?.close();navigate(i.id);}}}><span><strong>{i.label}</strong><small>{i.detail}</small></span><small>{!i.allowed?"Unavailable":current===i.id?"Current":"↗"}</small></button>)}{!results.length&&<p>No matching workspaces.</p>}</div>
  <p className="studio-dialog-note">Navigation only. No recovery operation is executed by this palette.</p>
 </dialog></>;
}
