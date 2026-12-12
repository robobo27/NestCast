"""Networking helpers for resolving .local mDNS hostnames on multi-NIC hosts."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse, urlunparse


def get_local_ip_for_peer(peer_ip: str | None = None) -> str:
    """Return the local IPv4 address on the interface that routes to peer_ip."""
    target = peer_ip or "8.8.8.8"
    port = 8009 if peer_ip else 53
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((target, port))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def _shared_prefix_bits(ip_a: str, ip_b: str) -> int:
    try:
        int_a = int(ipaddress.IPv4Address(ip_a))
        int_b = int(ipaddress.IPv4Address(ip_b))
    except ipaddress.AddressValueError:
        return -1
    xor = int_a ^ int_b
    if xor == 0:
        return 32
    return 32 - xor.bit_length()


def resolve_ipv4_for_subnet(hostname: str, peer_ip: str | None = None) -> str:
    """Resolve hostname to the IPv4 address best matching peer_ip's subnet."""
    try:
        ipaddress.IPv4Address(hostname)
        return hostname
    except ipaddress.AddressValueError:
        pass

    reference_ip = peer_ip or get_local_ip_for_peer(None)

    infos = socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM)
    candidates: list[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in candidates:
            candidates.append(addr)

    if not candidates:
        raise OSError(f"No IPv4 address found for hostname: {hostname}")

    # Prefer non-loopback addresses on the same subnet as reference_ip
    best = max(
        candidates,
        key=lambda ip: (
            not ip.startswith("127."),
            _shared_prefix_bits(ip, reference_ip),
        ),
    )
    return best


def resolve_target_url(
    base_url: str,
    peer_ip: str | None = None,
    use_proxy: bool = False,
    proxy_port: int = 8766,
    server_host_ip: str | None = None,
) -> str:
    """Return a Nest-Hub-reachable URL for base_url (rewriting .local/localhost)."""
    parsed = urlparse(base_url)
    scheme = parsed.scheme or "http"
    hostname = parsed.hostname or "localhost"
    port = parsed.port

    if use_proxy:
        host_ip = server_host_ip or get_local_ip_for_peer(peer_ip)
        return f"http://{host_ip}:{proxy_port}"

    if hostname.endswith(".local") or hostname == "localhost":
        resolved_ip = resolve_ipv4_for_subnet(hostname, peer_ip=peer_ip)
        netloc = f"{resolved_ip}:{port}" if port else resolved_ip
        return urlunparse((scheme, netloc, parsed.path.rstrip("/"), "", "", ""))

    return base_url.rstrip("/")
