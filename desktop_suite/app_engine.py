"""ARCWYRE Drive (PhoenixCore) — Serves compiled dashboard + full in-process read-only USB/Image/Contract bridge."""

from __future__ import annotations

import contextlib
import io
import json
import mimetypes
import os
import sys
from pathlib import Path
from flask import Flask, jsonify, request, send_from_directory
import platform_exclusive

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("application/wasm", ".wasm")


def _load_core_modules(bundle_root: Path):
    """Locates and imports usb_creator, writer_safety_contract, and real_writer_interface."""
    for cand in [
        bundle_root / "phoenix_core",
        bundle_root,
        bundle_root.parent,
        Path(r"C:\Users\hareb\Desktop\Bobbys-Apps\PhoenixCore-"),
    ]:
        if (cand / "usb_creator.py").exists():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            import usb_creator
            import writer_safety_contract
            import real_writer_interface

            return usb_creator, writer_safety_contract, real_writer_interface
    return None, None, None


def _capture_json(fn, *args, **kwargs):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ret = fn(*args, **kwargs)
    raw = buf.getvalue().strip()
    if raw:
        return json.loads(raw)
    if isinstance(ret, (dict, list)):
        return ret
    raise RuntimeError("Bridge function returned empty output")


def _resolve_spa_dir(bundle_root: Path) -> Path:
    cand = bundle_root / "real_app"
    if (cand / "index.html").exists():
        return cand
    disk_rel = "PhoenixCore-/dashboard/dist"
    for base in [
        Path(r"C:\Users\hareb\Desktop\Bobbys-Apps"),
        bundle_root.parent,
        bundle_root.parent.parent,
        Path.cwd(),
    ]:
        p = base / disk_rel
        if (p / "index.html").exists():
            return p
    return bundle_root / "ui"


def start_server(port: int, bundle_root: Path, meta: dict):
    app = Flask(__name__)
    spa_dir = _resolve_spa_dir(bundle_root)
    assets_dir = bundle_root / "assets"
    usb_creator, wsc, rwi = _load_core_modules(bundle_root)

    def _require_core():
        if usb_creator is None:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "PhoenixCore Python backend (usb_creator.py) not found.",
                    }
                ),
                503,
            )
        return None

    @app.route("/api/health")
    def health():
        return jsonify(
            {
                "ok": True,
                "app": meta["title"],
                "engine": "PhoenixCore",
                "bridge_ready": usb_creator is not None,
                "spa_dir": str(spa_dir),
                "real_bundle": (spa_dir / "index.html").exists(),
            }
        )

    @app.route("/api/platform")
    def plat():
        return jsonify(platform_exclusive.get_system_overview())

    @app.route("/api/usb")
    def api_usb():
        return jsonify(platform_exclusive.scan_usb_hardware())

    @app.route("/api/disks")
    def api_disks():
        return jsonify(platform_exclusive.scan_physical_disks())

    @app.route("/api/clipboard")
    def api_clip():
        return jsonify({"text": platform_exclusive.get_clipboard_text()})

    # ── Real PhoenixCore Bridge Routes (matching dashboard/vite.config.js) ──

    @app.route("/api/usb/scan")
    def api_usb_scan():
        err = _require_core()
        if err:
            return err
        try:
            payload = _capture_json(usb_creator.print_drive_scan_json)
            return jsonify(payload)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.drive_scan.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "read_only_drive_scan",
                        "drives": [],
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/usb/safety")
    def api_usb_safety():
        err = _require_core()
        if err:
            return err
        drive_path = request.args.get("path", "").strip()
        if not drive_path:
            return (
                jsonify(
                    {
                        "schema": "bootforge.drive_safety.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "read_only_drive_safety_check",
                        "drive": None,
                        "error": "Missing required query parameter: path",
                    }
                ),
                400,
            )
        try:
            payload = _capture_json(usb_creator.print_drive_safety_json, drive_path)
            return jsonify(payload)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.drive_safety.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "read_only_drive_safety_check",
                        "drive": None,
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/image/inspect")
    def api_image_inspect():
        err = _require_core()
        if err:
            return err
        image_path = request.args.get("path", "").strip()
        if not image_path:
            return (
                jsonify(
                    {
                        "schema": "bootforge.image_inspection.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "read_only_image_inspection",
                        "image": None,
                        "error": "Missing required query parameter: path",
                    }
                ),
                400,
            )
        try:
            payload = _capture_json(usb_creator.print_image_inspection_json, image_path)
            return jsonify(payload)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.image_inspection.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "read_only_image_inspection",
                        "image": None,
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/plan")
    def api_write_plan():
        err = _require_core()
        if err:
            return err
        drive = request.args.get("drive", "").strip()
        image = request.args.get("image", "").strip()
        if not drive or not image:
            return (
                jsonify(
                    {
                        "schema": "bootforge.write_plan.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "dry_run_write_plan",
                        "actual_write_enabled": False,
                        "requires_future_confirmation": True,
                        "error": "Missing required query parameters: drive and image are required.",
                    }
                ),
                400,
            )
        try:
            payload = _capture_json(usb_creator.print_write_plan_json, drive, image)
            return jsonify(payload)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.write_plan.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "dry_run_write_plan",
                        "actual_write_enabled": False,
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/audit")
    def api_write_audit():
        err = _require_core()
        if err:
            return err
        drive = request.args.get("drive", "").strip()
        image = request.args.get("image", "").strip()
        if not drive or not image:
            return (
                jsonify(
                    {
                        "schema": "bootforge.write_plan_audit.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "dry_run_write_plan_audit",
                        "validation_status": "failed",
                        "eligible": False,
                        "blocked": True,
                        "block_reasons": [
                            "Missing required query parameters: drive and image are required."
                        ],
                        "checks": [],
                        "write_plan": {},
                        "error": "Missing required query parameters: drive and image are required.",
                    }
                ),
                400,
            )
        try:
            payload = _capture_json(
                usb_creator.print_write_plan_audit_json, drive, image
            )
            return jsonify(payload)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.write_plan_audit.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "dry_run_write_plan_audit",
                        "validation_status": "failed",
                        "blocked": True,
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/export", methods=["POST"])
    def api_write_export():
        err = _require_core()
        if err:
            return err
        body = request.get_json(force=True, silent=True) or {}
        drive = body.get("drive", "")
        image = body.get("image", "")
        fmt = body.get("format", "json")
        export_path = body.get("path", "")
        if not drive or not image or not export_path:
            return (
                jsonify(
                    {
                        "schema": "bootforge.audit_export.v1",
                        "safe_mode": True,
                        "destructive": False,
                        "operation": "audit_evidence_export",
                        "status": "failed",
                        "error": "Missing required parameters: drive, image, format, and path are required.",
                    }
                ),
                400,
            )
        try:
            res = usb_creator.build_audit_export_payload(drive, image, fmt, export_path)
            return jsonify(res)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.audit_export.v1",
                        "status": "failed",
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/contract")
    def api_write_contract():
        err = _require_core()
        if err:
            return err
        try:
            payload = wsc.build_contract_preview_payload(
                target_drive=request.args.get("drive") or None,
                image=request.args.get("image") or None,
                audit_passed=request.args.get("auditPassed") == "true",
                simulation_passed=False,
            )
            return jsonify(payload)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.writer_safety_contract.v1",
                        "real_writer_implemented": False,
                        "destructive_operations_enabled": False,
                        "blocked": True,
                        "block_reasons": [str(exc)],
                    }
                ),
                500,
            )

    @app.route("/api/write/contract/export", methods=["POST"])
    def api_write_contract_export():
        err = _require_core()
        if err:
            return err
        body = request.get_json(force=True, silent=True) or {}
        export_path = body.get("exportPath")
        export_type = body.get("exportType", "json")
        if not export_path or export_type not in ("json", "markdown"):
            return (
                jsonify(
                    {
                        "schema": "bootforge.writer_safety_contract_export.v1",
                        "status": "failed",
                        "error": "exportPath and exportType (json|markdown) are required.",
                    }
                ),
                400,
            )
        try:
            contract = wsc.build_contract_preview_payload(
                target_drive=body.get("drive") or None,
                image=body.get("image") or None,
                audit_passed=bool(body.get("auditPassed")),
                simulation_passed=False,
            )
            if export_type == "json":
                res = wsc.export_writer_contract_json(contract, export_path)
            else:
                res = wsc.export_writer_contract_markdown(contract, export_path)
            return jsonify(res)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.writer_safety_contract_export.v1",
                        "status": "failed",
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/contract/ledger", methods=["POST"])
    def api_write_contract_ledger():
        err = _require_core()
        if err:
            return err
        body = request.get_json(force=True, silent=True) or {}
        ledger_path = body.get("ledgerPath")
        if not ledger_path:
            return (
                jsonify(
                    {
                        "schema": "bootforge.writer_safety_contract_ledger_append.v1",
                        "status": "failed",
                        "error": "ledgerPath is required.",
                    }
                ),
                400,
            )
        try:
            contract = wsc.build_contract_preview_payload(
                target_drive=body.get("drive") or None,
                image=body.get("image") or None,
                audit_passed=bool(body.get("auditPassed")),
                simulation_passed=False,
            )
            rec = wsc.build_writer_contract_ledger_record(
                contract, body.get("eventType", "dashboard_preview_action")
            )
            res = wsc.append_writer_contract_ledger_record(rec, ledger_path)
            return jsonify(res)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.writer_safety_contract_ledger_append.v1",
                        "status": "failed",
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/contract/readiness")
    def api_write_contract_readiness():
        err = _require_core()
        if err:
            return err
        try:
            contract = wsc.build_contract_preview_payload(
                target_drive=request.args.get("drive") or None,
                image=request.args.get("image") or None,
                audit_passed=request.args.get("auditPassed") == "true",
                simulation_passed=False,
                typed_confirmation=request.args.get("typedConfirmation") or None,
                destructive_acknowledgement=request.args.get(
                    "destructiveAcknowledgement"
                )
                or None,
            )
            ledger = wsc.build_writer_contract_ledger_record(
                contract, "dashboard_readiness_check"
            )
            gate = wsc.build_final_destructive_readiness_gate(contract, ledger)
            return jsonify(gate)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.final_destructive_readiness_gate.v1",
                        "status": "failed",
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/hardware-preflight")
    def api_hardware_preflight():
        err = _require_core()
        if err:
            return err
        drive = request.args.get("drive") or None
        image = request.args.get("image") or None
        try:
            lock = rwi.build_removable_target_identity_lock(drive)
            image_payload = None
            if image and os.path.exists(image):
                image_payload = {
                    "image_path": image,
                    "image_sha256": usb_creator.calculate_file_sha256(image),
                    "image_size_bytes": os.path.getsize(image),
                }
            res = rwi.build_physical_writer_preflight_result(lock, image_payload)
            return jsonify(res)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.hardware_writer_preflight.v1",
                        "status": "failed",
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/target-identity-lock", methods=["POST"])
    def api_target_identity_lock():
        err = _require_core()
        if err:
            return err
        body = request.get_json(force=True, silent=True) or {}
        try:
            lock = rwi.build_removable_target_identity_lock(body.get("drive"))
            return jsonify(lock)
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.removable_target_identity_lock.v1",
                        "status": "failed",
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/hardware-lab-permissions")
    def api_hardware_lab_permissions():
        err = _require_core()
        if err:
            return err
        try:
            return jsonify(rwi.build_hardware_lab_permission_status())
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.hardware_lab_permission_status.v1",
                        "status": "failed",
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/physical-dryrun", methods=["GET", "POST"])
    def api_physical_dryrun():
        err = _require_core()
        if err:
            return err
        body = (
            (request.get_json(force=True, silent=True) or {})
            if request.method == "POST"
            else request.args
        )
        drive = body.get("drive")
        image = body.get("image")
        try:
            if not drive or not image or not os.path.exists(image):
                return jsonify(
                    {
                        "schema": "bootforge.physical_writer_dryrun_result.v1",
                        "blocked": True,
                        "block_reasons": [
                            "Valid removable target drive and existing OS image path are required for real physical dry-run."
                        ],
                    }
                )
            lock = rwi.build_removable_target_identity_lock(drive)
            image_payload = {
                "image_path": image,
                "image_sha256": usb_creator.calculate_file_sha256(image),
                "image_size_bytes": os.path.getsize(image),
            }
            contract = wsc.build_contract_preview_payload(
                target_drive=drive,
                image=image,
                audit_passed=str(body.get("auditPassed", "")).lower() == "true",
                simulation_passed=False,
                typed_confirmation=body.get("typedConfirmation") or None,
                destructive_acknowledgement=body.get("destructiveAcknowledgement")
                or None,
            )
            ledger = wsc.build_writer_contract_ledger_record(
                contract, "dashboard_physical_dryrun"
            )
            gate = wsc.build_final_destructive_readiness_gate(contract, ledger)
            preflight = rwi.build_physical_writer_preflight_result(lock, image_payload)
            req_obj = rwi.build_physical_writer_dryrun_request(preflight, gate, None)
            adapter = rwi.PhysicalDryRunWriterAdapter()
            return jsonify(adapter.execute_dryrun(req_obj))
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.physical_writer_dryrun_result.v1",
                        "status": "failed",
                        "blocked": True,
                        "error": str(exc),
                    }
                ),
                500,
            )

    @app.route("/api/write/physical-usb-write-lab-status")
    def api_physical_usb_write_lab_status():
        err = _require_core()
        if err:
            return err
        try:
            return jsonify(rwi.build_physical_usb_write_lab_status())
        except Exception as exc:
            return (
                jsonify(
                    {
                        "schema": "bootforge.physical_usb_write_lab_status.v1",
                        "status": "failed",
                        "error": str(exc),
                    }
                ),
                500,
            )

    # Never fall through /api/* to index.html!
    @app.route("/api/<path:unknown>", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    def api_not_found(unknown):
        return (
            jsonify({"ok": False, "error": f"Unknown API endpoint: /api/{unknown}"}),
            404,
        )

    @app.route("/_nw_assets/<path:f>")
    def nw_assets(f):
        return send_from_directory(assets_dir, f)

    @app.route("/", defaults={"path": ""})
    @app.route("/<path:path>")
    def serve_spa(path):
        if path:
            target = spa_dir / path
            if target.exists() and target.is_file():
                return send_from_directory(spa_dir, path)
        return send_from_directory(spa_dir, "index.html")

    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
