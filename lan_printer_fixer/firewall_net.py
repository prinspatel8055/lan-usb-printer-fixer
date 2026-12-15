"""Windows Network Profile, Firewall, ARP/DNS cache, and LAN adapter diagnostics."""

from __future__ import annotations

from dataclasses import dataclass

from .admin import is_admin, run_cmd, run_powershell, run_powershell_json


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


@dataclass
class NetProfileInfo:
    """Windows Network Connection Profile for an interface."""

    interface_alias: str
    name: str
    network_category: str
    ipv4_connectivity: str


@dataclass
class FirewallPrinterStatus:
    """Summary of File & Printer Sharing firewall rules."""

    enabled_rules: int
    total_rules: int
    profiles_blocking: list[str]


def get_network_profiles() -> list[NetProfileInfo]:
    """List active Windows connection profiles (Public/Private/Domain)."""
    ps = r"""
    Get-NetConnectionProfile -ErrorAction SilentlyContinue | ForEach-Object {
        [PSCustomObject]@{
            InterfaceAlias = [string]$_.InterfaceAlias
            Name = [string]$_.Name
            Category = [string]$_.NetworkCategory
            IPv4Connectivity = [string]$_.IPv4Connectivity
        }
    } | ConvertTo-Json -Depth 2
    """
    data, err = run_powershell_json(ps, timeout=12)
    if err or not data:
        return []
    if isinstance(data, dict):
        data = [data]
    return [
        NetProfileInfo(
            interface_alias=str(r.get("InterfaceAlias", "")),
            name=str(r.get("Name", "")),
            network_category=str(r.get("Category", "")),
            ipv4_connectivity=str(r.get("IPv4Connectivity", "")),
        )
        for r in data
    ]


def set_profile_private(interface_alias: str) -> tuple[bool, str]:
    """Switch a network interface's connection profile from Public to Private."""
    ps = f"Set-NetConnectionProfile -InterfaceAlias {_ps_quote(interface_alias)} -NetworkCategory Private"
    res = run_powershell(ps, timeout=15)
    if res.ok:
        return True, f"Network profile for '{interface_alias}' set to Private."
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Could not change profile for '{interface_alias}'{hint}: {res.stderr or res.stdout}"


def get_printer_firewall_status() -> FirewallPrinterStatus:
    """Check whether Windows Firewall File & Printer Sharing rules are enabled."""
    ps = r"""
    $rules = Get-NetFirewallRule -DisplayGroup 'File and Printer Sharing' -ErrorAction SilentlyContinue
    $total = @($rules).Count
    $enabled = @($rules | Where-Object { $_.Enabled -eq 'True' }).Count
    $profiles = Get-NetFirewallProfile -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -eq $true } | ForEach-Object { [string]$_.Name }
    [PSCustomObject]@{
        Total = [int]$total
        Enabled = [int]$enabled
        ActiveProfiles = @($profiles)
    } | ConvertTo-Json -Depth 2
    """
    data, err = run_powershell_json(ps, timeout=15)
    if err or not isinstance(data, dict):
        return FirewallPrinterStatus(0, 0, [])
    return FirewallPrinterStatus(
        enabled_rules=int(data.get("Enabled") or 0),
        total_rules=int(data.get("Total") or 0),
        profiles_blocking=[str(x) for x in (data.get("ActiveProfiles") or [])],
    )


def enable_printer_firewall_rules() -> tuple[bool, str]:
    """Enable File and Printer Sharing and add TCP 9100/631/515 printer port rule."""
    ps = r"""
    Enable-NetFirewallRule -DisplayGroup 'File and Printer Sharing' -ErrorAction SilentlyContinue
    $ruleName = 'LAN_Printer_Fixer_Ports'
    $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if (-not $existing) {
        New-NetFirewallRule -DisplayName $ruleName -Direction Outbound -Protocol TCP -RemotePort 9100,631,515 -Action Allow -Profile Any | Out-Null
    }
    "Enabled File and Printer Sharing and allowed LAN printer ports (9100, 631, 515)."
    """
    res = run_powershell(ps, timeout=20)
    if res.ok:
        return True, res.stdout
    hint = " (Run as Administrator)" if not is_admin() else ""
    return False, f"Failed to update firewall rules{hint}: {res.stderr or res.stdout}"


def flush_network_caches() -> tuple[bool, str]:
    """Flush DNS resolver cache and clear ARP neighbor cache."""
    r1 = run_cmd(["ipconfig", "/flushdns"], timeout=10)
    r2 = run_cmd(["arp", "-d", "*"], timeout=10)
    msgs = []
    if r1.ok:
        msgs.append("DNS cache flushed")
    if r2.ok:
        msgs.append("ARP table cleared")
    else:
        msgs.append(f"ARP clear note: {r2.stderr or r2.stdout}")
    return r1.ok, "; ".join(msgs)
