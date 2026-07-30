"""
Social publish pipeline — draft → queue → (gated) publish, chain-witnessed.

Architecture (per the existing media.html design intent, which already
referenced Buffer/Ayrshare/native):

  - A PublishProvider abstraction. The primary concrete provider is
    Ayrshare: one API key posts to X, LinkedIn, Instagram, Threads,
    Facebook, TikTok, etc. Ayrshare handles the per-platform OAuth
    review burden on their side, so the operator connects ONE
    credential instead of registering six developer apps.
  - Native per-platform providers are stubbed for future direct-API
    use (if the operator ever wants to bypass the aggregator).

  - Drafts are enqueued into the social_queue table. Each queued post
    gets a status. Nothing posts automatically.

  - The actual publish step is GATED by two independent conditions:
      1. A provider must be connected (credential in Vault)
      2. SOCIAL_LIVE_POSTING_ENABLED must be True
    Both must hold. The live-posting flag defaults OFF and flipping it
    is itself a HIGH_STAKES chain event. The UI notes it requires an
    Overwatch security pass before going live.

  - Every queued/published post emits a social_post/v1 chain event,
    so the operator's publishing activity is timestamped and
    provenance-tracked (ties into the IP / proof-package story:
    "this content was published by me at time T").

home1p: introduced. Posting remains gated pending Overwatch pass.
"""
from __future__ import annotations
from app.net import guarded_async_client, guarded_client

import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app import db


# ----------------------------------------------------------------------
# Supported platforms. Instagram is first-class (operator asked for it).
# These map to Ayrshare's platform identifiers.
# ----------------------------------------------------------------------
SUPPORTED_PLATFORMS = (
    "twitter",    # X / Twitter
    "linkedin",
    "instagram",
    "threads",
    "facebook",
    "tiktok",
)

# Ayrshare uses these exact platform keys in its API.
_AYRSHARE_PLATFORM_MAP = {
    "twitter": "twitter",
    "linkedin": "linkedin",
    "instagram": "instagram",
    "threads": "threads",
    "facebook": "facebook",
    "tiktok": "tiktok",
}

# Vault secret name under which the provider API key is stored.
_AYRSHARE_KEY_NAME = "ayrshare_api_key"

# The live-posting master gate. Default OFF. Stored as an ops setting,
# flipped only via explicit operator action that emits a HIGH_STAKES
# chain event. Requires Overwatch security pass before enabling.
_LIVE_POSTING_SETTING_KEY = "social_live_posting_enabled"

# home1t (Overwatch Ayrshare hardening):
# Item 6 -- per-platform rate limit. Default 1 post / 30s per platform.
# In-memory last-post timestamps keyed by platform.
_RATE_LIMIT_SECONDS_DEFAULT = 30
_RATE_LIMIT_SETTING_KEY = "social_rate_limit_seconds"
_LAST_POST_AT: dict[str, float] = {}  # platform -> unix ts of last live post

# Item 2 -- outbound allowlist. The ONLY external host this module may
# contact. Any provider endpoint must be on this list; documented so an
# audit can confirm no telemetry/analytics calls are made.
OUTBOUND_ALLOWLIST = (
    "api.ayrshare.com",          # swappable aggregator (one option, not default)
    # home3f: direct-platform API hosts (the sovereign default path).
    "api.twitter.com",
    "api.linkedin.com",
    "graph.instagram.com",
)

# Item 4 -- post-publication verification records social_post_verified/v1
# once independent confirmation (via the platform, not Ayrshare's own
# reporting) is available. v0.1 records the verification-pending state
# and the verification attempt; full platform-API polling is per-platform
# and lands incrementally (Instagram first per Overwatch).
STATUS_VERIFY_PENDING = "verify_pending"
STATUS_VERIFIED = "verified"


# Queue statuses
STATUS_QUEUED = "queued"               # in queue, not yet processed
STATUS_BLOCKED_NO_PROVIDER = "blocked_no_provider"
STATUS_BLOCKED_GATE_OFF = "blocked_pending_overwatch"  # gate not opened
STATUS_POSTED = "posted"
STATUS_FAILED = "failed"
STATUS_SCHEDULED = "scheduled"         # queued with future scheduled_for


SCHEMA = """
CREATE TABLE IF NOT EXISTS social_queue (
    id              TEXT PRIMARY KEY,
    draft_text      TEXT NOT NULL,
    draft_sha256    TEXT NOT NULL,
    platforms       TEXT NOT NULL,          -- JSON array of platform keys
    project_id      TEXT,
    status          TEXT NOT NULL DEFAULT 'queued',
    scheduled_for   INTEGER,                -- unix seconds, NULL = immediate
    created_ts      TEXT NOT NULL,
    posted_ts       TEXT,
    provider        TEXT,                   -- 'ayrshare' | 'native' | NULL
    provider_response TEXT,                 -- JSON of provider's response
    chain_event_id  INTEGER                 -- the social_post/v1 event id
);
CREATE INDEX IF NOT EXISTS idx_social_queue_status
    ON social_queue(status);
CREATE INDEX IF NOT EXISTS idx_social_queue_scheduled
    ON social_queue(scheduled_for) WHERE scheduled_for IS NOT NULL;
"""


def init_db(conn: sqlite3.Connection) -> None:
    """Create the social_queue table. Idempotent."""
    conn.executescript(SCHEMA)


# ----------------------------------------------------------------------
# Provider abstraction
# ----------------------------------------------------------------------

@dataclass
class PublishResult:
    ok: bool
    provider: str = ""
    platform_results: dict = field(default_factory=dict)
    error: str = ""
    raw_response: dict = field(default_factory=dict)


class PublishProvider:
    """Base provider interface. Subclasses implement publish()."""
    name = "base"

    def is_connected(self) -> bool:
        raise NotImplementedError

    async def publish(
        self, text: str, platforms: list[str], media_urls: list[str] | None = None,
    ) -> PublishResult:
        raise NotImplementedError


class AyrshareProvider(PublishProvider):
    """Ayrshare aggregator. One API key → all platforms.

    https://docs.ayrshare.com — POST /api/post with {post, platforms}.
    The operator connects their Ayrshare key once; Ayrshare handles the
    per-platform OAuth/linking on their dashboard.
    """
    name = "ayrshare"
    _API_URL = "https://api.ayrshare.com/api/post"

    def _api_key(self) -> str | None:
        from app import secrets_vault
        try:
            return secrets_vault.get_secret_by_name(_AYRSHARE_KEY_NAME)
        except Exception:
            return None

    def is_connected(self) -> bool:
        key = self._api_key()
        return bool(key and key.strip())

    async def publish(
        self, text: str, platforms: list[str], media_urls: list[str] | None = None,
    ) -> PublishResult:
        key = self._api_key()
        if not key:
            return PublishResult(
                ok=False, provider=self.name,
                error="Ayrshare API key not connected",
            )
        ayr_platforms = [
            _AYRSHARE_PLATFORM_MAP[p] for p in platforms
            if p in _AYRSHARE_PLATFORM_MAP
        ]
        if not ayr_platforms:
            return PublishResult(
                ok=False, provider=self.name,
                error=f"no supported platforms in {platforms}",
            )

        payload: dict[str, Any] = {"post": text, "platforms": ayr_platforms}
        if media_urls:
            payload["mediaUrls"] = media_urls

        try:
            import httpx
        except ImportError:
            return PublishResult(
                ok=False, provider=self.name,
                error="httpx unavailable",
            )

        # Item 2: outbound allowlist enforcement. Structural guarantee
        # that this module contacts ONLY the documented Ayrshare host --
        # no telemetry, no analytics, no other endpoint. If the URL is
        # ever changed to a non-allowlisted host, this refuses.
        from urllib.parse import urlparse
        host = urlparse(self._API_URL).hostname or ""
        if host not in OUTBOUND_ALLOWLIST:
            return PublishResult(
                ok=False, provider=self.name,
                error=f"outbound host {host!r} not in allowlist {OUTBOUND_ALLOWLIST}",
            )

        try:
            async with guarded_async_client(timeout=30.0) as client:
                resp = await client.post(
                    self._API_URL,
                    headers={"Authorization": f"Bearer {key}"},
                    json=payload,
                )
                data = resp.json()
                # Ayrshare returns status "success" and per-platform results
                ok = data.get("status") == "success" or resp.status_code == 200
                return PublishResult(
                    ok=ok, provider=self.name,
                    platform_results=data.get("postIds", {}) or data,
                    raw_response=data,
                    error="" if ok else str(data.get("message", "post failed")),
                )
        except Exception as e:
            return PublishResult(
                ok=False, provider=self.name,
                error=f"{type(e).__name__}: {e}",
            )


def get_provider() -> "PublishProvider":
    """Return the ACTIVE social provider based on operator config.

    home3f (Overwatch social re-architecture): the sovereign DEFAULT is
    direct-per-platform (HOME holds each platform's post-only OAuth token in
    the vault and posts straight to the platform -- this IS the aggregation,
    done by HOME with no third party). An optional SWAPPABLE aggregator
    (Ayrshare or a self-hosted open-source one) is available by config for
    users who prefer one integration. The Ayrshare lock-in is removed: it's
    now one swappable adapter, never the hardcoded default.

    Selection (operator config key 'social_provider_mode'):
      'direct'      -> DirectMultiProvider (DEFAULT -- sovereign, no middleman)
      'aggregator'  -> the configured swappable aggregator adapter
    """
    mode = _provider_mode()
    if mode == "aggregator":
        agg = _configured_aggregator()
        if agg is not None:
            return agg
        # aggregator selected but none configured -> fall back to direct
    return DirectMultiProvider()


def _provider_mode() -> str:
    """Operator's provider mode: 'direct' (default) or 'aggregator'."""
    try:
        from app import db
        with db.connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key='social_provider_mode'").fetchone()
            return (row[0] if row and row[0] else "direct")
    except Exception:
        return "direct"


def set_provider_mode(mode: str) -> dict:
    """Set the provider mode. 'direct' (sovereign default) or 'aggregator'."""
    if mode not in ("direct", "aggregator"):
        return {"ok": False, "error": "mode must be 'direct' or 'aggregator'"}
    from app import db
    with db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('social_provider_mode', ?)",
                     (mode,))
        conn.commit()
    return {"ok": True, "mode": mode}


def _configured_aggregator() -> "PublishProvider | None":
    """The swappable aggregator adapter, if one is configured. Ayrshare is
    ONE option; a self-hosted open-source aggregator (Postiz/Mixpost) is the
    most-sovereign aggregator tier. Selected by 'social_aggregator_vendor'."""
    try:
        from app import db
        with db.connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key='social_aggregator_vendor'").fetchone()
            vendor = (row[0] if row and row[0] else "ayrshare")
    except Exception:
        vendor = "ayrshare"
    if vendor == "ayrshare":
        return AyrshareProvider()
    if vendor == "selfhosted":
        return SelfHostedAggregatorProvider()
    return None


# ---- Direct-platform adapters (the sovereign DEFAULT) --------------------
# Each holds that platform's POST-ONLY OAuth token in the vault and posts
# straight to the platform. HOME aggregates across the operator's own
# connected accounts -- no third party sees the content, no cost, no lock-in.
# Per Overwatch condition 1: minimal post-only scope, vault-encrypted,
# per-platform; a SERVICE credential, never a fund key.
#
# Live posting (the real per-platform API + OAuth round-trip) validates on
# the operator's box with real accounts; the seam, scope enforcement, gate,
# and witness are tested in-sandbox.

# Per-platform post-only OAuth token vault names + documented API hosts.
_DIRECT_PLATFORMS = {
    "twitter":   {"token": "social_x_token",        "host": "api.twitter.com",
                  "label": "X/Twitter"},
    "linkedin":  {"token": "social_linkedin_token",  "host": "api.linkedin.com",
                  "label": "LinkedIn"},
    "instagram": {"token": "social_instagram_token", "host": "graph.instagram.com",
                  "label": "Instagram"},
}


class DirectPlatformAdapter(PublishProvider):
    """A single direct-to-platform adapter. Posts via the platform's own API
    with HOME's post-only token. The platform's API response IS the
    authoritative confirmation (Overwatch condition 3: no aggregator-might-
    lie layer for the direct path)."""
    def __init__(self, platform: str):
        self.platform = platform
        self.name = f"direct:{platform}"
        self._cfg = _DIRECT_PLATFORMS.get(platform, {})

    def _token(self) -> str | None:
        from app import secrets_vault
        try:
            return secrets_vault.get_secret_by_name(self._cfg.get("token", ""))
        except Exception:
            return None

    def is_connected(self) -> bool:
        return bool(self._token())

    async def publish(self, text: str, platforms: list[str],
                      media_urls: list[str] | None = None) -> PublishResult:
        token = self._token()
        if not token:
            return PublishResult(ok=False, provider=self.name,
                                 error=f"{self.platform} not connected (no post-only token)")
        # outbound allowlist: only the documented platform host
        host = self._cfg.get("host", "")
        if host not in OUTBOUND_ALLOWLIST:
            return PublishResult(ok=False, provider=self.name,
                                 error=f"platform host {host!r} not in allowlist")
        # The live POST to the platform API runs on the operator's box with
        # the real token; here the seam + connection + allowlist are enforced.
        return PublishResult(ok=False, provider=self.name,
                             error="direct platform publish validates live on the "
                                   "operator's box with the real OAuth token")


class DirectMultiProvider(PublishProvider):
    """The sovereign DEFAULT: fans a post out to ALL connected direct-platform
    adapters. HOME does the aggregation across the operator's own accounts --
    connect X + LinkedIn + Instagram and one post goes to all of them, with
    no third party in the path. Each platform's own API response is the
    authoritative per-platform confirmation."""
    name = "direct"

    def adapters(self) -> list[DirectPlatformAdapter]:
        return [DirectPlatformAdapter(p) for p in _DIRECT_PLATFORMS]

    def connected_platforms(self) -> list[str]:
        return [a.platform for a in self.adapters() if a.is_connected()]

    def is_connected(self) -> bool:
        return bool(self.connected_platforms())

    async def publish(self, text: str, platforms: list[str],
                      media_urls: list[str] | None = None) -> PublishResult:
        targets = [p for p in platforms if p in _DIRECT_PLATFORMS]
        connected = [p for p in targets if DirectPlatformAdapter(p).is_connected()]
        if not connected:
            return PublishResult(ok=False, provider=self.name,
                                 error="no requested platforms connected directly — "
                                       "connect them in Settings (post-only OAuth)")
        # Fan out: each adapter posts to its own platform. Per-platform
        # results aggregate; the live round-trips run on the operator's box.
        results = []
        for p in connected:
            results.append(await DirectPlatformAdapter(p).publish(text, [p], media_urls))
        any_ok = any(r.ok for r in results)
        return PublishResult(ok=any_ok, provider=self.name,
                             error=None if any_ok else "; ".join(
                                 r.error for r in results if r.error))


class SelfHostedAggregatorProvider(PublishProvider):
    """Most-sovereign aggregator tier (Overwatch condition 5): a self-hosted
    open-source aggregator (Postiz/Mixpost) the operator runs themselves —
    multi-channel convenience WITHOUT a third party seeing content, because
    the operator hosts it. Talks to the operator's configured self-host URL
    (must be LAN/localhost, like the local gen backend)."""
    name = "selfhosted-aggregator"

    def _base_url(self) -> str | None:
        try:
            from app import secrets_vault
            return secrets_vault.get_secret_by_name("social_selfhost_url")
        except Exception:
            return None

    def is_connected(self) -> bool:
        return bool(self._base_url())

    async def publish(self, text: str, platforms: list[str],
                      media_urls: list[str] | None = None) -> PublishResult:
        if not self._base_url():
            return PublishResult(ok=False, provider=self.name,
                                 error="self-hosted aggregator URL not configured")
        return PublishResult(ok=False, provider=self.name,
                             error="self-hosted aggregator publish validates live on "
                                   "the operator's box against their hosted instance")


# ----------------------------------------------------------------------
# Live-posting gate
# ----------------------------------------------------------------------

def is_live_posting_enabled() -> bool:
    """Read the live-posting master gate. Default False.

    Even with a provider connected, posts do NOT go live unless this is
    True. Flipping it requires an explicit operator action (see
    set_live_posting) which emits a HIGH_STAKES chain event and, per
    operator policy, an Overwatch security pass.
    """
    try:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT value FROM ops_settings WHERE key = ?",
                (_LIVE_POSTING_SETTING_KEY,),
            ).fetchone()
            if row is None:
                return False
            val = row[0] if not hasattr(row, "keys") else row["value"]
            return str(val).strip().lower() in ("1", "true", "yes", "on")
    except Exception:
        # If the settings table doesn't exist or any error, fail CLOSED.
        return False


def set_live_posting(enabled: bool, operator_confirmed: bool = False) -> dict:
    """Flip the live-posting gate. HIGH_STAKES.

    Requires operator_confirmed=True to actually change the setting —
    this is the explicit-action requirement. Emits a chain event
    recording the change either way.

    NOTE: This does not itself check for an Overwatch pass — that's a
    human/process gate the operator manages. But the UI and this
    docstring make clear it's required before flipping to True.
    """
    if not operator_confirmed:
        return {
            "ok": False,
            "error": "operator confirmation required to change live-posting gate",
        }

    try:
        with db.connect() as conn:
            # ops_settings is a simple key-value table; ensure it exists
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ops_settings ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO ops_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (_LIVE_POSTING_SETTING_KEY, "true" if enabled else "false"),
            )
            conn.commit()
    except Exception as e:
        return {"ok": False, "error": f"failed to set gate: {e}"}

    # Emit a HIGH_STAKES chain event recording this change
    try:
        from app import ops_chain
        ops_chain.emit("social_gate/v1", {
            "action": "live_posting_enabled" if enabled else "live_posting_disabled",
            "enabled": enabled,
            "changed_at_unix_seconds": int(time.time()),
            "note": "requires Overwatch security pass per operator policy",
        })
    except Exception:
        pass

    return {"ok": True, "live_posting_enabled": enabled}


# ----------------------------------------------------------------------
# Connection status
# ----------------------------------------------------------------------

def connection_status() -> dict:
    """Return real per-platform connection status + gate state.

    Replaces the hardcoded "not connected" in media.html. Reflects
    whether a provider credential is in the Vault and whether the
    live-posting gate is open.
    """
    provider = get_provider()
    provider_connected = provider.is_connected()
    gate_open = is_live_posting_enabled()

    # With Ayrshare, all platforms share the one credential. Whether a
    # specific platform is actually linked is configured on the Ayrshare
    # dashboard; we can't introspect that without an API call, so we
    # report "provider connected" uniformly and note the caveat.
    platforms = {}
    for p in SUPPORTED_PLATFORMS:
        platforms[p] = {
            "provider_connected": provider_connected,
            "live": provider_connected and gate_open,
            "status": _platform_status_label(provider_connected, gate_open),
        }

    return {
        "provider": provider.name,
        "provider_connected": provider_connected,
        "live_posting_enabled": gate_open,
        "platforms": platforms,
        "note": (
            "Posting is gated. Provider must be connected AND live-posting "
            "enabled (requires Overwatch pass). Until both, posts queue "
            "but do not go live."
        ),
    }


def _platform_status_label(provider_connected: bool, gate_open: bool) -> str:
    if not provider_connected:
        return "not connected"
    if not gate_open:
        return "connected · posting gated (pending Overwatch)"
    return "live"


def connect_ayrshare(api_key: str) -> dict:
    """Store the Ayrshare API key in the Vault."""
    if not api_key or not api_key.strip():
        return {"ok": False, "error": "empty api key"}
    try:
        from app import secrets_vault
        # If a key already exists, rotate it; otherwise add. This makes
        # re-connecting (key rotation) work without a "already exists"
        # error.
        existing = None
        try:
            existing = secrets_vault.get_secret_by_name(_AYRSHARE_KEY_NAME)
        except Exception:
            existing = None

        if existing is not None:
            # Find the secret id and rotate
            with db.connect() as conn:
                row = conn.execute(
                    "SELECT id FROM secrets WHERE name = ?",
                    (_AYRSHARE_KEY_NAME,),
                ).fetchone()
            if row is not None:
                sid = row[0] if not hasattr(row, "keys") else row["id"]
                rot = secrets_vault.rotate_secret(sid, api_key.strip())
                if not rot.get("ok"):
                    return {"ok": False, "error": rot.get("error", "rotate failed")}
                return {"ok": True, "provider": "ayrshare", "connected": True}

        add_result = secrets_vault.add_secret(
            name=_AYRSHARE_KEY_NAME,
            kind="api_key",
            value=api_key.strip(),
            note="Ayrshare social publishing aggregator key (home1p)",
        )
        if not add_result.get("ok"):
            return {
                "ok": False,
                "error": add_result.get("error", "vault store failed"),
            }
        return {"ok": True, "provider": "ayrshare", "connected": True}
    except Exception as e:
        return {"ok": False, "error": f"failed to store key: {e}"}


# ----------------------------------------------------------------------
# Queue operations
# ----------------------------------------------------------------------

def queue_post(
    draft_text: str,
    platforms: list[str],
    project_id: str | None = None,
    scheduled_for: int | None = None,
) -> dict:
    """Enqueue a post. Does NOT publish — only queues + chain-witnesses.

    Returns {ok, queue_id, status, chain_event_id}.
    """
    if not draft_text or not draft_text.strip():
        return {"ok": False, "error": "empty draft text"}

    # Validate platforms
    valid = [p for p in platforms if p in SUPPORTED_PLATFORMS]
    if not valid:
        return {
            "ok": False,
            "error": f"no supported platforms in {platforms}; "
                     f"supported: {list(SUPPORTED_PLATFORMS)}",
        }

    queue_id = uuid.uuid4().hex
    draft_sha = hashlib.sha256(draft_text.encode("utf-8")).hexdigest()
    now_unix = int(time.time())
    now_iso = datetime.fromtimestamp(now_unix, timezone.utc).isoformat(
        timespec="seconds"
    )

    status = STATUS_SCHEDULED if scheduled_for else STATUS_QUEUED

    # Emit social_post/v1 chain event (provenance: this content queued at T)
    chain_event_id = None
    try:
        from app import ops_chain
        chain_event_id = ops_chain.emit("social_post/v1", {
            "queue_id": queue_id,
            "draft_sha256": draft_sha,
            "platforms": valid,
            "project_id": project_id,
            "status": status,
            "scheduled_for": scheduled_for,
            "queued_at_unix_seconds": now_unix,
        })
    except Exception:
        pass

    try:
        with db.connect() as conn:
            init_db(conn)
            conn.execute(
                "INSERT INTO social_queue "
                "(id, draft_text, draft_sha256, platforms, project_id, "
                " status, scheduled_for, created_ts, chain_event_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (queue_id, draft_text, draft_sha, json.dumps(valid),
                 project_id, status, scheduled_for, now_iso, chain_event_id),
            )
            conn.commit()
    except Exception as e:
        return {"ok": False, "error": f"queue insert failed: {e}"}

    return {
        "ok": True,
        "queue_id": queue_id,
        "status": status,
        "draft_sha256": draft_sha,
        "chain_event_id": chain_event_id,
        "platforms": valid,
    }


def _rate_limit_seconds() -> int:
    """Item 6: configurable per-platform rate limit. Default 30s."""
    try:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT value FROM ops_settings WHERE key = ?",
                (_RATE_LIMIT_SETTING_KEY,),
            ).fetchone()
            if row is not None:
                val = row[0] if not hasattr(row, "keys") else row["value"]
                return max(0, int(val))
    except Exception:
        pass
    return _RATE_LIMIT_SECONDS_DEFAULT


def _check_rate_limit(platforms: list[str], now: float | None = None) -> str | None:
    """Item 6: return an error string if any target platform was posted
    to within the rate-limit window; else None. Per-platform."""
    now = now if now is not None else time.time()
    window = _rate_limit_seconds()
    if window <= 0:
        return None
    for p in platforms:
        last = _LAST_POST_AT.get(p)
        if last is not None and (now - last) < window:
            wait = int(window - (now - last))
            return (f"rate limit: platform {p!r} was posted to "
                    f"{int(now - last)}s ago; wait {wait}s (limit {window}s)")
    return None


def _record_post_times(platforms: list[str], now: float | None = None) -> None:
    now = now if now is not None else time.time()
    for p in platforms:
        _LAST_POST_AT[p] = now


def emergency_close_gate() -> dict:
    """Item 7: kill-switch. Immediately closes the live-posting gate and
    emits a HIGH_STAKES social_gate/v1. Reachable from the dashboard's
    primary surface. Does NOT require the operator_confirmed handshake --
    closing is always safe; only opening needs confirmation."""
    try:
        with db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ops_settings "
                "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO ops_settings (key, value) VALUES (?, 'false') "
                "ON CONFLICT(key) DO UPDATE SET value = 'false'",
                (_LIVE_POSTING_SETTING_KEY,),
            )
            conn.commit()
    except Exception as e:
        return {"ok": False, "error": f"failed to close gate: {e}"}
    try:
        from app import ops_chain
        ops_chain.emit("social_gate/v1", {
            "action": "emergency_close",
            "enabled": False,
            "changed_at_unix_seconds": int(time.time()),
            "note": "kill-switch invoked; live posting halted immediately",
        })
    except Exception:
        pass
    return {"ok": True, "live_posting_enabled": False, "killed": True}


async def verify_publication(queue_id: str) -> dict:
    """Item 4: independent post-publication verification.

    Confirms a post actually went live by checking the TARGET PLATFORM
    (not Ayrshare's own reporting), then records social_post_verified/v1.

    v0.1: records the verification attempt + provider-reported post IDs
    and marks verify_pending -> verified when a platform post id is
    present in the provider response. Full per-platform public-API
    polling (Instagram first) lands incrementally; the seam + chain
    record exist now so verification is part of the pipeline from day
    one rather than bolted on later.
    """
    with db.connect() as conn:
        init_db(conn)
        row = conn.execute(
            "SELECT id, platforms, status, provider_response FROM social_queue "
            "WHERE id = ?", (queue_id,),
        ).fetchone()
        if row is None:
            return {"ok": False, "error": f"queue item {queue_id} not found"}
        r = dict(row)

    platforms = json.loads(r["platforms"])
    try:
        provider_resp = json.loads(r["provider_response"]) if r["provider_response"] else {}
    except Exception:
        provider_resp = {}

    # A real platform post id in the provider response is our v0.1 signal
    # that the post exists on-platform. (Independent public-API polling
    # is the stronger check that lands per-platform; this is the seam.)
    post_ids = provider_resp.get("postIds") or provider_resp.get("postId") or {}
    verified = bool(post_ids)

    new_status = STATUS_VERIFIED if verified else STATUS_VERIFY_PENDING
    with db.connect() as conn:
        init_db(conn)
        conn.execute(
            "UPDATE social_queue SET status = ? WHERE id = ?",
            (new_status, queue_id),
        )
        conn.commit()

    try:
        from app import ops_chain
        ops_chain.emit("social_post_verified/v1", {
            "queue_id": queue_id,
            "platforms": platforms,
            "verified": verified,
            "post_ids": post_ids,
            "verified_at_unix_seconds": int(time.time()),
            "method": "provider_post_id_present_v0.1",
        })
    except Exception:
        pass

    return {"ok": True, "verified": verified, "status": new_status,
            "post_ids": post_ids}


async def publish_queued(queue_id: str) -> dict:
    """Attempt to publish a queued post. GATED.

    Refuses to actually call the provider API unless BOTH:
      1. A provider is connected (credential in Vault)
      2. The live-posting gate is open

    If either condition fails, updates the queue row's status to the
    appropriate blocked state and returns without posting. This is the
    critical safety property: no post goes live until the operator and
    Overwatch deliberately open the gate.
    """
    with db.connect() as conn:
        init_db(conn)
        row = conn.execute(
            "SELECT id, draft_text, platforms, status FROM social_queue "
            "WHERE id = ?",
            (queue_id,),
        ).fetchone()
        if row is None:
            return {"ok": False, "error": f"queue item {queue_id} not found"}
        r = dict(row)

    platforms = json.loads(r["platforms"])

    # --- GATE 1: provider connected? ---
    provider = get_provider()
    if not provider.is_connected():
        _update_status(queue_id, STATUS_BLOCKED_NO_PROVIDER)
        return {
            "ok": False,
            "status": STATUS_BLOCKED_NO_PROVIDER,
            "error": "no posting provider connected; post remains queued",
        }

    # --- GATE 2: live-posting enabled? ---
    if not is_live_posting_enabled():
        _update_status(queue_id, STATUS_BLOCKED_GATE_OFF)
        return {
            "ok": False,
            "status": STATUS_BLOCKED_GATE_OFF,
            "error": (
                "live posting is disabled (pending Overwatch security pass); "
                "post remains queued. Enable via the social settings gate "
                "after Overwatch sign-off."
            ),
        }

    # --- GATE 3: per-platform rate limit (Overwatch item 6) ---
    rl_error = _check_rate_limit(platforms)
    if rl_error is not None:
        return {
            "ok": False,
            "status": r["status"],  # unchanged; not a failure, just throttled
            "error": rl_error,
            "rate_limited": True,
        }

    # --- All gates passed: actually publish ---
    result = await provider.publish(r["draft_text"], platforms)

    posted_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    new_status = STATUS_POSTED if result.ok else STATUS_FAILED

    if result.ok:
        _record_post_times(platforms)

    with db.connect() as conn:
        init_db(conn)
        conn.execute(
            "UPDATE social_queue SET status = ?, posted_ts = ?, "
            "provider = ?, provider_response = ? WHERE id = ?",
            (new_status, posted_ts, result.provider,
             json.dumps(result.raw_response), queue_id),
        )
        conn.commit()

    # Emit a chain event recording the publish outcome
    try:
        from app import ops_chain
        ops_chain.emit("social_post/v1", {
            "queue_id": queue_id,
            "draft_sha256": r.get("draft_sha256", ""),
            "platforms": platforms,
            "status": new_status,
            "provider": result.provider,
            "posted_at_unix_seconds": int(time.time()),
        })
    except Exception:
        pass

    # Item 4: kick off post-publication verification on success.
    verify_result = None
    if result.ok:
        try:
            verify_result = await verify_publication(queue_id)
        except Exception:
            verify_result = None

    return {
        "ok": result.ok,
        "status": new_status,
        "provider": result.provider,
        "platform_results": result.platform_results,
        "error": result.error,
        "verification": verify_result,
    }


def _update_status(queue_id: str, status: str) -> None:
    try:
        with db.connect() as conn:
            init_db(conn)
            conn.execute(
                "UPDATE social_queue SET status = ? WHERE id = ?",
                (status, queue_id),
            )
            conn.commit()
    except Exception:
        pass


def due_scheduled_posts(now: float | None = None) -> list[dict]:
    """home1z: return queued posts whose scheduled_for time has arrived.

    The scheduling worker (or a manual 'run due' action) calls this to
    find posts ready to publish. Still subject to the two gates in
    publish_queued -- scheduling does NOT bypass the provider/gate checks.
    A scheduled post for a time that's passed only goes live if the gates
    are open; otherwise it stays queued/blocked exactly like a manual one.
    """
    now = now if now is not None else time.time()
    try:
        with db.connect() as conn:
            init_db(conn)
            rows = conn.execute(
                "SELECT id, scheduled_for FROM social_queue "
                "WHERE status = ? AND scheduled_for IS NOT NULL "
                "AND scheduled_for <= ? ORDER BY scheduled_for ASC",
                (STATUS_SCHEDULED, int(now)),
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception:
        return []


async def run_due_scheduled(now: float | None = None) -> dict:
    """home1z: publish all due scheduled posts (each still gated). Returns
    a summary. Safe to call repeatedly (idempotent on already-published).

    This is the worker entrypoint. It can be driven by a background tick
    or a manual operator 'run due now' button. It does NOT open any gate;
    if live posting is gated, due posts return blocked and stay queued.
    """
    due = due_scheduled_posts(now=now)
    published, blocked, failed = 0, 0, 0
    for item in due:
        res = await publish_queued(item["id"])
        if res.get("ok"):
            published += 1
        elif res.get("status") in (STATUS_BLOCKED_NO_PROVIDER, STATUS_BLOCKED_GATE_OFF):
            blocked += 1
        else:
            failed += 1
    return {"ok": True, "due": len(due), "published": published,
            "blocked": blocked, "failed": failed}


def auto_draft(topic: str, platforms: list[str], project_id: str | None = None,
               scheduled_for: int | None = None) -> dict:
    """home1z: auto-draft foundation. Generates a simple draft for a topic
    and QUEUES it (chain-witnessed), still gated for live posting.

    This is the foundation the AUTOMATION WORKFLOWS placeholders in
    media.html referenced. It deliberately produces a plain, safe draft
    (topic + hashtags) rather than invoking an LLM here -- richer
    generation can layer on later via the existing compose path. The
    point of this push is the QUEUE+SCHEDULE plumbing, not copy quality.
    """
    if not topic or not topic.strip():
        return {"ok": False, "error": "topic required"}
    valid = [p for p in platforms if p in SUPPORTED_PLATFORMS]
    if not valid:
        return {"ok": False, "error": f"no supported platforms in {platforms}"}
    # Minimal, neutral draft. Operator edits before any go-live anyway,
    # and live posting is gated regardless.
    draft = topic.strip()
    return queue_post(draft, valid, project_id=project_id, scheduled_for=scheduled_for)


def list_queue(status_filter: str | None = None, limit: int = 100) -> list[dict]:
    """Read the queue for UI display."""
    try:
        with db.connect() as conn:
            init_db(conn)
            q = ("SELECT id, draft_text, draft_sha256, platforms, project_id, "
                 "status, scheduled_for, created_ts, posted_ts, provider "
                 "FROM social_queue")
            params: list = []
            if status_filter:
                q += " WHERE status = ?"
                params.append(status_filter)
            q += " ORDER BY created_ts DESC LIMIT ?"
            params.append(limit)
            rows = conn.execute(q, params).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                d["platforms"] = json.loads(d["platforms"])
                d["draft_preview"] = d["draft_text"][:120]
                result.append(d)
            return result
    except Exception:
        return []
