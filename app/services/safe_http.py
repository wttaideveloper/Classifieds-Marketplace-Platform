"""One HTTPS request to an address that a business typed in (a CalDAV server).

Such an address must never reach our own network, so: https only, ports 443 / 8443, no credentials in the address, and every address the name resolves to
must be a public one. The connection is made to the address that was checked (the name cannot resolve differently a moment later), while the certificate is
still verified against the name. Redirects are NOT followed here: the caller decides, and each new address is checked again. Proxy settings from the
environment are not used.
"""
from __future__ import annotations

import ipaddress
import socket
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import certifi
import urllib3

PORTS = (443, 8443)
MAX_BYTES = 2 * 1024 * 1024
# IPv6 ranges that carry an IPv4 address inside them (NAT64, 6to4): "public" by number, but they can lead to a private IPv4 address
_EMBEDDING = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"), ipaddress.ip_network("2002::/16"))


class AddressNotAllowed(Exception):
    """The address may not be called. The message is safe to show to the person who typed it."""


class Unreachable(Exception):
    def __init__(self, message: str, timeout: bool = False):
        super().__init__(message)
        self.timeout = timeout


@dataclass
class Response:
    status: int
    headers: dict = field(default_factory=dict)      # lower-case names
    content: bytes = b""


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif any(ip in network for network in _EMBEDDING):
            return False
    return ip.is_global and not ip.is_multicast


def check_url(url: str) -> tuple[str, int, str, str]:
    """(host, port, address to connect to, path with query). Raises AddressNotAllowed or Unreachable."""
    try:
        parts = urlsplit((url or "").strip())
        host, port = (parts.hostname or "").rstrip("."), parts.port or 443
    except ValueError:
        raise AddressNotAllowed("That is not a valid address")
    if parts.scheme.lower() != "https" or not host:
        raise AddressNotAllowed("Use an address that starts with https://")
    if parts.username is not None or parts.password is not None:
        raise AddressNotAllowed("Do not put a user name or password in the address")
    if port not in PORTS:
        raise AddressNotAllowed("Only ports 443 and 8443 are allowed")
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise Unreachable(f"The server name {host} could not be found")
    addresses = [info[4][0] for info in found]
    if not addresses or not all(_public(a) for a in addresses):
        raise AddressNotAllowed("That address is not a public server")
    path = parts.path or "/"
    return host, port, addresses[0], f"{path}?{parts.query}" if parts.query else path


def send(method: str, url: str, *, headers: dict | None = None, body: bytes | None = None, timeout: float = 20) -> Response:
    host, port, address, path = check_url(url)
    pool = urllib3.HTTPSConnectionPool(address, port=port, server_hostname=host, assert_hostname=host, cert_reqs="CERT_REQUIRED", ca_certs=certifi.where(),
                                       timeout=urllib3.Timeout(connect=min(timeout, 10), read=timeout), retries=False)
    started = time.monotonic()
    try:
        response = pool.urlopen(method, path, body=body, headers={**(headers or {}), "Host": host if port == 443 else f"{host}:{port}"},
                                redirect=False, retries=False, preload_content=False, assert_same_host=False)
        content = bytearray()
        for chunk in response.stream(65536, decode_content=True):
            content.extend(chunk)
            if len(content) > MAX_BYTES:
                raise Unreachable("The server's answer is too large")
            if time.monotonic() - started > timeout * 2:
                raise Unreachable("The server took too long to answer", timeout=True)
        return Response(response.status, {k.lower(): v for k, v in response.headers.items()}, bytes(content))
    except (urllib3.exceptions.ConnectTimeoutError, urllib3.exceptions.ReadTimeoutError):
        raise Unreachable("The server did not answer in time", timeout=True)
    except urllib3.exceptions.SSLError:
        raise Unreachable("The server's security certificate could not be verified")
    except (urllib3.exceptions.HTTPError, OSError) as exc:
        raise Unreachable(f"Could not reach the server: {type(exc).__name__}")
    finally:
        pool.close()
