"""FastAPI backend server powering the Modern Web UI, USB Auto-Driver, Auto-Fix, and Direct Print."""

from __future__ import annotations

import os
import shutil
import socket
import tempfile
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .admin import is_admin, relaunch_as_admin
from .auto_fixer import AutoWatchdog, auto_fix_specific_printer, validate_printer_for_print
from .document_printer import (
    PreparedDocument,
    prepare_document,
    print_pdf_file,
    render_pdf_preview_png,
)
from .firewall_net import (
    enable_printer_firewall_rules,
    flush_network_caches,
    get_network_profiles,
    get_printer_firewall_status,
    set_profile_private,
)
from .network_scanner import (
    get_arp_neighbors,
    get_local_interfaces,
    parse_target_ips,
    ping_host,
    probe_device,
    scan_lan_for_printers,
)
from .printer_manager import (
    add_lan_printer_copy,
    bind_printer_to_lan_ip,
    cancel_all_jobs_for_printer,
    cancel_print_job,
    clear_printer_offline_and_pause,
    clear_stuck_spooler_queue,
    disable_snmp_on_port,
    get_spooler_health,
    install_discovered_lan_printer,
    list_print_jobs,
    list_printers,
    restart_spooler,
    send_test_page,
    set_default_printer,
)
from .usb_driver_manager import (
    auto_download_and_install_driver,
    enable_usb_printer_device,
    install_inf_driver,
    list_usb_printer_devices,
    scan_usb_plug_and_play,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(PROJECT_ROOT, "web")
UPLOAD_CACHE_DIR = os.path.join(tempfile.gettempdir(), "lan_printer_fixer_docs")

watchdog = AutoWatchdog()
_doc_registry: dict[str, PreparedDocument] = {}
_doc_lock = threading.Lock()
_slow_state_cache: dict[str, Any] = {"ts": 0.0, "profiles": [], "firewall": None}


class AutoFixRequest(BaseModel):
    printer_name: str | None = None
    ip_override: str | None = None
    run_driver_check: bool = True


class WatchdogConfigRequest(BaseModel):
    enabled: bool | None = None
    auto_heal_enabled: bool | None = None


class LanScanRequest(BaseModel):
    target: str
    only_printers: bool = True


class TestIpRequest(BaseModel):
    ip: str


class BindLanRequest(BaseModel):
    printer_name: str
    ip_address: str
    port_number: int = 9100
    disable_snmp: bool = True
    mode: str = "switch"  # "switch" or "add_copy"


class InstallDiscoveredLanRequest(BaseModel):
    ip_address: str
    model_name: str = ""
    open_ports: list[int] = []
    disable_snmp: bool = True


class PrinterActionRequest(BaseModel):
    action: str
    printer_name: str | None = None


class CancelJobRequest(BaseModel):
    printer_name: str
    job_id: int


class UsbDeviceRequest(BaseModel):
    instance_id: str = ""
    model_hint: str = ""
    hardware_ids: list[str] = []


class InfPathRequest(BaseModel):
    inf_path: str


class NetProfileRequest(BaseModel):
    interface_alias: str


class PrintSendRequest(BaseModel):
    doc_id: str
    printer_name: str
    copies: int = 1
    page_range: str = ""
    grayscale: bool = False
    auto_fix_first: bool = False


@asynccontextmanager
async def lifespan(_app: FastAPI):
    os.makedirs(UPLOAD_CACHE_DIR, exist_ok=True)
    watchdog.start()
    yield
    watchdog.stop()


def create_app() -> FastAPI:
    app = FastAPI(title="LAN & USB Smart Printer Studio", version="2.0.0", lifespan=lifespan)

    if os.path.isdir(WEB_DIR):
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.get("/")
    def index() -> FileResponse:
        index_path = os.path.join(WEB_DIR, "index.html")
        if not os.path.isfile(index_path):
            raise HTTPException(status_code=404, detail="Frontend web/index.html not found.")
        return FileResponse(index_path)

    @app.get("/api/state")
    def api_state() -> dict[str, Any]:
        spooler = get_spooler_health()
        interfaces = get_local_interfaces()
        printers = list_printers()
        jobs = list_print_jobs()
        now = time.monotonic()
        if now - _slow_state_cache["ts"] > 20.0 or _slow_state_cache["firewall"] is None:
            _slow_state_cache["profiles"] = get_network_profiles()
            _slow_state_cache["firewall"] = get_printer_firewall_status()
            _slow_state_cache["ts"] = now
        profiles = _slow_state_cache["profiles"]
        fw = _slow_state_cache["firewall"]
        usb_devices = list_usb_printer_devices()
        return {
            "is_admin": is_admin(),
            "spooler": spooler.__dict__,
            "interfaces": [{**i.__dict__, "cidr": i.cidr, "display_label": i.display_label} for i in interfaces],
            "printers": [
                {
                    **p.__dict__,
                    "port_type": p.port_type,
                    "is_virtual": p.is_virtual,
                }
                for p in printers
            ],
            "jobs": [j.__dict__ for j in jobs],
            "usb_devices": [
                {
                    **u.__dict__,
                    "needs_driver": u.needs_driver,
                    "support_url": u.support_url,
                }
                for u in usb_devices
            ],
            "network_profiles": [n.__dict__ for n in profiles],
            "firewall": fw.__dict__,
            "watchdog": watchdog.get_state(),
        }

    @app.post("/api/elevate")
    def api_elevate() -> dict[str, Any]:
        if is_admin():
            return {"ok": True, "message": "Already running as Administrator."}
        main_py = os.path.join(PROJECT_ROOT, "main.py")
        launched = relaunch_as_admin(main_py)
        return {
            "ok": launched,
            "message": "UAC elevation prompt opened. Accept it to launch Administrator mode."
            if launched
            else "Elevation was cancelled.",
        }

    @app.post("/api/auto-fix")
    def api_auto_fix(req: AutoFixRequest) -> dict[str, Any]:
        return auto_fix_specific_printer(
            printer_name=req.printer_name,
            ip_override=(req.ip_override or "").strip() or None,
            run_driver_check=req.run_driver_check,
        )

    @app.post("/api/watchdog/config")
    def api_watchdog_config(req: WatchdogConfigRequest) -> dict[str, Any]:
        return watchdog.set_config(enabled=req.enabled, auto_heal_enabled=req.auto_heal_enabled)

    @app.post("/api/lan/scan")
    def api_lan_scan(req: LanScanRequest) -> dict[str, Any]:
        cidr_part = req.target.split("(", 1)[0].strip()
        local_ip = None
        for iface in get_local_interfaces():
            if iface.cidr == cidr_part or iface.ip_address in req.target:
                local_ip = iface.ip_address
                break
        try:
            targets = parse_target_ips(cidr_part, local_ip=local_ip)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid IP/CIDR: {exc}")

        for arp_ip in get_arp_neighbors():
            if arp_ip not in targets:
                targets.append(arp_ip)

        devices = scan_lan_for_printers(targets, max_workers=64, only_printers=req.only_printers)
        return {
            "scanned_count": len(targets),
            "devices": [
                {
                    **d.__dict__,
                    "ports_summary": d.ports_summary,
                    "display_name": d.display_name,
                }
                for d in devices
            ],
        }

    @app.post("/api/lan/test-ip")
    def api_lan_test_ip(req: TestIpRequest) -> dict[str, Any]:
        ip = req.ip.strip()
        if not ip:
            raise HTTPException(status_code=400, detail="IP address required.")
        ping_ok, rtt = ping_host(ip)
        dev = probe_device(ip, tcp_timeout=0.9, deep_info=True)
        return {
            "ip": ip,
            "ping_ok": ping_ok,
            "rtt_ms": rtt,
            "device": (
                {
                    **dev.__dict__,
                    "ports_summary": dev.ports_summary,
                    "display_name": dev.display_name,
                }
                if dev
                else None
            ),
        }

    @app.post("/api/printers/bind-lan")
    def api_bind_lan(req: BindLanRequest) -> dict[str, Any]:
        if req.mode == "add_copy":
            ok, msg = add_lan_printer_copy(
                req.printer_name,
                req.ip_address,
                port_number=req.port_number,
                disable_snmp=req.disable_snmp,
            )
        else:
            ok, msg = bind_printer_to_lan_ip(
                req.printer_name,
                req.ip_address,
                port_number=req.port_number,
                disable_snmp=req.disable_snmp,
            )
        return {"ok": ok, "message": msg}

    @app.post("/api/lan/auto-discover")
    def api_lan_auto_discover() -> dict[str, Any]:
        devices = watchdog.refresh_lan_discovery_now()
        return {"ok": True, "devices": devices}

    @app.post("/api/lan/install-printer")
    def api_install_discovered_lan(req: InstallDiscoveredLanRequest) -> dict[str, Any]:
        ok, msg = install_discovered_lan_printer(
            req.ip_address,
            model_name=req.model_name,
            open_ports=req.open_ports,
            disable_snmp=req.disable_snmp,
        )
        installed_name = ""
        if ok:
            for p in list_printers():
                if p.port_host_address == req.ip_address or (req.model_name and req.model_name.lower() in p.name.lower()):
                    installed_name = p.name
                    break
        return {"ok": ok, "message": msg, "installed_name": installed_name}

    @app.post("/api/printers/action")
    def api_printer_action(req: PrinterActionRequest) -> dict[str, Any]:
        act = req.action
        pname = req.printer_name or ""
        if act == "restart_spooler":
            ok, msg = restart_spooler()
        elif act == "clear_spooler":
            ok, msg = clear_stuck_spooler_queue()
        elif act == "online":
            ok, msg = clear_printer_offline_and_pause(pname)
        elif act == "disable_snmp":
            printers = list_printers()
            matched = next((p for p in printers if p.name == pname), None)
            if not matched:
                return {"ok": False, "message": f"Printer '{pname}' not found."}
            if matched.port_type != "TCP/IP (LAN)":
                return {"ok": False, "message": f"'{pname}' uses '{matched.port_name}' ({matched.port_type}), not TCP/IP."}
            ok, msg = disable_snmp_on_port(matched.port_name)
        elif act == "set_default":
            ok, msg = set_default_printer(pname)
        elif act == "test_page":
            ok, msg = send_test_page(pname)
        elif act == "cancel_all_jobs":
            ok, msg = cancel_all_jobs_for_printer(pname)
        else:
            raise HTTPException(status_code=400, detail=f"Unknown action: {act}")
        return {"ok": ok, "message": msg}

    @app.post("/api/jobs/cancel")
    def api_cancel_job(req: CancelJobRequest) -> dict[str, Any]:
        ok, msg = cancel_print_job(req.printer_name, req.job_id)
        return {"ok": ok, "message": msg}

    @app.post("/api/usb/scan")
    def api_usb_scan() -> dict[str, Any]:
        ok, msg = scan_usb_plug_and_play()
        devices = list_usb_printer_devices()
        return {
            "ok": ok,
            "message": msg,
            "usb_devices": [
                {**u.__dict__, "needs_driver": u.needs_driver, "support_url": u.support_url} for u in devices
            ],
        }

    @app.post("/api/usb/enable")
    def api_usb_enable(req: UsbDeviceRequest) -> dict[str, Any]:
        ok, msg = enable_usb_printer_device(req.instance_id)
        return {"ok": ok, "message": msg}

    @app.post("/api/usb/auto-driver")
    def api_usb_auto_driver(req: UsbDeviceRequest) -> dict[str, Any]:
        ok, msg, details = auto_download_and_install_driver(req.model_hint, req.hardware_ids)
        return {"ok": ok, "message": msg, "details": details}

    @app.post("/api/usb/install-inf")
    def api_usb_install_inf(req: InfPathRequest) -> dict[str, Any]:
        ok, msg = install_inf_driver(req.inf_path.strip().strip('"'))
        return {"ok": ok, "message": msg}

    @app.post("/api/network/set-private")
    def api_net_private(req: NetProfileRequest) -> dict[str, Any]:
        ok, msg = set_profile_private(req.interface_alias)
        _slow_state_cache["ts"] = 0.0
        return {"ok": ok, "message": msg}

    @app.post("/api/network/fix-firewall")
    def api_fix_fw() -> dict[str, Any]:
        ok, msg = enable_printer_firewall_rules()
        _slow_state_cache["ts"] = 0.0
        return {"ok": ok, "message": msg}

    @app.post("/api/network/flush-cache")
    def api_flush_cache() -> dict[str, Any]:
        ok, msg = flush_network_caches()
        return {"ok": ok, "message": msg}

    @app.post("/api/print/upload")
    async def api_print_upload(file: UploadFile = File(...)) -> dict[str, Any]:
        os.makedirs(UPLOAD_CACHE_DIR, exist_ok=True)
        orig_name = os.path.basename(file.filename or "document.pdf")
        tmp_path = os.path.join(UPLOAD_CACHE_DIR, f"raw_{orig_name}")
        with open(tmp_path, "wb") as out_f:
            shutil.copyfileobj(file.file, out_f)
        prep: PreparedDocument | None = None
        try:
            prep = prepare_document(tmp_path, UPLOAD_CACHE_DIR, original_name=orig_name)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        finally:
            try:
                if os.path.exists(tmp_path) and (prep is None or os.path.abspath(tmp_path) != os.path.abspath(prep.pdf_path)):
                    os.remove(tmp_path)
            except Exception:
                pass

        with _doc_lock:
            _doc_registry[prep.doc_id] = prep

        return {
            "doc_id": prep.doc_id,
            "original_name": prep.original_name,
            "page_count": prep.page_count,
            "converter_used": prep.converter_used,
            "preview_url": f"/api/print/preview/{prep.doc_id}?page=0",
        }

    @app.get("/api/print/preview/{doc_id}")
    def api_print_preview(doc_id: str, page: int = Query(0, ge=0)) -> Response:
        with _doc_lock:
            prep = _doc_registry.get(doc_id)
        if not prep:
            raise HTTPException(status_code=404, detail="Uploaded document expired or not found.")
        try:
            png_bytes = render_pdf_preview_png(prep.pdf_path, page_index=page)
            return Response(content=png_bytes, media_type="image/png")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/print/send")
    def api_print_send(req: PrintSendRequest) -> dict[str, Any]:
        with _doc_lock:
            prep = _doc_registry.get(req.doc_id)
        if not prep:
            raise HTTPException(status_code=404, detail="Document not found. Please upload again.")

        fix_report = None
        if req.auto_fix_first:
            fix_report = auto_fix_specific_printer(printer_name=req.printer_name, run_driver_check=False)

        ready, reason_code, ready_msg = validate_printer_for_print(req.printer_name)
        if not ready:
            suggested_lan = None
            if reason_code == "usb_unplugged":
                cached = watchdog.get_state().get("discovered_lan_printers") or []
                uninstalled = [d for d in cached if not d.get("already_installed")]
                suggested_lan = uninstalled[0] if uninstalled else (cached[0] if cached else None)
            return {
                "ok": False,
                "reason": reason_code,
                "message": ready_msg,
                "suggested_lan": suggested_lan,
                "auto_fix": fix_report,
            }

        ok, msg = print_pdf_file(
            prep.pdf_path,
            printer_name=req.printer_name,
            copies=req.copies,
            page_range=req.page_range,
            grayscale=req.grayscale,
            job_title=prep.original_name,
        )
        return {"ok": ok, "reason": "ok" if ok else "print_error", "message": msg, "auto_fix": fix_report}

    return app


app = create_app()


def _find_free_port(preferred: int = 8765) -> int:
    for port in (preferred, 8766, 8767, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    return preferred


def launch_web_app(port: int = 8765, open_window: bool = True) -> None:
    """Start the FastAPI server and open the Modern UI window."""
    import sys

    # Prevent uvicorn logging crashes when launched via pythonw.exe (stdout/stderr is None)
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    chosen_port = _find_free_port(port)
    url = f"http://127.0.0.1:{chosen_port}"

    if open_window:
        def _open() -> None:
            import subprocess
            import time

            time.sleep(1.1)
            # Prefer Microsoft Edge/Chrome in standalone desktop --app mode if available
            edge_paths = [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            ]
            for exe in edge_paths:
                if os.path.isfile(exe):
                    try:
                        subprocess.Popen([exe, f"--app={url}", "--window-size=1280,820"])
                        return
                    except Exception:
                        pass
            webbrowser.open(url)

        threading.Thread(target=_open, daemon=True).start()

    print(f"LAN & USB Smart Printer Studio running at {url}")
    uvicorn.run(app, host="127.0.0.1", port=chosen_port, log_level="warning", log_config=None)
