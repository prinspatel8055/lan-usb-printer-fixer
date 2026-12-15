"""Entry point for Smart Printer Studio (LAN, USB Auto-Driver, Auto-Fix & Direct Print)."""

from __future__ import annotations

import argparse
import json
import sys

from lan_printer_fixer.admin import is_admin
from lan_printer_fixer.firewall_net import get_network_profiles, get_printer_firewall_status
from lan_printer_fixer.network_scanner import get_local_interfaces
from lan_printer_fixer.printer_manager import get_spooler_health, list_print_jobs, list_printers
from lan_printer_fixer.usb_driver_manager import list_usb_printer_devices


def run_cli_diagnostics() -> int:
    """Print read-only system and printer diagnostics as JSON."""
    payload = {
        "is_admin": is_admin(),
        "spooler": get_spooler_health().__dict__,
        "interfaces": [i.__dict__ for i in get_local_interfaces()],
        "printers": [p.__dict__ for p in list_printers()],
        "usb_devices": [u.__dict__ for u in list_usb_printer_devices()],
        "jobs": [j.__dict__ for j in list_print_jobs()],
        "network_profiles": [n.__dict__ for n in get_network_profiles()],
        "firewall": get_printer_firewall_status().__dict__,
    }
    print(json.dumps(payload, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smart Printer Studio")
    parser.add_argument("--diagnose", action="store_true", help="Print read-only JSON diagnostics and exit")
    parser.add_argument("--tkinter", action="store_true", help="Launch classic Tkinter desktop UI instead of Web UI")
    parser.add_argument("--port", type=int, default=8765, help="Web UI server port (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Start Web UI server without opening window")
    parser.add_argument("--lang", choices=["gu", "en"], default="gu", help="Default language for Tkinter fallback")
    args = parser.parse_args(argv)

    if args.diagnose:
        return run_cli_diagnostics()

    if args.tkinter:
        from lan_printer_fixer.gui import launch_gui

        launch_gui(default_lang=args.lang)
        return 0

    from lan_printer_fixer.web_server import launch_web_app

    launch_web_app(port=args.port, open_window=not args.no_browser)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
