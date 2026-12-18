"""Universal Auto-Fix engine (LAN, WSD, USB) and live USB/Spooler Watchdog."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from .admin import is_admin
from .firewall_net import enable_printer_firewall_rules, get_network_profiles, set_profile_private
from .network_scanner import check_tcp_port, ping_host, quick_auto_discover_printers
from .printer_manager import (
    PrinterInfo,
    bind_printer_to_lan_ip,
    cancel_print_job,
    clear_printer_offline_and_pause,
    clear_stuck_spooler_queue,
    disable_snmp_on_port,
    get_spooler_health,
    list_print_jobs,
    list_printers,
    restart_spooler,
)
from .usb_driver_manager import (
    UsbPrinterDevice,
    auto_download_and_install_driver,
    enable_usb_printer_device,
    extract_usb_port_from_instance_id,
    list_usb_printer_devices,
    scan_usb_plug_and_play,
)


def _is_usb_port_connected(port_name: str, usb_devices: list[UsbPrinterDevice]) -> bool:
    """Return True if a specific Windows USB port (e.g. USB006) matches a plugged-in USB printer."""
    p_up = (port_name or "").strip().upper()
    if not usb_devices:
        return False
    connected_ports = {extract_usb_port_from_instance_id(u.instance_id) for u in usb_devices}
    connected_ports.discard("")
    if connected_ports:
        return p_up in connected_ports
    return any(u.pnp_class.lower() in ("printer", "usbprint") and not u.needs_driver for u in usb_devices)


@dataclass
class FixStep:
    title: str
    ok: bool
    message: str


def auto_fix_specific_printer(
    printer_name: str | None = None,
    ip_override: str | None = None,
    run_driver_check: bool = True,
) -> dict:
    """Automatically diagnose and fix software issues for a selected printer (or all physical printers)."""
    steps: list[FixStep] = []

    # 1. Spooler check & repair (avoid failing non-admin restart if Spooler is already healthy)
    health = get_spooler_health()
    if health.service_status.lower() != "running" or health.stuck_files_count > 0:
        ok, msg = clear_stuck_spooler_queue()
        steps.append(FixStep("Clear Stuck Spool Queue & Restart Spooler", ok, msg))
    elif is_admin():
        ok, msg = restart_spooler()
        steps.append(FixStep("Refresh Print Spooler Service", ok, msg))
    else:
        steps.append(FixStep("Print Spooler Check", True, "Print Spooler is Running (0 stuck spool files)."))

    printers = list_printers()
    physical = [p for p in printers if not p.is_virtual]
    targets: list[PrinterInfo]
    if printer_name:
        targets = [p for p in physical if p.name == printer_name]
        if not targets:
            targets = [p for p in printers if p.name == printer_name]
    else:
        targets = physical

    if not targets and not ip_override:
        steps.append(
            FixStep(
                "Printer Lookup",
                False,
                "No physical Windows printer found. Plug in USB cable or scan LAN IP first.",
            )
        )

    usb_devices = list_usb_printer_devices()

    for p in targets:
        # 2. Clear any errored/retained print jobs so queue isn't jammed
        if p.job_count > 0 or "error" in p.status.lower():
            jobs = list_print_jobs(p.name)
            cleared_cnt = 0
            for j in jobs:
                if any(tok in j.job_status.lower() for tok in ("error", "retained", "blocked", "offline")):
                    c_ok, _ = cancel_print_job(p.name, j.job_id)
                    if c_ok:
                        cleared_cnt += 1
            if cleared_cnt > 0:
                steps.append(FixStep(f"Clear Errored Jobs ({p.name})", True, f"Cancelled {cleared_cnt} stuck/error print job(s)."))

        # 3. Clear Offline & Paused flags
        if p.work_offline or p.status.lower() in ("offline", "paused", "error"):
            ok, msg = clear_printer_offline_and_pause(p.name)
            steps.append(FixStep(f"Clear Offline / Pause ({p.name})", ok, msg))
        else:
            steps.append(FixStep(f"Online Check ({p.name})", True, f"'{p.name}' is Online ({p.status})."))

        # 3. Handle by port type
        if p.port_type == "TCP/IP (LAN)":
            target_ip = ip_override or p.port_host_address
            if ip_override and ip_override != p.port_host_address:
                ok, msg = bind_printer_to_lan_ip(p.name, ip_override, port_number=9100, disable_snmp=True)
                steps.append(FixStep(f"Update LAN IP ({p.name})", ok, msg))
            elif p.snmp_enabled is True:
                ok, msg = disable_snmp_on_port(p.port_name)
                steps.append(FixStep(f"Disable False-Offline SNMP ({p.port_name})", ok, msg))

            if target_ip:
                ping_ok, rtt = ping_host(target_ip)
                p9100 = check_tcp_port(target_ip, 9100, timeout=0.7)
                p631 = check_tcp_port(target_ip, 631, timeout=0.7)
                reachable = p9100 is not None or p631 is not None or ping_ok
                steps.append(
                    FixStep(
                        f"LAN Connectivity ({target_ip})",
                        reachable,
                        f"Ping={'OK (' + str(rtt) + 'ms)' if ping_ok else 'No reply'}, "
                        f"Port 9100={'Open' if p9100 is not None else 'Closed'}, "
                        f"Port 631={'Open' if p631 is not None else 'Closed'}",
                    )
                )

        elif p.port_type == "WSD (Network)":
            if ip_override:
                ok, msg = bind_printer_to_lan_ip(p.name, ip_override, port_number=9100, disable_snmp=True)
                steps.append(FixStep(f"Migrate WSD -> TCP/IP ({p.name})", ok, msg))
            else:
                steps.append(
                    FixStep(
                        f"WSD Port Warning ({p.name})",
                        True,
                        "Printer uses a WSD port which can drop offline. Scan LAN & bind to Standard TCP/IP for maximum stability.",
                    )
                )

        elif p.port_type == "USB":
            if ip_override:
                ok, msg = bind_printer_to_lan_ip(p.name, ip_override, port_number=9100, disable_snmp=True)
                steps.append(FixStep(f"Switch USB -> LAN IP ({p.name})", ok, msg))
            else:
                ok_pnp, msg_pnp = scan_usb_plug_and_play()
                steps.append(FixStep(f"USB PnP Refresh ({p.name})", ok_pnp, msg_pnp))
                matched_usb = next(
                    (
                        u
                        for u in usb_devices
                        if p.name.lower() in u.friendly_name.lower() or u.friendly_name.lower() in p.name.lower()
                    ),
                    None,
                )
                port_connected = _is_usb_port_connected(p.port_name, usb_devices)
                if not port_connected:
                    steps.append(
                        FixStep(
                            f"USB Cable Check ({p.name})",
                            False,
                            f"'{p.name}' is on {p.port_name} (USB), which is NOT currently plugged in! "
                            "Plug its USB cable in OR switch/auto-install it as a LAN printer.",
                        )
                    )
                elif matched_usb and matched_usb.needs_driver and run_driver_check:
                    enable_usb_printer_device(matched_usb.instance_id)
                    d_ok, d_msg, _ = auto_download_and_install_driver(
                        matched_usb.friendly_name, matched_usb.hardware_ids
                    )
                    steps.append(FixStep(f"Auto Driver Check ({matched_usb.friendly_name})", d_ok, d_msg))

    # 4. Network profile & firewall if running as Admin and dealing with LAN
    if is_admin() and (ip_override or any(p.port_type in ("TCP/IP (LAN)", "WSD (Network)") for p in targets)):
        for prof in get_network_profiles():
            if prof.network_category.lower() == "public" and "wi-fi" not in prof.interface_alias.lower():
                ok, msg = set_profile_private(prof.interface_alias)
                steps.append(FixStep(f"Set LAN Private ({prof.interface_alias})", ok, msg))
        fw_ok, fw_msg = enable_printer_firewall_rules()
        steps.append(FixStep("Verify Printer Firewall Ports", fw_ok, fw_msg))

    overall_ok = all(s.ok for s in steps) if steps else False
    passed = sum(1 for s in steps if s.ok)
    return {
        "ok": overall_ok,
        "printer": printer_name or "All Printers",
        "steps": [{"title": s.title, "ok": s.ok, "message": s.message} for s in steps],
        "summary": f"Completed {passed}/{len(steps)} repair step(s).",
    }


def validate_printer_for_print(printer_name: str) -> tuple[bool, str, str]:
    """Verify a Windows printer has an active physical path before spooling a job.

    Returns (ok, reason_code, message).
    """
    printers = list_printers()
    p = next((x for x in printers if x.name == printer_name), None)
    if p is None:
        return False, "not_found", f"Printer '{printer_name}' not found in Windows."

    # Clear any previously failed/retained jobs so they don't block the queue
    if p.job_count > 0 or "error" in p.status.lower():
        for j in list_print_jobs(p.name):
            if any(tok in j.job_status.lower() for tok in ("error", "retained", "blocked")):
                cancel_print_job(p.name, j.job_id)

    if p.port_type == "USB":
        usb_devices = list_usb_printer_devices()
        if not _is_usb_port_connected(p.port_name, usb_devices):
            connected_hints = [
                f"{u.friendly_name} ({extract_usb_port_from_instance_id(u.instance_id) or 'USB'})"
                for u in usb_devices
                if not u.needs_driver
            ]
            hint_txt = f" Plugged USB printer detected: {', '.join(connected_hints)}." if connected_hints else ""
            return (
                False,
                "usb_unplugged",
                f"'{p.name}' haal {p.port_name} (USB) port par set chhe ane aa port par cable connect nathi!{hint_txt}",
            )

    if p.port_type == "TCP/IP (LAN)" and p.port_host_address:
        ip = p.port_host_address
        p9100 = check_tcp_port(ip, 9100, timeout=0.9)
        p631 = check_tcp_port(ip, 631, timeout=0.9)
        p515 = check_tcp_port(ip, 515, timeout=0.9)
        if p9100 is None and p631 is None and p515 is None:
            ping_ok, _ = ping_host(ip)
            if not ping_ok:
                return (
                    False,
                    "lan_unreachable",
                    f"LAN Printer '{p.name}' ({ip}) unreachable chhe. LAN cable ane printer power check karo.",
                )

    return True, "ok", "Printer is ready."


@dataclass
class WatchdogEvent:
    timestamp: str
    kind: str
    title: str
    message: str


class AutoWatchdog:
    """Background monitor that detects USB & LAN printers and auto-heals stuck spooler/offline states."""

    def __init__(self) -> None:
        self.enabled: bool = True
        self.auto_heal_enabled: bool = True
        self.events: list[WatchdogEvent] = []
        self.discovered_lan_printers: list[dict] = []
        self._known_usb_ids: set[str] = set()
        self._known_lan_ips: set[str] = set()
        self._last_lan_scan_ts: float = 0.0
        self._initialized: bool = False
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _add_event(self, kind: str, title: str, message: str) -> None:
        ev = WatchdogEvent(
            timestamp=datetime.now().strftime("%H:%M:%S"),
            kind=kind,
            title=title,
            message=message,
        )
        with self._lock:
            self.events.insert(0, ev)
            del self.events[40:]

    def get_state(self) -> dict:
        with self._lock:
            return {
                "enabled": self.enabled,
                "auto_heal_enabled": self.auto_heal_enabled,
                "known_usb_count": len(self._known_usb_ids),
                "discovered_lan_printers": list(self.discovered_lan_printers),
                "events": [e.__dict__ for e in self.events[:15]],
            }

    def set_config(self, enabled: bool | None = None, auto_heal_enabled: bool | None = None) -> dict:
        with self._lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if auto_heal_enabled is not None:
                self.auto_heal_enabled = bool(auto_heal_enabled)
        return self.get_state()

    def refresh_lan_discovery_now(self, include_subnet_scan: bool = True) -> list[dict]:
        """Run immediate zero-config LAN discovery and update cached printers."""
        devices = quick_auto_discover_printers(include_subnet_scan=include_subnet_scan)
        installed = list_printers()
        installed_ips = {p.port_host_address for p in installed if p.port_host_address}

        rows: list[dict] = []
        for d in devices:
            rows.append(
                {
                    "ip": d.ip,
                    "display_name": d.display_name,
                    "brand_hint": d.brand_hint,
                    "open_ports": d.open_ports,
                    "ports_summary": d.ports_summary,
                    "latency_ms": d.latency_ms,
                    "already_installed": d.ip in installed_ips,
                }
            )
        with self._lock:
            self.discovered_lan_printers = rows
            self._last_lan_scan_ts = time.monotonic()
            new_ips = {r["ip"] for r in rows} - self._known_lan_ips
            self._known_lan_ips = {r["ip"] for r in rows}
        for r in rows:
            if r["ip"] in new_ips:
                self._add_event(
                    "lan_detected",
                    f"LAN Printer Detected: {r['display_name']}",
                    f"Found at {r['ip']} ({r['ports_summary']}) — Ready to Auto-Install or Switch!",
                )
        return rows

    def _loop(self) -> None:
        # Wait briefly so fast test lifespans exit cleanly without spawning heavy scans
        if self._stop_event.wait(0.8):
            return
        # Fast initial multicast + ARP pass (~1.8s) so plugged LAN printers appear immediately
        try:
            if self.enabled:
                self.refresh_lan_discovery_now(include_subnet_scan=False)
        except Exception:
            pass
        while not self._stop_event.is_set():
            try:
                if self.enabled:
                    self._poll_once()
                    if time.monotonic() - self._last_lan_scan_ts >= 30.0:
                        self.refresh_lan_discovery_now(include_subnet_scan=True)
            except Exception:
                pass
            self._stop_event.wait(5.0)

    def _poll_once(self) -> None:
        usb_list: list[UsbPrinterDevice] = list_usb_printer_devices()
        current_ids = {u.instance_id for u in usb_list if u.instance_id}

        if not self._initialized:
            self._known_usb_ids = current_ids
            self._initialized = True
            return

        new_ids = current_ids - self._known_usb_ids
        removed_ids = self._known_usb_ids - current_ids
        self._known_usb_ids = current_ids

        for uid in new_ids:
            dev = next((u for u in usb_list if u.instance_id == uid), None)
            if dev is None:
                continue
            self._add_event(
                "usb_connected",
                f"USB Printer Detected: {dev.friendly_name}",
                f"Plugged in ({dev.instance_id}). Status: {dev.status}, Driver OK: {not dev.needs_driver}",
            )
            if self.auto_heal_enabled:
                scan_usb_plug_and_play()
                if dev.needs_driver:
                    ok, msg, _ = auto_download_and_install_driver(dev.friendly_name, dev.hardware_ids)
                    self._add_event("auto_driver", f"Auto-Driver: {dev.friendly_name}", msg if ok else f"Note: {msg}")

        for uid in removed_ids:
            self._add_event("usb_removed", "USB Printer Disconnected", f"Device removed: {uid}")

        if self.auto_heal_enabled:
            health = get_spooler_health()
            if health.service_status.lower() != "running":
                ok, msg = restart_spooler()
                self._add_event("auto_heal", "Auto-Healed Stopped Spooler", msg if ok else f"Needs Admin: {msg}")
