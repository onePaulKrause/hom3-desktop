"""
Security middleware for HOM3.

This is defense-in-depth on top of uvicorn binding to 127.0.0.1, which is
what keeps other machines out. Said plainly: the Host check stops a
web page in a browser on this machine that points its own name at
127.0.0.1 (DNS rebinding) -- the browser sends that name, and it is
refused. A program that writes its own Host header can name localhost,
so against programs, and against a router or proxy someone else runs,
the 127.0.0.1 binding and the OS firewall are the controls, not this.

Layers (in order):
  1. Host binding -- localhost/127.0.0.1 only (rejects external hostnames)
  2. Rate limiting -- per-endpoint buckets for expensive operations
  3. Request size cap -- refuse >1MB bodies
  4. Method whitelist -- no TRACE/CONNECT/etc
  5. A policy on every page (page_policy) -- scripts, styles and fonts come
     from HOM3 itself and nowhere else, airgap on or off
"""
from __future__ import annotations

import re
import time
from collections import defaultdict, deque

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

# Allowed hosts -- ONLY localhost variants. Any other Host header is rejected.
ALLOWED_HOSTS = {
    "localhost",
    "127.0.0.1",
    "[::1]",
}

# What a page of HOM3 may load and where it may send. Its scripts are HOM3's
# own files and the ones written in the page; none is built from text (no
# eval). Another site can neither frame a page nor take a form from it.
_PAGE = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
         "style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
         "frame-src 'self'; base-uri 'self'; form-action 'self'; "
         "frame-ancestors 'self'")
_LOOPBACK = "'self' http://127.0.0.1:* http://localhost:*"


def page_policy(airgap: bool, page: bool) -> str:
    """The Content-Security-Policy of a response. With airgap on, pictures,
    sound and requests stay on this machine; with it off they may come from
    the web (radio, a station's stream, covers). `page` is an HTML page:
    it embeds no plugin content (a PDF opened in the reader is not one)."""
    out = "" if airgap else " http: https:"
    return (_PAGE + "; connect-src " + _LOOPBACK + out
            + "; img-src " + _LOOPBACK + " data: blob:" + out
            + "; media-src " + _LOOPBACK + " data: blob:" + out
            + ("; object-src 'none'" if page else ""))


# Per-endpoint rate limits. Key = path prefix, value = (max_calls, window_seconds).
# These are intentionally forgiving for local use but catch runaway loops.
RATE_LIMITS = {
    "/api/chat":          (30, 60),    # 30 direct-line chats per minute
    "/api/runs":          (10, 60),    # 10 new runs per minute
    "/api/media/compose": (15, 60),    # 15 media drafts per minute
    "/api/validate/run":  (5, 300),    # 5 validation runs per 5 minutes
    "/api/scanner":       (120, 60),   # 120 scanner polls per minute
}

# Bodies larger than this get rejected (prevents accidental DoS via huge paste)
MAX_BODY_BYTES = 1_000_000  # 1 MB

# The two doors a sealed message comes in by: the gateway other HOM3
# devices POST to, and the import of a bundle carried in by hand. A sealed
# message is its body in base64 with its keys and two signatures around
# it, so the 1 MB of body Comms has always carried is up to 1.41 MB on
# the wire. Under the 1 MB limit above, a sealed message with more than
# about 740 KB of body (a video clip) would be refused by the device it
# is for, every time. These two paths take up to SEALED_DOOR_BYTES;
# app/sealed_comms.py then holds the body itself to 1 MB. Every other
# path keeps MAX_BODY_BYTES.
SEALED_DOORS = ("/api/comms/gateway/receive", "/api/comms/sneakernet/import")
SEALED_DOOR_BYTES = 1_500_000

# The doors a file comes in by. Each reads what it is sent itself and has its
# own limit where it needs one; every other path keeps MAX_BODY_BYTES.
FILE_DOORS = re.compile(
    r"/api/library/(ingest|import_bundle|[^/]+/replace_content)"
    r"|/api/media(/.*)?|/media/save|/api/lite/turn"
    r"|/api/music/upload|/api/creator/upload(/.*)?"
    r"|/api/security/restore")

# Dangerous HTTP methods we never want
BLOCKED_METHODS = {"TRACE", "CONNECT", "OPTIONS"}
# Note: OPTIONS would be needed for CORS preflight, but we don't serve CORS;
# the UI is same-origin. So blocking it is safe.


class _RateBuckets:
    """In-memory sliding-window rate limiter.
    One dict of deques per endpoint. Memory is bounded by the window size
    times the limit -- worst case a few hundred timestamps per endpoint."""

    def __init__(self) -> None:
        self._buckets: dict[str, deque] = defaultdict(deque)

    def check(self, endpoint: str, max_calls: int, window_s: int) -> bool:
        """Return True if allowed, False if rate-limited."""
        now = time.monotonic()
        bucket = self._buckets[endpoint]
        cutoff = now - window_s
        # Trim old entries
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= max_calls:
            return False
        bucket.append(now)
        return True


_rate_buckets = _RateBuckets()


def _matching_limit(path: str) -> tuple[int, int] | None:
    """Find the longest prefix match in RATE_LIMITS."""
    best: tuple[int, int] | None = None
    best_len = -1
    for prefix, limit in RATE_LIMITS.items():
        if path.startswith(prefix) and len(prefix) > best_len:
            best = limit
            best_len = len(prefix)
    return best


class SecurityMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # Mark UI activity for adaptive heartbeat. Skip background partials
        # (those auto-refresh every 30s and would defeat idle detection).
        path = request.url.path
        is_background = (
            path.startswith("/partials/")
            or path == "/api/backup/status"
            or path.startswith("/api/heartbeat")
        )
        if not is_background:
            try:
                from app import homebase
                homebase.mark_ui_activity()
            except Exception:
                pass

        # 1. Method check
        if request.method in BLOCKED_METHODS:
            return JSONResponse(
                {"error": f"method {request.method} not allowed"},
                status_code=405,
            )

        # 2. Host header check -- strip port, compare against allowed set.
        #    A request that names no host is refused too (a browser
        #    always sends one), and after the name only a port may follow
        host_header = request.headers.get("host", "").strip().lower()
        if host_header.startswith("["):
            host_name, _, after = host_header.partition("]")
            host_name += "]"
            host_port = after[1:] if after.startswith(":") else ("" if not after else "-")
        else:
            host_name, _, host_port = host_header.partition(":")
        if not (host_name in ALLOWED_HOSTS and (host_port == "" or (host_port.isascii() and host_port.isdigit()))):
            return JSONResponse(
                {"error": "host not allowed; this console is localhost-only"},
                status_code=403,
            )

        # 3. Body size cap -- only enforceable via Content-Length. The doors
        #    a file comes in by (FILE_DOORS) are exempt.
        cl = request.headers.get("content-length")
        _cap = SEALED_DOOR_BYTES if request.url.path in SEALED_DOORS else MAX_BODY_BYTES
        if (cl and cl.isdigit() and int(cl) > _cap
                and FILE_DOORS.fullmatch(request.url.path) is None):
            return JSONResponse(
                {"error": f"request body exceeds {_cap} bytes"},
                status_code=413,
            )

        # 4. Rate limiting for POST/PUT/DELETE on /api/* endpoints
        if request.method in {"POST", "PUT", "DELETE"}:
            # Media ingest + voice turns are legitimate heavy
            # traffic (a 3-hour movie, a 12-hour session) — never throttled.
            # Brute-force protection on everything else stands untouched.
            if request.url.path.startswith(("/api/library/ingest", "/api/lite/turn", "/api/media")) \
                    or request.url.path.endswith("/replace_content"):
                return await call_next(request)
            limit = _matching_limit(request.url.path)
            if limit is not None:
                max_calls, window_s = limit
                if not _rate_buckets.check(request.url.path, max_calls, window_s):
                    return JSONResponse(
                        {
                            "error": "rate limit exceeded",
                            "endpoint": request.url.path,
                            "limit": f"{max_calls} per {window_s}s",
                        },
                        status_code=429,
                    )

        # All checks passed -- proceed
        response = await call_next(request)

        # Security headers on the way out. A route that sends a tighter
        # policy of its own (a Library artifact) keeps it.
        if "content-security-policy" not in response.headers:
            try:
                from app import sec_tools
                _airgap = sec_tools.airgap_on()
            except Exception:
                _airgap = True                 # cannot tell: the strict one
            response.headers["Content-Security-Policy"] = page_policy(
                _airgap, response.headers.get("content-type", "").startswith("text/html"))
        response.headers["X-Content-Type-Options"] = "nosniff"
        # SAMEORIGIN, not DENY. DENY blocks the iframe used by
        # the Library PDF viewer (/library/{id}/content loaded into
        # <iframe src=...>). SAMEORIGIN still prevents external sites
        # from framing our pages (clickjacking protection intact) but
        # allows our own pages to frame their own resources. The
        # threat-model trade-off: clickjacking from same-origin requires
        # the attacker to already have RCE on 127.0.0.1, in which case
        # iframe protection is the least of our concerns.
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(self), camera=(self)"
        return response
