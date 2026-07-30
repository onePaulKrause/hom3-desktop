"""The egress chokepoint (homev1v) — Overwatch Flag 1.

Airgap completeness was a per-call checklist (4 of N points covered). That
is exactly how a false-airgap promise happens: one missed adapter and
"nothing leaves" becomes a lie. The fix is structural — ONE guard every
outbound path calls, so airgap is enforced by construction, not vigilance.

  egress_guard.check(url)  -> raises EgressBlocked if airgap is ON and the
                              host is not loopback.

Server-side callers (httpx, urllib, raw sockets) call check() before they
reach the network. The browser side is sealed by the airgap CSP in
SecurityMiddleware (connect/img/media-src -> self under airgap). Both sides
sealed = real airgap.

This also becomes the single place declared_egress() can introspect, and
the single place a future allowlist/log would live. One door.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class EgressBlocked(RuntimeError):
    """Raised when airgap is ON and a non-loopback egress was attempted."""


def _is_loopback_host(host: str) -> bool:
    if not host:
        return False
    h = host.strip("[]").lower()
    if h in ("localhost", "loopback"):
        return True
    # literal loopback IPs
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        pass
    # hostname that resolves ONLY to loopback (don't let evil.com -> 1.2.3.4)
    try:
        infos = socket.getaddrinfo(h, None)
        addrs = {info[4][0] for info in infos}
        return bool(addrs) and all(ipaddress.ip_address(a).is_loopback for a in addrs)
    except (socket.gaierror, ValueError):
        return False


def is_loopback_url(url: str) -> bool:
    try:
        return _is_loopback_host(urlparse(url).hostname or "")
    except Exception:
        return False


def check(url: str, *, why: str = "") -> None:
    """Gate one outbound URL. No-op unless airgap is ON and host is remote."""
    from app import sec_tools
    if not sec_tools.airgap_on():
        return
    if is_loopback_url(url):
        return
    host = ""
    try:
        host = urlparse(url).hostname or url
    except Exception:
        host = url
    raise EgressBlocked(
        f"airgap is ON — outbound to {host} blocked"
        + (f" ({why})" if why else "")
        + ". Turn airgap off in the Security tab to allow it.")


def check_host(host: str, *, why: str = "") -> None:
    """Socket-level variant for raw connections (chat IRC, p2p)."""
    from app import sec_tools
    if not sec_tools.airgap_on():
        return
    if _is_loopback_host(host):
        return
    raise EgressBlocked(
        f"airgap is ON — connection to {host} blocked"
        + (f" ({why})" if why else "") + ".")
