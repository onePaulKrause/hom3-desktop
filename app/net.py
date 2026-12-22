"""Guarded HTTP clients -- the ONE way server-side code reaches the network.

Every request made through these clients passes egress_guard.check() at the
transport layer first (including redirects), so airgap is enforced by
construction, not by each call site remembering. No httpx client is made
and no httpx function (httpx.get, httpx.post, httpx.stream ...) is called
anywhere in app/ outside this module -- enforced by
tests/test_airgap_complete.py.

The clients share one set of TLS settings, tls_context(): the certificate
list that comes with HOM3's packages, without the roots HOM3 refuses.
"""
from __future__ import annotations

import hashlib
import os
import re
import ssl

import httpx

from app import egress_guard

# Root certificates these clients refuse, by the SHA-256 of the certificate,
# whatever the installed certificate list (the certifi package) says.
DISTRUSTED_ROOTS = frozenset({
    # emSign ECC Root CA - G3: intermediate CAs under it had their private
    # keys compromised (certifi advisory GHSA-6q48-6c7w-9gw2). certifi
    # 2026.10.18 and later leave it out; an older certifi gets the same
    # answer here.
    "86a1ecba089c4a8d3bbe2734c612ba341d813e043cf9e8a862cd5c57a36bbe6b",
})

_PEM_CERT = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)
_trusted: str | None = None       # the list these clients check against, read once ("" = httpx's own)


def trusted_pem(text: str) -> tuple[str, int]:
    """The certificates of a PEM list without the refused roots, and how
    many were left out."""
    kept, left_out = [], 0
    for block in _PEM_CERT.findall(text):
        try:
            der = ssl.PEM_cert_to_DER_cert(block)
        except ValueError:
            continue
        if hashlib.sha256(der).hexdigest() in DISTRUSTED_ROOTS:
            left_out += 1
        else:
            kept.append(block)
    return "\n".join(kept) + "\n", left_out


def tls_context(bundle: str | None = None):
    """The TLS settings of an HTTPS connection these clients make.

    The certificate list is certifi's without DISTRUSTED_ROOTS; the rest is
    Python's default, so the server's certificate and its name are checked.
    Where SSL_CERT_FILE or SSL_CERT_DIR names another list, that is its
    owner's choice and httpx reads it as before: the answer is True, httpx's
    word for its own default. It is True as well if certifi's list cannot be
    read. Certificates are checked either way.

    `bundle` names another PEM file to read instead of certifi's (tests)."""
    global _trusted
    if bundle is not None:
        with open(bundle, encoding="utf-8") as f:
            return ssl.create_default_context(cadata=trusted_pem(f.read())[0])
    if _trusted is None:
        pem = ""
        if not (os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR")):
            try:
                import certifi
                with open(certifi.where(), encoding="utf-8") as f:
                    pem = trusted_pem(f.read())[0]
                ssl.create_default_context(cadata=pem)      # it must load
            except Exception:
                pem = ""
        _trusted = pem
    if not _trusted:
        return True
    return ssl.create_default_context(cadata=_trusted)


class _GuardedTransport(httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        egress_guard.check(str(request.url), why="guarded transport")
        return super().handle_request(request)


class _GuardedAsyncTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        egress_guard.check(str(request.url), why="guarded transport")
        return await super().handle_async_request(request)


def guarded_client(**kwargs) -> httpx.Client:
    """Sync httpx client that enforces the egress guard on every request."""
    kwargs.pop("transport", None)
    return httpx.Client(transport=_GuardedTransport(verify=tls_context()), **kwargs)


def guarded_async_client(**kwargs) -> httpx.AsyncClient:
    """Async httpx client that enforces the egress guard on every request."""
    kwargs.pop("transport", None)
    return httpx.AsyncClient(transport=_GuardedAsyncTransport(verify=tls_context()), **kwargs)


def guarded_urlopen(url_or_req, *args, **kwargs):
    """urllib.request.urlopen that enforces the egress guard first.

    The ONE way server-side code may use urllib for outbound. Accepts either a
    URL string or a urllib.request.Request (we extract .full_url to check).
    egress_guard.check() no-ops on loopback, so local backends keep working;
    a remote URL under airgap raises EgressBlocked before any socket opens.
    Enforced by tests/test_airgap_complete.py (no raw urlopen outside net.py).
    """
    import urllib.request

    if hasattr(url_or_req, "full_url"):
        target = url_or_req.full_url
    else:
        target = str(url_or_req)
    egress_guard.check(target, why="guarded urlopen")
    return urllib.request.urlopen(url_or_req, *args, **kwargs)


def guarded_tls_connect(host, port, context, *, timeout, why=""):
    """A TLS connection (the outside witness's collector) through the
    egress guard. The guard decides first, from the host text alone: under
    airgap a host off this machine raises EgressBlocked before any name is
    looked up or any socket opens."""
    import socket

    egress_guard.check_host(str(host), why=why or "TLS connection")
    raw = socket.create_connection((str(host), int(port)), timeout=timeout)
    try:
        return context.wrap_socket(raw, server_hostname=str(host).strip("[]"))
    except BaseException:
        raw.close()
        raise
