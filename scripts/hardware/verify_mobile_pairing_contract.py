#!/usr/bin/env python3
"""Authenticated local mobile-to-desktop pairing contract verifier (Waves 24-25)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = "bws.mobile-pairing-contract/v1"
ALLOWED_SCOPES = ("plan:read", "plan:propose", "guide:offline_read")
DESTRUCTIVE_ACTIONS = frozenset(
    {
        "format_media",
        "write_raw_disk",
        "erase_partition",
        "execute_media_write",
        "repartition_internal_disk",
    }
)


@dataclass
class PairingSession:
    session_id: str
    desktop_host_id: str
    approval_code: str
    issued_at_unix: int
    expires_at_unix: int
    allowed_scopes: tuple[str, ...] = ALLOWED_SCOPES
    revoked: bool = False
    seen_nonces: set[str] = field(default_factory=set)


def create_session(
    desktop_host_id: str, ttl_seconds: int = 300, now_unix: int = 1000
) -> tuple[PairingSession, bytes]:
    """Create short-TTL pairing session with explicit desktop approval bounds."""
    host = desktop_host_id.strip()
    if not host:
        raise ValueError("desktop_host_id required")
    clamped_ttl = max(60, min(900, int(ttl_seconds)))
    entropy = os.urandom(32)
    sid = "pk-pair-" + hashlib.sha256(host.encode("utf-8") + entropy).hexdigest()[:16]
    code_int = int.from_bytes(entropy[:4], "little") % 1_000_000
    return (
        PairingSession(
            session_id=sid,
            desktop_host_id=host,
            approval_code=f"{code_int:06d}",
            issued_at_unix=now_unix,
            expires_at_unix=now_unix + clamped_ttl,
        ),
        entropy,
    )


def sign_plan_envelope(
    session_id: str,
    secret: bytes,
    plan_sha256: str,
    requested_action: str,
    nonce: str,
    issued_at_unix: int,
) -> dict[str, Any]:
    """Build HMAC-SHA256 authenticated plan-transfer envelope."""
    canonical = f"{session_id.strip()}|{plan_sha256.strip().lower()}|{requested_action.strip()}|{nonce.strip()}|{issued_at_unix}"
    mac = hmac.new(secret, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "session_id": session_id.strip(),
        "plan_sha256": plan_sha256.strip().lower(),
        "requested_action": requested_action.strip(),
        "nonce": nonce.strip(),
        "issued_at_unix": issued_at_unix,
        "hmac_sha256": mac,
    }


def verify_plan_envelope(
    session: PairingSession,
    secret: bytes,
    envelope: dict[str, Any],
    now_unix: int,
) -> dict[str, Any]:
    """Fail-closed verifier refusing expiry, revocation, tamper, replay, and phone-initiated writes."""

    def _reject(code: str, detail: str) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "accepted": False,
            "failure_code": code,
            "desktop_destructive_write_unlocked": False,
            "detail": detail,
        }

    if session.revoked:
        return _reject("pairing_revoked", "Session revoked on desktop")
    if envelope.get("session_id") != session.session_id:
        return _reject("unauthorized_mobile_request", "Session ID mismatch")
    if now_unix > session.expires_at_unix or now_unix < session.issued_at_unix:
        return _reject("expired_mobile_pairing", "Pairing token expired")

    action = str(envelope.get("requested_action") or "").strip()
    if action.lower() in DESTRUCTIVE_ACTIONS:
        return _reject(
            "unauthorized_mobile_request",
            f"Mobile action '{action}' denied; desktop host confirmation mandatory",
        )
    if action not in session.allowed_scopes:
        return _reject("unauthorized_mobile_request", f"Scope '{action}' denied")

    plan_sha = str(envelope.get("plan_sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", plan_sha, re.IGNORECASE):
        return _reject("tampered_recovery_plan", "Malformed plan_sha256")
    nonce = str(envelope.get("nonce") or "").strip()
    if not nonce:
        return _reject("unauthorized_mobile_request", "Missing nonce")

    canonical = (
        f"{envelope['session_id'].strip()}|{plan_sha.lower()}|{action}|"
        f"{nonce}|{int(envelope.get('issued_at_unix', 0))}"
    )
    expected = hmac.new(secret, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    supplied = str(envelope.get("hmac_sha256") or "").lower()
    if not hmac.compare_digest(expected, supplied):
        return _reject("tampered_recovery_plan", "HMAC-SHA256 mismatch")

    if nonce in session.seen_nonces:
        return _reject("duplicate_execution_request", "Nonce replay rejected")
    session.seen_nonces.add(nonce)
    return {
        "schema_version": SCHEMA_VERSION,
        "accepted": True,
        "failure_code": None,
        "desktop_destructive_write_unlocked": False,
        "detail": "Authenticated plan accepted for desktop operator review",
    }


def build_offline_guide(
    target_model: str, target_arch: str, entry: dict[str, Any], plan_sha256: str
) -> dict[str, Any]:
    """Generate SHA-256-sealed offline recovery guide for mobile display."""
    payload = {
        "schema_version": "bws.offline-recovery-guide/v1",
        "target_model": target_model,
        "target_arch": target_arch,
        "catalog_entry_id": entry["id"],
        "official_url": entry["source_url"],
        "minimum_media_gb": entry["minimum_media_gb"],
        "plan_sha256": plan_sha256,
        "offline_capable": True,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload["guide_sha256"] = hashlib.sha256(raw).hexdigest()
    return payload
