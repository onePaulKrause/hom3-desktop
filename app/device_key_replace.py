"""
device_key_replace -- replace this device's signing key from Settings.

The in-app ceremony creates a signing key once. This is the other
half: a device that already has a key gets a NEW one, made from 24 NEW
words, with the handoff recorded in the logbook:

  1. the office PIN is verified; the CURRENT key is opened (with the office
     PIN, or the PIN it was made with if that differs -- e.g. a key made at
     a terminal under a separate home PIN)
  2. the current key files are COPIED to data/key-archive/<stamp>-device-0-
     0-v1/ (kept: forensic record of a revoked key;
     scripts/burn_old_keys.py destroys it when you say so)
  3. the new key is derived from the new words at m/HOME'/0'/0' and stored
     in the same slot, wrapped under the office PIN (the same code path the
     console recovery and the first-run ceremony use)
  4. one logbook transaction: the OLD key signs key-rotation/v1 (its last
     act names its successor), the old signer is marked revoked, the new
     signer registers and signs device/v1 with supersedes_pubkey
  5. the session signer switches to the new key
Any failure in 3-4 puts the old key file back and rolls the logbook
transaction back: nothing changed.

A key that signs with ML-DSA-87 as well as Ed25519 (app/pq_sign.py)
is two keys, and both are replaced. The old key signs its handoff with
both (or the replacement is refused: one signature where two are due would
break its chain), the handoff names the new key's identity (both keys'
fingerprint), the new key's first entry is its pq-key/v1, and the old
post-quantum key file is archived and, on any failure, put back with the
other (or removed again, where there was none). The app always signs with device slot 0
(ops_chain, health, preflight), so the new key takes that slot rather than
a new index.

A key made now also has a certificate from its home's root
(app/root_sign.py), kept beside the two keys. New words are a new root, so
the new key gets the new root's certificate; the old key's certificate
file is archived and put back with the others on any failure. The handoff
the old key signs also names the new key's root ("new_root").

What this device keeps sealed at rest (app/at_rest.py: received
messages, its copies of what it sent, finished envelopes, refused
messages' starts) is sealed to its message key, which is replaced with the
signing key. In step 4, in the same transaction, every such seal is opened
with the old message key and made again to the new one; a sealed message
that arrived while the device was locked, for the old key, is opened with
it and kept sealed at rest to the new one; and the new public message key
is noted for what arrives while the device is locked. If any of that
fails, the replacement fails and nothing changes. The old message key is
opened (with the PIN that opens the old signing key) before the new key
is made, and dropped at the end; it stays in the archive with the others.

Pure module: no FastAPI. Dependencies resolve lazily so tests can inject a
temporary keystore and database. ASCII-only.
"""
from __future__ import annotations

import os
import secrets
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.office_pin_change import CUSTODY_LOCK, ChangeError

DEVICE_INDEX = 0


class ReplaceError(ChangeError):
    pass


@dataclass
class Deps:
    connect: object = None
    keys_mod: object = None
    keystore_mod: object = None
    logbook_mod: object = None
    ops_chain_mod: object = None
    device_ks: object = None
    archive_root: Path = None


def _resolve(d: Deps | None) -> Deps:
    d = d or Deps()
    if d.connect is None:
        from app import db
        d.connect = db.connect
    if d.keys_mod is None:
        from app import keys
        d.keys_mod = keys
    if d.keystore_mod is None:
        from app import keystore
        d.keystore_mod = keystore
    if d.logbook_mod is None:
        from app import logbook
        d.logbook_mod = logbook
    if d.ops_chain_mod is None:
        from app import ops_chain
        d.ops_chain_mod = ops_chain
    if d.device_ks is None:
        d.device_ks = d.keystore_mod.get_keystore(backend="file")
    if d.archive_root is None:
        # the archive scripts/burn_old_keys.py works on (relative data/,
        # exactly as keys.py resolves the keystore)
        d.archive_root = Path("data") / "key-archive"
    return d


def _slot(d: Deps) -> str:
    return d.keys_mod.ks_name_for_device(DEVICE_INDEX, d.keys_mod.PURPOSE_SIGNING)


def key_present(deps: Deps | None = None) -> bool:
    d = _resolve(deps)
    return bool(d.device_ks.exists(_slot(d)))


def open_current_key(office_pin: str, old_key_pin: str = "",
                     deps: Deps | None = None) -> bytes:
    """Return the current signing key's private bytes, or refuse with a
    reason the page can act on (need_old_key_pin)."""
    d = _resolve(deps)
    slot = _slot(d)
    if not d.device_ks.exists(slot):
        raise ReplaceError(409, "no signing key on this device yet -- create "
                                "one (nothing to replace)")
    use = old_key_pin or office_pin
    bad_pin = getattr(d.keystore_mod, "KeyStoreBadPinError", ())
    try:
        return bytes(d.device_ks.retrieve(slot, use))
    except bad_pin:
        if old_key_pin:
            raise ReplaceError(401, "that PIN does not open your current "
                                    "signing key", need_old_key_pin=True)
        raise ReplaceError(401, "your current signing key does not open with "
                                "your office PIN. It was made with a different "
                                "PIN (a terminal ceremony asks for its own "
                                "PIN). Enter that PIN below.",
                           need_old_key_pin=True)
    except Exception as exc:
        raise ReplaceError(500, "your current signing key could not be read: "
                                "%s" % str(exc)[:120])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp-keyreplace")
    tmp.write_bytes(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def replace(*, office_pin: str, old_key_pin: str, mnemonic: str,
            device_name: str = "device-0", deps: Deps | None = None) -> dict:
    """Replace the signing key. Caller has verified the office PIN and the
    four-word paper check. Raises ReplaceError; nothing changes on failure."""
    d = _resolve(deps)
    if not CUSTODY_LOCK.acquire(blocking=False):
        raise ReplaceError(409, "another PIN or key change is running; wait "
                                "for it to finish")
    try:
        return _replace_locked(d, office_pin, old_key_pin, mnemonic,
                               device_name)
    finally:
        CUSTODY_LOCK.release()


def _replace_locked(d: Deps, office_pin: str, old_key_pin: str,
                    mnemonic: str, device_name: str) -> dict:
    keys, logbook, oc = d.keys_mod, d.logbook_mod, d.ops_chain_mod
    slot = _slot(d)
    path = keys.derivation_path(DEVICE_INDEX)

    old_priv = open_current_key(office_pin, old_key_pin, d)
    old_signer = logbook.Signer.from_private_bytes(
        old_priv, name=device_name, derivation_path=path)
    old_pub = old_signer.pubkey_hex
    # A key that signs with ML-DSA-87 too signs its handoff with both
    from app import pq_sign
    try:
        old_signer.pq = pq_sign.open_slot(d.device_ks, old_key_pin or office_pin,
                                          DEVICE_INDEX, old_pub)
    except pq_sign.PQError as exc:
        raise ReplaceError(409, "your current key signs with ML-DSA-87 as well "
                                "as Ed25519 and that key cannot be used, so it "
                                "cannot sign the handoff: %s" % str(exc)[:240])

    # The old message key, opened now (the slot is replaced below):
    # what is sealed at rest to it is sealed again to the new key
    old_msg = _old_message_key(d, old_key_pin or office_pin, old_pub)

    enc_path = Path(d.device_ks._enc_path(slot))
    salt_path = Path(d.device_ks._salt_path(slot))
    enc_bytes = enc_path.read_bytes()
    salt_bytes = salt_path.read_bytes() if salt_path.exists() else None
    # the post-quantum key's two files and the root certificate
    pq_paths = tuple(pq_sign.key_files(d.device_ks, DEVICE_INDEX))
    pq_before = [p.read_bytes() if p.exists() else None for p in pq_paths]

    stamp = time.strftime("%Y%m%d-%H%M%S")
    arch = Path(d.archive_root) / ("%s-%s" % (stamp, slot.replace("/", "-")))
    if arch.exists():
        arch = Path(str(arch) + "-" + secrets.token_hex(3))
    arch.mkdir(parents=True, exist_ok=True)
    for src in (enc_path, salt_path) + pq_paths:
        if src.exists():
            shutil.copy2(src, arch / src.name)

    # Background emits must not sign with a key that is about to be revoked.
    was_awake = bool(oc.is_unlocked())
    try:
        oc.lock_session()
    except Exception:
        pass

    def _put_back() -> None:
        _atomic_write(enc_path, enc_bytes)
        if salt_bytes is not None:
            _atomic_write(salt_path, salt_bytes)
        for p, before in zip(pq_paths, pq_before):      # And its post-quantum key (and certificate), as it was
            try:
                if before is None:
                    if p.exists():
                        p.unlink()
                else:
                    _atomic_write(p, before)
            except OSError:
                pass
        if was_awake:
            try:
                oc.unlock_with_pin(old_key_pin or office_pin)
            except Exception:
                pass

    try:
        try:
            res = keys.recover_from_master_mnemonic(
                mnemonic=mnemonic, device_index=DEVICE_INDEX,
                home_pin=office_pin)
        except ValueError as exc:
            raise ReplaceError(400, "the new words did not form a valid "
                                    "master: %s" % str(exc)[:120])
        new_priv = bytes(keys.load_device_private_key(
            home_pin=office_pin, device_index=DEVICE_INDEX))
        new_signer = logbook.Signer.from_private_bytes(
            new_priv, name=device_name, derivation_path=path)
        new_pub = new_signer.pubkey_hex
        if new_pub == old_pub:
            raise ReplaceError(400, "the new key equals the old one; nothing "
                                    "to replace")
        if res is not None and getattr(res, "device_pubkey_hex", new_pub) != new_pub:
            raise ReplaceError(500, "stored key does not match the derived "
                                    "key; nothing changed")
        with d.connect() as conn:
            row = conn.execute(
                "SELECT name FROM logbook.logbook_signers WHERE pubkey_hex = ?",
                (old_pub,)).fetchone()
            if row is None:
                # A key made at a terminal whose registration never landed:
                # record it so its revocation has a row.
                logbook.register_signer(conn, logbook.Signer.from_private_bytes(
                    old_priv, name=device_name + " (pre-replace)",
                    derivation_path=path))
            handoff = {
                "old_pubkey": old_pub,
                "old_path": path,
                "new_pubkey": new_pub,
                "new_path": path,
                "new_device_index": DEVICE_INDEX,
                "reason": "operator-initiated",
                "method": "settings: new 24-word master",
            }
            if getattr(new_signer, "pq", None) is not None:
                # The successor's identity is both its keys
                handoff["new_pq_alg"] = pq_sign.ALG
                handoff["new_identity"] = pq_sign.fingerprint(new_pub, new_signer.pq.public_bytes)
                new_root = pq_sign.root_of(new_signer)
                if new_root:
                    handoff["new_root"] = new_root                # And the root that certifies it
            rot = logbook.emit(conn, "key-rotation/v1", handoff, old_signer)
            conn.execute(
                "UPDATE logbook.logbook_signers SET revoked_ts = ? "
                "WHERE pubkey_hex = ? AND revoked_ts IS NULL",
                (_now_iso(), old_pub))
            logbook.register_signer(conn, new_signer)
            dev = logbook.emit(conn, "device/v1", {
                "name": device_name,
                "derivation_path": path,
                "pubkey": new_pub,
                "supersedes_pubkey": old_pub,
            }, new_signer)
            # What is kept sealed at rest goes over to the new message
            # key in this same transaction (app/at_rest.py); a failure here
            # fails the replacement and nothing changes
            from app import at_rest, sealed_comms
            new_msg = pq_sign.message_key_for(new_pub)
            new_public = new_msg.public if new_msg is not None else None
            if old_msg is not None:
                sealed_comms.open_held(conn, key=old_msg, public=new_public, signer=new_signer)
            at_rest.reseal(conn, old_msg, new_public, new_pub)
            if new_msg is not None and getattr(new_signer, "pq", None) is not None:
                sealed_comms.note_device_key(conn, new_pub, pq_sign.fingerprint(new_pub, new_signer.pq.public_bytes),
                                             new_msg.key_id)
    except ReplaceError:
        _put_back()
        _drop_quietly(arch)
        raise
    except Exception as exc:
        _put_back()
        _drop_quietly(arch)
        raise ReplaceError(500, "key replacement failed; your current key was "
                                "put back and nothing changed (%s)"
                                % str(exc)[:160])
    finally:
        old_priv = b"\x00" * 32
        old_msg = None

    signer_state = "locked"
    try:
        oc.unlock_with_pin(office_pin)
        signer_state = "awake" if oc.is_unlocked() else "locked"
    except Exception:
        signer_state = "locked"
    try:
        (arch / "ABOUT.txt").write_text(
            "Revoked signing key, archived by Settings key replacement at %s.\n"
            "Still wrapped under the PIN it was made with. Its last act signed\n"
            "the key-rotation/v1 handoff to %s.\n"
            "Keep it for forensic verification of old logbook entries, or\n"
            "delete this folder; it is no longer used for signing.\n"
            % (stamp, new_pub), encoding="ascii")
    except Exception:
        pass
    return {
        "device_pubkey_hex": new_pub,
        "old_pubkey_hex": old_pub,
        "derivation_path": path,
        "device_index": DEVICE_INDEX,
        "archive": str(arch),
        "rotation_event": rot,
        "device_event": dev,
        "signer": signer_state,
        "signs_with": (pq_sign.TEXT_BOTH if getattr(new_signer, "pq", None) is not None
                       else pq_sign.TEXT_CLASSICAL),
        "root": pq_sign.root_of(new_signer),                      # The new key's root identity, or None
    }


def _old_message_key(d: Deps, pin: str, old_pub: str):
    """The current key's message key (app/msg_seal.py), or None: it has
    none, or it does not open (then what was sealed at rest to it stays
    sealed to it, and the Comms page counts it as sealed to another key)."""
    from app import msg_seal, pq_sign
    have = pq_sign.message_key_for(old_pub)
    if have is not None:
        return have
    try:
        return msg_seal.open_slot(d.device_ks, pin, DEVICE_INDEX, old_pub)
    except Exception:
        return None


def _drop_quietly(p: Path) -> None:
    try:
        shutil.rmtree(p)
    except Exception:
        pass
