// Feature-gate drift guard: every command the UI gates on must be registered
// by a backend build, and the store-safe build must be a subset of the full one.
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const app = join(dirname(fileURLToPath(import.meta.url)), "..");
const mainRs = readFileSync(join(app, "src-tauri/src/main.rs"), "utf8");

function commandSet(name) {
  const match = mainRs.match(new RegExp(`command_set!\\s*\\{\\s*${name}\\s*,\\s*\\w+\\s*;([^}]*)\\}`));
  assert.ok(match, `command_set! ${name} not found in main.rs`);
  return match[1].split(",").map((s) => s.trim()).filter(Boolean);
}

const full = commandSet("FULL_COMMANDS");
const storeSafe = commandSet("STORE_SAFE_COMMANDS");

test("both builds report their own manifest command", () => {
  assert.ok(full.includes("registered_commands"));
  assert.ok(storeSafe.includes("registered_commands"));
});

test("store-safe commands are a subset of the full build and never write", () => {
  for (const command of storeSafe) assert.ok(full.includes(command), `${command} is store-safe only`);
  for (const forbidden of ["execute_media_write", "prepare_media_write", "capture_drive_image", "library_start_download", "start_companion_bridge"]) {
    assert.ok(!storeSafe.includes(forbidden), `${forbidden} leaked into store-safe`);
  }
});

test("every gated command in the UI exists in a backend build", () => {
  const src = join(app, "src");
  const used = new Set();
  for (const file of readdirSync(src).filter((f) => /\.(tsx?|jsx?)$/.test(f))) {
    const text = readFileSync(join(src, file), "utf8");
    for (const m of text.matchAll(/requiredCommand="([a-z0-9_]+)"/g)) used.add(m[1]);
    for (const m of text.matchAll(/manifest\.(?:has|state)\("([a-z0-9_]+)"\)/g)) used.add(m[1]);
  }
  assert.ok(used.size >= 5, `expected gated commands in the UI, found ${[...used]}`);
  for (const command of used) assert.ok(full.includes(command), `UI gates on "${command}", which no build registers`);
});

test("commands are listed once per build", () => {
  assert.equal(new Set(full).size, full.length);
  assert.equal(new Set(storeSafe).size, storeSafe.length);
});

test("every recipe action maps to a command the full build registers", () => {
  const recipes = readFileSync(join(app, "src-tauri/src/recipes.rs"), "utf8");
  const commands = [...recipes.matchAll(/Action \{[^}]*?command: "([a-z0-9_]*)"/gs)].map((m) => m[1]).filter(Boolean);
  assert.ok(commands.length >= 7, `expected recipe actions, found ${commands}`);
  for (const command of commands) assert.ok(full.includes(command), `recipe action uses "${command}", which no build registers`);
});

test("Linux-only image builders are hidden on Mac and Windows and gated in the UI", () => {
  const block = mainRs.match(/LINUX_HOST_ONLY_COMMANDS: &\[&str\] = &\[([^\]]*)\]/);
  assert.ok(block, "LINUX_HOST_ONLY_COMMANDS not found in main.rs");
  const linuxOnly = [...block[1].matchAll(/"([a-z0-9_]+)"/g)].map((m) => m[1]);
  for (const name of ["library_build_multiboot_image", "library_build_persistent_image", "linux_media_tools"]) {
    assert.ok(linuxOnly.includes(name), `${name} must be Linux-host-only`);
  }
  for (const name of linuxOnly) {
    assert.ok(full.includes(name), `${name} is not registered by the full build`);
    assert.ok(!storeSafe.includes(name), `${name} must not be in store-safe`);
  }
  assert.match(mainRs, /reported_commands\(all, cfg!\(target_os = "linux"\)\)/, "registered_commands must filter by host OS");
  const library = readFileSync(join(app, "src/ImageLibrary.tsx"), "utf8");
  for (const name of linuxOnly) assert.ok(library.includes(`manifest.has("${name}")`), `ImageLibrary does not gate on ${name}`);
  const recovery = readFileSync(join(app, "src/RecoveryCenter.tsx"), "utf8");
  assert.ok(recovery.includes('.has("linux_media_tools")'), "Windows media BIOS option must be gated on linux_media_tools");
});

test("partition restore phrase is identical in Rust and Python", () => {
  const python = readFileSync(join(app, "../../scripts/hardware/restore_partition_image.py"), "utf8");
  const py = python.match(/return f"(I AUTHORIZE OVERWRITING PARTITION [^"]+)"/)[1].replace(/\{[^}]+\}/g, "{}");
  const rs = mainRs.match(/format!\("(I AUTHORIZE OVERWRITING PARTITION [^"]+)"/)[1];
  assert.equal(rs, py);
});
