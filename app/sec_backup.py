"""Encrypted recovery blob (security tool 6).

One passphrase -> one file -> a new machine. Format:
  b"HOMEBLOB1" | 16B scrypt salt | 12B AESGCM nonce | ciphertext(zip)
  (HOMEBLOB2 is the same with Argon2id, 256 MiB, in place of scrypt; new
  blobs are made with it and both can be restored.)
Contents: the databases, settings and locked keys in data/, and
firstmate/data. NOT in it: models (re-downloadable, hash-pinned), pictures,
sound and video of any room (they can be huge; their lists are in it), the
portal's browser profile, the copies in data/backups, and .env.
RESTORE never overwrites a live install: it stages to restore_staged/ and
the operator moves files deliberately. Sovereignty includes the right to
not have your running system clobbered by a button.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
FMDATA = ROOT / "firstmate" / "data"
MAGIC = b"HOMEBLOB2"  # v2: Argon2id (v1 was scrypt; still restorable)


def _derive(passphrase: str, salt: bytes) -> bytes:
    # Review Flag 3: the blob can restore recovery-critical material,
    # so its KDF must match the vault, not be a weaker door to the same
    # house. Argon2id (the vault family) at 256 MiB — far past scrypt
    # n=2^14. The magic byte records the KDF so old blobs still restore.
    from argon2.low_level import hash_secret_raw, Type
    return hash_secret_raw(
        secret=passphrase.encode("utf-8"), salt=salt,
        time_cost=3, memory_cost=262144, parallelism=4,
        hash_len=32, type=Type.ID)


# Folders of data/ that stay out: copies of what is in the blob already,
# files waiting to be put in place, a browser's own files
LEFT_OUT = {"backups", "restore_staged", "portal"}
# Folders whose pictures, sound and video stay out; their lists are kept
MEDIA = {"media", "music", "creator", "received", "blobs", "thumbnails"}
KEPT = (".json", ".db", ".txt")


def _collect() -> bytes:
    from app import backup
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z, tempfile.TemporaryDirectory() as tmp:
        roots = [(DATA, "data"), (FMDATA, "firstmate_data")]
        for base, arc in roots:
            if not base.exists():
                continue
            for f in base.rglob("*"):
                if not f.is_file():
                    continue
                rel = f.relative_to(base)
                parts = set(p.lower() for p in rel.parts[:-1])
                if parts & LEFT_OUT or f.name == ".env":
                    continue
                if parts & MEDIA and f.suffix.lower() not in KEPT:
                    continue
                if f.name.endswith(("-wal", "-shm", "-journal")):
                    continue        # a database's working files: their content is in its copy
                if f.stat().st_size > 256 * 1024 * 1024:
                    continue  # blob is for state, not bulk
                src = f
                if f.suffix.lower() == ".db":
                    # HOM3 is running: a whole copy of the database as it is
                    # at one moment, not its file while it is written to
                    copy = Path(tmp) / f.name
                    copy.unlink(missing_ok=True)
                    backup._safe_copy(f, copy)
                    src = copy if copy.exists() else f
                z.write(src, f"{arc}/{rel}")
        z.writestr("MANIFEST.json", json.dumps({
            "created_unix": int(time.time()),
            "schema": "homeblob/v1",
            "excludes": ["models (hash-pinned, re-downloadable)",
                          "pictures, sound and video (their lists are included)",
                          "the portal's browser profile", "data/backups", ".env"],
        }, indent=1))
    return buf.getvalue()


def create(passphrase: str) -> bytes:
    if len(passphrase or "") < 8:
        raise ValueError("passphrase must be at least 8 characters")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, nonce = os.urandom(16), os.urandom(12)
    key = _derive(passphrase, salt)
    ct = AESGCM(key).encrypt(nonce, _collect(), MAGIC)
    return MAGIC + salt + nonce + ct


def restore_stage(blob: bytes, passphrase: str) -> dict:
    if not (blob.startswith(MAGIC) or blob.startswith(b"HOMEBLOB1")):
        return {"ok": False, "error": "not a HOM3 recovery blob"}
    legacy = blob.startswith(b"HOMEBLOB1")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    ml = len(MAGIC)
    salt = blob[ml:ml + 16]
    nonce = blob[ml + 16:ml + 28]
    ct = blob[ml + 28:]
    try:
        if legacy:
            from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
            key = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1).derive(passphrase.encode())
            plain = AESGCM(key).decrypt(nonce, ct, b"HOMEBLOB1")
        else:
            plain = AESGCM(_derive(passphrase, salt)).decrypt(nonce, ct, MAGIC)
    except Exception:
        return {"ok": False, "error": "wrong passphrase (or corrupted blob)"}
    stage = DATA / "restore_staged" / time.strftime("%Y%m%d-%H%M%S")
    stage.mkdir(parents=True, exist_ok=True)
    names = []
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        for info in z.infolist():
            # zip-slip guard
            dest = (stage / info.filename).resolve()
            if not str(dest).startswith(str(stage.resolve())):
                continue
            z.extract(info, stage)
            names.append(info.filename)
    return {"ok": True, "staged_to": str(stage.relative_to(ROOT)),
            "files": len(names),
            "note": "staged, NOT applied — review and move files deliberately; "
                    "a live system never gets clobbered by a button"}
