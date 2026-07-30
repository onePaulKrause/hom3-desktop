"""Guarded HTTP clients -- the ONE way server-side code reaches the network.

Every request made through these clients passes egress_guard.check() at the
transport layer first (including redirects), so airgap is enforced by
construction, not by each call site remembering. Raw httpx.Client/AsyncClient
must not be constructed anywhere in app/ outside this module -- enforced by
tests/test_airgap_complete.py.
"""
from __future__ import annotations

import httpx

from app import egress_guard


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
    return httpx.Client(transport=_GuardedTransport(), **kwargs)


def guarded_async_client(**kwargs) -> httpx.AsyncClient:
    """Async httpx client that enforces the egress guard on every request."""
    kwargs.pop("transport", None)
    return httpx.AsyncClient(transport=_GuardedAsyncTransport(), **kwargs)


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
