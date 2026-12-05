"""Only crawl public websites (SSRF protection, B14 - Kiran).

Clients give us URLs, and the worker opens them from inside our network. Without these
checks a client could make the worker open internal addresses, e.g. our database,
another service, or the cloud's metadata address 169.254.169.254 (which hands out keys).

check_url() must pass before EVERY request, including each redirect target.
Rules:
- only http and https, no "user:password@" in the URL, only ports 80 and 443
- no single-label host names (Docker names like "postgres", "core", "localhost")
  and no .local / .internal / .localhost names
- every IP address the name resolves to must be a public (global) address

Known gap: the HTTP client resolves the name again when it connects, so a DNS server
that answers differently the second time ("DNS rebinding") is not stopped here.
Production adds an egress firewall/proxy for that (deploy tasks).
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {None, 80, 443}
BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".localdomain")

Resolver = Callable[[str], Iterable[str]]


class UnsafeUrlError(ValueError):
    """The URL points somewhere the worker must not go. The message is safe to show."""


def resolve_host(host: str) -> list[str]:
    """All IP addresses of a host name (IPv4 and IPv6)."""
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # drop an IPv6 zone like %eth0
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def check_url(url: str, resolve: Resolver = resolve_host) -> None:
    """Raise UnsafeUrlError unless the URL points to a public website."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise UnsafeUrlError("The address is not a valid URL.") from exc

    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeUrlError("Only http and https addresses can be crawled.")
    if parts.username or parts.password:
        raise UnsafeUrlError("Addresses with a user name or password are not allowed.")
    if port not in ALLOWED_PORTS:
        raise UnsafeUrlError("Only the standard ports 80 and 443 are allowed.")

    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise UnsafeUrlError("The address has no host name.")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        addresses = [str(literal)]
    else:
        if "." not in host or host.endswith(BLOCKED_SUFFIXES):
            raise UnsafeUrlError("This address is not a public website.")
        try:
            addresses = list(resolve(host))
        except OSError as exc:
            raise UnsafeUrlError("The website's name could not be found.") from exc
        if not addresses:
            raise UnsafeUrlError("The website's name could not be found.")

    if not all(_is_public(address) for address in addresses):
        raise UnsafeUrlError("This address is not a public website.")
