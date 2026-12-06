import assert from "node:assert/strict";
import { searchModels } from "../src/model-search.mjs";
const models=["MacBookPro11,3","MacBookAir6,2","iMac14,2","Macmini7,1"];
const facts=[
 {model:"MacBookPro11,3",name:"MacBook Pro",cpu_generation:"Haswell",stock_gpu:["NVIDIA"]},
 {model:"MacBookAir6,2",name:"MacBook Air",cpu_generation:"Haswell",stock_gpu:["Intel"]},
 {model:"iMac14,2",name:"iMac",cpu_generation:"Haswell",stock_gpu:["NVIDIA"]},
 {model:"NotInCatalog",name:"Foreign",cpu_generation:"Future",stock_gpu:[]}
];
const ids=q=>searchModels(models,facts,q).map(m=>m.id);
assert.deepEqual(ids(""),models);
assert.deepEqual(ids("  MACBOOK   HASWELL "),["MacBookPro11,3","MacBookAir6,2"]);
assert.deepEqual(ids("nvidia imac"),["iMac14,2"]);
assert.deepEqual(ids("Macmini7,1"),["Macmini7,1"]);
assert.deepEqual(ids("Foreign"),[]);
assert.deepEqual(ids("No match"),[]);
assert.equal(searchModels(models,facts,"MacBookPro11,3")[0].label,"MacBookPro11,3 — MacBook Pro");
assert.equal(searchModels(models,facts,"Macmini7,1")[0].label,"Macmini7,1");
console.log("BootMatch catalog search: 8 assertions passed.");
