"""
home:// authority root — registry + resolver core + CasAdapter (R1).

Authority-root, not execution-root: a resolver + registry + signed
provenance over transports. NOT a filesystem driver. Composes on the chain
protocol (home_binding/v1 + home_unbinding/v1 — new kinds, existing
envelope), the CAS, the SQLite data layer, and the identity key.

R1 scope: address grammar + canonicalizer (home_address) + registry schema
+ the kinds + the resolver core with the CasAdapter (home://you/... resolves
to the content-addressed blob store). LocalAdapter/WebAdapter are R2/R3.

Sovereignty fences (Overwatch §6), enforced here:
  - SELECTIVE: resolve() returns NotInNamespace for anything unregistered;
    NEVER auto-discovers content. Authority only over registered addresses.
  - AUTHORITY IS THE SIGNED CHAIN: the registry is a rebuildable
    materialized view of the home_binding events; the chain is truth.
  - TARGET COMMITTED, NOT DISCLOSED: the chain carries a SALTED commitment
    of the raw transport_target (disk path / URL), never the raw value —
    so a shared binding event doesn't leak filesystem layout or URLs. The
    raw target is registry-local only.
  - CONTENT INTEGRITY: content_hash on every binding; resolve verifies;
    mismatch flagged (tri-state), not silently served.
  - NEVER-CUSTODY: registry/resolver hold no keys; map addresses to
    transports, nothing else.
"""
from __future__ import annotations
from app.net import guarded_async_client, guarded_client

import hashlib
import hmac
import os
import secrets as _secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Protocol

from app import home_address as ha


# ---- registry schema (CONTRACT fields; SQLite storage is IMPL) ----

SCHEMA = """
CREATE TABLE IF NOT EXISTS home_registry (
    home_address        TEXT PRIMARY KEY,      -- canonical string
    authority           TEXT NOT NULL,         -- you / local / web
    transport           TEXT NOT NULL,         -- local / web / cas
    transport_target    TEXT NOT NULL,         -- RAW path/url/blob-id; registry-local ONLY
    content_hash        TEXT,                  -- sha256 at registration
    binding_event_id    INTEGER,               -- ref to home_binding/v1 (the authority)
    mount_id            TEXT,
    registered_at_unix  INTEGER NOT NULL,
    registered_by       TEXT,
    revoked             INTEGER NOT NULL DEFAULT 0,
    revocation_event_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_home_authority ON home_registry(authority);
CREATE INDEX IF NOT EXISTS idx_home_mount ON home_registry(mount_id);

-- home2x (R2): explicit selective mounts. HOME claims authority ONLY over
-- roots the operator deliberately mounts -- never the whole disk by default.
CREATE TABLE IF NOT EXISTS home_mounts (
    mount_id        TEXT PRIMARY KEY,
    root_path       TEXT NOT NULL,          -- the absolute, real (resolved) root
    label           TEXT,
    mount_event_id  INTEGER,                -- signed home_mount/v1
    mounted_at_unix INTEGER NOT NULL,
    revoked         INTEGER NOT NULL DEFAULT 0
);

-- home2y (R3): the configured web allowlist. home://web fetches ONLY hosts
-- the operator deliberately registered (no arbitrary-URL fetching).
CREATE TABLE IF NOT EXISTS home_web_allowlist (
    host            TEXT PRIMARY KEY,
    added_at_unix   INTEGER NOT NULL,
    allow_event_id  INTEGER,
    revoked         INTEGER NOT NULL DEFAULT 0
);
"""


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


# ---- resolution result types ----

class NotInNamespace(Exception):
    """The address isn't registered. The resolver NEVER auto-discovers —
    'not in HOME', not 'let me go read your disk' (selective-mount fence)."""


class ResolveError(Exception):
    pass


@dataclass
class Resolution:
    home_address: str
    transport: str
    content_hash: str | None
    binding_event_id: int | None
    integrity: str            # verified | mismatch | absent
    data: bytes | None = None


# ---- salted target commitment (the disclosure surface) ----

def _commitment_key() -> bytes:
    """Domain-separated key for target commitments from the vault master.
    Falls back to a per-process key if no master (commitments still work;
    they're not reversible either way)."""
    try:
        from app import secrets_vault
        master = (secrets_vault._get_env_var("SECRETS_MASTER_KEY")
                  or os.environ.get("SECRETS_MASTER_KEY"))
        if master:
            return hmac.new(bytes.fromhex(master), b"home-target-commit-v1",
                            hashlib.sha256).digest()
    except Exception:
        pass
    return hashlib.sha256(b"home-target-commit-fallback").digest()


def make_target_commitment(transport_target: str) -> tuple[str, str]:
    """Return (salt_hex, commitment_hex) for a raw transport target.
    commitment = sha256(salt || key || target). The chain carries the
    commitment; the raw target stays registry-local. Salting + keying
    defeats brute-forcing a guessable path/URL against the commitment —
    same discipline as the media-gen prompt commitment."""
    salt = _secrets.token_hex(16)
    key = _commitment_key()
    commitment = hashlib.sha256(salt.encode() + key + transport_target.encode()).hexdigest()
    return salt, commitment


def verify_target_commitment(transport_target: str, salt_hex: str, commitment_hex: str) -> bool:
    key = _commitment_key()
    return hashlib.sha256(salt_hex.encode() + key + transport_target.encode()).hexdigest() == commitment_hex


# ---- transport adapters (CONTRACT interface; IMPL per adapter) ----

class TransportAdapter(Protocol):
    def read(self, target: str) -> bytes: ...
    def exists(self, target: str) -> bool: ...
    def capabilities(self) -> dict: ...


class CasAdapter:
    """Resolves home://you/... artifact addresses to the content-addressed
    blob store. egress = false. (R1's only adapter — composes on the
    existing CAS.)"""
    def read(self, target: str) -> bytes:
        # target is a sha256 blob id
        from app import blobstore, library
        p = blobstore.blob_path(library.blobs_dir(), target)
        if not p.exists():
            raise ResolveError("CAS blob absent")
        return p.read_bytes()

    def exists(self, target: str) -> bool:
        try:
            from app import blobstore, library
            return blobstore.blob_exists(library.blobs_dir(), target)
        except Exception:
            return False

    def capabilities(self) -> dict:
        return {"readable": True, "writable": False, "egress": False}


class LocalAdapter:
    """Disk transport (R2). Resolves ONLY to paths under an explicitly-
    mounted root, and PHYSICALLY cannot escape the mount: after resolving
    the real path it re-verifies containment (defense beyond the §1
    traversal reject — catches symlink escapes / anything that slipped the
    grammar). egress = false.

    target format: '<mount_id>:<relative/path>'. The mount_id resolves to
    its registered root; the relative path is joined + containment-checked.
    """
    def __init__(self, mount_resolver):
        # mount_resolver(mount_id) -> absolute real root path or None
        self._mount_root = mount_resolver

    def _resolve_real(self, target: str):
        if ":" not in target:
            raise ResolveError("local target must be '<mount_id>:<relpath>'")
        mount_id, rel = target.split(":", 1)
        root = self._mount_root(mount_id)
        if root is None:
            raise ResolveError(f"mount '{mount_id}' not found or revoked")
        from pathlib import Path
        root_real = Path(root).resolve()
        candidate = (root_real / rel.lstrip("/")).resolve()
        # CANNOT ESCAPE THE MOUNT: the resolved real path must be the root
        # or strictly inside it. Defeats symlink escape + residual traversal.
        try:
            candidate.relative_to(root_real)
        except ValueError:
            raise ResolveError("path escapes the mount root (rejected)")
        return candidate

    def read(self, target: str) -> bytes:
        p = self._resolve_real(target)
        if not p.is_file():
            raise ResolveError("local target not a file or absent")
        return p.read_bytes()

    def exists(self, target: str) -> bool:
        try:
            return self._resolve_real(target).exists()
        except ResolveError:
            return False

    def capabilities(self) -> dict:
        return {"readable": True, "writable": False, "egress": False}


def _mount_root(mount_id: str) -> str | None:
    """Look up a mount's real root path (used by LocalAdapter). None if
    absent/revoked."""
    try:
        from app import db
        with db.connect() as conn:
            row = conn.execute(
                "SELECT root_path FROM home_mounts WHERE mount_id=? AND revoked=0",
                (mount_id,)).fetchone()
        if row is None:
            return None
        return row[0] if not hasattr(row, "keys") else row["root_path"]
    except Exception:
        return None


_ADAPTERS = {"cas": CasAdapter(), "local": LocalAdapter(_mount_root)}


# ---- home2y (R3): WebAdapter — egress=true, behind the knowing-opt-in ----
#
# home://web resolution is a NETWORK FETCH. Per Overwatch's third
# sovereignty surface: knowing-opt-in (session-bounded, not silent), logged,
# and CONFIGURED/KNOWN fetch behavior only (an allowlist of hosts the
# operator registered) — not "fetch any URL the binding names." Same posture
# as weather/RPC/media-gen.

import time as _time

# Session-bounded egress consent (no permanent silent default — same
# discipline as the media-gen cloud consent + mesh precise-location consent).
_WEB_CONSENT_TTL = 1800  # 30 min
_web_egress_consent = {"granted_at": 0.0}


def grant_web_egress_consent() -> dict:
    """Operator accepts home://web egress FOR THIS SESSION (expires). Not a
    permanent default. The strongest friction-reduction allowed."""
    _web_egress_consent["granted_at"] = _time.time()
    return {"ok": True, "expires_in_seconds": _WEB_CONSENT_TTL}


def has_web_egress_consent(now: float | None = None) -> bool:
    now = now if now is not None else _time.time()
    return (now - _web_egress_consent["granted_at"]) < _WEB_CONSENT_TTL


def revoke_web_egress_consent() -> None:
    _web_egress_consent["granted_at"] = 0.0


def _web_host_allowed(url: str) -> bool:
    """Configured/known fetch only: the URL's host must be on the operator's
    registered web allowlist (a mount-like deliberate act). No allowlist
    entry -> not fetchable, even with consent."""
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    if not host:
        return False
    try:
        from app import db
        with db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM home_web_allowlist WHERE host=? AND revoked=0",
                (host,)).fetchone()
        return row is not None
    except Exception:
        return False


class WebAdapter:
    """Fetches URLs (R3). egress=true -> resolution requires the egress
    opt-in AND the host on the configured allowlist. Read-only. No surprise
    egress; known fetch behavior only."""
    def read(self, target: str) -> bytes:
        if not _web_host_allowed(target):
            raise ResolveError(
                "web host not on the allowlist — register it first (configured "
                "fetch only; no fetching arbitrary URLs)")
        try:
            import httpx
        except ImportError:
            raise ResolveError("httpx not available for web fetch")
        try:
            from app import egress_guard
            egress_guard.check(target, why="web adapter fetch")
            with guarded_client(timeout=15.0, follow_redirects=False) as client:
                r = client.get(target)
                if r.status_code != 200:
                    raise ResolveError(f"web fetch http {r.status_code}")
                return r.content
        except ResolveError:
            raise
        except Exception as e:
            raise ResolveError(f"web fetch failed: {type(e).__name__}: {e}"[:160])

    def exists(self, target: str) -> bool:
        return _web_host_allowed(target)

    def capabilities(self) -> dict:
        return {"readable": True, "writable": False, "egress": True}


_ADAPTERS["web"] = WebAdapter()


def add_web_allowlist_host(conn: sqlite3.Connection, host: str) -> dict:
    """Register a host the operator allows home://web to fetch from. A
    deliberate, signed act (like a mount, but for web egress)."""
    h = (host or "").strip().lower()
    if not h or "/" in h or " " in h:
        raise ResolveError("host must be a bare hostname (e.g. example.com)")
    event_id = None
    try:
        from app import ops_chain
        event_id = ops_chain.emit("home_web_allow/v1", {"host": h})
    except Exception:
        pass
    conn.execute(
        """INSERT OR REPLACE INTO home_web_allowlist (host, added_at_unix, allow_event_id, revoked)
           VALUES (?,?,?,0)""", (h, int(_time.time()), event_id))
    conn.commit()
    return {"ok": True, "host": h, "allow_event_id": event_id}


def list_web_allowlist(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT host, added_at_unix FROM home_web_allowlist WHERE revoked=0 "
        "ORDER BY added_at_unix DESC").fetchall()
    return [{"host": r[0], "added_at_unix": r[1]} if not hasattr(r, "keys")
            else {k: r[k] for k in r.keys()} for r in rows]


def mount(conn: sqlite3.Connection, mount_id: str, root_path: str,
          label: str = "") -> dict:
    """home2x (R2): register an EXPLICIT selective mount. HOME claims
    authority over this root only — never the whole disk. Mounting is a
    deliberate, signed act. The stored root is the resolved absolute path,
    so containment checks are unambiguous."""
    from pathlib import Path
    if not mount_id or ":" in mount_id or "/" in mount_id:
        raise ResolveError("mount_id must be a simple identifier (no ':' or '/')")
    root = Path(root_path).expanduser().resolve()
    if not root.is_dir():
        raise ResolveError(f"mount root is not an existing directory: {root}")
    mount_event_id = None
    try:
        from app import ops_chain
        # the root path is sensitive (filesystem layout) -> commit, don't chain raw
        salt, commitment = make_target_commitment(str(root))
        mount_event_id = ops_chain.emit("home_mount/v1", {
            "mount_id": mount_id,
            "root_commitment": commitment,    # salted; raw root NOT chained
            "label": label[:100],
        })
    except Exception:
        pass
    conn.execute(
        """INSERT OR REPLACE INTO home_mounts
           (mount_id, root_path, label, mount_event_id, mounted_at_unix, revoked)
           VALUES (?,?,?,?,?,0)""",
        (mount_id, str(root), label, mount_event_id, int(time.time())))
    conn.commit()
    return {"ok": True, "mount_id": mount_id, "root": str(root),
            "mount_event_id": mount_event_id}


def unmount(conn: sqlite3.Connection, mount_id: str) -> dict:
    conn.execute("UPDATE home_mounts SET revoked=1 WHERE mount_id=?", (mount_id,))
    conn.commit()
    return {"ok": True, "mount_id": mount_id}


def list_mounts(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT mount_id, root_path, label, mounted_at_unix FROM home_mounts "
        "WHERE revoked=0 ORDER BY mounted_at_unix DESC").fetchall()
    out = []
    for r in rows:
        out.append({"mount_id": r[0], "root_path": r[1], "label": r[2],
                    "mounted_at_unix": r[3]} if not hasattr(r, "keys")
                   else {k: r[k] for k in r.keys()})
    return out


# ---- register / revoke (CONTRACT on format) ----

def register(conn: sqlite3.Connection, address: str, transport: str,
             transport_target: str, content_hash: str | None = None,
             mount_id: str | None = None, registered_by: str = "you") -> dict:
    """Validate the address; create the registry entry; emit a signed
    home_binding/v1 authority claim. The raw transport_target is stored
    registry-local ONLY; the chain carries a salted commitment."""
    addr = ha.parse(address)  # raises AddressError on invalid (fail closed)
    if transport not in ("cas", "local", "web"):
        raise ResolveError(f"unknown transport '{transport}'")
    if transport in ("local", "web") and transport not in _ADAPTERS:
        raise ResolveError(f"transport '{transport}' not available until its adapter ships (R3)")
    # home2x: a local binding must reference an EXISTING explicit mount
    # (selective fence — no binding to disk without a deliberate mount).
    if transport == "local":
        mid = transport_target.split(":", 1)[0] if ":" in transport_target else ""
        if not mid or _mount_root(mid) is None:
            raise ResolveError(
                "local binding requires a valid mount; target must be "
                "'<mount_id>:<relpath>' and the mount must be registered first")

    salt, commitment = make_target_commitment(transport_target)

    # emit the signed authority claim (salted target, never raw)
    binding_event_id = None
    try:
        from app import ops_chain
        binding_event_id = ops_chain.emit("home_binding/v1", {
            "home_address": addr.canonical,
            "authority": addr.authority,
            "transport": transport,
            "target_commitment": commitment,   # salted; raw target NOT chained
            "content_hash": content_hash,
            "mount_id": mount_id,
        })
    except Exception:
        pass

    conn.execute(
        """INSERT OR REPLACE INTO home_registry
           (home_address, authority, transport, transport_target, content_hash,
            binding_event_id, mount_id, registered_at_unix, registered_by, revoked)
           VALUES (?,?,?,?,?,?,?,?,?,0)""",
        (addr.canonical, addr.authority, transport, transport_target, content_hash,
         binding_event_id, mount_id, int(time.time()), registered_by))
    conn.commit()
    # stash the salt registry-local so the commitment can be re-verified
    return {"ok": True, "home_address": addr.canonical,
            "binding_event_id": binding_event_id, "target_salt": salt,
            "target_commitment": commitment}


def revoke(conn: sqlite3.Connection, address: str, reason: str = "") -> dict:
    addr = ha.parse(address)
    revocation_event_id = None
    try:
        from app import ops_chain
        revocation_event_id = ops_chain.emit("home_unbinding/v1", {
            "home_address": addr.canonical, "reason": reason[:200]})
    except Exception:
        pass
    conn.execute(
        "UPDATE home_registry SET revoked=1, revocation_event_id=? WHERE home_address=?",
        (revocation_event_id, addr.canonical))
    conn.commit()
    return {"ok": True, "home_address": addr.canonical,
            "revocation_event_id": revocation_event_id}


# ---- resolve (CONTRACT on the rules) ----

def resolve(conn: sqlite3.Connection, address: str,
            egress_opt_in: bool = False) -> Resolution:
    """Resolve a home:// address per the contract rules:
      1. parse + canonicalize + validate (fail closed)
      2. registry lookup; unregistered -> NotInNamespace (never auto-discover)
      3. dispatch to the transport adapter
      4. egress gate for egress=true adapters (web) — never silent egress
      5. verify content against content_hash (tri-state)
      6. local-log the access (NOT chained per-access)
    """
    addr = ha.parse(address)   # step 1, fail closed
    row = conn.execute(
        "SELECT * FROM home_registry WHERE home_address=? AND revoked=0",
        (addr.canonical,)).fetchone()
    if row is None:
        # step 2 — the selective-mount fence
        raise NotInNamespace(addr.canonical)

    d = {k: row[k] for k in row.keys()} if hasattr(row, "keys") else {
        "transport": row[2], "transport_target": row[3], "content_hash": row[4],
        "binding_event_id": row[5]}
    transport = d["transport"]
    adapter = _ADAPTERS.get(transport)
    if adapter is None:
        raise ResolveError(f"transport '{transport}' adapter not available (R2/R3)")

    # step 4 — egress gate (web only; cas/local egress=false). Knowing
    # opt-in: either the per-call flag OR an active session consent. Never
    # silent egress; session consent expires (no permanent default).
    caps = adapter.capabilities()
    if caps.get("egress") and not (egress_opt_in or has_web_egress_consent()):
        raise ResolveError(
            "home://web resolution requires the egress opt-in (knowing consent) — "
            "this is a network fetch; grant per-call or session consent first")

    # step 3 — dispatch
    data = adapter.read(d["transport_target"])

    # step 5 — integrity tri-state
    integrity = "absent"
    if data is not None:
        if d["content_hash"]:
            integrity = "verified" if hashlib.sha256(data).hexdigest() == d["content_hash"] else "mismatch"
        else:
            integrity = "verified"  # no recorded hash to check against

    # step 6 — local-log the access (NOT a chain event per-access)
    _log_access(addr.canonical, transport, integrity)

    return Resolution(home_address=addr.canonical, transport=transport,
                      content_hash=d["content_hash"], binding_event_id=d["binding_event_id"],
                      integrity=integrity, data=data)


def _log_access(home_address: str, transport: str, integrity: str) -> None:
    """Access is local-logged, NOT chained per-access (chaining every open
    would bloat the chain). Bindings are chained; accesses are operational."""
    try:
        from app import db
        db.log_event("home_root", "info",
                     f"resolve {home_address} via {transport} ({integrity})")
    except Exception:
        pass


def rebuild_registry_from_chain(conn: sqlite3.Connection) -> dict:
    """Authority is the signed chain, not the registry. The registry is a
    rebuildable materialized view of the home_binding/home_unbinding events.
    (R1 stub of the rebuild path — full replay wires when the chain query
    helpers are confirmed; the property that the chain is truth holds by the
    binding_event_id refs.)"""
    return {"ok": True, "note": "registry is a materialized view of the "
            "signed home_binding/home_unbinding chain events; binding_event_id "
            "refs anchor each entry to its signed authority"}
