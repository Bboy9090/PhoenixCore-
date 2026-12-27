use crate::os_catalog::{find_catalog_entry, load_os_image_catalog};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::time::{SystemTime, UNIX_EPOCH};

const MIN_PAIRING_TTL_SECS: u64 = 60;
const MAX_PAIRING_TTL_SECS: u64 = 900;
const DESTRUCTIVE_ACTIONS: [&str; 5] = [
    "format_media",
    "write_raw_disk",
    "erase_partition",
    "execute_media_write",
    "repartition_internal_disk",
];

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct MobilePairingSession {
    pub schema: String,
    pub session_id: String,
    pub desktop_host_id: String,
    pub approval_code: String,
    pub issued_at_unix: u64,
    pub expires_at_unix: u64,
    pub allowed_scopes: Vec<String>,
    pub revoked: bool,
    pub desktop_write_confirmation_mandatory: bool,
    pub qr_payload_json: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct MobilePlanEnvelope {
    pub session_id: String,
    pub plan_sha256: String,
    pub requested_action: String,
    pub nonce: String,
    pub issued_at_unix: u64,
    pub hmac_sha256: String,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct MobileEnvelopeVerification {
    pub schema: &'static str,
    pub accepted: bool,
    pub failure_code: Option<String>,
    pub desktop_destructive_write_unlocked: bool,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct OfflineRecoveryGuide {
    pub schema: &'static str,
    pub target_model: String,
    pub target_arch: String,
    pub catalog_entry_id: String,
    pub os_name: String,
    pub official_download_url: String,
    pub minimum_media_gb: u64,
    pub dedicated_media_required: bool,
    pub boot_selection_guidance: Vec<String>,
    pub recovery_steps: Vec<String>,
    pub post_boot_verification_checklist: Vec<String>,
    pub known_limitations: Vec<String>,
    pub plan_sha256: Option<String>,
    pub offline_capable: bool,
    pub documentation_only_warning: &'static str,
    pub guide_sha256: String,
}

pub fn hmac_sha256(key: &[u8], data: &[u8]) -> [u8; 32] {
    const BLOCK_SIZE: usize = 64;
    let mut padded_key = [0u8; BLOCK_SIZE];
    if key.len() > BLOCK_SIZE {
        let hashed = Sha256::digest(key);
        padded_key[..32].copy_from_slice(&hashed);
    } else {
        padded_key[..key.len()].copy_from_slice(key);
    }

    let mut ipad = [0x36u8; BLOCK_SIZE];
    let mut opad = [0x5Cu8; BLOCK_SIZE];
    for i in 0..BLOCK_SIZE {
        ipad[i] ^= padded_key[i];
        opad[i] ^= padded_key[i];
    }

    let mut inner = Sha256::new();
    inner.update(ipad);
    inner.update(data);
    let inner_digest = inner.finalize();

    let mut outer = Sha256::new();
    outer.update(opad);
    outer.update(inner_digest);
    let outer_digest = outer.finalize();
    let mut out = [0u8; 32];
    out.copy_from_slice(&outer_digest);
    out
}

pub fn hmac_sha256_hex(key: &[u8], data: &[u8]) -> String {
    let bytes = hmac_sha256(key, data);
    let mut hex = String::with_capacity(64);
    for b in bytes {
        hex.push_str(&format!("{b:02x}"));
    }
    hex
}

fn constant_time_eq_ascii_hex(a: &str, b: &str) -> bool {
    let a_bytes = a.as_bytes();
    let b_bytes = b.as_bytes();
    if a_bytes.len() != b_bytes.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in a_bytes.iter().zip(b_bytes.iter()) {
        diff |= x.to_ascii_lowercase() ^ y.to_ascii_lowercase();
    }
    diff == 0
}

pub fn canonical_envelope_signing_input(envelope: &MobilePlanEnvelope) -> String {
    format!(
        "{}|{}|{}|{}|{}",
        envelope.session_id.trim(),
        envelope.plan_sha256.trim().to_ascii_lowercase(),
        envelope.requested_action.trim(),
        envelope.nonce.trim(),
        envelope.issued_at_unix
    )
}

pub fn create_mobile_pairing_session(
    desktop_host_id: &str,
    ttl_seconds: Option<u64>,
    now_unix: Option<u64>,
) -> Result<MobilePairingSession, String> {
    let host = desktop_host_id.trim();
    if host.is_empty() {
        return Err("desktop host identifier is required for mobile pairing".to_string());
    }
    let issued_at = now_unix.unwrap_or_else(|| {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0)
    });
    let ttl = ttl_seconds
        .unwrap_or(300)
        .clamp(MIN_PAIRING_TTL_SECS, MAX_PAIRING_TTL_SECS);
    let expires_at = issued_at.saturating_add(ttl);

    let entropy = format!("{host}:{issued_at}:{}", std::process::id());
    let digest = Sha256::digest(entropy.as_bytes());
    let session_id = format!(
        "pk-pair-{}",
        digest[..8].iter().map(|b| format!("{b:02x}")).collect::<String>()
    );
    let code_num = u32::from_le_bytes([digest[8], digest[9], digest[10], digest[11]]) % 1_000_000;
    let approval_code = format!("{code_num:06}");

    let allowed_scopes = vec![
        "plan:read".to_string(),
        "plan:propose".to_string(),
        "guide:offline_read".to_string(),
    ];

    let qr_payload = serde_json::json!({
        "schema": "phoenix_key.mobile_qr_pairing.v1",
        "session_id": session_id,
        "desktop_host_id": host,
        "approval_code_required": true,
        "expires_at_unix": expires_at,
        "allowed_scopes": allowed_scopes,
        "desktop_write_confirmation_mandatory": true
    });

    Ok(MobilePairingSession {
        schema: "phoenix_key.mobile_pairing_session.v1".to_string(),
        session_id,
        desktop_host_id: host.to_string(),
        approval_code,
        issued_at_unix: issued_at,
        expires_at_unix: expires_at,
        allowed_scopes,
        revoked: false,
        desktop_write_confirmation_mandatory: true,
        qr_payload_json: qr_payload.to_string(),
    })
}

pub fn revoke_mobile_pairing_session(session: &mut MobilePairingSession) {
    session.revoked = true;
}

pub fn verify_mobile_plan_envelope(
    session: &MobilePairingSession,
    shared_secret: &[u8],
    envelope: &MobilePlanEnvelope,
    seen_nonces: &mut HashSet<String>,
    now_unix: u64,
) -> MobileEnvelopeVerification {
    let fail = |code: &str, detail: String| MobileEnvelopeVerification {
        schema: "phoenix_key.mobile_envelope_verification.v1",
        accepted: false,
        failure_code: Some(code.to_string()),
        desktop_destructive_write_unlocked: false,
        detail,
    };

    if session.revoked {
        return fail("pairing_revoked", "Mobile pairing session has been revoked on desktop.".to_string());
    }
    if envelope.session_id.trim() != session.session_id {
        return fail("unauthorized_mobile_request", "Envelope session_id does not match active pairing session.".to_string());
    }
    if now_unix > session.expires_at_unix || now_unix < session.issued_at_unix {
        return fail("expired_mobile_pairing", "Mobile pairing session is expired or not yet valid.".to_string());
    }

    let action = envelope.requested_action.trim();
    if DESTRUCTIVE_ACTIONS.iter().any(|blocked| blocked.eq_ignore_ascii_case(action)) {
        return fail(
            "unauthorized_mobile_request",
            format!("Destructive action '{action}' is permanently blocked from mobile pairing; explicit confirmation on the execution desktop host is required."),
        );
    }
    if !session.allowed_scopes.iter().any(|s| s == action) {
        return fail(
            "unauthorized_mobile_request",
            format!("Requested scope '{action}' is outside the granted pairing scopes."),
        );
    }

    if envelope.plan_sha256.len() != 64 || !envelope.plan_sha256.bytes().all(|b| b.is_ascii_hexdigit()) {
        return fail("tampered_recovery_plan", "Envelope plan_sha256 is malformed.".to_string());
    }
    if envelope.nonce.trim().is_empty() {
        return fail("unauthorized_mobile_request", "Envelope nonce is required.".to_string());
    }

    let signing_input = canonical_envelope_signing_input(envelope);
    let expected_hmac = hmac_sha256_hex(shared_secret, signing_input.as_bytes());
    if !constant_time_eq_ascii_hex(&expected_hmac, envelope.hmac_sha256.trim()) {
        return fail("tampered_recovery_plan", "HMAC-SHA256 verification failed; recovery plan envelope may have been altered.".to_string());
    }

    if !seen_nonces.insert(envelope.nonce.trim().to_string()) {
        return fail(
            "duplicate_execution_request",
            "Envelope nonce was already processed; duplicate/replayed mobile request rejected.".to_string(),
        );
    }

    MobileEnvelopeVerification {
        schema: "phoenix_key.mobile_envelope_verification.v1",
        accepted: true,
        failure_code: None,
        desktop_destructive_write_unlocked: false,
        detail: "Authenticated mobile plan transfer accepted for review only; local target verification and desktop confirmation remain required before any storage write.".to_string(),
    }
}

pub fn generate_offline_recovery_guide(
    target_model: &str,
    target_arch: &str,
    catalog_entry_id: &str,
    plan_sha256: Option<String>,
) -> Result<OfflineRecoveryGuide, String> {
    let model = target_model.trim();
    let arch = target_arch.trim();
    if model.is_empty() || arch.is_empty() {
        return Err("target_model and target_arch are required to generate an offline recovery guide".to_string());
    }
    let catalog = load_os_image_catalog()?;
    let entry = find_catalog_entry(&catalog, catalog_entry_id)
        .ok_or_else(|| format!("unknown OS catalog entry '{}'", catalog_entry_id.trim()))?;

    let mut boot_selection_guidance = vec![
        "Verify the USB drive was freshly created and readback-verified on the healthy preparation host before booting the target computer.".to_string(),
        "Disconnect unrelated external drives before selecting a boot device so internal/backup drives cannot be confused.".to_string(),
    ];
    if model.to_ascii_lowercase().contains("mac") || entry.family == "macos" {
        if arch.eq_ignore_ascii_case("arm64") {
            boot_selection_guidance.push("Apple Silicon Mac documentation note: Press and hold the power button until Loading Startup Options appears.".to_string());
        } else {
            boot_selection_guidance.push("Intel Mac documentation note: Hold Option (Alt) immediately after power-on to open Startup Manager.".to_string());
        }
    } else {
        boot_selection_guidance.push("PC UEFI/BIOS documentation note: Consult manufacturer hotkey (commonly F12, F11, F8, F2, or Esc) for one-time boot selection without modifying permanent firmware defaults silently.".to_string());
    }

    let recovery_steps = vec![
        format!("1. Acquire official {} media from {} and verify published integrity checksums.", entry.name, entry.source_url),
        format!("2. Prepare verified media onto >= {} GB removable target via ARCWYRE Drive Desktop ({}).", entry.minimum_media_gb, if entry.requires_dedicated_media { "dedicated USB required" } else { "guarded target write" }),
        "3. Back up accessible personal files prior to any destructive partition or OS reinstall step.".to_string(),
        "4. Boot the target machine using the one-time boot selector and follow the OS installer/repair prompts manually.".to_string(),
    ];

    let post_boot_verification_checklist = vec![
        "Confirm operating system boots cleanly after USB removal.".to_string(),
        "Verify expected OS version and CPU architecture.".to_string(),
        "Verify internal storage availability, network connectivity, and required hardware drivers.".to_string(),
    ];

    let mut guide = OfflineRecoveryGuide {
        schema: "phoenix_key.offline_recovery_guide.v1",
        target_model: model.to_string(),
        target_arch: arch.to_string(),
        catalog_entry_id: entry.id.clone(),
        os_name: entry.name.clone(),
        official_download_url: entry.source_url.clone(),
        minimum_media_gb: entry.minimum_media_gb,
        dedicated_media_required: entry.requires_dedicated_media,
        boot_selection_guidance,
        recovery_steps,
        post_boot_verification_checklist,
        known_limitations: entry.known_limitations.clone(),
        plan_sha256,
        offline_capable: true,
        documentation_only_warning: "Offline recovery guide reflects general documentation and preflight records; it does not verify live firmware state or prove physical boot.",
        guide_sha256: String::new(),
    };
    let encoded = serde_json::to_vec(&guide)
        .map_err(|e| format!("cannot serialize offline recovery guide: {e}"))?;
    guide.guide_sha256 = format!("{:x}", Sha256::digest(encoded));
    Ok(guide)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn verifies_signed_envelope_and_blocks_expiry_revocation_tamper_replay_and_writes() {
        let mut session = create_mobile_pairing_session("macbook-pro-desk", Some(300), Some(1000)).unwrap();
        let secret = b"ephemeral-pairing-secret-32bytes!";
        let mut seen = HashSet::new();

        let mut env = MobilePlanEnvelope {
            session_id: session.session_id.clone(),
            plan_sha256: "a".repeat(64),
            requested_action: "plan:propose".to_string(),
            nonce: "nonce-001".to_string(),
            issued_at_unix: 1050,
            hmac_sha256: String::new(),
        };
        env.hmac_sha256 = hmac_sha256_hex(secret, canonical_envelope_signing_input(&env).as_bytes());

        let ok = verify_mobile_plan_envelope(&session, secret, &env, &mut seen, 1100);
        assert!(ok.accepted);
        assert!(!ok.desktop_destructive_write_unlocked);

        // Duplicate replay blocked
        let replay = verify_mobile_plan_envelope(&session, secret, &env, &mut seen, 1101);
        assert!(!replay.accepted);
        assert_eq!(replay.failure_code.as_deref(), Some("duplicate_execution_request"));

        // Tampered plan blocked
        let mut tampered = env.clone();
        tampered.plan_sha256 = "b".repeat(64);
        tampered.nonce = "nonce-002".to_string();
        let tamper_res = verify_mobile_plan_envelope(&session, secret, &tampered, &mut seen, 1102);
        assert!(!tamper_res.accepted);
        assert_eq!(tamper_res.failure_code.as_deref(), Some("tampered_recovery_plan"));

        // Destructive phone request blocked even with valid HMAC
        let mut destructive = env.clone();
        destructive.requested_action = "format_media".to_string();
        destructive.nonce = "nonce-003".to_string();
        destructive.hmac_sha256 = hmac_sha256_hex(secret, canonical_envelope_signing_input(&destructive).as_bytes());
        let dest_res = verify_mobile_plan_envelope(&session, secret, &destructive, &mut seen, 1103);
        assert!(!dest_res.accepted);
        assert_eq!(dest_res.failure_code.as_deref(), Some("unauthorized_mobile_request"));

        // Expired session blocked
        let mut fresh_env = env.clone();
        fresh_env.nonce = "nonce-004".to_string();
        fresh_env.hmac_sha256 = hmac_sha256_hex(secret, canonical_envelope_signing_input(&fresh_env).as_bytes());
        let exp_res = verify_mobile_plan_envelope(&session, secret, &fresh_env, &mut seen, 2000);
        assert!(!exp_res.accepted);
        assert_eq!(exp_res.failure_code.as_deref(), Some("expired_mobile_pairing"));

        // Revoked session blocked
        revoke_mobile_pairing_session(&mut session);
        let rev_res = verify_mobile_plan_envelope(&session, secret, &fresh_env, &mut seen, 1105);
        assert!(!rev_res.accepted);
        assert_eq!(rev_res.failure_code.as_deref(), Some("pairing_revoked"));
    }

    #[test]
    fn generates_offline_recovery_guide_with_sha256() {
        let guide = generate_offline_recovery_guide(
            "MacBookPro16,1",
            "x86_64",
            "windows-10",
            Some("c".repeat(64)),
        )
        .unwrap();
        assert!(guide.offline_capable);
        assert_eq!(guide.guide_sha256.len(), 64);
        assert!(guide.boot_selection_guidance.iter().any(|l| l.contains("Option")));
    }
}
