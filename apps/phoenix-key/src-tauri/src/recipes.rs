//! ARCWYRE Drive recipes: versioned, signed JSON documents that chain existing
//! ARCWYRE Drive actions (diagnostics, image library, image builders, firmware
//! checks) and may at most *propose* an image to the guarded writer.
//!
//! Fail-closed rules:
//! - only actions in [`ACTIONS`] exist; anything else makes the recipe invalid;
//! - every capability an action needs must be declared in `capabilities`;
//! - parameters are checked per action; `${inputs.x}` / `${steps.n.field}`
//!   references must point at declared inputs or earlier steps;
//! - no floats, bounded sizes, printable strings only;
//! - a recipe runs only when it is built into the app or signed (Ed25519) by a
//!   key the person explicitly trusted; anything else can be previewed only;
//! - no action writes a drive. `media.propose_write` hands an image path to
//!   Media Builder, which still needs a fresh scan and the typed authorization.
//!
//! "Plugins" are data-only recipe packs. Executable third-party code is not
//! supported.

use ed25519_dalek::{Signature, Verifier, VerifyingKey};
use serde::Serialize;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

pub const SCHEMA: &str = "arcwyre-drive.recipe.v1";
const SIGNING_CONTEXT: &[u8] = b"arcwyre-drive.recipe.v1\n";
const MAX_RECIPE_BYTES: usize = 64 * 1024;
const MAX_STEPS: usize = 32;
const MAX_INPUTS: usize = 16;
const MAX_STRING: usize = 2048;

pub struct Action {
    pub name: &'static str,
    pub command: &'static str,
    pub capability: &'static str,
    /// (parameter, kind, required). Kinds: string, bool, int, item_id, folder, file, url, sha256, step_ref, item_list.
    pub params: &'static [(&'static str, &'static str, bool)],
    pub summary: &'static str,
}

pub const CAPABILITIES: &[&str] = &["read", "network", "build_image", "propose_write"];

pub const ACTIONS: &[Action] = &[
    Action { name: "diagnostics.run", command: "run_host_diagnostics", capability: "read", params: &[("include_serials", "bool", false)], summary: "Collect host, drive health and battery diagnostics" },
    Action { name: "library.list", command: "library_list", capability: "read", params: &[], summary: "List images in the image library" },
    // Verification can fetch publisher data (the ChromeOS recovery feed), so it
    // is a network action, never a read-only one.
    Action { name: "library.verify", command: "library_verify", capability: "network", params: &[("item_id", "item_id", true)], summary: "Re-verify a library image against its publisher" },
    Action {
        name: "library.download",
        command: "library_start_download",
        capability: "network",
        params: &[("catalog_entry_id", "string", true), ("url", "url", true), ("manifest_url", "url", false), ("signature_url", "url", false), ("sha256", "sha256", false), ("board", "string", false)],
        summary: "Download an OS image from its publisher and verify it",
    },
    Action { name: "image.persistent", command: "library_build_persistent_image", capability: "build_image", params: &[("item_id", "item_id", true), ("size_mb", "int", true)], summary: "Build a Linux live USB image that keeps changes" },
    Action { name: "image.multiboot", command: "library_build_multiboot_image", capability: "build_image", params: &[("items", "item_list", true), ("legacy_bios", "bool", false), ("secure_boot", "bool", false)], summary: "Build one USB image with several Linux ISOs" },
    Action { name: "firmware.samsung", command: "inspect_samsung_firmware", capability: "read", params: &[("folder", "folder", true), ("verify_md5", "bool", false)], summary: "Check a Samsung firmware folder" },
    Action { name: "firmware.fastboot", command: "inspect_fastboot_factory", capability: "read", params: &[("folder", "folder", true), ("compute_hashes", "bool", false)], summary: "Check a Fastboot factory image folder" },
    Action { name: "drivers.inspect", command: "inspect_driver_folder", capability: "read", params: &[("folder", "folder", true)], summary: "Check a driver package: catalogs and Windows signatures" },
    Action { name: "drivers.inject", command: "inject_windows_drivers", capability: "build_image", params: &[("wim", "file", true), ("index", "int", true), ("folder", "folder", true)], summary: "Add signed drivers to a copy of a Windows image (Windows only)" },
    Action { name: "media.propose_write", command: "", capability: "propose_write", params: &[("image_from_step", "step_ref", true)], summary: "Open the image in Media Builder (the write still needs your authorization)" },
];

const INPUT_KINDS: &[&str] = &["library_item", "folder", "file", "int", "bool", "string"];

#[derive(Debug, Clone, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Trust {
    BuiltIn,
    Signed,
    Untrusted,
    Unsigned,
}

#[derive(Debug, Clone, Serialize)]
pub struct StepPlan {
    pub index: usize,
    pub action: String,
    pub command: String,
    pub capability: String,
    pub summary: String,
    pub params: Value,
}

#[derive(Debug, Clone, Serialize)]
pub struct RecipeReport {
    pub schema: &'static str,
    pub valid: bool,
    pub runnable: bool,
    pub trust: Trust,
    pub signer_key_id: Option<String>,
    pub id: Option<String>,
    pub version: Option<String>,
    pub title: Option<String>,
    pub description: Option<String>,
    pub capabilities: Vec<String>,
    pub inputs: Vec<Value>,
    pub steps: Vec<StepPlan>,
    /// SHA-256 of the canonical recipe (signature removed): what a run receipt binds to.
    pub recipe_sha256: Option<String>,
    pub errors: Vec<String>,
    pub warnings: Vec<String>,
}

#[derive(Debug, Clone, Serialize, serde::Deserialize, PartialEq)]
pub struct TrustedKey {
    pub key_id: String,
    pub public_key_hex: String,
    pub label: String,
    pub added_at_unix: u64,
}

/// Canonical JSON: object keys sorted by byte order at every level, no
/// whitespace, serde_json string escaping. Independent of map ordering features.
pub fn canonical_json(value: &Value) -> String {
    match value {
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            let body: Vec<String> = keys.iter().map(|k| format!("{}:{}", Value::String((*k).clone()), canonical_json(&map[*k]))).collect();
            format!("{{{}}}", body.join(","))
        }
        Value::Array(items) => format!("[{}]", items.iter().map(canonical_json).collect::<Vec<_>>().join(",")),
        other => other.to_string(),
    }
}

pub fn key_id(public_key: &[u8]) -> String {
    hex(&Sha256::digest(public_key))[..16].to_string()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn unhex(text: &str) -> Option<Vec<u8>> {
    if text.len() % 2 != 0 || !text.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    (0..text.len()).step_by(2).map(|i| u8::from_str_radix(&text[i..i + 2], 16).ok()).collect()
}

pub fn parse_public_key(public_key_hex: &str) -> Result<VerifyingKey, String> {
    let bytes = unhex(public_key_hex.trim()).filter(|b| b.len() == 32).ok_or("a public key is 64 hex characters (32 bytes)")?;
    let array: [u8; 32] = bytes.try_into().map_err(|_| "bad key length")?;
    VerifyingKey::from_bytes(&array).map_err(|_| "not a valid Ed25519 public key".to_string())
}

fn check_value_shape(value: &Value, path: &str, errors: &mut Vec<String>) {
    match value {
        Value::Number(n) if !(n.is_i64() || n.is_u64()) => errors.push(format!("{path}: numbers must be whole numbers")),
        Value::String(s) if s.len() > MAX_STRING || s.chars().any(|c| c.is_control()) => errors.push(format!("{path}: text is too long or contains control characters")),
        Value::Array(items) => items.iter().enumerate().for_each(|(i, v)| check_value_shape(v, &format!("{path}[{i}]"), errors)),
        Value::Object(map) => map.iter().for_each(|(k, v)| check_value_shape(v, &format!("{path}.{k}"), errors)),
        _ => {}
    }
}

fn semver(text: &str) -> bool {
    let parts: Vec<&str> = text.split('.').collect();
    parts.len() == 3 && parts.iter().all(|p| !p.is_empty() && p.len() <= 6 && p.bytes().all(|b| b.is_ascii_digit()))
}

fn reference(text: &str) -> Option<&str> {
    text.strip_prefix("${").and_then(|t| t.strip_suffix('}'))
}

fn check_param(kind: &str, value: &Value, inputs: &[(String, String)], step_index: usize) -> Result<(), String> {
    if let Some(Value::String(s)) = Some(value) {
        if let Some(target) = reference(s) {
            if let Some(name) = target.strip_prefix("inputs.") {
                let input = inputs.iter().find(|(n, _)| n == name).ok_or_else(|| format!("refers to undeclared input '{name}'"))?;
                let compatible = match kind {
                    "item_id" => input.1 == "library_item",
                    "folder" => input.1 == "folder",
                    "file" => input.1 == "file",
                    "int" => input.1 == "int",
                    "bool" => input.1 == "bool",
                    "string" => input.1 == "string" || input.1 == "library_item",
                    _ => false,
                };
                return if compatible { Ok(()) } else { Err(format!("input '{name}' ({}) cannot be used as {kind}", input.1)) };
            }
            if let Some(rest) = target.strip_prefix("steps.") {
                let n: usize = rest.split('.').next().and_then(|n| n.parse().ok()).ok_or("bad step reference")?;
                return if n < step_index { Ok(()) } else { Err(format!("refers to step {n}, which has not run yet")) };
            }
            return Err(format!("unknown reference '{s}'"));
        }
    }
    let ok = match kind {
        "string" => value.as_str().map(|s| !s.is_empty() && s.len() <= 200).unwrap_or(false),
        "bool" => value.is_boolean(),
        "int" => value.as_u64().map(|n| (1..=1_048_576).contains(&n)).unwrap_or(false),
        "item_id" => value.as_str().map(|s| !s.is_empty() && s.len() <= 128 && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')).unwrap_or(false),
        "folder" | "file" => value.as_str().map(|s| !s.is_empty() && s.len() <= 1024).unwrap_or(false),
        "url" => value.as_str().map(|s| s.starts_with("https://") && s.len() <= 2048 && !s.contains(char::is_whitespace)).unwrap_or(false),
        "sha256" => value.as_str().map(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())).unwrap_or(false),
        "step_ref" => false, // must be a ${steps.n.field} reference
        "item_list" => value.as_array().map(|a| !a.is_empty() && a.len() <= 8 && a.iter().all(|v| v.as_str().map(|s| reference(s).map(|r| r.starts_with("inputs.")).unwrap_or(false) || (!s.is_empty() && s.len() <= 128)).unwrap_or(false))).unwrap_or(false),
        _ => false,
    };
    if ok { Ok(()) } else { Err(format!("must be a valid {kind}")) }
}

/// Validate a recipe document and decide whether it may run.
pub fn inspect(text: &str, built_in: bool, trusted: &[TrustedKey]) -> RecipeReport {
    let mut report = RecipeReport {
        schema: "arcwyre-drive.recipe-inspection.v1",
        valid: false,
        runnable: false,
        trust: Trust::Unsigned,
        signer_key_id: None,
        id: None,
        version: None,
        title: None,
        description: None,
        capabilities: Vec::new(),
        inputs: Vec::new(),
        steps: Vec::new(),
        recipe_sha256: None,
        errors: Vec::new(),
        warnings: Vec::new(),
    };
    if text.len() > MAX_RECIPE_BYTES {
        report.errors.push("recipe is larger than 64 KiB".into());
        return report;
    }
    let mut doc: Map<String, Value> = match serde_json::from_str::<Value>(text) {
        Ok(Value::Object(map)) => map,
        Ok(_) => {
            report.errors.push("a recipe is a JSON object".into());
            return report;
        }
        Err(e) => {
            report.errors.push(format!("not valid JSON: {e}"));
            return report;
        }
    };
    let signature = doc.remove("signature");
    let unsigned = Value::Object(doc.clone());
    let canonical = canonical_json(&unsigned);
    report.recipe_sha256 = Some(hex(&Sha256::digest(canonical.as_bytes())));
    check_value_shape(&unsigned, "recipe", &mut report.errors);

    let allowed_keys: BTreeSet<&str> = ["schema", "id", "version", "title", "description", "author", "capabilities", "inputs", "steps"].into_iter().collect();
    for key in doc.keys() {
        if !allowed_keys.contains(key.as_str()) {
            report.errors.push(format!("unknown field '{key}'"));
        }
    }
    if doc.get("schema").and_then(Value::as_str) != Some(SCHEMA) {
        report.errors.push(format!("schema must be {SCHEMA}"));
    }
    report.id = doc.get("id").and_then(Value::as_str).map(str::to_string);
    if !report.id.as_deref().map(|id| !id.is_empty() && id.len() <= 64 && id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-' || b == b'.')).unwrap_or(false) {
        report.errors.push("id must be lowercase letters, digits, '-' or '.' (at most 64)".into());
    }
    report.version = doc.get("version").and_then(Value::as_str).map(str::to_string);
    if !report.version.as_deref().map(semver).unwrap_or(false) {
        report.errors.push("version must look like 1.2.3".into());
    }
    report.title = doc.get("title").and_then(Value::as_str).map(str::to_string);
    if report.title.as_deref().map(|t| t.is_empty() || t.len() > 120).unwrap_or(true) {
        report.errors.push("title is required (at most 120 characters)".into());
    }
    report.description = doc.get("description").and_then(Value::as_str).map(str::to_string);

    let declared: Vec<String> = doc.get("capabilities").and_then(Value::as_array).map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_string)).collect()).unwrap_or_default();
    for cap in &declared {
        if !CAPABILITIES.contains(&cap.as_str()) {
            report.errors.push(format!("unknown capability '{cap}'"));
        }
    }
    report.capabilities = declared.clone();

    let mut inputs: Vec<(String, String)> = Vec::new();
    if let Some(list) = doc.get("inputs") {
        match list.as_array() {
            Some(items) if items.len() <= MAX_INPUTS => {
                let mut normalized = Vec::new();
                for (i, item) in items.iter().enumerate() {
                    let name = item.get("name").and_then(Value::as_str).unwrap_or("");
                    let kind = item.get("kind").and_then(Value::as_str).unwrap_or("");
                    let label = item.get("label");
                    if label.map(|l| !l.as_str().map(|t| !t.is_empty() && t.len() <= 80).unwrap_or(false)).unwrap_or(false) {
                        report.errors.push(format!("inputs[{i}]: label must be text of at most 80 characters"));
                    } else if name.is_empty() || name.len() > 32 || !name.bytes().all(|b| b.is_ascii_lowercase() || b == b'_') {
                        report.errors.push(format!("inputs[{i}]: name must be lowercase letters or '_'"));
                    } else if !INPUT_KINDS.contains(&kind) {
                        report.errors.push(format!("inputs[{i}]: kind must be one of {}", INPUT_KINDS.join(", ")));
                    } else if inputs.iter().any(|(n, _)| n == name) {
                        report.errors.push(format!("inputs[{i}]: duplicate name '{name}'"));
                    } else {
                        inputs.push((name.to_string(), kind.to_string()));
                        // Only validated definitions reach the report, so the
                        // preview of a refused recipe can always be drawn.
                        let mut def = json!({ "name": name, "kind": kind });
                        if let Some(text) = label.and_then(Value::as_str) {
                            def["label"] = json!(text);
                        }
                        normalized.push(def);
                    }
                }
                report.inputs = normalized;
            }
            _ => report.errors.push(format!("inputs must be a list of at most {MAX_INPUTS}")),
        }
    }

    let mut used: BTreeSet<&str> = BTreeSet::new();
    match doc.get("steps").and_then(Value::as_array) {
        Some(steps) if !steps.is_empty() && steps.len() <= MAX_STEPS => {
            for (index, step) in steps.iter().enumerate() {
                let action_name = step.get("action").and_then(Value::as_str).unwrap_or("");
                let Some(action) = ACTIONS.iter().find(|a| a.name == action_name) else {
                    report.errors.push(format!("steps[{index}]: unknown action '{action_name}'"));
                    continue;
                };
                used.insert(action.capability);
                if !declared.iter().any(|c| c == action.capability) {
                    report.errors.push(format!("steps[{index}]: {} needs the '{}' capability, which the recipe does not declare", action.name, action.capability));
                }
                let params = step.get("params").cloned().unwrap_or(Value::Object(Map::new()));
                let Some(param_map) = params.as_object() else {
                    report.errors.push(format!("steps[{index}]: params must be an object"));
                    continue;
                };
                for key in param_map.keys() {
                    if !action.params.iter().any(|(name, _, _)| name == key) {
                        report.errors.push(format!("steps[{index}]: {} has no parameter '{key}'", action.name));
                    }
                }
                for (name, kind, required) in action.params {
                    match param_map.get(*name) {
                        None if *required => report.errors.push(format!("steps[{index}]: missing parameter '{name}'")),
                        None => {}
                        Some(value) => {
                            if let Err(e) = check_param(kind, value, &inputs, index) {
                                report.errors.push(format!("steps[{index}].{name}: {e}"));
                            }
                        }
                    }
                }
                report.steps.push(StepPlan { index, action: action.name.into(), command: action.command.into(), capability: action.capability.into(), summary: action.summary.into(), params });
            }
        }
        _ => report.errors.push(format!("steps must be a list of 1 to {MAX_STEPS}")),
    }
    for cap in &declared {
        if !used.contains(cap.as_str()) {
            report.warnings.push(format!("capability '{cap}' is declared but not used"));
        }
    }

    if built_in {
        report.trust = Trust::BuiltIn;
    } else if let Some(sig) = signature {
        let key_id_value = sig.get("key_id").and_then(Value::as_str).unwrap_or("").to_string();
        let sig_bytes = sig.get("ed25519").and_then(Value::as_str).and_then(unhex).filter(|b| b.len() == 64);
        report.signer_key_id = Some(key_id_value.clone());
        match (trusted.iter().find(|k| k.key_id == key_id_value), sig_bytes) {
            (_, None) => report.errors.push("signature is malformed (ed25519 must be 128 hex characters)".into()),
            (None, Some(_)) => {
                report.trust = Trust::Untrusted;
                report.warnings.push(format!("signed by key {key_id_value}, which you have not trusted; preview only"));
            }
            (Some(key), Some(bytes)) => {
                let array: [u8; 64] = bytes.try_into().expect("length checked");
                let verified = parse_public_key(&key.public_key_hex).map(|vk| {
                    let mut message = SIGNING_CONTEXT.to_vec();
                    message.extend_from_slice(canonical.as_bytes());
                    vk.verify(&message, &Signature::from_bytes(&array)).is_ok()
                });
                match verified {
                    Ok(true) => report.trust = Trust::Signed,
                    Ok(false) => report.errors.push(format!("signature does not match the recipe (key {key_id_value}); it was changed after signing")),
                    Err(e) => report.errors.push(format!("trusted key {key_id_value} is unusable: {e}")),
                }
            }
        }
    } else {
        report.warnings.push("unsigned recipe: preview only".into());
    }

    report.valid = report.errors.is_empty();
    report.runnable = report.valid && matches!(report.trust, Trust::BuiltIn | Trust::Signed);
    report
}

pub const BUILT_IN: &[(&str, &str)] = &[
    ("check-this-computer", include_str!("../recipes/check-this-computer.json")),
    ("persistent-linux-usb", include_str!("../recipes/persistent-linux-usb.json")),
    ("check-phone-firmware", include_str!("../recipes/check-phone-firmware.json")),
    ("add-windows-drivers", include_str!("../recipes/add-windows-drivers.json")),
];

#[cfg(test)]
mod tests {
    #[test]
    fn verifying_an_image_needs_the_network_capability() {
        let text = serde_json::json!({
            "schema": "arcwyre-drive.recipe.v1", "id": "verify-only", "version": "1.0.0", "title": "Verify",
            "capabilities": ["read"],
            "inputs": [{"name": "image", "kind": "library_item"}],
            "steps": [{"action": "library.verify", "params": {"item_id": "${inputs.image}"}}]
        }).to_string();
        let report = inspect(&text, false, &[]);
        assert!(report.errors.iter().any(|e| e.contains("'network'")), "{:?}", report.errors);
    }

    #[test]
    fn malformed_inputs_never_reach_the_report() {
        let text = serde_json::json!({
            "schema": "arcwyre-drive.recipe.v1", "id": "bad-inputs", "version": "1.0.0", "title": "Bad inputs",
            "capabilities": ["read"],
            "inputs": [null, {"name": "image", "kind": "string", "label": {"x": 1}}, {"name": "ok", "kind": "string", "label": "Fine"}],
            "steps": [{"action": "library.list", "params": {}}]
        }).to_string();
        let report = inspect(&text, false, &[]);
        assert!(!report.valid);
        assert_eq!(report.inputs, vec![serde_json::json!({"name": "ok", "kind": "string", "label": "Fine"})]);
        assert!(report.errors.iter().any(|e| e.contains("label")), "{:?}", report.errors);
    }

    use super::*;
    use ed25519_dalek::{Signer, SigningKey};

    fn recipe(steps: Value, caps: &[&str]) -> Value {
        serde_json::json!({
            "schema": SCHEMA, "id": "test.recipe", "version": "1.0.0", "title": "Test",
            "capabilities": caps, "inputs": [{"name": "image", "kind": "library_item", "label": "Image"}, {"name": "folder", "kind": "folder", "label": "Folder"}],
            "steps": steps,
        })
    }

    fn sign(doc: &Value, key: &SigningKey) -> Value {
        let mut message = SIGNING_CONTEXT.to_vec();
        message.extend_from_slice(canonical_json(doc).as_bytes());
        let mut signed = doc.clone();
        signed["signature"] = serde_json::json!({"key_id": key_id(key.verifying_key().as_bytes()), "ed25519": hex(&key.sign(&message).to_bytes())});
        signed
    }

    fn trust(key: &SigningKey) -> Vec<TrustedKey> {
        vec![TrustedKey { key_id: key_id(key.verifying_key().as_bytes()), public_key_hex: hex(key.verifying_key().as_bytes()), label: "test".into(), added_at_unix: 0 }]
    }

    #[test]
    fn built_in_recipes_are_valid_and_runnable() {
        for (name, text) in BUILT_IN {
            let report = inspect(text, true, &[]);
            assert!(report.valid, "{name}: {:?}", report.errors);
            assert!(report.runnable);
            assert!(report.warnings.is_empty(), "{name}: {:?}", report.warnings);
        }
    }

    #[test]
    fn unsigned_recipes_preview_but_never_run() {
        let doc = recipe(serde_json::json!([{"action": "diagnostics.run"}]), &["read"]);
        let report = inspect(&doc.to_string(), false, &[]);
        assert!(report.valid);
        assert!(!report.runnable);
        assert_eq!(report.trust, Trust::Unsigned);
    }

    #[test]
    fn fails_closed_on_unknown_actions_capabilities_params_and_references() {
        let cases = [
            (serde_json::json!([{"action": "shell.exec", "params": {"cmd": "rm -rf /"}}]), vec!["read"], "unknown action"),
            (serde_json::json!([{"action": "library.download", "params": {"catalog_entry_id": "x", "url": "https://a/b.iso"}}]), vec!["read"], "network"),
            (serde_json::json!([{"action": "library.download", "params": {"catalog_entry_id": "x", "url": "http://a/b.iso"}}]), vec!["network"], "valid url"),
            (serde_json::json!([{"action": "diagnostics.run", "params": {"elevated": true}}]), vec!["read"], "no parameter 'elevated'"),
            (serde_json::json!([{"action": "image.persistent", "params": {"item_id": "${inputs.missing}", "size_mb": 4096}}]), vec!["build_image"], "undeclared input"),
            (serde_json::json!([{"action": "image.persistent", "params": {"item_id": "${inputs.folder}", "size_mb": 4096}}]), vec!["build_image"], "cannot be used"),
            (serde_json::json!([{"action": "media.propose_write", "params": {"image_from_step": "${steps.0.image_path}"}}]), vec!["propose_write"], "not run yet"),
            (serde_json::json!([{"action": "image.persistent", "params": {"item_id": "abc", "size_mb": 4.5}}]), vec!["build_image"], "whole numbers"),
            (serde_json::json!([]), vec!["read"], "steps must be"),
        ];
        for (steps, caps, needle) in cases {
            let report = inspect(&recipe(steps, &caps).to_string(), true, &[]);
            assert!(!report.valid && !report.runnable, "{needle}");
            assert!(report.errors.iter().any(|e| e.contains(needle)), "expected '{needle}' in {:?}", report.errors);
        }
        let mut extra = recipe(serde_json::json!([{"action": "diagnostics.run"}]), &["read"]);
        extra["run_as_root"] = serde_json::json!(true);
        assert!(inspect(&extra.to_string(), true, &[]).errors.iter().any(|e| e.contains("unknown field")));
    }

    #[test]
    fn signatures_from_trusted_keys_run_and_tampering_is_caught() {
        let key = SigningKey::from_bytes(&[7u8; 32]);
        let doc = recipe(serde_json::json!([{"action": "firmware.fastboot", "params": {"folder": "${inputs.folder}"}}]), &["read"]);
        let signed = sign(&doc, &key);
        assert_eq!(inspect(&signed.to_string(), false, &[]).trust, Trust::Untrusted);
        let ok = inspect(&signed.to_string(), false, &trust(&key));
        assert!(ok.runnable, "{:?}", ok.errors);
        assert_eq!(ok.trust, Trust::Signed);

        let mut tampered = signed.clone();
        tampered["steps"][0]["params"]["compute_hashes"] = serde_json::json!(true);
        let bad = inspect(&tampered.to_string(), false, &trust(&key));
        assert!(!bad.runnable);
        assert!(bad.errors.iter().any(|e| e.contains("changed after signing")));

        // Key order and whitespace do not matter: the signature covers the canonical form.
        let pretty = serde_json::to_string_pretty(&signed).unwrap();
        assert!(inspect(&pretty, false, &trust(&key)).runnable);
    }

    #[test]
    fn python_signed_fixture_verifies() {
        // Signed by scripts/recipes/sign_recipe.py with the published TEST-ONLY seed 00..1f.
        let fixture = include_str!("../recipes/test-fixtures/python-signed.json");
        let key = SigningKey::from_bytes(&std::array::from_fn(|i| i as u8));
        let report = inspect(fixture, false, &trust(&key));
        assert!(report.runnable, "{:?}", report.errors);
    }

    #[test]
    fn canonical_json_sorts_keys_at_every_level() {
        let value: Value = serde_json::from_str(r#"{"b":1,"a":{"d":[{"z":1,"y":"é\n"}],"c":true}}"#).unwrap();
        assert_eq!(canonical_json(&value), r#"{"a":{"c":true,"d":[{"y":"é\n","z":1}]},"b":1}"#);
    }
}
