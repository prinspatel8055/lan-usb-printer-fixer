"""Windows Print Spooler, Printer Queue, WSD/USB->TCP/IP Port, and Offline/Pause repair tools."""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from typing import Any

from .admin import is_admin, run_cmd, run_powershell, run_powershell_json


def _ps_quote(value: str) -> str:
    """Safely single-quote a string for PowerShell."""
    return "'" + value.replace("'", "''") + "'"


@dataclass
class PrinterInfo:
    """Represents a Windows printer and its port/status metadata."""

    name: str
    driver_name: str
    port_name: str
    port_host_address: str
    port_monitor: str
    status: str
    work_offline: bool
    is_default: bool
    shared: bool
    job_count: int
    snmp_enabled: bool | None = None

    @property
    def port_type(self) -> str:
        p = self.port_name.upper()
        mon = self.port_monitor.upper()
        if self.port_host_address or "TCP" in mon or p.startswith("IP_"):
            return "TCP/IP (LAN)"
        if "WSD" in p or "WSD" in mon:
            return "WSD (Network)"
        if p.startswith("USB"):
            return "USB"
        if p in ("PORTPROMPT:", "NUL:", "FILE:") or p.startswith("SHRFAX"):
            return "Virtual"
        return "Local/Other"

    @property
    def is_virtual(self) -> bool:
        return self.port_type == "Virtual" or self.name in (
            "Microsoft Print to PDF",
            "Microsoft XPS Document Writer",
            "Fax",
            "OneNote (Desktop)",
            "Send To OneNote 16",
        )


@dataclass
class PrintJobInfo:
    """Represents a single queued print job in Windows."""

    job_id: int
    printer_name: str
    document_name: str
    user_name: str
    job_status: str
    size_bytes: int
    submitted_time: str


@dataclass
class SpoolerHealth:
    """Status of the Windows Print Spooler service and spool directory."""

    service_status: str
    start_type: str
    stuck_files_count: int
    spool_dir: str


def get_spooler_health() -> SpoolerHealth:
    """Return current Print Spooler service status and pending spool file count instantaneously."""
    spool_dir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "spool", "PRINTERS")
    stuck_cnt = 0
    try:
        if os.path.isdir(spool_dir):
            with os.scandir(spool_dir) as it:
                stuck_cnt = sum(1 for entry in it if entry.is_file())
    except Exception:
        stuck_cnt = 0

    try:
        import win32service
        import win32serviceutil

        state_code = win32serviceutil.QueryServiceStatus("Spooler")[1]
        state_map = {
            win32service.SERVICE_STOPPED: "Stopped",
            win32service.SERVICE_START_PENDING: "Starting",
            win32service.SERVICE_STOP_PENDING: "Stopping",
            win32service.SERVICE_RUNNING: "Running",
            win32service.SERVICE_PAUSED: "Paused",
        }
        status_str = state_map.get(state_code, "Unknown")
        start_type = "Automatic"
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\Spooler") as k:
                start_val, _ = winreg.QueryValueEx(k, "Start")
                start_type = {2: "Automatic", 3: "Manual", 4: "Disabled"}.get(int(start_val), "Unknown")
        except Exception:
            pass
        return SpoolerHealth(status_str, start_type, stuck_cnt, spool_dir)
    except Exception:
        pass

    ps = r"""
    $svc = Get-Service -Name Spooler -ErrorAction SilentlyContinue
    $spoolDir = Join-Path $env:SystemRoot 'System32\spool\PRINTERS'
    $count = 0
    if (Test-Path $spoolDir) {
        $count = @(Get-ChildItem -Path $spoolDir -File -ErrorAction SilentlyContinue).Count
    }
    [PSCustomObject]@{
        Status = if ($svc) { [string]$svc.Status } else { 'Missing' }
        StartType = if ($svc) { [string]$svc.StartType } else { 'Unknown' }
        StuckFiles = [int]$count
        SpoolDir = $spoolDir
    } | ConvertTo-Json
    """
    data, err = run_powershell_json(ps, timeout=12)
    if err or not isinstance(data, dict):
        return SpoolerHealth("Unknown", "Unknown", stuck_cnt, spool_dir)
    return SpoolerHealth(
        service_status=str(data.get("Status", "Unknown")),
        start_type=str(data.get("StartType", "Unknown")),
        stuck_files_count=int(data.get("StuckFiles") or stuck_cnt),
        spool_dir=str(data.get("SpoolDir") or spool_dir),
    )


def _read_tcpip_port_registry() -> dict[str, tuple[str, bool | None]]:
    """Read Standard TCP/IP port HostAddress & SNMP Enabled flag directly from Windows Registry."""
    info: dict[str, tuple[str, bool | None]] = {}
    try:
        import winreg

        base = r"SYSTEM\CurrentControlSet\Control\Print\Monitors\Standard TCP/IP Port\Ports"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root_key:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root_key, idx)
                    idx += 1
                except OSError:
                    break
                try:
                    with winreg.OpenKey(root_key, sub_name) as pk:
                        host = ""
                        for field_name in ("HostName", "IPAddress"):
                            try:
                                val, _ = winreg.QueryValueEx(pk, field_name)
                                if val:
                                    host = str(val).strip()
                                    break
                            except OSError:
                                pass
                        snmp_val: bool | None = None
                        try:
                            s, _ = winreg.QueryValueEx(pk, "SNMP Enabled")
                            snmp_val = bool(int(s))
                        except OSError:
                            pass
                        info[sub_name] = (host, snmp_val)
                except OSError:
                    continue
    except Exception:
        pass
    return info


def _decode_win32_printer_status(status_code: int, work_offline: bool) -> str:
    if status_code & 0x0002:
        return "Error"
    if status_code & 0x0001:
        return "Paused"
    if (status_code & 0x0080) or work_offline:
        return "Offline"
    if status_code & 0x0400:
        return "Printing"
    if status_code & 0x1000:
        return "PaperOut"
    return "Normal"


def list_printers() -> list[PrinterInfo]:
    """List installed Windows printers instantaneously via win32print + registry (with PowerShell fallback)."""
    try:
        import win32print

        raw_printers = win32print.EnumPrinters(
            win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS, None, 2
        )
        try:
            default_name = win32print.GetDefaultPrinter()
        except Exception:
            default_name = ""

        port_monitors: dict[str, str] = {}
        try:
            for pt in win32print.EnumPorts(None, 2):
                port_monitors[str(pt.get("pName", ""))] = str(pt.get("pMonitorName", ""))
        except Exception:
            pass

        tcp_reg = _read_tcpip_port_registry()

        printers: list[PrinterInfo] = []
        for rp in raw_printers:
            name = str(rp.get("pPrinterName", ""))
            port_name = str(rp.get("pPortName", ""))
            driver_name = str(rp.get("pDriverName", ""))
            attrs = int(rp.get("Attributes") or 0)
            status_code = int(rp.get("Status") or 0)
            work_offline = bool(attrs & 0x0400)  # PRINTER_ATTRIBUTE_WORK_OFFLINE
            shared = bool(attrs & 0x0008)        # PRINTER_ATTRIBUTE_SHARED

            host_addr, snmp_enabled = tcp_reg.get(port_name, ("", None))
            if not host_addr and port_name.lower().startswith("http"):
                m = re.search(r"://([^/:]+)", port_name)
                if m:
                    host_addr = m.group(1)

            printers.append(
                PrinterInfo(
                    name=name,
                    driver_name=driver_name,
                    port_name=port_name,
                    port_host_address=host_addr,
                    port_monitor=port_monitors.get(port_name, ""),
                    status=_decode_win32_printer_status(status_code, False),
                    work_offline=work_offline,
                    is_default=(name == default_name),
                    shared=shared,
                    job_count=int(rp.get("cJobs") or 0),
                    snmp_enabled=snmp_enabled,
                )
            )
        printers.sort(key=lambda p: (1 if p.is_virtual else 0, 0 if p.is_default else 1, p.name.lower()))
        return printers
    except Exception:
        pass

    ps = r"""
    $printers = Get-Printer -ErrorAction SilentlyContinue
    $ports = Get-PrinterPort -ErrorAction SilentlyContinue
    $portMap = @{}
    foreach ($pt in $ports) { $portMap[$pt.Name] = $pt }

    $wmiPrinters = Get-CimInstance -ClassName Win32_Printer -ErrorAction SilentlyContinue
    $wmiMap = @{}
    foreach ($wp in $wmiPrinters) { $wmiMap[$wp.Name] = $wp }

    $tcpPorts = Get-CimInstance -ClassName Win32_TCPIPPrinterPort -ErrorAction SilentlyContinue
    $tcpMap = @{}
    foreach ($tp in $tcpPorts) { $tcpMap[$tp.Name] = $tp }

    $out = foreach ($p in $printers) {
        $pt = $portMap[$p.PortName]
        $wp = $wmiMap[$p.Name]
        $tp = $tcpMap[$p.PortName]
        [PSCustomObject]@{
            Name = [string]$p.Name
            DriverName = [string]$p.DriverName
            PortName = [string]$p.PortName
            HostAddress = if ($pt -and $pt.PrinterHostAddress) { [string]$pt.PrinterHostAddress } elseif ($tp -and $tp.HostAddress) { [string]$tp.HostAddress } else { '' }
            PortMonitor = if ($pt) { [string]$pt.PortMonitor } else { '' }
            Status = [string]$p.PrinterStatus
            WorkOffline = if ($wp) { [bool]$wp.WorkOffline } else { $false }
            IsDefault = if ($wp) { [bool]$wp.Default } else { $false }
            Shared = [bool]$p.Shared
            JobCount = [int]$p.JobCount
            SNMPEnabled = if ($tp) { [bool]$tp.SNMPEnabled } else { $null }
        }
    }
    $out | ConvertTo-Json -Depth 3
    """
    data, err = run_powershell_json(ps, timeout=20)
    if err or not data:
        return []
    if isinstance(data, dict):
        data = [data]

    printers = []
    for row in data:
        printers.append(
            PrinterInfo(
                name=str(row.get("Name", "")),
                driver_name=str(row.get("DriverName", "")),
                port_name=str(row.get("PortName", "")),
                port_host_address=str(row.get("HostAddress", "") or ""),
                port_monitor=str(row.get("PortMonitor", "") or ""),
                status=str(row.get("Status", "Unknown")),
                work_offline=bool(row.get("WorkOffline", False)),
                is_default=bool(row.get("IsDefault", False)),
                shared=bool(row.get("Shared", False)),
                job_count=int(row.get("JobCount") or 0),
                snmp_enabled=row.get("SNMPEnabled"),
            )
        )
    printers.sort(key=lambda p: (1 if p.is_virtual else 0, 0 if p.is_default else 1, p.name.lower()))
    return printers


def list_print_jobs(printer_name: str | None = None) -> list[PrintJobInfo]:
    """List pending/errored print jobs instantaneously via win32print."""
    try:
        import win32print

        target_names = [printer_name] if printer_name else [p.name for p in list_printers()]
        jobs: list[PrintJobInfo] = []
        for pname in target_names:
            try:
                h = win32print.OpenPrinter(pname)
                try:
                    raw_jobs = win32print.EnumJobs(h, 0, 100, 1)
                    for rj in raw_jobs:
                        st_str = str(rj.get("pStatus") or "")
                        st_code = int(rj.get("Status") or 0)
                        if not st_str:
                            flags = []
                            if st_code & 0x0002:
                                flags.append("Error")
                            if st_code & 0x0010:
                                flags.append("Printing")
                            if st_code & 0x0001:
                                flags.append("Paused")
                            if st_code & 0x0020:
                                flags.append("Offline")
                            if st_code & 0x2000:
                                flags.append("Retained")
                            st_str = ", ".join(flags) or "Queued"
                        sub = rj.get("Submitted")
                        sub_str = sub.strftime("%Y-%m-%d %H:%M:%S") if hasattr(sub, "strftime") else str(sub or "")
                        jobs.append(
                            PrintJobInfo(
                                job_id=int(rj.get("JobId") or 0),
                                printer_name=pname,
                                document_name=str(rj.get("pDocument") or ""),
                                user_name=str(rj.get("pUserName") or ""),
                                job_status=st_str,
                                size_bytes=int(rj.get("Size") or 0),
                                submitted_time=sub_str,
                            )
                        )
                finally:
                    win32print.ClosePrinter(h)
            except Exception:
                continue
        return jobs
    except Exception:
        pass

    if printer_name:
        target = f"-PrinterName {_ps_quote(printer_name)}"
        ps = (
            f"$jobs = Get-PrintJob {target} -ErrorAction SilentlyContinue; "
        )
    else:
        ps = (
            "$jobs = Get-Printer -ErrorAction SilentlyContinue | "
            "ForEach-Object { Get-PrintJob -PrinterName $_.Name -ErrorAction SilentlyContinue }; "
        )
    ps += r"""
    $out = foreach ($j in $jobs) {
        [PSCustomObject]@{
            Id = [int]$j.Id
            PrinterName = [string]$j.PrinterName
            DocumentName = [string]$j.DocumentName
            UserName = [string]$j.UserName
            JobStatus = [string]$j.JobStatus
            Size = [int64]$j.Size
            SubmittedTime = if ($j.SubmittedTime) { $j.SubmittedTime.ToString('yyyy-MM-dd HH:mm:ss') } else { '' }
        }
    }
    $out | ConvertTo-Json -Depth 3
    """
    data, err = run_powershell_json(ps, timeout=15)
    if err or not data:
        return []
    if isinstance(data, dict):
        data = [data]

    return [
        PrintJobInfo(
            job_id=int(r.get("Id") or 0),
            printer_name=str(r.get("PrinterName", "")),
            document_name=str(r.get("DocumentName", "")),
            user_name=str(r.get("UserName", "")),
            job_status=str(r.get("JobStatus", "")),
            size_bytes=int(r.get("Size") or 0),
            submitted_time=str(r.get("SubmittedTime", "")),
        )
        for r in data
    ]


def restart_spooler() -> tuple[bool, str]:
    """Restart the Windows Print Spooler service (and set StartupType Automatic)."""
    ps = r"""
    Set-Service -Name Spooler -StartupType Automatic -ErrorAction SilentlyContinue
    Restart-Service -Name Spooler -Force
    $s = (Get-Service -Name Spooler).Status
    "Spooler status: $s"
    """
    res = run_powershell(ps, timeout=25)
    if res.ok:
        return True, res.stdout or "Print Spooler restarted successfully."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Failed to restart Print Spooler{hint}: {res.stderr or res.stdout}"


def clear_stuck_spooler_queue() -> tuple[bool, str]:
    """Stop Print Spooler, delete stuck spool files, and restart Spooler."""
    ps = r"""
    Stop-Service -Name Spooler -Force
    $spoolDir = Join-Path $env:SystemRoot 'System32\spool\PRINTERS'
    $removed = 0
    if (Test-Path $spoolDir) {
        $files = Get-ChildItem -Path $spoolDir -File -ErrorAction SilentlyContinue
        $removed = @($files).Count
        $files | Remove-Item -Force -ErrorAction SilentlyContinue
    }
    Set-Service -Name Spooler -StartupType Automatic -ErrorAction SilentlyContinue
    Start-Service -Name Spooler
    "Cleared $removed spool file(s) and restarted Print Spooler."
    """
    res = run_powershell(ps, timeout=30)
    if res.ok:
        return True, res.stdout or "Cleared stuck print queue and restarted Spooler."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Failed to clear spooler queue{hint}: {res.stderr or res.stdout}"


def clear_printer_offline_and_pause(printer_name: str) -> tuple[bool, str]:
    """Disable 'Use Printer Offline', resume paused printer, and resume paused jobs."""
    q_name = _ps_quote(printer_name)
    ps = rf"""
    $name = {q_name}
    $wp = Get-CimInstance -ClassName Win32_Printer | Where-Object {{ $_.Name -eq $name }}
    if (-not $wp) {{ throw "Printer not found: $name" }}
    if ($wp.WorkOffline) {{
        Set-CimInstance -InputObject $wp -Property @{{ WorkOffline = $false }}
    }}
    try {{
        Invoke-CimMethod -InputObject $wp -MethodName Resume | Out-Null
    }} catch {{}}
    $jobs = Get-PrintJob -PrinterName $name -ErrorAction SilentlyContinue
    foreach ($j in $jobs) {{
        try {{ Resume-PrintJob -PrinterName $name -ID $j.Id -ErrorAction SilentlyContinue }} catch {{}}
    }}
    $after = Get-Printer -Name $name
    "Printer '$name' status is now: $($after.PrinterStatus)"
    """
    res = run_powershell(ps, timeout=20)
    if res.ok:
        return True, res.stdout or f"Printer '{printer_name}' online/resumed."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Could not update '{printer_name}'{hint}: {res.stderr or res.stdout}"


def disable_snmp_on_port(port_name: str) -> tuple[bool, str]:
    """Disable SNMP status polling on a Standard TCP/IP port to fix false Offline status."""
    q_port = _ps_quote(port_name)
    ps = rf"""
    $portName = {q_port}
    $tp = Get-CimInstance -ClassName Win32_TCPIPPrinterPort | Where-Object {{ $_.Name -eq $portName }}
    if (-not $tp) {{ throw "TCP/IP port '$portName' not found." }}
    Set-CimInstance -InputObject $tp -Property @{{ SNMPEnabled = $false }}
    "Disabled SNMP Status check on port '$portName'."
    """
    res = run_powershell(ps, timeout=15)
    if res.ok:
        return True, res.stdout
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Failed to disable SNMP on '{port_name}'{hint}: {res.stderr or res.stdout}"


def create_tcpip_port(ip_address: str, port_number: int = 9100, disable_snmp: bool = True) -> tuple[bool, str, str]:
    """Create (or verify) a Windows Standard TCP/IP Printer Port for ip_address.

    Returns (ok, port_name, message).
    """
    try:
        ip_obj = ipaddress.IPv4Address(ip_address.strip())
    except ValueError:
        return False, "", f"Invalid IPv4 address: {ip_address}"

    ip_str = str(ip_obj)
    port_name = f"IP_{ip_str}" if port_number == 9100 else f"IP_{ip_str}_{port_number}"
    q_port = _ps_quote(port_name)
    q_ip = _ps_quote(ip_str)
    snmp_val = "$false" if disable_snmp else "$true"

    ps = rf"""
    $portName = {q_port}
    $ip = {q_ip}
    $existing = Get-PrinterPort -Name $portName -ErrorAction SilentlyContinue
    if (-not $existing) {{
        Add-PrinterPort -Name $portName -PrinterHostAddress $ip -PortNumber {int(port_number)}
    }}
    $tp = Get-CimInstance -ClassName Win32_TCPIPPrinterPort -ErrorAction SilentlyContinue | Where-Object {{ $_.Name -eq $portName }}
    if ($tp) {{
        Set-CimInstance -InputObject $tp -Property @{{ SNMPEnabled = {snmp_val} }} -ErrorAction SilentlyContinue
    }}
    "Ready TCP/IP port: $portName ($ip`:{int(port_number)})"
    """
    res = run_powershell(ps, timeout=20)
    if res.ok:
        return True, port_name, res.stdout or f"Created TCP/IP port {port_name}"
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, port_name, f"Failed to create TCP/IP port{hint}: {res.stderr or res.stdout}"


def bind_printer_to_lan_ip(
    printer_name: str,
    ip_address: str,
    port_number: int = 9100,
    disable_snmp: bool = True,
) -> tuple[bool, str]:
    """Create a Standard TCP/IP port for ip_address and switch printer_name to it."""
    ok, port_name, msg = create_tcpip_port(ip_address, port_number=port_number, disable_snmp=disable_snmp)
    if not ok:
        return False, msg

    q_printer = _ps_quote(printer_name)
    q_port = _ps_quote(port_name)
    ps = rf"""
    Set-Printer -Name {q_printer} -PortName {q_port}
    $wp = Get-CimInstance -ClassName Win32_Printer | Where-Object {{ $_.Name -eq {q_printer} }}
    if ($wp -and $wp.WorkOffline) {{
        Set-CimInstance -InputObject $wp -Property @{{ WorkOffline = $false }}
    }}
    "Switched '$({q_printer})' to LAN port '$({q_port})'."
    """
    res = run_powershell(ps, timeout=20)
    if res.ok:
        return True, f"Switched '{printer_name}' to LAN port '{port_name}' ({ip_address}:{port_number})."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Failed to switch port for '{printer_name}'{hint}: {res.stderr or res.stdout}"


def add_lan_printer_copy(
    source_printer_name: str,
    ip_address: str,
    new_printer_name: str | None = None,
    port_number: int = 9100,
    disable_snmp: bool = True,
) -> tuple[bool, str]:
    """Add a new LAN printer queue reusing an existing installed driver."""
    ok, port_name, msg = create_tcpip_port(ip_address, port_number=port_number, disable_snmp=disable_snmp)
    if not ok:
        return False, msg

    target_name = (new_printer_name or f"{source_printer_name} (LAN)").strip()
    # Keep printer name safe length
    target_name = re.sub(r'[\\/:*?"<>|]', "_", target_name)[:120]
    q_src = _ps_quote(source_printer_name)
    q_new = _ps_quote(target_name)
    q_port = _ps_quote(port_name)

    ps = rf"""
    $src = Get-Printer -Name {q_src} -ErrorAction Stop
    $exists = Get-Printer -Name {q_new} -ErrorAction SilentlyContinue
    if ($exists) {{
        Set-Printer -Name {q_new} -PortName {q_port}
        "Updated existing LAN printer '$({q_new})' to port '$({q_port})'."
    }} else {{
        Add-Printer -Name {q_new} -DriverName $src.DriverName -PortName {q_port}
        "Created new LAN printer '$({q_new})' using driver '$($src.DriverName)' on port '$({q_port})'."
    }}
    """
    res = run_powershell(ps, timeout=25)
    if res.ok:
        return True, f"LAN printer '{target_name}' is ready on {ip_address}:{port_number}."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Failed to add LAN printer '{target_name}'{hint}: {res.stderr or res.stdout}"


def list_installed_drivers() -> list[str]:
    """Return names of printer drivers currently registered in Windows."""
    ps = "Get-PrinterDriver -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name | ConvertTo-Json"
    data, err = run_powershell_json(ps, timeout=12)
    if err or not data:
        return []
    if isinstance(data, str):
        return [data]
    return [str(x) for x in data if x]


def install_discovered_lan_printer(
    ip_address: str,
    model_name: str = "",
    open_ports: list[int] | None = None,
    disable_snmp: bool = True,
) -> tuple[bool, str]:
    """Auto-install a newly discovered LAN printer in Windows using the best available driver or IPP."""
    try:
        ip_obj = ipaddress.IPv4Address(ip_address.strip())
    except ValueError:
        return False, f"Invalid IPv4 address: {ip_address}"

    ip_str = str(ip_obj)
    ports = open_ports or [9100, 631]
    clean_model = re.sub(r'[\\/:*?"<>|]', " ", model_name).strip()
    printer_name = (f"{clean_model} (LAN)" if clean_model else f"LAN Printer ({ip_str})")[:120]
    q_name = _ps_quote(printer_name)

    drivers = list_installed_drivers()
    lower_model = clean_model.lower()
    tokens = [t for t in re.split(r"[^a-z0-9]+", lower_model) if len(t) >= 3 and t not in ("series", "printer", "network")]

    chosen_driver = ""
    # 1. Exact/strong model match (e.g. L6170, M200)
    for drv in drivers:
        dl = drv.lower()
        if any(tok in dl for tok in tokens if any(ch.isdigit() for ch in tok)):
            chosen_driver = drv
            break

    # 2. Brand class driver match
    if not chosen_driver and "epson" in lower_model:
        for preferred in ("Epson ESC/P-R V4 Class Driver", "Epson ESC/P Standard 10 V4 Class Driver"):
            if preferred in drivers:
                chosen_driver = preferred
                break

    if not chosen_driver:
        for drv in drivers:
            dl = drv.lower()
            if any(tok in dl for tok in tokens) and "microsoft" not in dl:
                chosen_driver = drv
                break

    # 3. If a vendor/model TCP/IP driver was matched and 9100 is open, bind via Standard TCP/IP Port
    if chosen_driver and 9100 in ports:
        ok, port_name, msg = create_tcpip_port(ip_str, port_number=9100, disable_snmp=disable_snmp)
        if not ok:
            return False, msg
        q_drv = _ps_quote(chosen_driver)
        q_port = _ps_quote(port_name)
        ps = rf"""
        $exists = Get-Printer -Name {q_name} -ErrorAction SilentlyContinue
        if ($exists) {{
            Set-Printer -Name {q_name} -PortName {q_port}
        }} else {{
            Add-Printer -Name {q_name} -DriverName {q_drv} -PortName {q_port}
        }}
        "Installed '{printer_name}' on {port_name} using driver '{chosen_driver}'."
        """
        res = run_powershell(ps, timeout=25)
        if res.ok:
            return True, f"Installed '{printer_name}' ({ip_str}:9100) using driver '{chosen_driver}'."
        hint = " (Run as Administrator)" if not is_admin() else ""
        return False, f"Failed to install '{printer_name}'{hint}: {res.stderr or res.stdout}"

    # 4. Fallback: Windows driverless IPP (Port 631) using Microsoft IPP Class Driver
    if 631 in ports:
        ipp_url = f"http://{ip_str}:631/ipp/print"
        q_ipp = _ps_quote(ipp_url)
        ps_ipp = rf"""
        Add-PrinterDriver -Name 'Microsoft IPP Class Driver' -ErrorAction SilentlyContinue
        $exists = Get-Printer -IppURL {q_ipp} -ErrorAction SilentlyContinue
        if (-not $exists) {{
            Add-Printer -IppURL {q_ipp} -ErrorAction Stop
        }}
        "Installed IPP network printer via $({q_ipp})."
        """
        res = run_powershell(ps_ipp, timeout=30)
        if res.ok:
            return True, f"Installed '{clean_model or ip_str}' via Windows IPP ({ipp_url})."
        hint = " (Run as Administrator)" if not is_admin() else ""
        return False, f"IPP auto-install failed{hint}: {res.stderr or res.stdout}"

    return False, f"No matching driver found for '{clean_model or ip_str}' and port 631 (IPP) is closed. Install vendor driver or select an existing driver."


def set_default_printer(printer_name: str) -> tuple[bool, str]:
    """Set the specified printer as the Windows default printer."""
    q_name = _ps_quote(printer_name)
    ps = rf"""
    $wp = Get-CimInstance -ClassName Win32_Printer | Where-Object {{ $_.Name -eq {q_name} }}
    if (-not $wp) {{ throw "Printer not found" }}
    $r = Invoke-CimMethod -InputObject $wp -MethodName SetDefaultPrinter
    if ($r.ReturnValue -ne 0) {{ throw "ReturnValue=$($r.ReturnValue)" }}
    "Set default printer to {q_name}"
    """
    res = run_powershell(ps, timeout=15)
    if res.ok:
        return True, f"Default printer set to '{printer_name}'."
    return False, f"Could not set default printer: {res.stderr or res.stdout}"


def send_test_page(printer_name: str) -> tuple[bool, str]:
    """Trigger the official Windows Printer Test Page for printer_name."""
    res = run_cmd(["rundll32.exe", "printui.dll,PrintUIEntry", "/k", "/n", printer_name], timeout=15)
    if res.ok:
        return True, f"Windows Test Page sent to '{printer_name}'."
    # Fallback via WMI PrintTestPage
    q_name = _ps_quote(printer_name)
    ps = rf"""
    $wp = Get-CimInstance -ClassName Win32_Printer | Where-Object {{ $_.Name -eq {q_name} }}
    if (-not $wp) {{ throw "Printer not found" }}
    $r = Invoke-CimMethod -InputObject $wp -MethodName PrintTestPage
    "TestPage ReturnValue=$($r.ReturnValue)"
    """
    ps_res = run_powershell(ps, timeout=15)
    if ps_res.ok:
        return True, f"Test page requested for '{printer_name}'."
    return False, f"Failed to print test page: {res.stderr or ps_res.stderr}"


def cancel_print_job(printer_name: str, job_id: int) -> tuple[bool, str]:
    """Cancel a specific print job."""
    ps = f"Remove-PrintJob -PrinterName {_ps_quote(printer_name)} -ID {int(job_id)}"
    res = run_powershell(ps, timeout=15)
    if res.ok:
        return True, f"Cancelled job #{job_id} on '{printer_name}'."
    return False, f"Failed to cancel job #{job_id}: {res.stderr or res.stdout}"


def cancel_all_jobs_for_printer(printer_name: str) -> tuple[bool, str]:
    """Cancel all print jobs on the specified printer."""
    q_name = _ps_quote(printer_name)
    ps = rf"""
    $jobs = Get-PrintJob -PrinterName {q_name} -ErrorAction SilentlyContinue
    $count = @($jobs).Count
    foreach ($j in $jobs) {{
        Remove-PrintJob -PrinterName {q_name} -ID $j.Id -ErrorAction SilentlyContinue
    }}
    "Cancelled $count job(s) on {q_name}."
    """
    res = run_powershell(ps, timeout=20)
    if res.ok:
        return True, res.stdout or f"Cancelled jobs on '{printer_name}'."
    return False, f"Failed to cancel jobs: {res.stderr or res.stdout}"


def run_auto_repair_all(
    selected_printer: str | None = None,
    discovered_ip: str | None = None,
) -> list[tuple[str, bool, str]]:
    """Run a safe automated repair sequence for common Windows LAN printer software issues."""
    steps: list[tuple[str, bool, str]] = []

    health = get_spooler_health()
    if health.service_status.lower() != "running" or health.stuck_files_count > 0:
        ok, msg = clear_stuck_spooler_queue()
        steps.append(("Clear Stuck Queue & Restart Spooler", ok, msg))
    else:
        ok, msg = restart_spooler()
        steps.append(("Refresh Print Spooler Service", ok, msg))

    printers = list_printers()
    physical = [p for p in printers if not p.is_virtual]
    targets = [p for p in physical if p.name == selected_printer] if selected_printer else physical

    for p in targets:
        if p.work_offline or p.status.lower() in ("offline", "paused", "error"):
            ok, msg = clear_printer_offline_and_pause(p.name)
            steps.append((f"Bring '{p.name}' Online", ok, msg))
        if p.snmp_enabled is True:
            ok, msg = disable_snmp_on_port(p.port_name)
            steps.append((f"Disable SNMP Status Bug ({p.port_name})", ok, msg))

    if selected_printer and discovered_ip:
        matched = next((p for p in physical if p.name == selected_printer), None)
        if matched and matched.port_type != "TCP/IP (LAN)":
            ok, msg = bind_printer_to_lan_ip(selected_printer, discovered_ip, port_number=9100, disable_snmp=True)
            steps.append((f"Bind '{selected_printer}' to LAN IP {discovered_ip}", ok, msg))

    if not steps:
        steps.append(("System Check", True, "All checked printers and Print Spooler look healthy."))
    return steps
