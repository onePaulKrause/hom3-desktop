"""
Security middleware for LLM Ops Console.

This is defense-in-depth on top of uvicorn binding to 127.0.0.1. Even if
someone binds to 0.0.0.0 or an attacker exploits a router to proxy requests,
these checks catch it.

Layers (in order):
  1. Host binding -- localhost/127.0.0.1 only (rejects external hostnames)
  2. Rate limiting -- per-endpoint buckets for expensive operations
  3. Request size cap -- refuse >1MB bodies
  4. Method whitelist -- no TRACE/CONNECT/etc
"""
from __future__ import annotations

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
        # v16: mark UI activity for adaptive heartbeat. Skip background partials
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

        # 2. Host header check -- strip port, compare against allowed set
        host_header = request.headers.get("host", "").lower()
        host_without_port = host_header.split(":")[0] if host_header else ""
        # Handle IPv6 brackets
        if host_without_port and not (
            host_without_port in ALLOWED_HOSTS
            or host_header.startswith("[::1]")
        ):
            return JSONResponse(
                {"error": "host not allowed; this console is localhost-only"},
                status_code=403,
            )

        # 3. Body size cap -- only enforceable via Content-Length. homev1h:
        #    media ingest and voice turns are EXEMPT (operator call: ingest
        #    is never size-restricted; the upload handler streams chunks
        #    straight to disk so RAM never holds the file either). The 1MB
        #    cap still guards every other endpoint.
        _uncapped = ("/api/library/ingest", "/api/library/{artifact_id}/replace_content", "/api/lite/turn", "/api/media")  # homev1n: includes the LEGACY ingest routes — the middleware cap was 413ing movies before the 128GB route code ever ran
        cl = request.headers.get("content-length")
        if (cl and cl.isdigit() and int(cl) > MAX_BODY_BYTES
                and not any(request.url.path.startswith(x) for x in _uncapped)):
            return JSONResponse(
                {"error": f"request body exceeds {MAX_BODY_BYTES} bytes"},
                status_code=413,
            )

        # 4. Rate limiting for POST/PUT/DELETE on /api/* endpoints
        if request.method in {"POST", "PUT", "DELETE"}:
            # homev1k: media ingest + voice turns are legitimate heavy
            # traffic (a 3-hour movie, a 12-hour session) — never throttled.
            # Brute-force protection on everything else stands untouched.
            if request.url.path.startswith(("/api/library/ingest", "/api/library/{artifact_id}/replace_content", "/api/lite/turn", "/api/media")):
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

        # Security headers on the way out. Content-Security-Policy is tuned
        # for our own HTMX + React-via-CDN pages; don't tighten without
        # testing Sandbox (uses unpkg) and screensaver (inline canvas JS).
        try:
            from app import sec_tools
            _airgap = sec_tools.airgap_on()
        except Exception:
            _airgap = False
        if _airgap:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "connect-src 'self' http://127.0.0.1:* http://localhost:*; "
                "img-src 'self' data: blob: http://127.0.0.1:* http://localhost:*; "
                "media-src 'self' data: blob: http://127.0.0.1:* http://localhost:*; "
                "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
                "style-src 'self' 'unsafe-inline'; font-src 'self' data:; frame-src 'self'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        # home1n: SAMEORIGIN, not DENY. DENY blocks the iframe used by
        # the Library PDF viewer (/library/{id}/content loaded into
        # <iframe src=...>). SAMEORIGIN still prevents external sites
        # from framing our pages (clickjacking protection intact) but
        # allows our own pages to frame their own resources. The
        # threat-model trade-off: clickjacking from same-origin requires
        # the attacker to already have RCE on 127.0.0.1, in which case
        # iframe protection is the least of our concerns.
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(self), camera=()"
        return response
