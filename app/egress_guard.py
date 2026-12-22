"""The egress chokepoint.

Airgap is structural, not a per-call checklist: ONE guard every outbound
path calls, so it is enforced by construction, not vigilance.

  egress_guard.check(url)  -> raises EgressBlocked if airgap is ON and the
                              host is not loopback.

Server-side callers (httpx, urllib, raw sockets) call check() before they
reach the network. The browser side is sealed by the airgap CSP in
SecurityMiddleware (connect/img/media-src -> self under airgap). Both sides
sealed = real airgap.

This also becomes the single place declared_egress() can introspect, and
the single place a future allowlist/log would live. One door.

No name is ever looked up to decide. Asking a DNS server is itself
traffic, and a name can carry data out (<data>.attacker.example), so
only "localhost" and literal loopback addresses (127.0.0.0/8, ::1)
pass; every other host is refused before anything is sent -- including
a name a hosts file maps to 127.0.0.1. scripts/check_airgap_dns.py
counts the lookups (none) and, on Windows, watches port 53 while it runs.

Scope, said plainly: this guard covers HOM3's own outbound code -- the
clients from app/net.py and the raw sockets that call check_host(). It
does not cover the programs HOM3 starts (a PlainSpeak command, whisper,
piper, the portal's browser), third-party code that opens its own
sockets, the browser HOM3's pages run in beyond their content policy,
or anything else on this machine. A hard airgap is the operating
system's firewall, HOM3OS, and the radio switch on HOM3's own board.
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse


class EgressBlocked(RuntimeError):
    """Raised when airgap is ON and a non-loopback egress was attempted."""


def _is_loopback_host(host: str) -> bool:
    """Loopback, decided from the text alone: exactly "localhost",
    or a literal loopback address (127.0.0.0/8, ::1). No name is looked
    up -- not even one a hosts file maps to 127.0.0.1 -- so a name the
    guard refuses never reaches a DNS server."""
    if not host:
        return False
    h = host.strip("[]").lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _bracket_host_ok(netloc: str) -> bool:
    """A host in brackets counts only when nothing but a port follows
    the bracket. "[::1].example" is a name, not this machine: Python 3.13
    refuses such a URL, older ones read the part in brackets as the host,
    and the guard's answer must not depend on which one runs it."""
    host = netloc.rpartition("@")[2]
    if not host.startswith("["):
        return True
    end = host.find("]")
    return end > 0 and re.fullmatch(r"(:\d*)?", host[end + 1:]) is not None


def is_loopback_url(url: str) -> bool:
    try:
        parts = urlparse(url)
        if not _bracket_host_ok(parts.netloc):
            return False
        return _is_loopback_host(parts.hostname or "")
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
