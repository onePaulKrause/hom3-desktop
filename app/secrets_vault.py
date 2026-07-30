"""
Encrypted secrets vault -- PIN-wrapped at-rest key (v6r).

WHAT CHANGED AND WHY (v6r security fix, operator-blessed):
The previous design stored the AES master key in PLAINTEXT in .env
(SECRETS_MASTER_KEY, derived sha256(seed+salt) with a hardcoded default
seed). Ciphertext was encrypted at rest; the key to it was not -- a lock
with the key taped to the door. On a compromised machine every stored
credential was effectively readable.

NEW SCHEME (envelope encryption, keystore parity):
  - A random 32-byte Vault Data Key (VDK) encrypts every secret row
    (AES-256-GCM, per-row 12-byte nonce, format unchanged: b64(nonce||ct)).
  - The VDK itself is stored ONLY wrapped: Argon2id(PIN, salt) -> AES-GCM,
    via the existing app.keystore FileKeyStore (same mechanism that already
    protects the chain signing keys). Files: data/keys/vault-0-v1.enc/.salt.
  - The PIN is the room:office launch PIN. It is never stored; the unwrapped
    VDK lives only in process memory after unlock.
  - Locked vault => every operation FAILS CLOSED with an honest reason.
    There is no fallback key, no env var, no weak mode.

MIGRATION (runs automatically at first PIN unlock after this update):
  1. snapshot data/secrets.db -> data/secrets.db.pre-rekey-<ts> (0600)
  2. decrypt EVERY row with the legacy .env key; any failure aborts the
     whole migration with the legacy key left intact (never brick)
  3. generate a fresh VDK, re-encrypt all rows in one transaction
  4. wrap the VDK under the PIN (keystore), THEN strip SECRETS_MASTER_KEY
     and MASTER_KEY_SALT from .env
  5. attest via ops_chain rotation/v1 (action=rekey). Idempotent: re-runs
     detect the wrapped key and only clean up leftovers.
  NOTE: the legacy key may persist in old .env backups. Rotating stored
  credentials at the providers is the only cure for past copies; the
  migration log says so honestly.

Never:
  - Logs decrypted secret values
  - Returns secret values via API endpoints (metadata only)
  - Writes any key material to .env
"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets as py_secrets
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    HAVE_CRYPTO = True
except ImportError:
    HAVE_CRYPTO = False

from app import db

# =============================================================================
# Paths + constants
# =============================================================================

ENV_PATH = Path(".env")                       # legacy location (strip-only now)
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
KEYS_DIR = DATA_DIR / "keys"
VAULT_KEY_NAME = "vault/0/v1"                 # -> data/keys/vault-0-v1.enc
LEGACY_ENV_KEY = "SECRETS_MASTER_KEY"
LEGACY_MEDIA_KEY_NAME = "__media_key_legacy_v1"
LEGACY_ENV_SALT = "MASTER_KEY_SALT"
LOCKED_MSG = ("vault locked -- unlock with your room:office PIN "
              "(office door or Lite unlock); secrets are encrypted under it")

# Unwrapped VDK, process memory only. Never persisted.
_SESSION_VDK: bytes | None = None


# =============================================================================
# .env helpers (legacy cleanup only -- this module never WRITES key material)
# =============================================================================

def _read_env_lines() -> list[str]:
    if not ENV_PATH.exists():
        return []
    return ENV_PATH.read_text(encoding="utf-8").splitlines()


def _write_env_lines(lines: list[str]) -> None:
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _get_env_var(key: str) -> str | None:
    for line in _read_env_lines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip()
    return None


def _strip_env_keys(*keys: str) -> None:
    """Remove named entries from .env, preserving everything else."""
    if not ENV_PATH.exists():
        return
    keep: list[str] = []
    for line in _read_env_lines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in keys:
                continue
        keep.append(line)
    _write_env_lines(keep)


def _legacy_key_bytes() -> bytes | None:
    hex_str = _get_env_var(LEGACY_ENV_KEY) or os.environ.get(LEGACY_ENV_KEY)
    if not hex_str:
        return None
    try:
        return bytes.fromhex(hex_str)
    except ValueError:
        return None


# =============================================================================
# Session / keystore
# =============================================================================

def _keystore():
    from app import keystore as ks_mod
    return ks_mod.get_keystore("file", base_dir=KEYS_DIR)


def is_unlocked() -> bool:
    return _SESSION_VDK is not None


def lock_vault() -> None:
    """Drop the in-memory key. Ciphertext at rest is all that remains."""
    global _SESSION_VDK
    _SESSION_VDK = None


def vault_status() -> dict:
    """Honest state for UI/health: never key material."""
    wrapped = False
    try:
        wrapped = _keystore().exists(VAULT_KEY_NAME)
    except Exception:
        pass
    return {
        "unlocked": is_unlocked(),
        "wrapped_key_present": wrapped,
        "legacy_env_key_present": _get_env_var(LEGACY_ENV_KEY) is not None,
    }


def on_pin_unlock(pin: str) -> dict:
    """Called wherever the room:office PIN is successfully verified.
    Unwraps the VDK; on first unlock after the v6r update, migrates the
    legacy .env-keyed vault. Fresh installs get their VDK provisioned here.
    NEVER raises -- returns {ok, ...} so a vault problem cannot block the
    room unlock itself."""
    global _SESSION_VDK
    try:
        if _SESSION_VDK is not None:
            return {"ok": True, "state": "already-unlocked"}
        if not HAVE_CRYPTO:
            return {"ok": False, "error": "cryptography library not installed"}
        ks = _keystore()
        if ks.exists(VAULT_KEY_NAME):
            try:
                vdk = ks.retrieve(VAULT_KEY_NAME, pin)
            except Exception:
                return {"ok": False, "error":
                        "vault key would not unwrap with this PIN"}
            _SESSION_VDK = bytes(vdk)
            # crash-window cleanup: wrapped key exists but legacy lines linger
            if _get_env_var(LEGACY_ENV_KEY) is not None:
                _strip_env_keys(LEGACY_ENV_KEY, LEGACY_ENV_SALT)
                db.log_event("system", "info",
                             "vault: removed leftover legacy key lines from .env")
            return {"ok": True, "state": "unlocked"}
        if _legacy_key_bytes() is not None:
            return _migrate_legacy(pin)
        # No wrapped key, no legacy key. Rows present would mean orphaned
        # ciphertext -- refuse loudly rather than pretend.
        try:
            with db.connect() as conn:
                n = conn.execute("SELECT COUNT(*) FROM secrets").fetchone()[0]
        except Exception:
            n = 0
        if n:
            return {"ok": False, "error":
                    "vault has %d encrypted secrets but no key exists "
                    "(wrapped key missing and no legacy .env key); restore "
                    "data/keys/ or the pre-rekey snapshot" % n}
        vdk = py_secrets.token_bytes(32)
        ks.store(VAULT_KEY_NAME, vdk, pin)
        _SESSION_VDK = vdk
        db.log_event("system", "info",
                     "vault: provisioned PIN-wrapped key (fresh install)")
        return {"ok": True, "state": "provisioned"}
    except Exception as exc:                     # pragma: no cover
        return {"ok": False, "error": str(exc)[:200]}


def rewrap_vault_key(old_pin: str, new_pin: str) -> dict:
    """Called by pin.change_pin for room:office. Re-wraps the VDK under the
    new PIN. Secret rows are untouched (envelope pattern: only the wrap
    changes)."""
    try:
        ks = _keystore()
        if not ks.exists(VAULT_KEY_NAME):
            return {"ok": True, "state": "no-vault-key"}
        try:
            vdk = ks.retrieve(VAULT_KEY_NAME, old_pin)
        except Exception:
            return {"ok": False, "error": "old PIN did not unwrap vault key"}
        ks.delete(VAULT_KEY_NAME)
        ks.store(VAULT_KEY_NAME, vdk, new_pin)
        db.log_event("system", "info", "vault: key re-wrapped for PIN change")
        return {"ok": True, "state": "rewrapped"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


# =============================================================================
# Legacy migration
# =============================================================================

def _aes_decrypt_with(key: bytes, blob_b64: str) -> str:
    aes = AESGCM(key)
    raw = base64.b64decode(blob_b64.encode("ascii"))
    return aes.decrypt(raw[:12], raw[12:], associated_data=None).decode("utf-8")


def _aes_encrypt_with(key: bytes, plaintext: str) -> str:
    aes = AESGCM(key)
    nonce = py_secrets.token_bytes(12)
    ct = aes.encrypt(nonce, plaintext.encode("utf-8"), associated_data=None)
    return base64.b64encode(nonce + ct).decode("ascii")


def _migrate_legacy(pin: str) -> dict:
    """Re-key the vault off the plaintext .env master key. Transactional:
    any row that will not decrypt aborts the WHOLE migration with the legacy
    key left fully intact -- a half-migrated vault is worse than a delayed
    one."""
    global _SESSION_VDK
    legacy = _legacy_key_bytes()
    if legacy is None:
        return {"ok": False, "error": "legacy key vanished mid-migration"}

    # 1. snapshot
    src = DATA_DIR / "secrets.db"
    snap = None
    if src.exists():
        snap = DATA_DIR / ("secrets.db.pre-rekey-%d" % int(time.time()))
        shutil.copy2(src, snap)
        try:
            os.chmod(snap, 0o600)
        except OSError:
            pass

    # 2. decrypt everything with the legacy key -- all or nothing
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id, ciphertext FROM secrets").fetchall()
    except Exception as exc:
        return {"ok": False, "error": "cannot read vault: %s" % str(exc)[:120]}
    plain: list[tuple[str, str]] = []
    for r in rows:
        try:
            plain.append((r["id"], _aes_decrypt_with(legacy, r["ciphertext"])))
        except Exception:
            return {"ok": False, "error":
                    "secret %s... would not decrypt with the legacy key; "
                    "migration ABORTED, legacy key left in place, nothing "
                    "changed (snapshot kept: %s)"
                    % (str(r["id"])[:8], snap.name if snap else "none")}

    # 3. new VDK + re-encrypt in one transaction
    vdk = py_secrets.token_bytes(32)
    try:
        with db.connect() as conn:
            conn.executemany(
                "UPDATE secrets SET ciphertext = ? WHERE id = ?",
                [(_aes_encrypt_with(vdk, pt), sid) for sid, pt in plain])
    except Exception as exc:
        return {"ok": False, "error":
                "re-encrypt failed, restore the pre-rekey snapshot if rows "
                "look wrong: %s" % str(exc)[:120]}

    # 4. wrap under the PIN FIRST, then strip .env (crash between the two
    # is recovered by the leftover-cleanup in on_pin_unlock)
    try:
        _keystore().store(VAULT_KEY_NAME, vdk, pin)
    except Exception as exc:
        return {"ok": False, "error":
                "rows re-keyed but wrapping failed -- DO NOT delete the "
                "pre-rekey snapshot; error: %s" % str(exc)[:120]}
    # Carry the legacy-derived MEDIA key through as a vault row so media
    # blobs encrypted under the old .env master stay readable after the
    # strip. Rides the new VDK like any secret; new blobs use the clean
    # subkey. Harmless if no encrypted blobs exist.
    import hmac as _hmac
    legacy_media = _hmac.new(legacy, b"home-media-blob-v1",
                             hashlib.sha256).hexdigest()
    _strip_env_keys(LEGACY_ENV_KEY, LEGACY_ENV_SALT)
    _SESSION_VDK = vdk
    try:
        r = add_secret(name=LEGACY_MEDIA_KEY_NAME, kind="internal",
                       value=legacy_media,
                       note="carried through v6r re-key so pre-existing "
                            "encrypted media stays readable; new media uses "
                            "the PIN-wrapped key")
        if not r.get("ok") and "already exists" not in str(r.get("error")):
            db.log_event("system", "warn",
                         "vault: could not carry legacy media key: %s"
                         % r.get("error"))
    except Exception:
        pass

    db.log_event("system", "info",
                 "vault re-keyed: %d secrets moved off the plaintext .env "
                 "master key onto a PIN-wrapped key. The old key may still "
                 "exist in .env BACKUPS -- rotating stored credentials at "
                 "their providers is the only cure for past copies."
                 % len(plain))
    try:
        from app import ops_chain
        ops_chain.emit("rotation/v1", {"action": "rekey",
                                       "count": len(plain),
                                       "scheme": "pin-wrapped-vdk/v1"})
    except Exception:
        pass
    return {"ok": True, "state": "migrated", "count": len(plain),
            "snapshot": (snap.name if snap else None)}


# =============================================================================
# Back-compat shims (old API, no callers found in-tree; kept so nothing
# external breaks -- and they can never reintroduce the hole)
# =============================================================================

def ensure_master_key(seed: str = "") -> tuple[str, bool]:
    """LEGACY SHIM. Never generates or writes key material anymore. If a
    legacy key is still present it just reports that migration is pending."""
    if _get_env_var(LEGACY_ENV_KEY) is not None:
        db.log_event("system", "info",
                     "vault: legacy .env key detected; it will be re-keyed "
                     "onto a PIN-wrapped key at first PIN unlock")
    return ("", False)


# =============================================================================
# Encryption primitives (session VDK only)
# =============================================================================

def _encrypt(plaintext: str) -> str:
    if not HAVE_CRYPTO:
        raise RuntimeError("cryptography library not installed; "
                           "run: pip install cryptography")
    if _SESSION_VDK is None:
        raise RuntimeError(LOCKED_MSG)
    return _aes_encrypt_with(_SESSION_VDK, plaintext)


def _decrypt(blob_b64: str) -> str:
    if not HAVE_CRYPTO:
        raise RuntimeError("cryptography library not installed")
    if _SESSION_VDK is None:
        raise RuntimeError(LOCKED_MSG)
    return _aes_decrypt_with(_SESSION_VDK, blob_b64)


def derive_subkey(context: bytes) -> bytes | None:
    """Domain-separated 32-byte subkey off the session VDK (e.g. blobstore).
    None while locked -- callers already treat None as fail-closed."""
    if _SESSION_VDK is None:
        return None
    return hashlib.sha256(_SESSION_VDK + b"|subkey|" + bytes(context)).digest()


# =============================================================================
# DB layer -- public API unchanged from the previous module
# =============================================================================

@dataclass
class SecretMeta:
    """What we expose via the API. Never includes the value."""
    id: str
    name: str
    kind: str
    note: str
    created_ts: str
    last_used_ts: str | None
    rotation_count: int


def list_secrets() -> list[SecretMeta]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, name, kind, note, created_ts, last_used_ts, rotation_count "
            "FROM secrets ORDER BY created_ts DESC"
        ).fetchall()
    return [SecretMeta(
        id=r["id"], name=r["name"], kind=r["kind"], note=r["note"],
        created_ts=r["created_ts"], last_used_ts=r["last_used_ts"],
        rotation_count=r["rotation_count"],
    ) for r in rows]


def add_secret(*, name: str, kind: str, value: str, note: str = "") -> dict:
    if not name.strip():
        return {"ok": False, "error": "name required"}
    if not value:
        return {"ok": False, "error": "value required"}
    if len(value) > 50_000:
        return {"ok": False, "error": "value too large (max 50KB)"}
    try:
        ciphertext = _encrypt(value)
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}
    sid = str(uuid.uuid4())
    now = db.now_iso()
    with db.connect() as conn:
        existing = conn.execute(
            "SELECT id FROM secrets WHERE name = ?", (name,)).fetchone()
        if existing:
            return {"ok": False, "error": f"a secret named '{name}' already exists"}
        conn.execute(
            """INSERT INTO secrets
               (id, name, kind, note, ciphertext, created_ts, last_used_ts, rotation_count)
               VALUES (?, ?, ?, ?, ?, ?, NULL, 0)""",
            (sid, name, kind, note, ciphertext, now))
    db.log_event("system", "info", f"Secret added: {name} (kind={kind})")
    try:
        from app import ops_chain
        ops_chain.emit("rotation/v1", {"action": "add", "secret_id": sid,
                                       "name": name, "kind": kind})
    except Exception:
        pass
    return {"ok": True, "id": sid}


def rotate_secret(secret_id: str, new_value: str) -> dict:
    if not new_value:
        return {"ok": False, "error": "new value required"}
    try:
        ciphertext = _encrypt(new_value)
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}
    with db.connect() as conn:
        cur = conn.execute(
            """UPDATE secrets SET ciphertext = ?,
               rotation_count = rotation_count + 1 WHERE id = ?""",
            (ciphertext, secret_id))
        if cur.rowcount == 0:
            return {"ok": False, "error": "secret not found"}
    db.log_event("system", "info", f"Secret {secret_id[:8]}... rotated")
    try:
        from app import ops_chain
        ops_chain.emit("rotation/v1", {"action": "rotate",
                                       "secret_id": secret_id})
    except Exception:
        pass
    return {"ok": True}


def delete_secret(secret_id: str) -> dict:
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM secrets WHERE id = ?", (secret_id,))
        if cur.rowcount == 0:
            return {"ok": False, "error": "secret not found"}
    db.log_event("system", "info", f"Secret {secret_id[:8]}... deleted")
    try:
        from app import ops_chain
        ops_chain.emit("rotation/v1", {"action": "delete",
                                       "secret_id": secret_id})
    except Exception:
        pass
    return {"ok": True}


def reveal_secret(secret_id: str) -> str | None:
    """Decrypted value, server-side use only. None when missing, undecryptable,
    or LOCKED (fail closed -- callers already treat None as unavailable)."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT ciphertext FROM secrets WHERE id = ?", (secret_id,)
        ).fetchone()
    if not row:
        return None
    try:
        plaintext = _decrypt(row["ciphertext"])
    except Exception:
        return None
    with db.connect() as conn:
        conn.execute("UPDATE secrets SET last_used_ts = ? WHERE id = ?",
                     (db.now_iso(), secret_id))
    return plaintext


def get_secret_by_name(name: str) -> str | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT id FROM secrets WHERE name = ?", (name,)).fetchone()
    if not row:
        return None
    return reveal_secret(row["id"])
