"""
office_pin_change -- change the office PIN from Settings.

The room:office PIN is the one PIN the app asks for at the door. It
is also the lock on two keys at rest:
  - the secrets vault key   data/keys/vault-0-v1.enc   (Argon2id + AES-GCM)
  - the device signing key  data/device-0-0-v1.enc     (same keystore)
Changing the PIN record alone would strand both under the old PIN. So a
change here is one operation:

  1. the CURRENT PIN is verified (rate-limited; a wrong try is recorded and
     counts toward the lockout -- it is not rolled back with the request)
  2. every key wrap that opens with the current PIN is opened in memory
  3. a rollback copy of those files is written (data/key-archive/)
  4. each is re-wrapped under the NEW PIN and read back with it
  5. the PIN record changes -- and the home (master) PIN record too, if it
     was the same PIN (the one-PIN setup the door assumes)
  6. success: the rollback copy is deleted, so no copy wrapped under the
     old PIN is left behind. Any failure in 4-5: every file is put back,
     the PIN record is untouched, nothing changed.
A key wrap that does NOT open with the current PIN (e.g. a signing key made
at a terminal under a separate home PIN) is left exactly as it is, and the
report says so. Secret rows and logbook events are never touched: only the
wraps change.

Pure module: no FastAPI. Production dependencies are resolved lazily so
the logic is testable with a temporary keystore and database. ASCII-only.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

OFFICE = "room:office"
HOME = "home"
MIN_LEN = 6                 # The same as app.pin.MIN_NEW_PIN_LEN (a test holds the two together)
MAX_LEN = 64
VAULT_KEY_NAME = "vault/0/v1"
SIGNING_KEY_NAME = "device/0/0/v1"
_DEVICE_NAME_RE = re.compile(r"^device/\d+/\d+/v\d+$")

# One key-custody operation at a time (PIN change or signing-key replace).
CUSTODY_LOCK = threading.Lock()


class ChangeError(Exception):
    """An operator-facing refusal. `code` is the HTTP status to answer."""

    def __init__(self, code: int, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


# -- dependency resolution (lazy, overridable in tests) ----------------------

@dataclass
class Deps:
    connect: object = None          # db.connect-style context manager factory
    pin_mod: object = None          # app.pin
    vault_ks: object = None         # keystore for the vault key (data/keys)
    device_ks: object = None        # keystore for device keys (data)
    keystore_mod: object = None     # app.keystore (for its error classes)
    archive_root: Path = None       # where rollback copies live briefly
    after_change: object = None     # callable(new_pin, report) -> dict | None
    log: object = None              # callable(message) -> None


def _resolve(d: Deps | None) -> Deps:
    d = d or Deps()
    if d.connect is None:
        from app import db
        d.connect = db.connect
    if d.pin_mod is None:
        from app import pin
        d.pin_mod = pin
    if d.keystore_mod is None:
        from app import keystore
        d.keystore_mod = keystore
    if d.vault_ks is None:
        from app import secrets_vault
        d.vault_ks = secrets_vault._keystore()
    if d.device_ks is None:
        # exactly how keys.py resolves it, so the file re-wrapped here is
        # the file ops_chain / the door will open
        d.device_ks = d.keystore_mod.get_keystore(backend="file")
    if d.archive_root is None:
        from app import secrets_vault
        d.archive_root = Path(secrets_vault.DATA_DIR) / "key-archive"
    if d.log is None:
        def _log(msg: str) -> None:
            try:
                from app import db
                db.log_event("system", "info", msg)
            except Exception:
                pass
        d.log = _log
    if d.after_change is None:
        d.after_change = _wake_after_change
    return d


# -- PIN checks -------------------------------------------------------------

def verify_office_pin(pin_value: str, deps: Deps | None = None) -> None:
    """Rate-limited verify of the office PIN. The attempt row (ok or wrong)
    is COMMITTED: the error is caught inside the connection block, so a wrong
    PIN counts toward the lockout instead of rolling back with the request.
    Raises the pin module's PinError subclasses."""
    connect = deps.connect if deps is not None and deps.connect else None
    pin_mod = deps.pin_mod if deps is not None and deps.pin_mod else None
    if connect is None:
        from app import db
        connect = db.connect
    if pin_mod is None:
        from app import pin as pin_mod
    err = None
    with connect() as conn:
        try:
            pin_mod.verify_pin(conn, OFFICE, pin_value)
        except pin_mod.PinError as e:
            err = e
    if err is not None:
        raise err


def _same_pin_without_logging(conn, pin_mod, scope: str, value: str) -> bool:
    """Does `scope`'s stored PIN equal `value`? Read-only (no attempt row).
    Only ever called after the office PIN itself verified, so it is not an
    oracle for anyone who does not already hold that PIN."""
    row = conn.execute(
        "SELECT salt_hex, hash_hex, memory_cost, time_cost, parallelism "
        "FROM logbook.pin_records WHERE scope = ?", (scope,)).fetchone()
    if row is None:
        return False
    derived = pin_mod._argon2id_hash(
        value, bytes.fromhex(row["salt_hex"]),
        memory_cost=row["memory_cost"], time_cost=row["time_cost"],
        parallelism=row["parallelism"])
    return secrets.compare_digest(derived, bytes.fromhex(row["hash_hex"]))


def check_new_pin(old_pin: str, new_pin: str) -> None:
    if not isinstance(new_pin, str) or len(new_pin) < MIN_LEN:
        raise ChangeError(400, "the new PIN must be at least %d characters"
                          % MIN_LEN)
    if len(new_pin) > MAX_LEN:
        raise ChangeError(400, "the new PIN is too long (%d max)" % MAX_LEN)
    if new_pin.strip() != new_pin:
        raise ChangeError(400, "the new PIN cannot start or end with a space")
    if new_pin == old_pin:
        raise ChangeError(400, "the new PIN is the same as the current one")


# -- key wraps ---------------------------------------------------------------

@dataclass
class _Wrap:
    label: str
    ks: object
    name: str
    status: str = ""
    plaintext: bytes | None = None
    enc_path: Path | None = None
    salt_path: Path | None = None
    enc_bytes: bytes | None = None
    salt_bytes: bytes | None = None
    rewritten: bool = False


def _label(name: str) -> str:
    if name == VAULT_KEY_NAME:
        return "vault key"
    if name == SIGNING_KEY_NAME:
        return "signing key"
    return "device key " + name


def _inventory(d: Deps) -> list:
    wraps = []
    try:
        if d.vault_ks.exists(VAULT_KEY_NAME):
            wraps.append(_Wrap(_label(VAULT_KEY_NAME), d.vault_ks, VAULT_KEY_NAME))
    except Exception:
        pass
    try:
        names = sorted(d.device_ks.list_keys())
    except Exception:
        names = []
    for n in names:
        if _DEVICE_NAME_RE.match(n):
            wraps.append(_Wrap(_label(n), d.device_ks, n))
    return wraps


def _open_all(d: Deps, wraps: list, old_pin: str) -> None:
    bad_pin = getattr(d.keystore_mod, "KeyStoreBadPinError", ())
    for w in wraps:
        try:
            w.plaintext = bytes(w.ks.retrieve(w.name, old_pin))
            w.status = "open"
        except bad_pin:
            w.status = "other-pin"
        except Exception:
            w.status = "unreadable"


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp-pinchange")
    tmp.write_bytes(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _snapshot(d: Deps, wraps: list) -> Path | None:
    """Copy each to-be-rewritten wrap aside. Kept in memory too; the disk
    copy only matters if the process dies mid-change (RESTORE.txt beside it
    says how to put it back). Deleted on success and on handled failure."""
    todo = [w for w in wraps if w.status == "open"]
    if not todo:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    root = Path(d.archive_root) / ("pin-change-rollback-" + stamp + "-"
                                   + secrets.token_hex(3))
    try:
        root.mkdir(parents=True, exist_ok=True)
        lines = ["Office PIN change in progress (or interrupted). These files are",
                 "the key wraps as they were BEFORE the change, still under the OLD",
                 "PIN. If HOM3 stopped mid-change: copy each file back to the path",
                 "listed, then use the OLD PIN. Deleted automatically on success.", ""]
        for i, w in enumerate(todo):
            w.enc_path = Path(w.ks._enc_path(w.name))
            w.salt_path = Path(w.ks._salt_path(w.name))
            w.enc_bytes = w.enc_path.read_bytes()
            w.salt_bytes = w.salt_path.read_bytes() if w.salt_path.exists() else None
            for src in (w.enc_path, w.salt_path):
                if src.exists():
                    dst = root / ("%d-%s" % (i, src.name))
                    shutil.copy2(src, dst)
                    lines.append("%s  ->  %s" % (dst.name, src))
        (root / "RESTORE.txt").write_text("\n".join(lines) + "\n", encoding="ascii",
                                          errors="replace")
    except Exception as exc:
        _drop(root)
        raise ChangeError(500, "could not write the rollback copy, so nothing "
                               "was changed (%s)" % str(exc)[:120])
    return root


def _restore(wraps: list) -> list:
    """Put back every wrap this run rewrote. Returns any paths it could not
    restore (should be empty; reported loudly if not)."""
    stuck = []
    for w in wraps:
        if not w.rewritten:
            continue
        try:
            _atomic_write(w.enc_path, w.enc_bytes)
            if w.salt_bytes is not None:
                _atomic_write(w.salt_path, w.salt_bytes)
            w.rewritten = False
        except Exception:
            stuck.append(str(w.enc_path))
    return stuck


def _drop(root: Path | None) -> bool:
    """Delete the rollback copy. False if it is still on disk afterwards."""
    if root is None:
        return True
    try:
        shutil.rmtree(root)
    except Exception:
        pass
    return not Path(root).exists()


# -- the operation -------------------------------------------------------------

def change_office_pin(old_pin: str, new_pin: str,
                      deps: Deps | None = None) -> dict:
    """Change the office PIN and carry every lock it holds. See module doc.
    Raises ChangeError (refusals, failures with nothing changed) or the pin
    module's PinError subclasses (wrong current PIN, lockout)."""
    check_new_pin(old_pin, new_pin)
    d = _resolve(deps)
    if not CUSTODY_LOCK.acquire(blocking=False):
        raise ChangeError(409, "another PIN or key change is running; "
                               "wait for it to finish")
    try:
        return _change_locked(d, old_pin, new_pin)
    finally:
        CUSTODY_LOCK.release()


def _change_locked(d: Deps, old_pin: str, new_pin: str) -> dict:
    verify_office_pin(old_pin, d)                     # raises PinError

    with d.connect() as conn:
        home_set = bool(d.pin_mod.is_set(conn, HOME))
        home_follows = home_set and _same_pin_without_logging(
            conn, d.pin_mod, HOME, old_pin)

    wraps = _inventory(d)
    _open_all(d, wraps, old_pin)

    root = _snapshot(d, wraps)
    try:
        for w in wraps:
            if w.status != "open":
                continue
            # marked BEFORE the write: a store that fails halfway (new .enc
            # landed, .salt did not) must still be put back
            w.rewritten = True
            w.ks.store(w.name, w.plaintext, new_pin)
            back = bytes(w.ks.retrieve(w.name, new_pin))
            if not secrets.compare_digest(back, w.plaintext):
                raise ChangeError(500, "%s did not read back under the new "
                                       "PIN" % w.label)
            w.status = "rewrapped"
        with d.connect() as conn:
            conn.execute("DELETE FROM logbook.pin_records WHERE scope = ?",
                         (OFFICE,))
            d.pin_mod.set_pin(conn, OFFICE, new_pin)
            if home_follows:
                conn.execute("DELETE FROM logbook.pin_records WHERE scope = ?",
                             (HOME,))
                d.pin_mod.set_pin(conn, HOME, new_pin)
    except Exception as exc:
        stuck = _restore(wraps)
        if stuck:
            # Keep the rollback copy on disk: it is now the way back.
            raise ChangeError(500, "PIN change failed AND %d key file(s) could "
                                   "not be put back automatically; the "
                                   "originals are in %s (see RESTORE.txt). "
                                   "Your PIN is unchanged." % (len(stuck), root),
                              stuck=stuck)
        _drop(root)
        if isinstance(exc, ChangeError):
            raise
        raise ChangeError(500, "PIN change failed; nothing was changed "
                               "(%s)" % str(exc)[:160])
    finally:
        for w in wraps:
            if w.plaintext is not None:
                w.plaintext = b"\x00" * len(w.plaintext)
                w.plaintext = None
    dropped = _drop(root)

    report = {
        "office_pin": "changed",
        "home_pin": ("followed" if home_follows
                     else ("separate" if home_set else "not set")),
        "locks": [{"what": w.label, "name": w.name, "result": {
            "rewrapped": "re-wrapped under the new PIN",
            "other-pin": "opens with a different PIN -- unchanged",
            "unreadable": "could not be read -- unchanged",
        }.get(w.status, w.status)} for w in wraps],
    }
    if not wraps:
        report["locks"].append({"what": "keys", "name": "",
                                "result": "none stored yet -- nothing to re-wrap"})
    if not dropped:
        # The change is done; only the tidy-up failed (a file in use). Say
        # so: that folder still holds the keys under the OLD PIN.
        report["note"] = ("the rollback copy could not be deleted: %s -- "
                          "delete that folder by hand; it holds your keys "
                          "under the OLD PIN" % root)
    try:
        d.log("office PIN changed in Settings; re-wrapped: %s; home PIN %s"
              % (", ".join(w.name for w in wraps if w.status == "rewrapped")
                 or "none", report["home_pin"]))
    except Exception:
        pass
    try:
        extra = d.after_change(new_pin, report)
        if isinstance(extra, dict):
            report.update(extra)
    except Exception:
        pass
    return report


def _wake_after_change(new_pin: str, report: dict) -> dict:
    """Best-effort proof that the new PIN opens what it now holds: wake the
    vault with it and (if asleep) the signer. Then witness the change on the
    logbook -- names only, never PIN material."""
    out = {}
    try:
        from app import secrets_vault
        v = secrets_vault.on_pin_unlock(new_pin)
        out["vault"] = {"ok": bool(v.get("ok")), "state": v.get("state"),
                        "error": v.get("error")}
    except Exception as exc:
        out["vault"] = {"ok": False, "error": str(exc)[:120]}
    try:
        from app import ops_chain
        if not ops_chain.is_unlocked():
            ops_chain.unlock_with_pin(new_pin)
        out["signer"] = "awake" if ops_chain.is_unlocked() else "locked"
    except Exception:
        out["signer"] = "locked"
    try:
        from app import ops_chain
        ops_chain.emit("rotation/v1", {
            "action": "office_pin_changed",
            "rewrapped": [l["name"] for l in report.get("locks", [])
                          if l.get("result", "").startswith("re-wrapped")],
            "home_pin": report.get("home_pin"),
        })
    except Exception:
        pass
    return out
