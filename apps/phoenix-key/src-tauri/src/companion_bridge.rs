//! ARCWYRE Drive phone link: a short-lived, local-network HTTP bridge for the
//! ARCWYRE Drive Mobile companion app.
//!
//! Boundaries:
//! - It only runs after the desktop user starts a pairing, and it stops at the
//!   pairing's expiry (at most 15 minutes) or when the user stops it.
//! - Every request must carry an HMAC-SHA256 signature made with a 256-bit
//!   secret that only travels inside the pairing QR code / pairing code.
//!   Timestamps are bounded and nonces cannot be replayed.
//! - Endpoints are read-only (status, media targets, peripherals, catalog,
//!   offline guide) or propose-only (a phone proposal lands in a desktop inbox
//!   for review). Nothing here can prepare, authorize or execute a write.
//! - Every response is signed so the phone can detect tampering.

use crate::mobile_pairing::hmac_sha256_hex;
use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream, UdpSocket};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub const PAIRING_SCHEMA: &str = "arcwyre_drive.companion_pairing.v1";
pub const PAIRING_CODE_PREFIX: &str = "ARCWYRE1:";
const REQUEST_SIGNING_TAG: &str = "ARCWYRE-COMPANION-V1";
const RESPONSE_SIGNING_TAG: &str = "ARCWYRE-COMPANION-V1-RESPONSE";
const MIN_TTL_SECS: u64 = 60;
const MAX_TTL_SECS: u64 = 900;
const MAX_CLOCK_SKEW_SECS: u64 = 120;
const MAX_HEADER_BYTES: usize = 16 * 1024;
const MAX_BODY_BYTES: usize = 64 * 1024;
const MAX_NONCES: usize = 20_000;
const MAX_PROPOSALS: usize = 25;
const MAX_ACTIVITY: usize = 40;
const DESTRUCTIVE_WORDS: [&str; 8] = [
    "format",
    "erase",
    "wipe",
    "write_raw",
    "execute_media_write",
    "repartition",
    "authorize",
    "destroy",
];

/// Read-only data sources the bridge may serve. Injected so the protocol can be
/// tested without Tauri or real hardware.
#[derive(Clone)]
pub struct BridgeProviders {
    pub status: fn() -> Value,
    pub media_targets: fn() -> Result<Value, String>,
    pub peripherals: fn() -> Result<Value, String>,
    pub diagnostics: fn() -> Result<Value, String>,
    pub catalog: fn() -> Result<Value, String>,
    pub guide: fn(&Value) -> Result<Value, String>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct PairingInfo {
    pub schema: &'static str,
    pub session_id: String,
    pub hosts: Vec<String>,
    pub port: u16,
    pub issued_at_unix: u64,
    pub expires_at_unix: u64,
    pub verification_code: String,
    pub pairing_code: String,
    pub qr_svg: String,
    pub allowed_scopes: Vec<&'static str>,
    pub desktop_write_confirmation_mandatory: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct BridgeStatus {
    pub schema: &'static str,
    pub active: bool,
    pub session_id: Option<String>,
    pub expires_at_unix: Option<u64>,
    pub phone_seen: bool,
    pub accepted_requests: u64,
    pub rejected_requests: u64,
    pub proposals: Vec<Value>,
    pub activity: Vec<Value>,
}

struct Session {
    session_id: String,
    secret: [u8; 32],
    issued_at_unix: u64,
    expires_at_unix: u64,
    seen_nonces: HashSet<String>,
    accepted: u64,
    rejected: u64,
    proposals: Vec<Value>,
    activity: Vec<Value>,
}

pub struct Bridge {
    session: Arc<Mutex<Session>>,
    stop: Arc<AtomicBool>,
    pairing: PairingInfo,
}

fn now_unix() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn sha256_hex(bytes: &[u8]) -> String {
    hex(&Sha256::digest(bytes))
}

fn random_bytes<const N: usize>() -> Result<[u8; N], String> {
    let mut out = [0u8; N];
    getrandom::getrandom(&mut out).map_err(|e| format!("secure random source unavailable: {e}"))?;
    Ok(out)
}

/// Six digits both screens show, so the user can confirm the phone paired with
/// this desktop and not an impostor on the network.
pub fn verification_code(secret: &[u8]) -> String {
    let mac = hmac_sha256_hex(secret, b"ARCWYRE-COMPANION-VERIFY");
    let n = u32::from_str_radix(&mac[..8], 16).unwrap_or(0) % 1_000_000;
    format!("{n:06}")
}

pub fn request_signing_input(
    method: &str,
    path: &str,
    timestamp: u64,
    nonce: &str,
    body: &[u8],
) -> String {
    format!(
        "{REQUEST_SIGNING_TAG}\n{}\n{}\n{}\n{}\n{}",
        method.to_ascii_uppercase(),
        path,
        timestamp,
        nonce,
        sha256_hex(body)
    )
}

pub fn response_signing_input(nonce: &str, status: u16, body: &[u8]) -> String {
    format!(
        "{RESPONSE_SIGNING_TAG}\n{}\n{}\n{}",
        nonce,
        status,
        sha256_hex(body)
    )
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    let (a, b) = (a.as_bytes(), b.as_bytes());
    if a.len() != b.len() {
        return false;
    }
    a.iter()
        .zip(b.iter())
        .fold(0u8, |acc, (x, y)| acc | (x.to_ascii_lowercase() ^ y.to_ascii_lowercase()))
        == 0
}

fn base64url(bytes: &[u8]) -> String {
    const ALPHABET: &[u8; 64] =
        b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let mut out = String::with_capacity(bytes.len() * 4 / 3 + 4);
    for chunk in bytes.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
        let n = (u32::from(b[0]) << 16) | (u32::from(b[1]) << 8) | u32::from(b[2]);
        let chars = chunk.len() + 1;
        for i in 0..chars {
            out.push(ALPHABET[((n >> (18 - 6 * i)) & 63) as usize] as char);
        }
    }
    out
}

fn qr_svg(text: &str) -> Result<String, String> {
    use qrcodegen::{QrCode, QrCodeEcc};
    let qr = QrCode::encode_text(text, QrCodeEcc::Medium)
        .map_err(|e| format!("cannot encode pairing QR code: {e:?}"))?;
    let border = 4;
    let size = qr.size() + border * 2;
    let mut path = String::new();
    for y in 0..qr.size() {
        for x in 0..qr.size() {
            if qr.get_module(x, y) {
                path.push_str(&format!("M{},{}h1v1h-1z", x + border, y + border));
            }
        }
    }
    Ok(format!(
        "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {size} {size}\" shape-rendering=\"crispEdges\"><rect width=\"100%\" height=\"100%\" fill=\"#ffffff\"/><path d=\"{path}\" fill=\"#08070d\"/></svg>"
    ))
}

/// The address other devices on the LAN most likely reach. Connecting a UDP
/// socket sends no packets; it only asks the OS which interface it would use.
fn lan_addresses() -> Vec<String> {
    let mut hosts = Vec::new();
    for probe in ["192.0.2.1:9", "[2001:db8::1]:9"] {
        let bind = if probe.starts_with('[') { "[::]:0" } else { "0.0.0.0:0" };
        if let Ok(socket) = UdpSocket::bind(bind) {
            if socket.connect(probe).is_ok() {
                if let Ok(addr) = socket.local_addr() {
                    let ip = addr.ip();
                    if !ip.is_loopback() && !ip.is_unspecified() {
                        hosts.push(match addr {
                            SocketAddr::V4(v4) => v4.ip().to_string(),
                            SocketAddr::V6(v6) => format!("[{}]", v6.ip()),
                        });
                    }
                }
            }
        }
    }
    hosts
}

fn scope_for(method: &str, path: &str) -> Option<&'static str> {
    match (method, path) {
        ("GET", "/v1/status")
        | ("GET", "/v1/media-targets")
        | ("GET", "/v1/peripherals")
        | ("GET", "/v1/diagnostics")
        | ("GET", "/v1/catalog") => Some("plan:read"),
        ("POST", "/v1/guide") => Some("guide:offline_read"),
        ("POST", "/v1/proposals") => Some("plan:propose"),
        _ => None,
    }
}

pub const ALLOWED_SCOPES: [&str; 3] = ["plan:read", "plan:propose", "guide:offline_read"];

#[derive(Debug, PartialEq, Eq)]
pub struct HttpRequest {
    pub method: String,
    pub path: String,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl HttpRequest {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(key, _)| key.eq_ignore_ascii_case(name))
            .map(|(_, value)| value.as_str())
    }
}

pub fn read_request<R: Read>(stream: R) -> Result<HttpRequest, String> {
    let mut reader = BufReader::new(stream.take((MAX_HEADER_BYTES + MAX_BODY_BYTES) as u64));
    let mut header_bytes = 0usize;
    let mut line = String::new();
    reader
        .read_line(&mut line)
        .map_err(|e| format!("cannot read request line: {e}"))?;
    header_bytes += line.len();
    let mut parts = line.trim_end().split(' ');
    let method = parts.next().unwrap_or("").to_string();
    let target = parts.next().unwrap_or("").to_string();
    if method.is_empty() || !target.starts_with('/') || !parts.next().unwrap_or("").starts_with("HTTP/1.") {
        return Err("malformed request line".to_string());
    }
    let path = target.split('?').next().unwrap_or("").to_string();
    let mut headers = Vec::new();
    loop {
        line.clear();
        let read = reader
            .read_line(&mut line)
            .map_err(|e| format!("cannot read header: {e}"))?;
        header_bytes += read;
        if read == 0 || header_bytes > MAX_HEADER_BYTES {
            return Err("request headers are incomplete or too large".to_string());
        }
        let trimmed = line.trim_end();
        if trimmed.is_empty() {
            break;
        }
        let (key, value) = trimmed
            .split_once(':')
            .ok_or_else(|| "malformed header".to_string())?;
        headers.push((key.trim().to_string(), value.trim().to_string()));
    }
    let length = headers
        .iter()
        .find(|(k, _)| k.eq_ignore_ascii_case("content-length"))
        .map(|(_, v)| v.parse::<usize>().map_err(|_| "invalid content-length".to_string()))
        .transpose()?
        .unwrap_or(0);
    if length > MAX_BODY_BYTES {
        return Err("request body is too large".to_string());
    }
    let mut body = vec![0u8; length];
    reader
        .read_exact(&mut body)
        .map_err(|e| format!("cannot read request body: {e}"))?;
    Ok(HttpRequest { method, path, headers, body })
}

pub struct HttpResponse {
    pub status: u16,
    pub body: Vec<u8>,
    pub signature: Option<String>,
}

fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        202 => "Accepted",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        409 => "Conflict",
        410 => "Gone",
        429 => "Too Many Requests",
        500 => "Internal Server Error",
        _ => "Error",
    }
}

fn write_response<W: Write>(mut stream: W, response: &HttpResponse) -> std::io::Result<()> {
    let mut head = format!(
        "HTTP/1.1 {} {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n",
        response.status,
        reason(response.status),
        response.body.len()
    );
    if let Some(signature) = &response.signature {
        head.push_str(&format!("X-Arcwyre-Response-Signature: {signature}\r\n"));
    }
    head.push_str("\r\n");
    stream.write_all(head.as_bytes())?;
    stream.write_all(&response.body)?;
    stream.flush()
}

fn error_body(code: &str, detail: &str) -> Vec<u8> {
    json!({ "ok": false, "error": code, "detail": detail })
        .to_string()
        .into_bytes()
}

fn record(session: &mut Session, accepted: bool, method: &str, path: &str, note: &str) {
    if accepted {
        session.accepted += 1;
    } else {
        session.rejected += 1;
    }
    session.activity.push(json!({
        "at_unix": now_unix(),
        "accepted": accepted,
        "method": method,
        "path": path,
        "note": note,
    }));
    if session.activity.len() > MAX_ACTIVITY {
        let extra = session.activity.len() - MAX_ACTIVITY;
        session.activity.drain(..extra);
    }
}

fn contains_destructive_word(value: &Value) -> bool {
    match value {
        Value::String(s) => {
            let lower = s.to_ascii_lowercase();
            DESTRUCTIVE_WORDS.iter().any(|word| lower.contains(word))
        }
        Value::Array(items) => items.iter().any(contains_destructive_word),
        Value::Object(map) => map
            .iter()
            .any(|(k, v)| (k == "action" || k == "kind") && contains_destructive_word(v)),
        _ => false,
    }
}

fn text_field(body: &Value, key: &str, max: usize) -> Result<Option<String>, String> {
    match body.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => {
            let trimmed = s.trim();
            if trimmed.len() > max || trimmed.chars().any(|c| c.is_control()) {
                Err(format!("{key} is too long or contains control characters"))
            } else if trimmed.is_empty() {
                Ok(None)
            } else {
                Ok(Some(trimmed.to_string()))
            }
        }
        Some(_) => Err(format!("{key} must be a string")),
    }
}

fn build_proposal(body: &Value, body_sha256: &str) -> Result<Value, String> {
    if !body.is_object() {
        return Err("proposal must be a JSON object".to_string());
    }
    if contains_destructive_word(body) {
        return Err(
            "destructive actions cannot be requested from the phone; propose a plan and confirm it on the desktop"
                .to_string(),
        );
    }
    let kind = text_field(body, "kind", 40)?.unwrap_or_default();
    if kind != "media_build" && kind != "diagnosis_note" {
        return Err("kind must be media_build or diagnosis_note".to_string());
    }
    let proposal = json!({
        "id": format!("prop-{}", &body_sha256[..12]),
        "kind": kind,
        "catalog_entry_id": text_field(body, "catalog_entry_id", 120)?,
        "target_drive_path": text_field(body, "target_drive_path", 260)?,
        "target_model": text_field(body, "target_model", 120)?,
        "target_arch": text_field(body, "target_arch", 20)?,
        "note": text_field(body, "note", 600)?,
        "body_sha256": body_sha256,
        "received_at_unix": now_unix(),
        "review_only": true,
        "desktop_confirmation_required": true,
    });
    Ok(proposal)
}

/// Authenticate and route one request. Pure apart from the providers, so it is
/// unit-tested directly.
fn handle_request(
    session_lock: &Mutex<Session>,
    providers: &BridgeProviders,
    request: &HttpRequest,
    now: u64,
) -> HttpResponse {
    let mut session = match session_lock.lock() {
        Ok(guard) => guard,
        Err(_) => {
            return HttpResponse { status: 500, body: error_body("internal", "bridge state unavailable"), signature: None }
        }
    };
    let method = request.method.as_str();
    let path = request.path.as_str();
    let reject = |session: &mut Session, status: u16, code: &str, detail: &str| {
        record(session, false, method, path, code);
        HttpResponse { status, body: error_body(code, detail), signature: None }
    };

    if now > session.expires_at_unix {
        return reject(&mut session, 410, "pairing_expired", "This phone link has expired. Start a new pairing on the desktop.");
    }
    let Some(scope) = scope_for(method, path) else {
        let known = ["/v1/status", "/v1/media-targets", "/v1/peripherals", "/v1/diagnostics", "/v1/catalog", "/v1/guide", "/v1/proposals"];
        return if known.contains(&path) {
            reject(&mut session, 405, "method_not_allowed", "Method not allowed for this endpoint.")
        } else {
            reject(&mut session, 404, "not_found", "Unknown endpoint.")
        };
    };
    if !ALLOWED_SCOPES.contains(&scope) {
        return reject(&mut session, 403, "scope_denied", "Scope not granted.");
    }

    let session_header = request.header("x-arcwyre-session").unwrap_or("");
    let timestamp = request
        .header("x-arcwyre-timestamp")
        .and_then(|v| v.parse::<u64>().ok());
    let nonce = request.header("x-arcwyre-nonce").unwrap_or("").to_string();
    let signature = request.header("x-arcwyre-signature").unwrap_or("");
    if !constant_time_eq(session_header, &session.session_id) {
        return reject(&mut session, 401, "unknown_session", "Request is not from the paired phone.");
    }
    let Some(timestamp) = timestamp else {
        return reject(&mut session, 401, "bad_timestamp", "Missing request timestamp.");
    };
    if timestamp.abs_diff(now) > MAX_CLOCK_SKEW_SECS {
        return reject(&mut session, 401, "clock_skew", "Phone and desktop clocks differ by more than two minutes.");
    }
    if nonce.len() < 16
        || nonce.len() > 64
        || !nonce.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return reject(&mut session, 401, "bad_nonce", "Request nonce is malformed.");
    }
    let expected = hmac_sha256_hex(
        &session.secret,
        request_signing_input(method, path, timestamp, &nonce, &request.body).as_bytes(),
    );
    if !constant_time_eq(&expected, signature) {
        return reject(&mut session, 401, "bad_signature", "Request signature is invalid.");
    }
    if session.seen_nonces.contains(&nonce) {
        return reject(&mut session, 409, "replayed_request", "This request was already processed.");
    }
    if session.seen_nonces.len() >= MAX_NONCES {
        return reject(&mut session, 429, "too_many_requests", "Request budget for this pairing is spent.");
    }
    session.seen_nonces.insert(nonce.clone());

    let body_json: Value = if request.body.is_empty() {
        Value::Null
    } else {
        match serde_json::from_slice(&request.body) {
            Ok(value) => value,
            Err(_) => return reject(&mut session, 400, "bad_json", "Request body is not valid JSON."),
        }
    };

    // Hardware and catalog providers can be slow (they run helpers). They run
    // without the session lock, so a slow scan from the phone never blocks the
    // desktop's own status polling; the lock is taken again to record and sign.
    let expires_at_unix = session.expires_at_unix;
    let provided: Option<Result<(u16, Value), (u16, String, String)>> =
        if matches!(path, "/v1/status" | "/v1/media-targets" | "/v1/peripherals" | "/v1/diagnostics" | "/v1/catalog" | "/v1/guide") {
            drop(session);
            let outcome = match path {
                "/v1/status" => {
                    let mut status = (providers.status)();
                    if let Value::Object(map) = &mut status {
                        map.insert("pairing_expires_at_unix".to_string(), json!(expires_at_unix));
                        map.insert("desktop_write_confirmation_mandatory".to_string(), json!(true));
                    }
                    Ok((200, status))
                }
                "/v1/media-targets" => (providers.media_targets)()
                    .map(|v| (200, v))
                    .map_err(|e| (500, "provider_failed".to_string(), e)),
                "/v1/peripherals" => (providers.peripherals)()
                    .map(|v| (200, v))
                    .map_err(|e| (500, "provider_failed".to_string(), e)),
                "/v1/diagnostics" => (providers.diagnostics)()
                    .map(|v| (200, v))
                    .map_err(|e| (500, "provider_failed".to_string(), e)),
                "/v1/catalog" => (providers.catalog)()
                    .map(|v| (200, v))
                    .map_err(|e| (500, "provider_failed".to_string(), e)),
                _ => (providers.guide)(&body_json)
                    .map(|v| (200, v))
                    .map_err(|e| (400, "guide_failed".to_string(), e)),
            };
            session = match session_lock.lock() {
                Ok(guard) => guard,
                Err(_) => {
                    return HttpResponse { status: 500, body: error_body("internal", "bridge state unavailable"), signature: None }
                }
            };
            Some(outcome)
        } else {
            None
        };

    let result: Result<(u16, Value), (u16, String, String)> = match (provided, path) {
        (Some(outcome), _) => outcome,
        (None, "/v1/proposals") => match build_proposal(&body_json, &sha256_hex(&request.body)) {
            Ok(proposal) => {
                if session.proposals.len() >= MAX_PROPOSALS {
                    Err((429, "inbox_full".to_string(), "The desktop inbox is full for this pairing.".to_string()))
                } else {
                    session.proposals.push(proposal.clone());
                    Ok((
                        202,
                        json!({
                            "accepted_for_review": true,
                            "proposal": proposal,
                            "detail": "Sent to the desktop inbox. Nothing is written until you review it, re-scan the drive and type the authorization phrase on the desktop.",
                        }),
                    ))
                }
            }
            Err(detail) => Err((400, "proposal_rejected".to_string(), detail)),
        },
        (None, _) => Err((404, "not_found".to_string(), "Unknown endpoint.".to_string())),
    };

    let (status, body) = match result {
        Ok((status, value)) => {
            record(&mut session, true, method, path, "ok");
            (status, json!({ "ok": true, "data": value }).to_string().into_bytes())
        }
        Err((status, code, detail)) => {
            // Authenticated but unsuccessful: still signed so the phone can trust the error.
            record(&mut session, false, method, path, &code);
            (status, error_body(&code, &detail))
        }
    };
    let signature = hmac_sha256_hex(
        &session.secret,
        response_signing_input(&nonce, status, &body).as_bytes(),
    );
    HttpResponse { status, body, signature: Some(signature) }
}

impl Bridge {
    pub fn start(ttl_seconds: Option<u64>, providers: BridgeProviders) -> Result<Bridge, String> {
        Self::start_on("0.0.0.0:0", ttl_seconds, providers, None)
    }

    pub fn start_on(
        bind: &str,
        ttl_seconds: Option<u64>,
        providers: BridgeProviders,
        host_override: Option<Vec<String>>,
    ) -> Result<Bridge, String> {
        let listener = TcpListener::bind(bind).map_err(|e| format!("cannot open phone link port: {e}"))?;
        listener
            .set_nonblocking(true)
            .map_err(|e| format!("cannot configure phone link port: {e}"))?;
        let port = listener
            .local_addr()
            .map_err(|e| format!("cannot read phone link port: {e}"))?
            .port();
        let secret = random_bytes::<32>()?;
        let id_bytes = random_bytes::<12>()?;
        let issued = now_unix();
        let ttl = ttl_seconds.unwrap_or(600).clamp(MIN_TTL_SECS, MAX_TTL_SECS);
        let session_id = format!("awd-{}", hex(&id_bytes));
        let hosts = host_override.unwrap_or_else(lan_addresses);
        if hosts.is_empty() {
            return Err("no local network address found; connect this computer to the same Wi-Fi as the phone".to_string());
        }
        let payload = json!({
            "schema": PAIRING_SCHEMA,
            "product": "ARCWYRE Drive",
            "session_id": session_id,
            "hosts": hosts,
            "port": port,
            "secret": hex(&secret),
            "issued_at_unix": issued,
            "expires_at_unix": issued + ttl,
            "scopes": ALLOWED_SCOPES,
        });
        let pairing_code = format!("{PAIRING_CODE_PREFIX}{}", base64url(payload.to_string().as_bytes()));
        let pairing = PairingInfo {
            schema: PAIRING_SCHEMA,
            session_id: session_id.clone(),
            hosts,
            port,
            issued_at_unix: issued,
            expires_at_unix: issued + ttl,
            verification_code: verification_code(&secret),
            qr_svg: qr_svg(&pairing_code)?,
            pairing_code,
            allowed_scopes: ALLOWED_SCOPES.to_vec(),
            desktop_write_confirmation_mandatory: true,
        };
        let session = Arc::new(Mutex::new(Session {
            session_id,
            secret,
            issued_at_unix: issued,
            expires_at_unix: issued + ttl,
            seen_nonces: HashSet::new(),
            accepted: 0,
            rejected: 0,
            proposals: Vec::new(),
            activity: Vec::new(),
        }));
        let stop = Arc::new(AtomicBool::new(false));
        let thread_session = Arc::clone(&session);
        let thread_stop = Arc::clone(&stop);
        thread::Builder::new()
            .name("arcwyre-phone-link".to_string())
            .spawn(move || serve(listener, thread_session, thread_stop, providers))
            .map_err(|e| format!("cannot start phone link thread: {e}"))?;
        Ok(Bridge { session, stop, pairing })
    }

    pub fn pairing(&self) -> &PairingInfo {
        &self.pairing
    }

    pub fn stop(&self) {
        self.stop.store(true, Ordering::SeqCst);
    }

    pub fn is_active(&self) -> bool {
        !self.stop.load(Ordering::SeqCst)
            && self
                .session
                .lock()
                .map(|s| now_unix() <= s.expires_at_unix)
                .unwrap_or(false)
    }

    pub fn status(&self) -> BridgeStatus {
        let active = self.is_active();
        match self.session.lock() {
            Ok(s) => BridgeStatus {
                schema: "arcwyre_drive.companion_bridge_status.v1",
                active,
                session_id: Some(s.session_id.clone()),
                expires_at_unix: Some(s.expires_at_unix),
                phone_seen: s.accepted > 0,
                accepted_requests: s.accepted,
                rejected_requests: s.rejected,
                proposals: s.proposals.clone(),
                activity: s.activity.clone(),
            },
            Err(_) => inactive_status(),
        }
    }

    #[cfg(test)]
    fn issued_at(&self) -> u64 {
        self.session.lock().unwrap().issued_at_unix
    }
}

impl Drop for Bridge {
    fn drop(&mut self) {
        self.stop();
    }
}

pub fn inactive_status() -> BridgeStatus {
    BridgeStatus {
        schema: "arcwyre_drive.companion_bridge_status.v1",
        active: false,
        session_id: None,
        expires_at_unix: None,
        phone_seen: false,
        accepted_requests: 0,
        rejected_requests: 0,
        proposals: Vec::new(),
        activity: Vec::new(),
    }
}

/// Requests the bridge handles at once; more are refused with 503.
const MAX_WORKERS: usize = 4;

struct WorkerSlot(Arc<AtomicUsize>);

impl Drop for WorkerSlot {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

fn serve(
    listener: TcpListener,
    session: Arc<Mutex<Session>>,
    stop: Arc<AtomicBool>,
    providers: BridgeProviders,
) {
    let active = Arc::new(AtomicUsize::new(0));
    loop {
        if stop.load(Ordering::SeqCst) {
            break;
        }
        let expired = session
            .lock()
            .map(|s| now_unix() > s.expires_at_unix)
            .unwrap_or(true);
        if expired {
            stop.store(true, Ordering::SeqCst);
            break;
        }
        match listener.accept() {
            Ok((stream, _)) => {
                // Each request runs on its own worker so a slow provider (a
                // diagnostics scan can take minutes) never stops the bridge
                // from answering the phone's other requests. Workers are
                // bounded; past the bound the phone is told to retry.
                if active.fetch_add(1, Ordering::SeqCst) >= MAX_WORKERS {
                    active.fetch_sub(1, Ordering::SeqCst);
                    let _ = stream.set_nonblocking(false);
                    let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
                    let busy = HttpResponse { status: 503, body: error_body("busy", "the desktop is answering other requests; try again"), signature: None };
                    let _ = write_response(&stream, &busy);
                    continue;
                }
                // The guard moves into the worker; if the thread cannot start,
                // dropping the unrun closure still releases the slot.
                let slot = WorkerSlot(Arc::clone(&active));
                let (session, providers) = (Arc::clone(&session), providers.clone());
                let _ = thread::Builder::new().name("arcwyre-bridge-request".into()).spawn(move || {
                    let _slot = slot;
                    handle_connection(stream, &session, &providers);
                });
            }
            Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(100));
            }
            Err(_) => thread::sleep(Duration::from_millis(250)),
        }
    }
}

fn handle_connection(stream: TcpStream, session: &Mutex<Session>, providers: &BridgeProviders) {
    let _ = stream.set_nonblocking(false);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(10)));
    let response = match stream.try_clone().map_err(|e| e.to_string()).and_then(read_request) {
        Ok(request) => handle_request(session, providers, &request, now_unix()),
        Err(detail) => HttpResponse { status: 400, body: error_body("bad_request", &detail), signature: None },
    };
    let _ = write_response(&stream, &response);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn providers() -> BridgeProviders {
        BridgeProviders {
            status: || json!({ "product": "ARCWYRE Drive", "version": "test" }),
            media_targets: || Ok(json!({ "devices": [{ "drive_path": "/dev/sdz" }] })),
            peripherals: || Ok(json!([])),
            diagnostics: || Ok(json!({ "schema": "bws.host-diagnostics/v1", "disks": [] })),
            catalog: || Ok(json!({ "entries": [] })),
            guide: |body| {
                if body.get("catalog_entry_id").is_some() {
                    Ok(json!({ "guide": true }))
                } else {
                    Err("catalog_entry_id is required".to_string())
                }
            },
        }
    }

    fn session(now: u64) -> Mutex<Session> {
        Mutex::new(Session {
            session_id: "awd-test".to_string(),
            secret: [7u8; 32],
            issued_at_unix: now,
            expires_at_unix: now + 600,
            seen_nonces: HashSet::new(),
            accepted: 0,
            rejected: 0,
            proposals: Vec::new(),
            activity: Vec::new(),
        })
    }

    fn signed(method: &str, path: &str, body: &str, now: u64, nonce: &str) -> HttpRequest {
        let signature = hmac_sha256_hex(
            &[7u8; 32],
            request_signing_input(method, path, now, nonce, body.as_bytes()).as_bytes(),
        );
        HttpRequest {
            method: method.to_string(),
            path: path.to_string(),
            headers: vec![
                ("X-Arcwyre-Session".to_string(), "awd-test".to_string()),
                ("X-Arcwyre-Timestamp".to_string(), now.to_string()),
                ("X-Arcwyre-Nonce".to_string(), nonce.to_string()),
                ("X-Arcwyre-Signature".to_string(), signature),
            ],
            body: body.as_bytes().to_vec(),
        }
    }

    fn body(response: &HttpResponse) -> Value {
        serde_json::from_slice(&response.body).unwrap()
    }

    #[test]
    fn diagnostics_endpoint_is_read_scope() {
        let now = 1_000_000;
        let s = session(now);
        let response = handle_request(&s, &providers(), &signed("GET", "/v1/diagnostics", "", now, "nonce-diag-00000001"), now);
        assert_eq!(response.status, 200);
        assert_eq!(body(&response)["data"]["schema"], "bws.host-diagnostics/v1");
    }

    #[test]
    fn signed_read_is_served_and_response_is_signed() {
        let now = 1_000_000;
        let s = session(now);
        let request = signed("GET", "/v1/media-targets", "", now, "nonce-0000000000001");
        let response = handle_request(&s, &providers(), &request, now);
        assert_eq!(response.status, 200);
        assert_eq!(body(&response)["data"]["devices"][0]["drive_path"], "/dev/sdz");
        let expected = hmac_sha256_hex(
            &[7u8; 32],
            response_signing_input("nonce-0000000000001", 200, &response.body).as_bytes(),
        );
        assert_eq!(response.signature.unwrap(), expected);
    }

    #[test]
    fn rejects_bad_signature_wrong_session_skew_and_replay() {
        let now = 1_000_000;
        let s = session(now);
        let p = providers();

        let mut tampered = signed("GET", "/v1/status", "", now, "nonce-0000000000002");
        tampered.path = "/v1/catalog".to_string();
        assert_eq!(body(&handle_request(&s, &p, &tampered, now))["error"], "bad_signature");

        let mut wrong = signed("GET", "/v1/status", "", now, "nonce-0000000000003");
        wrong.headers[0].1 = "awd-other".to_string();
        assert_eq!(body(&handle_request(&s, &p, &wrong, now))["error"], "unknown_session");

        let old = signed("GET", "/v1/status", "", now - 500, "nonce-0000000000004");
        assert_eq!(body(&handle_request(&s, &p, &old, now))["error"], "clock_skew");

        let first = signed("GET", "/v1/status", "", now, "nonce-0000000000005");
        assert_eq!(handle_request(&s, &p, &first, now).status, 200);
        assert_eq!(body(&handle_request(&s, &p, &first, now))["error"], "replayed_request");

        let unsigned = HttpRequest {
            method: "GET".to_string(),
            path: "/v1/status".to_string(),
            headers: Vec::new(),
            body: Vec::new(),
        };
        assert_eq!(handle_request(&s, &p, &unsigned, now).status, 401);
        let state = s.lock().unwrap();
        assert_eq!(state.accepted, 1);
        assert_eq!(state.rejected, 5);
    }

    #[test]
    fn expired_pairing_and_unknown_routes_are_refused() {
        let now = 1_000_000;
        let s = session(now);
        let p = providers();
        let late = signed("GET", "/v1/status", "", now + 601, "nonce-0000000000006");
        assert_eq!(handle_request(&s, &p, &late, now + 601).status, 410);
        let write = signed("POST", "/v1/write", "{}", now, "nonce-0000000000007");
        assert_eq!(handle_request(&s, &p, &write, now).status, 404);
        let wrong_method = signed("DELETE", "/v1/status", "", now, "nonce-0000000000008");
        assert_eq!(handle_request(&s, &p, &wrong_method, now).status, 405);
    }

    #[test]
    fn proposals_land_in_inbox_and_destructive_requests_are_refused() {
        let now = 1_000_000;
        let s = session(now);
        let p = providers();
        let ok_body = r#"{"kind":"media_build","catalog_entry_id":"ubuntu-24-04-desktop","target_drive_path":"/dev/sdz","note":"Customer laptop"}"#;
        let response = handle_request(&s, &p, &signed("POST", "/v1/proposals", ok_body, now, "nonce-0000000000009"), now);
        assert_eq!(response.status, 202);
        assert_eq!(body(&response)["data"]["proposal"]["desktop_confirmation_required"], true);
        assert!(response.signature.is_some());

        for bad in [
            r#"{"kind":"format_media","target_drive_path":"/dev/sdz"}"#,
            r#"{"kind":"media_build","action":"execute_media_write"}"#,
            r#"{"kind":"something_else"}"#,
            r#"[1,2]"#,
        ] {
            let nonce = format!("nonce-bad-{:010}", bad.len());
            let response = handle_request(&s, &p, &signed("POST", "/v1/proposals", bad, now, &nonce), now);
            assert_eq!(response.status, 400, "{bad}");
        }
        assert_eq!(s.lock().unwrap().proposals.len(), 1);
    }

    #[test]
    fn guide_errors_are_signed_but_unsuccessful() {
        let now = 1_000_000;
        let s = session(now);
        let response = handle_request(&s, &providers(), &signed("POST", "/v1/guide", "{}", now, "nonce-0000000000010"), now);
        assert_eq!(response.status, 400);
        assert_eq!(body(&response)["error"], "guide_failed");
        assert!(response.signature.is_some());
    }

    #[test]
    fn parses_http_request_and_bounds_body() {
        let raw = b"POST /v1/guide?x=1 HTTP/1.1\r\nHost: a\r\nContent-Length: 2\r\n\r\n{}";
        let request = read_request(&raw[..]).unwrap();
        assert_eq!(request.path, "/v1/guide");
        assert_eq!(request.body, b"{}");
        let big = format!("POST /v1/guide HTTP/1.1\r\nContent-Length: {}\r\n\r\n", MAX_BODY_BYTES + 1);
        assert!(read_request(big.as_bytes()).is_err());
        assert!(read_request(&b"garbage\r\n\r\n"[..]).is_err());
    }

    #[test]
    fn base64url_matches_reference_vectors() {
        assert_eq!(base64url(b""), "");
        assert_eq!(base64url(b"f"), "Zg");
        assert_eq!(base64url(b"fo"), "Zm8");
        assert_eq!(base64url(b"foo"), "Zm9v");
        assert_eq!(base64url(b"foob"), "Zm9vYg");
        assert_eq!(base64url(&[0xfb, 0xff]), "-_8");
    }

    #[test]
    fn live_bridge_serves_signed_requests_over_tcp() {
        let bridge = Bridge::start_on(
            "127.0.0.1:0",
            Some(120),
            providers(),
            Some(vec!["127.0.0.1".to_string()]),
        )
        .unwrap();
        let pairing = bridge.pairing().clone();
        assert!(pairing.pairing_code.starts_with(PAIRING_CODE_PREFIX));
        assert!(pairing.qr_svg.starts_with("<svg"));
        assert_eq!(pairing.verification_code.len(), 6);
        assert!(bridge.issued_at() > 0);

        // Recover the secret from the pairing code exactly as the phone would.
        let encoded = &pairing.pairing_code[PAIRING_CODE_PREFIX.len()..];
        let alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
        let mut bits = 0u32;
        let mut count = 0;
        let mut decoded = Vec::new();
        for c in encoded.chars() {
            bits = (bits << 6) | alphabet.find(c).unwrap() as u32;
            count += 6;
            if count >= 8 {
                count -= 8;
                decoded.push((bits >> count) as u8);
                bits &= (1 << count) - 1;
            }
        }
        let payload: Value = serde_json::from_slice(&decoded).unwrap();
        let secret_hex = payload["secret"].as_str().unwrap();
        let secret: Vec<u8> = (0..32)
            .map(|i| u8::from_str_radix(&secret_hex[i * 2..i * 2 + 2], 16).unwrap())
            .collect();
        assert_eq!(verification_code(&secret), pairing.verification_code);

        let now = now_unix();
        let nonce = "live-nonce-00000001";
        let signature = hmac_sha256_hex(
            &secret,
            request_signing_input("GET", "/v1/status", now, nonce, b"").as_bytes(),
        );
        let mut stream = TcpStream::connect(("127.0.0.1", pairing.port)).unwrap();
        write!(
            stream,
            "GET /v1/status HTTP/1.1\r\nHost: x\r\nX-Arcwyre-Session: {}\r\nX-Arcwyre-Timestamp: {now}\r\nX-Arcwyre-Nonce: {nonce}\r\nX-Arcwyre-Signature: {signature}\r\nContent-Length: 0\r\n\r\n",
            pairing.session_id
        )
        .unwrap();
        let mut raw = String::new();
        stream.read_to_string(&mut raw).unwrap();
        assert!(raw.starts_with("HTTP/1.1 200 OK"), "{raw}");
        assert!(raw.contains("X-Arcwyre-Response-Signature:"));
        assert!(raw.contains("\"pairing_expires_at_unix\""));
        let status = bridge.status();
        assert!(status.active && status.phone_seen);

        bridge.stop();
        thread::sleep(Duration::from_millis(300));
        assert!(TcpStream::connect(("127.0.0.1", pairing.port))
            .and_then(|mut s| {
                s.set_read_timeout(Some(Duration::from_millis(500)))?;
                let mut b = [0u8; 1];
                s.read(&mut b)
            })
            .map(|n| n == 0)
            .unwrap_or(true));
    }
}
