//! Desktop side of scripts/hardware/collect_diagnostics.py: read-only host
//! profile, drive health and battery wear, plus report export.

use serde_json::Value;
use std::fs;
use std::process::{Command, Stdio};
use std::time::{SystemTime, UNIX_EPOCH};

pub(crate) const COLLECTOR_SOURCE: &str = include_str!("../../../../scripts/hardware/collect_diagnostics.py");

fn last_json(stdout: &str) -> Result<Value, String> {
    let line = stdout
        .lines()
        .rev()
        .find(|line| line.trim_start().starts_with('{'))
        .ok_or_else(|| "diagnostics helper returned no result".to_string())?;
    serde_json::from_str(line).map_err(|e| format!("diagnostics helper returned invalid JSON: {e}"))
}

/// Collect diagnostics. `elevated` asks for administrator rights on Linux and
/// macOS so SMART data can be read; Windows uses the current rights.
pub fn collect(elevated: bool, include_serials: bool) -> Result<Value, String> {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let staging = std::env::temp_dir().join(format!("arcwyre-diag-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&staging).map_err(|e| e.to_string())?;
    let result = (|| {
        let script = staging.join("collect_diagnostics.py");
        fs::write(&script, COLLECTOR_SOURCE).map_err(|e| e.to_string())?;
        let mut args: Vec<&str> = Vec::new();
        if include_serials {
            args.push("--include-serials");
        }
        let value = if elevated && !cfg!(windows) {
            elevated_run(&script, &args)?
        } else {
            let python = crate::python_candidates()
                .iter()
                .find(|c| Command::new(c).arg("--version").stdout(Stdio::null()).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false))
                .ok_or_else(|| "Python 3 is required for diagnostics".to_string())?;
            let mut command = Command::new(python);
            if *python == "py" {
                command.arg("-3");
            }
            let output = command.arg(&script).args(&args).output().map_err(|e| format!("cannot run diagnostics: {e}"))?;
            last_json(&String::from_utf8_lossy(&output.stdout))?
        };
        if value.get("ok") != Some(&Value::Bool(true)) {
            return Err(value.get("error").and_then(Value::as_str).unwrap_or("diagnostics failed").to_string());
        }
        Ok(value["report"].clone())
    })();
    let _ = fs::remove_dir_all(&staging);
    result
}

#[cfg(not(windows))]
fn elevated_run(script: &std::path::Path, args: &[&str]) -> Result<Value, String> {
    crate::run_python_json_elevated(script, args, &[])
}

#[cfg(windows)]
fn elevated_run(_script: &std::path::Path, _args: &[&str]) -> Result<Value, String> {
    Err("elevated diagnostics are not used on Windows".to_string())
}

/// Save a report the user just collected into the library's reports folder.
pub fn export(report: &Value) -> Result<String, String> {
    if report.get("schema").and_then(Value::as_str) != Some("bws.host-diagnostics/v1") {
        return Err("not a diagnostics report".to_string());
    }
    let dir = crate::image_library::library_root()?.join("reports");
    fs::create_dir_all(&dir).map_err(|e| format!("cannot create the reports folder: {e}"))?;
    let secs = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let path = dir.join(format!("diagnostics-{secs}.json"));
    if path.exists() {
        return Err("a report with this name already exists; try again".to_string());
    }
    let text = serde_json::to_string_pretty(report).map_err(|e| e.to_string())?;
    fs::write(&path, text).map_err(|e| format!("cannot save the report: {e}"))?;
    Ok(path.to_string_lossy().to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn export_refuses_other_documents() {
        assert!(export(&serde_json::json!({"schema": "something-else"})).is_err());
        assert!(last_json("noise\n{\"ok\":true}").is_ok());
    }
}
