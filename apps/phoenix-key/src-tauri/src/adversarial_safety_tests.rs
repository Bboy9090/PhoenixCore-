use crate::image_inspector::inspect_image_artifact;
use crate::mobile_pairing::{
    canonical_envelope_signing_input, create_mobile_pairing_session,
    generate_offline_recovery_guide, hmac_sha256_hex, revoke_mobile_pairing_session,
    verify_mobile_plan_envelope, MobilePlanEnvelope,
};
use crate::omnidriver_adapter::assess_driver_readiness;
use crate::os_catalog::{load_os_image_catalog, match_inspected_image};
use crate::preflight_state_machine::{
    evaluate_precision_preflight, MediaTargetInput, PrecisionPreflightRequest,
};
use crate::toolkit_builder::plan_toolkit_profile;
use std::collections::HashSet;
use std::fs;
use std::time::{SystemTime, UNIX_EPOCH};

fn temp_dir(tag: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "phoenix-adversarial-{tag}-{}-{}",
        std::process::id(),
        SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
    ));
    fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn matrix_blocks_protected_ambiguous_disconnected_and_low_capacity_targets() {
    let dir = temp_dir("targets");
    let img = dir.join("ubuntu.iso");
    fs::write(&img, b"NOT_AN_ISO").unwrap();

    // Protected system disk
    let sys_res = evaluate_precision_preflight(&PrecisionPreflightRequest {
        target_model: "Precision Tower".to_string(),
        target_arch: "x86_64".to_string(),
        problem_category: "os_reinstall".to_string(),
        catalog_entry_id: "ubuntu-desktop-lts".to_string(),
        media_target: Some(MediaTargetInput {
            drive_path: Some("\\\\.\\PHYSICALDRIVE0".to_string()),
            capacity_bytes: Some(500_000_000_000),
            is_system: true,
            is_eligible: false,
            stable_id: Some("boot-nvme".to_string()),
            disconnected: false,
            authorization_present: true,
        }),
        ..Default::default()
    })
    .unwrap();
    assert!(sys_res.failure_codes.contains(&"protected_disk".to_string()));
    assert!(!sys_res.can_advance_to_media_write);

    // Ambiguous target without stable identity
    let ambig = evaluate_precision_preflight(&PrecisionPreflightRequest {
        target_model: "Precision Tower".to_string(),
        target_arch: "x86_64".to_string(),
        problem_category: "os_reinstall".to_string(),
        catalog_entry_id: "ubuntu-desktop-lts".to_string(),
        media_target: Some(MediaTargetInput {
            drive_path: Some("/dev/disk5".to_string()),
            capacity_bytes: Some(32_000_000_000),
            is_system: false,
            is_eligible: true,
            stable_id: None,
            disconnected: false,
            authorization_present: true,
        }),
        ..Default::default()
    })
    .unwrap();
    assert!(ambig.failure_codes.contains(&"target_ambiguous".to_string()));
    assert!(!ambig.can_advance_to_media_write);

    // Target disconnected mid-preparation
    let disc = evaluate_precision_preflight(&PrecisionPreflightRequest {
        target_model: "Precision Tower".to_string(),
        target_arch: "x86_64".to_string(),
        problem_category: "os_reinstall".to_string(),
        catalog_entry_id: "ubuntu-desktop-lts".to_string(),
        media_target: Some(MediaTargetInput {
            drive_path: Some("/dev/disk5".to_string()),
            capacity_bytes: Some(32_000_000_000),
            is_system: false,
            is_eligible: true,
            stable_id: Some("usb-abc".to_string()),
            disconnected: true,
            authorization_present: true,
        }),
        ..Default::default()
    })
    .unwrap();
    assert!(disc.failure_codes.contains(&"device_disconnected".to_string()));

    // Insufficient capacity (2 GB vs 8 GB required for Ubuntu)
    let small = evaluate_precision_preflight(&PrecisionPreflightRequest {
        target_model: "Precision Tower".to_string(),
        target_arch: "x86_64".to_string(),
        problem_category: "os_reinstall".to_string(),
        catalog_entry_id: "ubuntu-desktop-lts".to_string(),
        media_target: Some(MediaTargetInput {
            drive_path: Some("/dev/disk5".to_string()),
            capacity_bytes: Some(2_000_000_000),
            is_system: false,
            is_eligible: true,
            stable_id: Some("usb-abc".to_string()),
            disconnected: false,
            authorization_present: true,
        }),
        ..Default::default()
    })
    .unwrap();
    assert!(small.failure_codes.contains(&"insufficient_capacity".to_string()));

    // Missing authorization phrase
    let unauth = evaluate_precision_preflight(&PrecisionPreflightRequest {
        target_model: "Precision Tower".to_string(),
        target_arch: "x86_64".to_string(),
        problem_category: "os_reinstall".to_string(),
        catalog_entry_id: "ubuntu-desktop-lts".to_string(),
        media_target: Some(MediaTargetInput {
            drive_path: Some("/dev/disk5".to_string()),
            capacity_bytes: Some(32_000_000_000),
            is_system: false,
            is_eligible: true,
            stable_id: Some("usb-abc".to_string()),
            disconnected: false,
            authorization_present: false,
        }),
        ..Default::default()
    })
    .unwrap();
    assert!(unauth.failure_codes.contains(&"authorization_missing".to_string()));

    // Corrupt / unrecognizable image fails catalog & hash inspection
    let inspected = inspect_image_artifact(&img).unwrap();
    assert_eq!(inspected.container_type, "UNKNOWN");
    assert!(!inspected.bootability_proven);
    let catalog = load_os_image_catalog().unwrap();
    let matched = match_inspected_image(&inspected, &catalog, Some("ubuntu-desktop-lts"));
    assert!(!matched.container_compatible);

    fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn matrix_blocks_invalid_drivers_dedicated_coexistence_and_malicious_mobile_requests() {
    let dir = temp_dir("drivers-mobile");

    // Missing/empty driver repo blocks require_offline_drivers
    let driver_res = evaluate_precision_preflight(&PrecisionPreflightRequest {
        target_model: "MacBookPro16,1".to_string(),
        target_arch: "x86_64".to_string(),
        problem_category: "bootcamp_windows".to_string(),
        catalog_entry_id: "windows-11".to_string(),
        driver_repo_path: Some(dir.to_string_lossy().to_string()),
        hardware_ids: vec!["PCI\\VEN_14E4&DEV_4464".to_string()],
        require_offline_drivers: true,
        ..Default::default()
    })
    .unwrap();
    assert!(driver_res.failure_codes.contains(&"driver_unavailable".to_string()));
    assert!(assess_driver_readiness(&dir, &[], "windows", "x86_64").unwrap().matches.is_empty());

    // Dedicated-media coexistence denied for ChromeOS + Windows
    let toolkit = plan_toolkit_profile(
        "custom",
        &["chromeos-flex".to_string(), "windows-11".to_string()],
        Some(64),
    )
    .unwrap();
    assert!(!toolkit.coexistence_allowed);
    assert!(toolkit.dedicated_media_split_recommended);

    // Expired / unauthorized / tampered / replay / revoked mobile envelopes
    let mut session = create_mobile_pairing_session("desk-host", Some(120), Some(10_000)).unwrap();
    let secret = b"adversarial-mobile-secret";
    let mut nonces = HashSet::new();
    let mut env = MobilePlanEnvelope {
        session_id: session.session_id.clone(),
        plan_sha256: "f".repeat(64),
        requested_action: "plan:read".to_string(),
        nonce: "n1".to_string(),
        issued_at_unix: 10_010,
        hmac_sha256: String::new(),
    };
    env.hmac_sha256 = hmac_sha256_hex(secret, canonical_envelope_signing_input(&env).as_bytes());
    assert!(verify_mobile_plan_envelope(&session, secret, &env, &mut nonces, 10_020).accepted);

    // Wrong secret / tampered MAC
    assert_eq!(
        verify_mobile_plan_envelope(&session, b"wrong-key", &env, &mut nonces, 10_021)
            .failure_code
            .as_deref(),
        Some("tampered_recovery_plan")
    );
    // Replay
    assert_eq!(
        verify_mobile_plan_envelope(&session, secret, &env, &mut nonces, 10_022)
            .failure_code
            .as_deref(),
        Some("duplicate_execution_request")
    );
    // Phone write attempt
    let mut write_env = env.clone();
    write_env.requested_action = "execute_media_write".to_string();
    write_env.nonce = "n2".to_string();
    write_env.hmac_sha256 =
        hmac_sha256_hex(secret, canonical_envelope_signing_input(&write_env).as_bytes());
    assert_eq!(
        verify_mobile_plan_envelope(&session, secret, &write_env, &mut nonces, 10_023)
            .failure_code
            .as_deref(),
        Some("unauthorized_mobile_request")
    );

    // Offline guide works independently and preserves OS URL
    let guide = generate_offline_recovery_guide(
        "Chromebook Pixel",
        "x86_64",
        "chromeos-recovery",
        None,
    )
    .unwrap();
    assert!(guide.offline_capable);
    assert!(guide.dedicated_media_required);

    revoke_mobile_pairing_session(&mut session);
    let mut fresh = env.clone();
    fresh.nonce = "n3".to_string();
    fresh.hmac_sha256 = hmac_sha256_hex(secret, canonical_envelope_signing_input(&fresh).as_bytes());
    assert_eq!(
        verify_mobile_plan_envelope(&session, secret, &fresh, &mut nonces, 10_025)
            .failure_code
            .as_deref(),
        Some("pairing_revoked")
    );

    fs::remove_dir_all(&dir).unwrap();
}
