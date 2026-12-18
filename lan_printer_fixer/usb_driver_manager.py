"""USB Printer PnP detection, driver status inspection, and automatic driver download/install."""

from __future__ import annotations

import os
import re
import urllib.parse
from dataclasses import dataclass

from .admin import is_admin, run_cmd, run_powershell, run_powershell_json


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


VENDOR_SUPPORT_URLS: dict[str, str] = {
    "epson": "https://epson.com/Support/sl/s?q={query}",
    "hp": "https://support.hp.com/us-en/drivers/printers?q={query}",
    "canon": "https://www.usa.canon.com/support/p/{query}",
    "brother": "https://support.brother.com/g/b/productsearch.aspx?c=us&lang=en&content=dl&q={query}",
    "ricoh": "https://support.ricoh.com/bb/html/dr_ut_e/rc3/model/{query}/{query}.htm",
    "kyocera": "https://www.kyoceradocumentsolutions.us/en/support/downloads.html?search={query}",
    "pantum": "https://global.pantum.com/support/download/",
    "zebra": "https://www.zebra.com/us/en/support-downloads/printers.html",
}


@dataclass
class UsbPrinterDevice:
    """Represents a USB-connected printer or print-class PnP device."""

    friendly_name: str
    instance_id: str
    pnp_class: str
    status: str
    manufacturer: str
    hardware_ids: list[str]
    error_code: int
    driver_installed: bool
    service: str

    @property
    def needs_driver(self) -> bool:
        return self.error_code in (1, 18, 28, 31) or not self.driver_installed or self.status.lower() in ("error", "degraded")

    @property
    def support_url(self) -> str:
        combo = f"{self.manufacturer} {self.friendly_name}".lower()
        q = urllib.parse.quote_plus(self.friendly_name or self.manufacturer or "printer driver")
        for brand, tpl in VENDOR_SUPPORT_URLS.items():
            if brand in combo:
                return tpl.format(query=q)
        return f"https://www.google.com/search?q={q}+windows+driver+download"


def parse_page_or_vid_pid(instance_id: str) -> tuple[str, str]:
    """Extract USB VID and PID if present in a PnP InstanceId."""
    m = re.search(r"VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})", instance_id)
    if m:
        return m.group(1).upper(), m.group(2).upper()
    return "", ""


def extract_usb_port_from_instance_id(instance_id: str) -> str:
    """Extract Windows USB printer port like 'USB006' from a USBPRINT InstanceId if present."""
    m = re.search(r"(USB\d{3,})", instance_id or "", flags=re.IGNORECASE)
    return m.group(1).upper() if m else ""


def _humanize_usbprint_model(instance_id: str) -> str:
    """Convert 'USBPRINT\\EPSONL6170_SERIES\\...' into 'EPSON L6170 SERIES'."""
    parts = (instance_id or "").split("\\")
    if len(parts) >= 2 and parts[0].upper() == "USBPRINT":
        raw = parts[1].replace("_", " ").strip()
        raw = re.sub(r"^(EPSON|CANON|BROTHER|RICOH|HP|KYOCERA|XEROX|PANTUM)(?=[A-Z0-9])", r"\1 ", raw, flags=re.IGNORECASE)
        return raw.title() if raw.isupper() else raw
    return ""


def list_usb_printer_devices() -> list[UsbPrinterDevice]:
    """Enumerate USB-connected printers and USBPRINT/problem devices from Windows PnP."""
    ps = r"""
    $entities = Get-CimInstance -ClassName Win32_PnPEntity -ErrorAction SilentlyContinue | Where-Object {
        $_.PNPClass -eq 'Printer' -or
        $_.PNPClass -eq 'USBPrint' -or
        $_.Service -eq 'usbprint' -or
        $_.DeviceID -like 'USBPRINT\*' -or
        ($_.ConfigManagerErrorCode -eq 28 -and ($_.Name -match 'Print|EPSON|HP|Canon|Brother|Ricoh|Kyocera|LaserJet|DeskJet|Pantum|Zebra'))
    }
    $out = foreach ($e in $entities) {
        $hw = @()
        if ($e.HardwareID) { $hw = @($e.HardwareID | ForEach-Object { [string]$_ }) }
        [PSCustomObject]@{
            Name = if ($e.Name) { [string]$e.Name } elseif ($e.Caption) { [string]$e.Caption } else { 'USB Printer' }
            DeviceID = [string]$e.DeviceID
            PNPClass = if ($e.PNPClass) { [string]$e.PNPClass } else { 'Unknown' }
            Status = if ($e.Status) { [string]$e.Status } else { 'Unknown' }
            Manufacturer = if ($e.Manufacturer) { [string]$e.Manufacturer } else { '' }
            HardwareIDs = $hw
            ErrorCode = [int]($e.ConfigManagerErrorCode)
            Service = if ($e.Service) { [string]$e.Service } else { '' }
        }
    }
    $out | ConvertTo-Json -Depth 3
    """
    data, err = run_powershell_json(ps, timeout=15)
    if err or not data:
        return []
    if isinstance(data, dict):
        data = [data]

    # Map USB VID:PID to real model name from usbprint interface (e.g. 04B8:1130 -> EPSON L6170 Series)
    vidpid_models: dict[tuple[str, str], str] = {}
    for r in data:
        dev_id = str(r.get("DeviceID") or "")
        svc = str(r.get("Service") or "")
        name = str(r.get("Name") or "")
        vp = parse_page_or_vid_pid(dev_id)
        if vp != ("", "") and svc.lower() == "usbprint" and name:
            vidpid_models[vp] = name

    devices: list[UsbPrinterDevice] = []
    for r in data:
        dev_id = str(r.get("DeviceID") or "")
        err_code = int(r.get("ErrorCode") or 0)
        svc = str(r.get("Service") or "")
        pnp_cls = str(r.get("PNPClass") or "")
        name = str(r.get("Name") or "USB Printer")

        # Skip intermediate usbprint wrapper if a Printer-class USBPRINT child exists (avoid duplicate rows)
        if svc.lower() == "usbprint" and not dev_id.upper().startswith("USBPRINT\\"):
            continue

        vp = parse_page_or_vid_pid(dev_id)
        sibling_model = vidpid_models.get(vp, "")
        if "class driver" in name.lower():
            inferred = _humanize_usbprint_model(dev_id)
            port_tag = extract_usb_port_from_instance_id(dev_id)
            if inferred:
                name = f"{inferred} ({port_tag})" if port_tag else inferred
            svc = svc or "IPP Class Driver"
        elif err_code == 28 and sibling_model and sibling_model.lower() not in name.lower():
            name = f"{sibling_model} — {name}"

        driver_ok = err_code == 0 and (pnp_cls.lower() in ("printer", "usbprint") or bool(svc))
        devices.append(
            UsbPrinterDevice(
                friendly_name=name,
                instance_id=dev_id,
                pnp_class=pnp_cls,
                status=str(r.get("Status") or "Unknown"),
                manufacturer=str(r.get("Manufacturer") or ""),
                hardware_ids=[str(x) for x in (r.get("HardwareIDs") or [])],
                error_code=err_code,
                driver_installed=driver_ok,
                service=svc,
            )
        )
    # Put Printer-class devices first, then problem/scanner interfaces
    devices.sort(key=lambda d: (0 if d.pnp_class.lower() == "printer" else 1, d.friendly_name))
    return devices


def scan_usb_plug_and_play() -> tuple[bool, str]:
    """Trigger Windows PnP hardware scan so newly plugged USB printers register immediately."""
    res = run_cmd(["pnputil.exe", "/scan-devices"], timeout=20)
    if res.ok:
        return True, res.stdout or "Windows Plug-and-Play scan completed."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"PnP device scan failed{hint}: {res.stderr or res.stdout}"


def enable_usb_printer_device(instance_id: str) -> tuple[bool, str]:
    """Enable/restart a disabled or stuck USB PnP printer device."""
    q_id = _ps_quote(instance_id)
    ps = rf"""
    $dev = Get-PnpDevice -InstanceId {q_id} -ErrorAction Stop
    Enable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false -ErrorAction SilentlyContinue
    "Device '$($dev.FriendlyName)' enabled."
    """
    res = run_powershell(ps, timeout=20)
    if res.ok:
        return True, res.stdout or "USB device enabled."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Could not enable device{hint}: {res.stderr or res.stdout}"


def auto_download_and_install_driver(model_hint: str = "", hardware_ids: list[str] | None = None) -> tuple[bool, str, dict]:
    """Attempt automatic driver installation via PnP scan, local DriverStore, and Windows Update.

    Returns (ok, message, details_dict).
    """
    details: dict = {
        "pnp_scan": False,
        "windows_update_matches": [],
        "installed_from_wu": [],
        "local_driver_matched": "",
        "fallback_url": "",
    }

    # 1. Trigger PnP scan first
    pnp_ok, pnp_msg = scan_usb_plug_and_play()
    details["pnp_scan"] = pnp_ok

    # 2. Check Windows DriverStore / Print Drivers for matching model
    hint_clean = re.sub(r"[^A-Za-z0-9 ]+", " ", model_hint).strip()
    tokens = [t for t in hint_clean.split() if len(t) >= 3][:3]
    if tokens:
        pattern = ".*".join(re.escape(t) for t in tokens)
        ps_local = rf"""
        $drivers = Get-PrinterDriver -ErrorAction SilentlyContinue | Where-Object {{ $_.Name -match {_ps_quote(pattern)} }}
        if ($drivers) {{ ($drivers | Select-Object -First 1).Name }}
        """
        loc_res = run_powershell(ps_local, timeout=12)
        if loc_res.ok and loc_res.stdout:
            details["local_driver_matched"] = loc_res.stdout.strip()

    # 3. Search Windows Update Driver catalog using Microsoft.Update.Session COM API
    hw_filter_terms = [x for x in (hardware_ids or []) if x] + ([hint_clean] if hint_clean else [])
    q_terms = _ps_quote("|".join(hw_filter_terms[:6]))
    ps_wu = rf"""
    $termsRaw = {q_terms}
    $terms = @($termsRaw -split '\|' | Where-Object {{ $_.Trim().Length -gt 0 }})
    $session = New-Object -ComObject Microsoft.Update.Session
    $searcher = $session.CreateUpdateSearcher()
    $searcher.Online = $true
    $result = $searcher.Search("IsInstalled=0 and Type='Driver'")
    $matched = New-Object System.Collections.ArrayList
    foreach ($u in $result.Updates) {{
        $text = ($u.Title + ' ' + ($u.DriverModel -join ' ') + ' ' + ($u.DriverManufacturer -join ' ') + ' ' + ($u.DriverHardwareID -join ' '))
        $isMatch = $false
        if ($terms.Count -eq 0) {{
            if ($text -match 'Print|EPSON|HP|Canon|Brother|Ricoh|Kyocera') {{ $isMatch = $true }}
        }} else {{
            foreach ($t in $terms) {{
                if ($text -like "*$t*" -or ($u.DriverHardwareID -contains $t)) {{ $isMatch = $true; break }}
            }}
        }}
        if ($isMatch) {{ [void]$matched.Add($u) }}
    }}
    if ($matched.Count -eq 0) {{
        [PSCustomObject]@{{ Found = 0; Installed = @(); Titles = @() }} | ConvertTo-Json -Depth 3
        exit 0
    }}
    $titles = @($matched | ForEach-Object {{ $_.Title }})
    $toInstall = New-Object -ComObject Microsoft.Update.UpdateColl
    foreach ($m in $matched) {{
        if (-not $m.EulaAccepted) {{ $m.AcceptEula() }}
        [void]$toInstall.Add($m)
    }}
    $downloader = $session.CreateUpdateDownloader()
    $downloader.Updates = $toInstall
    $dlRes = $downloader.Download()
    $installer = $session.CreateUpdateInstaller()
    $installer.Updates = $toInstall
    $instRes = $installer.Install()
    $installedTitles = @()
    for ($i = 0; $i -lt $toInstall.Count; $i++) {{
        if ($instRes.GetUpdateResult($i).ResultCode -eq 2) {{
            $installedTitles += $toInstall.Item($i).Title
        }}
    }}
    [PSCustomObject]@{{
        Found = $matched.Count
        Titles = $titles
        Installed = $installedTitles
        ResultCode = [int]$instRes.ResultCode
    }} | ConvertTo-Json -Depth 3
    """
    wu_data, wu_err = run_powershell_json(ps_wu, timeout=90)

    q_url = urllib.parse.quote_plus(model_hint or "printer driver")
    fallback_url = f"https://www.google.com/search?q={q_url}+windows+driver+download"
    for brand, tpl in VENDOR_SUPPORT_URLS.items():
        if brand in model_hint.lower():
            fallback_url = tpl.format(query=q_url)
            break
    details["fallback_url"] = fallback_url

    if isinstance(wu_data, dict):
        found = int(wu_data.get("Found") or 0)
        titles = [str(x) for x in (wu_data.get("Titles") or [])]
        installed = [str(x) for x in (wu_data.get("Installed") or [])]
        details["windows_update_matches"] = titles
        details["installed_from_wu"] = installed

        if installed:
            scan_usb_plug_and_play()
            return (
                True,
                f"Downloaded & installed {len(installed)} official driver(s) from Windows Update: {', '.join(installed)}",
                details,
            )
        if found > 0:
            return (
                False,
                f"Found {found} driver update(s) ({', '.join(titles)}) in Windows Update, but installation returned an error (Administrator rights may be required).",
                details,
            )

    if details["local_driver_matched"]:
        return (
            True,
            f"PnP scan completed and matching local Windows driver '{details['local_driver_matched']}' is already installed.",
            details,
        )

    if wu_err:
        return (
            False,
            f"PnP scan ran ({pnp_msg}). Windows Update driver query note: {wu_err}. You can download the official vendor driver directly from the provided support link or install an .INF file.",
            details,
        )

    return (
        True if pnp_ok else False,
        "Windows Plug-and-Play scan completed. No pending Windows Update printer driver was required; if your printer still shows a missing driver, use the official vendor download link or select an .INF driver file.",
        details,
    )


def install_inf_driver(inf_path: str) -> tuple[bool, str]:
    """Install a downloaded Windows .inf printer driver package via pnputil."""
    if not os.path.isfile(inf_path) or not inf_path.lower().endswith(".inf"):
        return False, "Please provide a valid .inf driver file path."
    res = run_cmd(["pnputil.exe", "/add-driver", inf_path, "/install"], timeout=45)
    if res.ok:
        scan_usb_plug_and_play()
        return True, res.stdout or f"Installed driver from {os.path.basename(inf_path)}."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Failed to install INF driver{hint}: {res.stderr or res.stdout}"
