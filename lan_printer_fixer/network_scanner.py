"""LAN network discovery, port scanning, SNMP, and HTTP printer probing."""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable

from .admin import run_cmd, run_powershell_json

PRINTER_PORTS: tuple[tuple[int, str], ...] = (
    (9100, "RAW / JetDirect"),
    (631, "IPP / AirPrint"),
    (515, "LPR / LPD"),
    (80, "Web Config (HTTP)"),
    (443, "Web Config (HTTPS)"),
)

KNOWN_BRANDS = (
    "EPSON",
    "HP",
    "HEWLETT",
    "LASERJET",
    "DESKJET",
    "OFFICEJET",
    "CANON",
    "BROTHER",
    "RICOH",
    "KYOCERA",
    "XEROX",
    "SAMSUNG",
    "LEXMARK",
    "KONICA",
    "PANTUM",
    "ZEBRA",
    "TSC",
)


@dataclass
class NetworkInterfaceInfo:
    """Details of a local Windows IPv4 network interface."""

    alias: str
    description: str
    status: str
    ip_address: str
    prefix_length: int
    gateway: str
    mac_address: str
    is_ethernet: bool
    is_apipa: bool

    @property
    def cidr(self) -> str:
        try:
            net = ipaddress.IPv4Interface(f"{self.ip_address}/{self.prefix_length}").network
            return str(net)
        except Exception:
            return f"{self.ip_address}/24"

    @property
    def display_label(self) -> str:
        tag = "APIPA / Direct Cable" if self.is_apipa else ("Ethernet" if self.is_ethernet else "Network")
        return f"{self.alias} — {self.ip_address}/{self.prefix_length} [{tag}] ({self.status})"


@dataclass
class DiscoveredDevice:
    """A host found during LAN printer discovery or single-IP diagnostics."""

    ip: str
    open_ports: list[int] = field(default_factory=list)
    latency_ms: float | None = None
    hostname: str = ""
    snmp_model: str = ""
    http_title: str = ""
    brand_hint: str = ""
    is_likely_printer: bool = False

    @property
    def ports_summary(self) -> str:
        return ", ".join(str(p) for p in self.open_ports) if self.open_ports else "None"

    @property
    def display_name(self) -> str:
        for candidate in (self.snmp_model, self.http_title, self.hostname):
            if candidate:
                return candidate
        return self.brand_hint or "Network Device"


def _netmask_to_prefix(netmask: str | None) -> int:
    if not netmask:
        return 24
    try:
        return ipaddress.IPv4Network(f"0.0.0.0/{netmask}").prefixlen
    except Exception:
        return 24


def get_local_interfaces() -> list[NetworkInterfaceInfo]:
    """Return active non-loopback IPv4 interfaces instantaneously via psutil (with PowerShell fallback)."""
    try:
        import psutil

        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
        interfaces: list[NetworkInterfaceInfo] = []

        for alias, addr_list in addrs.items():
            lower_alias = alias.lower()
            if any(skip in lower_alias for skip in ("loopback", "vethernet", "vmware", "virtualbox", "bluetooth", "hyper-v")):
                continue
            st = stats.get(alias)
            is_up = bool(st.isup) if st else False
            if not is_up:
                continue

            ipv4 = None
            mac = ""
            for a in addr_list:
                if a.family == socket.AF_INET and a.address and not a.address.startswith("127."):
                    ipv4 = a
                elif getattr(psutil, "AF_LINK", None) == a.family and a.address:
                    mac = a.address

            if ipv4 is None:
                continue

            ip_str = ipv4.address
            prefix = _netmask_to_prefix(ipv4.netmask)
            is_eth = ("ethernet" in lower_alias or "local area" in lower_alias or "lan" in lower_alias) and "wi-fi" not in lower_alias
            interfaces.append(
                NetworkInterfaceInfo(
                    alias=alias,
                    description=alias,
                    status="Up" if is_up else "Disconnected",
                    ip_address=ip_str,
                    prefix_length=prefix,
                    gateway="",
                    mac_address=mac,
                    is_ethernet=is_eth,
                    is_apipa=ip_str.startswith("169.254."),
                )
            )

        if interfaces:
            interfaces.sort(key=lambda i: (0 if i.status.lower() == "up" else 1, 0 if i.is_ethernet else 1, i.alias))
            return interfaces
    except Exception:
        pass

    ps = r"""
    $adapters = Get-NetAdapter -ErrorAction SilentlyContinue
    $adapterMap = @{}
    foreach ($a in $adapters) { $adapterMap[$a.InterfaceIndex] = $a }
    $ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -ne '127.0.0.1' -and $_.PrefixOrigin -ne 'WellKnown' }
    $out = foreach ($ip in $ips) {
        $a = $adapterMap[$ip.InterfaceIndex]
        if ($null -eq $a -or $a.Status -ne 'Up') { continue }
        [PSCustomObject]@{
            Alias = $ip.InterfaceAlias
            Description = $a.InterfaceDescription
            Status = [string]$a.Status
            IPAddress = $ip.IPAddress
            PrefixLength = [int]$ip.PrefixLength
            Gateway = ''
            MacAddress = [string]$a.MacAddress
            MediaType = [string]$a.PhysicalMediaType
        }
    }
    $out | ConvertTo-Json -Depth 3
    """
    data, err = run_powershell_json(ps, timeout=15)
    if err or not data:
        return []
    if isinstance(data, dict):
        data = [data]

    interfaces = []
    for row in data:
        alias = str(row.get("Alias", ""))
        desc = str(row.get("Description", ""))
        ip = str(row.get("IPAddress", ""))
        if not ip:
            continue
        lower_combo = f"{alias} {desc} {row.get('MediaType', '')}".lower()
        if any(skip in lower_combo for skip in ("vethernet", "vmware", "virtualbox", "bluetooth", "hyper-v")):
            continue
        is_eth = ("ethernet" in lower_combo or "802.3" in lower_combo or "realtek" in lower_combo or "intel" in lower_combo) and "wi-fi" not in lower_combo
        interfaces.append(
            NetworkInterfaceInfo(
                alias=alias,
                description=desc,
                status=str(row.get("Status", "Unknown")),
                ip_address=ip,
                prefix_length=int(row.get("PrefixLength") or 24),
                gateway=str(row.get("Gateway") or ""),
                mac_address=str(row.get("MacAddress") or ""),
                is_ethernet=is_eth,
                is_apipa=ip.startswith("169.254."),
            )
        )
    interfaces.sort(key=lambda i: (0 if i.status.lower() == "up" else 1, 0 if i.is_ethernet else 1, i.alias))
    return interfaces


def get_arp_neighbors() -> list[str]:
    """Read dynamic/static IPv4 neighbor addresses from the Windows ARP cache."""
    res = run_cmd(["arp", "-a"], timeout=8)
    if not res.ok:
        return []
    ips: list[str] = []
    for match in re.findall(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", res.stdout):
        if match.startswith(("127.", "224.", "239.", "255.")) or match.endswith(".255"):
            continue
        if match not in ips:
            ips.append(match)
    return ips


def parse_target_ips(target_spec: str, local_ip: str | None = None) -> list[str]:
    """Expand CIDR, range (a-b), or single IP into a bounded list of IPv4 hosts."""
    spec = target_spec.strip()
    if not spec:
        return []

    if "-" in spec and "/" not in spec:
        parts = [p.strip() for p in spec.split("-", 1)]
        start_ip = ipaddress.IPv4Address(parts[0])
        if "." in parts[1]:
            end_ip = ipaddress.IPv4Address(parts[1])
        else:
            octets = parts[0].split(".")
            octets[-1] = parts[1]
            end_ip = ipaddress.IPv4Address(".".join(octets))
        if int(end_ip) < int(start_ip):
            start_ip, end_ip = end_ip, start_ip
        count = min(int(end_ip) - int(start_ip) + 1, 1024)
        return [str(ipaddress.IPv4Address(int(start_ip) + i)) for i in range(count)]

    if "/" in spec:
        net = ipaddress.IPv4Network(spec, strict=False)
        # If /16 (e.g., APIPA 169.254.0.0/16), keep scan fast by scanning the local /24 + ARP neighbors
        if net.prefixlen < 22:
            if local_ip and ipaddress.IPv4Address(local_ip) in net:
                sub = ipaddress.IPv4Network(f"{local_ip}/24", strict=False)
                hosts = [str(h) for h in sub.hosts()]
            else:
                hosts = []
            for arp_ip in get_arp_neighbors():
                if arp_ip not in hosts and not arp_ip.endswith(".255"):
                    hosts.append(arp_ip)
            return hosts[:512]
        return [str(h) for h in net.hosts()][:1024]

    ip_obj = ipaddress.IPv4Address(spec)
    return [str(ip_obj)]


def _encode_oid(oid: str) -> bytes:
    parts = [int(x) for x in oid.strip(".").split(".")]
    encoded = bytes([40 * parts[0] + parts[1]])
    for val in parts[2:]:
        if val == 0:
            encoded += b"\x00"
        else:
            buf = []
            while val > 0:
                buf.append(val & 0x7F)
                val >>= 7
            buf.reverse()
            for idx in range(len(buf) - 1):
                buf[idx] |= 0x80
            encoded += bytes(buf)
    return b"\x06" + bytes([len(encoded)]) + encoded


def _encode_len(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def build_snmp_v1_get(oid: str, community: str = "public", request_id: int = 1001) -> bytes:
    """Build a minimal ASN.1 BER SNMPv1 GetRequest packet without external dependencies."""
    oid_tlv = _encode_oid(oid)
    varbind = b"\x30" + _encode_len(len(oid_tlv) + 2) + oid_tlv + b"\x05\x00"
    varbind_list = b"\x30" + _encode_len(len(varbind)) + varbind
    req_bytes = request_id.to_bytes(2, "big", signed=False)
    req_id_tlv = b"\x02" + bytes([len(req_bytes)]) + req_bytes
    err_status = b"\x02\x01\x00"
    err_index = b"\x02\x01\x00"
    pdu_body = req_id_tlv + err_status + err_index + varbind_list
    pdu = b"\xa0" + _encode_len(len(pdu_body)) + pdu_body
    comm_bytes = community.encode("ascii", errors="ignore")
    comm_tlv = b"\x04" + _encode_len(len(comm_bytes)) + comm_bytes
    version_tlv = b"\x02\x01\x00"  # SNMPv1
    msg_body = version_tlv + comm_tlv + pdu
    return b"\x30" + _encode_len(len(msg_body)) + msg_body


def extract_snmp_strings(packet: bytes) -> list[str]:
    """Extract printable OCTET STRING values from an SNMP GetResponse packet."""
    strings: list[str] = []
    idx = 0
    n = len(packet)
    while idx < n - 2:
        tag = packet[idx]
        if tag == 0x04:  # OCTET STRING
            length = packet[idx + 1]
            offset = 2
            if length & 0x80:
                num_len_bytes = length & 0x7F
                if idx + 2 + num_len_bytes > n:
                    break
                length = int.from_bytes(packet[idx + 2 : idx + 2 + num_len_bytes], "big")
                offset = 2 + num_len_bytes
            start = idx + offset
            end = start + length
            if end <= n and length > 0:
                val = packet[start:end].decode("utf-8", errors="ignore").strip("\x00 \r\n\t")
                if val and val != "public" and any(ch.isalnum() for ch in val):
                    strings.append(val)
                idx = end
                continue
        idx += 1
    return strings


def query_snmp_device_info(ip: str, timeout: float = 0.6) -> str:
    """Query printer device/system description via SNMPv1 UDP port 161."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        # Try hrDeviceDescr (1.3.6.1.2.1.25.3.2.1.3.1) then sysDescr (1.3.6.1.2.1.1.1.0)
        for idx, oid in enumerate(("1.3.6.1.2.1.25.3.2.1.3.1", "1.3.6.1.2.1.1.1.0"), start=1):
            pkt = build_snmp_v1_get(oid, request_id=1000 + idx)
            sock.sendto(pkt, (ip, 161))
            data, _ = sock.recvfrom(2048)
            values = extract_snmp_strings(data)
            if values:
                return values[-1][:120]
    except Exception:
        return ""
    finally:
        sock.close()
    return ""


def probe_http_title(ip: str, port: int = 80, timeout: float = 1.0) -> str:
    """Fetch HTTP <title> or Server header from a printer web config page."""
    scheme = "https" if port == 443 else "http"
    url = f"{scheme}://{ip}:{port}/"
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={"User-Agent": "LANPrinterFixer/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx if scheme == "https" else None) as resp:
            server = resp.headers.get("Server", "")
            raw = resp.read(8192).decode("utf-8", errors="ignore")
            m = re.search(r"<title[^>]*>(.*?)</title>", raw, flags=re.IGNORECASE | re.DOTALL)
            title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
            if title:
                return title[:100]
            if server:
                return server[:80]
    except Exception:
        return ""
    return ""


def check_tcp_port(ip: str, port: int, timeout: float = 0.45) -> float | None:
    """Return latency in ms if TCP port accepts connections, else None."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        err = sock.connect_ex((ip, port))
        if err == 0:
            return round((time.perf_counter() - t0) * 1000.0, 1)
    except Exception:
        return None
    finally:
        sock.close()
    return None


def ping_host(ip: str, timeout_ms: int = 800) -> tuple[bool, float | None]:
    """Ping a host once and return (reachable, rtt_ms)."""
    res = run_cmd(["ping", "-n", "1", "-w", str(timeout_ms), ip], timeout=5)
    if not res.ok:
        return False, None
    m = re.search(r"time[=<]\s*(\d+(?:\.\d+)?)\s*ms", res.stdout, flags=re.IGNORECASE)
    rtt = float(m.group(1)) if m else 1.0
    return True, rtt


def _detect_brand(*texts: str) -> str:
    combined = " ".join(texts).upper()
    for brand in KNOWN_BRANDS:
        if brand in combined:
            return brand.title()
    return ""


def probe_device(
    ip: str,
    ports: tuple[int, ...] = (9100, 631, 515, 80, 443),
    tcp_timeout: float = 0.4,
    deep_info: bool = True,
) -> DiscoveredDevice | None:
    """Probe an IP for printer ports and identify device details."""
    open_ports: list[int] = []
    best_latency: float | None = None

    for port in ports:
        lat = check_tcp_port(ip, port, timeout=tcp_timeout)
        if lat is not None:
            open_ports.append(port)
            if best_latency is None or lat < best_latency:
                best_latency = lat

    if not open_ports:
        return None

    snmp_model = ""
    http_title = ""
    hostname = ""

    has_print_port = any(p in open_ports for p in (9100, 631, 515))
    if deep_info or has_print_port:
        snmp_model = query_snmp_device_info(ip, timeout=0.5)
        if 80 in open_ports:
            http_title = probe_http_title(ip, 80, timeout=0.9)
        elif 443 in open_ports:
            http_title = probe_http_title(ip, 443, timeout=0.9)
        if has_print_port or snmp_model or http_title:
            try:
                hostname = socket.gethostbyaddr(ip)[0]
            except Exception:
                hostname = ""

    brand_hint = _detect_brand(snmp_model, http_title, hostname)
    is_printer = has_print_port or bool(snmp_model and brand_hint) or bool(brand_hint and (80 in open_ports or 443 in open_ports))

    return DiscoveredDevice(
        ip=ip,
        open_ports=open_ports,
        latency_ms=best_latency,
        hostname=hostname,
        snmp_model=snmp_model,
        http_title=http_title,
        brand_hint=brand_hint,
        is_likely_printer=is_printer,
    )


def scan_lan_for_printers(
    target_ips: list[str],
    max_workers: int = 64,
    only_printers: bool = True,
    progress_cb: Callable[[int, int], None] | None = None,
) -> list[DiscoveredDevice]:
    """Concurrently scan target IPs for LAN printers and web-enabled devices."""
    results: list[DiscoveredDevice] = []
    total = len(target_ips)
    if total == 0:
        return results

    completed = 0
    with ThreadPoolExecutor(max_workers=min(max_workers, max(1, total))) as pool:
        futures = {pool.submit(probe_device, ip): ip for ip in target_ips}
        for fut in as_completed(futures):
            completed += 1
            if progress_cb:
                progress_cb(completed, total)
            dev = fut.result()
            if dev is None:
                continue
            if only_printers and not dev.is_likely_printer:
                continue
            results.append(dev)

    results.sort(key=lambda d: (0 if d.is_likely_printer else 1, ipaddress.IPv4Address(d.ip)))
    return results


def _build_mdns_ptr_query(service_name: str) -> bytes:
    """Build a standard mDNS PTR query packet for service discovery (e.g. _ipp._tcp.local)."""
    header = b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
    qname = b""
    for label in service_name.strip(".").split("."):
        b = label.encode("ascii")
        qname += bytes([len(b)]) + b
    qname += b"\x00"
    return header + qname + b"\x00\x0c\x00\x01"  # PTR, IN


def discover_multicast_printer_ips(local_ips: list[str] | None = None, timeout: float = 1.4) -> list[str]:
    """Send WS-Discovery (3702) and mDNS (5353) multicast probes to find LAN printers without internet/router."""
    if local_ips is None:
        local_ips = [i.ip_address for i in get_local_interfaces() if i.status.lower() == "up"]

    found: set[str] = set()
    local_set = set(local_ips)

    wsd_probe = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" '
        b'xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        b'xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery">'
        b"<soap:Header>"
        b"<wsa:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</wsa:Action>"
        b"<wsa:MessageID>urn:uuid:11111111-2222-3333-4444-555555555555</wsa:MessageID>"
        b"<wsa:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</wsa:To>"
        b"</soap:Header>"
        b"<soap:Body><wsd:Probe/></soap:Body></soap:Envelope>"
    )
    mdns_queries = [
        _build_mdns_ptr_query("_ipp._tcp.local"),
        _build_mdns_ptr_query("_printer._tcp.local"),
        _build_mdns_ptr_query("_pdl-datastream._tcp.local"),
    ]

    for lip in local_ips or ["0.0.0.0"]:
        for mcast_addr, mcast_port, payloads in (
            ("239.255.255.250", 3702, [wsd_probe]),
            ("224.0.0.251", 5353, mdns_queries),
        ):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            try:
                sock.settimeout(0.35)
                if lip != "0.0.0.0":
                    sock.bind((lip, 0))
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lip))
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
                for pkt in payloads:
                    sock.sendto(pkt, (mcast_addr, mcast_port))
                deadline = time.perf_counter() + timeout / max(1, len(local_ips) * 2)
                while time.perf_counter() < deadline:
                    try:
                        _data, addr = sock.recvfrom(4096)
                        if addr[0] not in local_set and not addr[0].startswith("127."):
                            found.add(addr[0])
                    except socket.timeout:
                        break
            except Exception:
                pass
            finally:
                sock.close()

    return sorted(found, key=lambda ip: ipaddress.IPv4Address(ip))


def quick_auto_discover_printers(include_subnet_scan: bool = True) -> list[DiscoveredDevice]:
    """Zero-config LAN discovery combining WS-Discovery/mDNS multicast, ARP table, and Ethernet subnets."""
    ifaces = get_local_interfaces()
    eth_ifaces = [i for i in ifaces if i.is_ethernet and i.status.lower() == "up"]
    active_ifaces = eth_ifaces or [i for i in ifaces if i.status.lower() == "up"]
    local_ips = [i.ip_address for i in active_ifaces]

    candidates: list[str] = []
    # 1. Multicast discovery works even on direct PC<->Printer cable (169.254.x.x) or isolated switch
    for ip in discover_multicast_printer_ips(local_ips=local_ips, timeout=1.4):
        if ip not in candidates and ip not in local_ips:
            candidates.append(ip)

    # 2. ARP neighbor table
    for ip in get_arp_neighbors():
        if ip not in candidates and ip not in local_ips:
            candidates.append(ip)

    # 3. Full /24 scan on Ethernet interfaces
    if include_subnet_scan:
        for iface in eth_ifaces:
            for ip in parse_target_ips(iface.cidr, local_ip=iface.ip_address):
                if ip not in candidates and ip not in local_ips:
                    candidates.append(ip)

    devices = scan_lan_for_printers(candidates, max_workers=64, only_printers=True)
    # Sort lowest latency first so directly attached / local-desk printer is #1
    devices.sort(key=lambda d: (d.latency_ms if d.latency_ms is not None else 9999.0, ipaddress.IPv4Address(d.ip)))
    return devices
