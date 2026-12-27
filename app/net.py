"""Guarded HTTP clients -- the ONE way server-side code reaches the network.

Every request made here passes egress_guard.check() before anything is
looked up or opened, every redirect included, so airgap is enforced by
construction, not by each call site remembering. No httpx client is made
and no httpx function (httpx.get, httpx.post, httpx.stream ...) is called
anywhere in app/ outside this module, and no raw urlopen -- enforced by
tests/test_airgap_complete.py. What the door lets through and what not is
in tests/test_web_door.py.

The httpx clients share one set of TLS settings, tls_context(): the
certificate list that comes with HOM3's packages, without the roots HOM3
refuses.
"""
from __future__ import annotations

import functools
import hashlib
import ipaddress
import os
import re
import socket
import ssl
import urllib.error
import urllib.request
from urllib.parse import unquote, urlsplit, urlunsplit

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
    return httpx.Client(transport=_GuardedTransport(verify=tls_context()),
                        event_hooks=_with_rule(kwargs.pop("event_hooks", None), _redirect_rule), **kwargs)


def guarded_async_client(**kwargs) -> httpx.AsyncClient:
    """Async httpx client that enforces the egress guard on every request."""
    kwargs.pop("transport", None)
    return httpx.AsyncClient(transport=_GuardedAsyncTransport(verify=tls_context()),
                             event_hooks=_with_rule(kwargs.pop("event_hooks", None), _redirect_rule_async), **kwargs)


# ------------------------------------------------------------------ addresses

_HIDDEN = re.compile(r"[\x00-\x20\x7f]")
_NOT_IN_A_NAME = re.compile(r"[\x00-\x20#%/:<>?@\[\\\]^|\x7f]")      # what no host name has


def ascii_host(host: str) -> str:
    """A host name as DNS and certificates write it. A name with letters
    outside ASCII gets its xn-- form by the rules browsers and httpx use
    (IDNA 2008, UTS 46). Python's urllib, smtplib, imaplib and ssl know only
    the rules of 2003: there some letters become others (the German sharp s
    becomes ss), which is another site's name. So a name is turned here,
    before any of them sees it. A plain name or an IP address comes back as
    it is. A name the rules do not allow raises ValueError."""
    host = str(host)
    if host.isascii():
        return host
    import idna
    return idna.encode(host, uts46=True).decode("ascii")


def host_key(host: str) -> str:
    """A host to compare with another: its ASCII form in small letters. A
    name that has no such form stays as it is."""
    try:
        return ascii_host(str(host).strip().lower()).lower()
    except ValueError:
        return str(host)


def web_address(url: str) -> str:
    """An http or https address with its host in that form, so the guard, a
    caller's own list and the connection all read the same name. Anything
    else raises ValueError: a file or an ftp address, a login in the address,
    a host with characters no host name has."""
    url = str(url).strip()
    if _HIDDEN.search(url):
        raise ValueError("that address has spaces or hidden characters in it")
    u = urlsplit(url)
    if u.scheme not in ("http", "https"):
        raise ValueError("only http:// and https:// addresses are opened")
    if "@" in u.netloc:
        raise ValueError("an address with a user name or password in it is not opened")
    m = re.fullmatch(r"(\[[0-9A-Fa-f:.]+(?:%[\w.~-]+)?\]|[^\[\]:]+)(:\d{0,5})?", u.netloc)
    if not m:
        raise ValueError("that address has no valid host name")
    host, port = m.group(1), m.group(2) or ""
    if host.startswith("["):
        return url
    name = ascii_host(unquote(host))
    if not name or _NOT_IN_A_NAME.search(name):
        raise ValueError("that address has no valid host name")
    return url if name == host else urlunsplit(u._replace(netloc=name + port))


def names_this_machine(host: str) -> bool:
    """Does this host, as it is written, end at this machine? Every spelling:
    localhost and names under it, 127.1, 0x7f000001, 0.0.0.0, ::1,
    ::ffff:127.0.0.1. Wider than the airgap guard's own answer, because that
    one lets something through and this one keeps something out. Nothing is
    looked up."""
    h = str(host or "").strip("[]").rstrip(".").lower()
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        try:
            ip = ipaddress.ip_address(socket.inet_aton(h))      # the short and the hex spellings
        except (OSError, ValueError):
            return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_loopback or ip.is_unspecified


# ------------------------------------------------------------------ redirects
# A redirect is a new address that another server picked. It gets the same
# rules as the first one and one more: a server elsewhere never sends HOM3
# to this machine. What listens here (HOM3 itself, a model) is not for
# others to point at.

def _sent_here(old_host: str, new_host: str) -> str:
    """Why this redirect is refused, or an empty string."""
    if names_this_machine(new_host) and not names_this_machine(old_host):
        return "refused: %s sent HOM3 on to %s, which is this machine" % (old_host, new_host)
    return ""


def _redirect_rule(response: httpx.Response) -> None:
    """httpx calls this with every answer, before it follows a redirect."""
    if not response.has_redirect_location:
        return
    old = response.request.url
    try:
        new = old.join(response.headers["location"])
    except httpx.InvalidURL:
        return                                                  # httpx says so itself
    why = _sent_here(old.host, new.host)
    if why:
        raise httpx.RequestError(why, request=response.request)


async def _redirect_rule_async(response: httpx.Response) -> None:
    _redirect_rule(response)


def _with_rule(hooks, rule) -> dict:
    hooks = dict(hooks or {})
    hooks["response"] = [rule, *hooks.get("response", [])]
    return hooks


class _AskTheGuard(urllib.request.BaseHandler):
    """The egress guard decides about each request before anything else
    happens: the first address and every redirect."""
    handler_order = 0

    def http_request(self, req):
        egress_guard.check(req.full_url, why="guarded urlopen")
        return req

    https_request = http_request


class _Proxies(urllib.request.ProxyHandler):
    """The proxy this computer is set to use, if any. What runs on this
    machine is asked directly, never through a proxy."""

    def proxy_open(self, req, proxy, type):
        if names_this_machine(urlsplit(req.full_url).hostname):
            return None
        return super().proxy_open(req, proxy, type)


class _Redirects(urllib.request.HTTPRedirectHandler):
    """The rules above for urllib, and the caller's own list (may_go_to).
    What was meant for the first server, an API key for one, does not go
    along to another."""
    GOES_ALONG = {"user-agent", "accept", "icy-metadata"}

    def __init__(self, may_go_to=None):
        self.may_go_to = may_go_to

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            try:
                newurl = web_address(newurl)
            except ValueError as exc:
                raise urllib.error.URLError("refused: a redirect to an address that is not opened (%s)" % exc)
            old, new = urlsplit(req.full_url), urlsplit(newurl)
            why = _sent_here(old.hostname, new.hostname)
            if why:
                raise urllib.error.URLError(why)
            if self.may_go_to is not None:
                self.may_go_to(newurl)
        except BaseException:
            fp.close()
            raise
        onward = super().redirect_request(req, fp, code, msg, headers, newurl)
        if (new.scheme, new.netloc.lower()) != (old.scheme, old.netloc.lower()):
            for name in [n for n in onward.headers if n.lower() not in self.GOES_ALONG]:
                del onward.headers[name]
        return onward


@functools.lru_cache(maxsize=1)
def _system_tls() -> ssl.SSLContext:
    """urllib's own TLS settings: this system's certificate list, read once."""
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    return context


def guarded_urlopen(url_or_req, data=None, timeout=60, *, context=None, may_go_to=None):
    """urllib.request.urlopen for web addresses, with the egress guard in
    front of the first address and of every redirect.

    The ONE way server-side code may use urllib for outbound. Accepts a URL
    string or a urllib.request.Request. Only http and https addresses are
    opened, and data: ones, which carry their content themselves; a file or
    an ftp address raises ValueError. egress_guard.check() no-ops on
    loopback, so local backends keep working; a remote address under airgap
    raises EgressBlocked before any name is looked up or any socket opens.

    may_go_to(address), if given, is called for every redirect and raises to
    refuse it: a caller with a list of its own holds redirects to it too.
    """
    req = url_or_req if hasattr(url_or_req, "full_url") else urllib.request.Request(str(url_or_req))
    if req.type == "data":
        egress_guard.check(req.full_url, why="guarded urlopen")
        return urllib.request.DataHandler().data_open(req)
    address = web_address(req.full_url)
    if address != req.full_url:
        req.full_url = address
    opener = urllib.request.OpenerDirector()
    for handler in (_AskTheGuard(), _Proxies(), urllib.request.HTTPHandler(),
                    urllib.request.HTTPSHandler(context=context or _system_tls()),
                    urllib.request.HTTPDefaultErrorHandler(), _Redirects(may_go_to),
                    urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener.open(req, data, timeout)


def guarded_tls_connect(host, port, context, *, timeout, why=""):
    """A TLS connection (the outside witness's collector) through the
    egress guard. The guard decides first, from the host text alone: under
    airgap a host off this machine raises EgressBlocked before any name is
    looked up or any socket opens."""
    host = ascii_host(host)
    egress_guard.check_host(host, why=why or "TLS connection")
    raw = socket.create_connection((host, int(port)), timeout=timeout)
    try:
        return context.wrap_socket(raw, server_hostname=host.strip("[]"))
    except BaseException:
        raw.close()
        raise
