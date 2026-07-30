"""
Content-addressed blob store for Library media (home1v).

Media (photo/video/audio) is stored at data/library/blobs/<sha256> --
the filename IS the content hash. Documents stay in-zip (unchanged).
See SPEC-library-media-CAS-v2.md and the Overwatch reviews.

Key properties (per Overwatch rulings):
  - Content-addressed: filename = sha256(plaintext). Integrity by
    construction; immutable; free dedup.
  - Hash-only path construction: the blob path is built ONLY from a
    validated 64-hex-char hash, never from a user-supplied filename.
  - Streamed write with a streamed-byte-count cap (5GB), checked against
    ACTUAL bytes written, never a declared Content-Length.
  - Range-streaming read in bounded chunks; NEVER whole-file-in-memory
    (hard condition -- Ty's 8GB machine would OOM otherwise).
  - Decrypt seam shaped to per-chunk AES-GCM: a BlobReader exposes a
    chunk-indexed transform with per-chunk framing shape. v0.1 wires the
    IDENTITY transform (plaintext at rest, matching the document
    posture). Encryption-at-rest fills the seam later WITHOUT changing
    the seam signature -- the interface is GCM-shaped now so the later
    fill-in is a drop-in, not a re-architecture.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Protocol


_HASH_RE = re.compile(r"^[a-f0-9]{64}$")

# Fixed chunk size. Range requests map to chunk boundaries. This is also
# the per-chunk-GCM framing unit when encryption-at-rest is filled in.
CHUNK_BYTES = 1024 * 1024  # 1 MB

MAX_BLOB_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB streamed-byte-count cap


class BlobTooLargeError(Exception):
    """Raised when a streamed write exceeds MAX_BLOB_BYTES. The message
    tells the operator what to do, so the reject reads as a designed
    limit rather than a bug."""
    def __init__(self, limit_bytes: int):
        gb = limit_bytes // (1024 * 1024 * 1024)
        super().__init__(
            f"file exceeds the {gb} GB single-artifact limit. For very "
            f"large video, split it or transcode to a smaller file "
            f"externally first, then ingest the pieces."
        )


def validate_hash(h: str) -> str:
    """Return the hash if it is a valid 64-char lowercase hex sha256,
    else raise ValueError. Used to gate ALL path construction."""
    if not _HASH_RE.match(h):
        raise ValueError("invalid blob hash (must be 64-char lowercase hex sha256)")
    return h


def blob_path(blobs_dir: Path, content_hash: str) -> Path:
    """Build the on-disk path for a blob from its hash ONLY. The hash is
    validated first; a user-supplied filename is NEVER used here."""
    h = validate_hash(content_hash)
    return blobs_dir / h


# ----------------------------------------------------------------------
# The decrypt seam (GCM-shaped, identity in v0.1)
# ----------------------------------------------------------------------

class ChunkTransform(Protocol):
    """Per-chunk transform applied on read. Shaped to per-chunk AES-GCM:
    the transform receives the chunk bytes AND its chunk index (the GCM
    nonce derivation input), and returns the plaintext chunk. v0.1 wires
    IdentityTransform; the encryption-at-rest gate wires a GcmTransform
    with the same signature."""
    def __call__(self, chunk: bytes, chunk_index: int) -> bytes: ...


def identity_transform(chunk: bytes, chunk_index: int) -> bytes:
    """v0.1: plaintext at rest. No-op. The seam exists so encryption is a
    fill-in later, not a rewrite. When encryption-at-rest lands, this is
    replaced by a GCM transform that authenticates + decrypts each chunk
    (failing authentication on a tampered ciphertext chunk before the
    bytes reach the player)."""
    return chunk


@dataclass
class BlobReader:
    """Range-aware, chunk-streaming reader over a content-addressed blob.

    NEVER reads the whole blob into memory. Streams CHUNK_BYTES at a
    time, applies the (optional) per-chunk transform, yields the bytes
    covering the requested range.

    The transform is chunk-indexed (GCM-shaped). v0.1 uses
    identity_transform; the signature is final so the encryption fill-in
    doesn't change the seam.
    """
    path: Path
    transform: ChunkTransform = identity_transform
    chunk_bytes: int = CHUNK_BYTES

    def size(self) -> int:
        return self.path.stat().st_size

    def stream_range(self, start: int, end_inclusive: int) -> Iterator[bytes]:
        """Yield bytes for [start, end_inclusive]. Reads chunk-aligned so
        a per-chunk transform (GCM auth/decrypt) operates on whole framing
        units, then trims to the exact requested sub-range.

        Range -> "which chunks cover these bytes": we read each covering
        chunk, transform it, and slice the portion inside [start, end]."""
        if start < 0 or end_inclusive < start:
            return
        first_chunk = start // self.chunk_bytes
        last_chunk = end_inclusive // self.chunk_bytes
        with open(self.path, "rb") as f:
            for idx in range(first_chunk, last_chunk + 1):
                chunk_start = idx * self.chunk_bytes
                f.seek(chunk_start)
                raw = f.read(self.chunk_bytes)
                if not raw:
                    break
                plain = self.transform(raw, idx)
                # Slice the portion of this chunk inside the requested range
                lo = max(start, chunk_start) - chunk_start
                hi = min(end_inclusive, chunk_start + len(plain) - 1) - chunk_start
                if hi >= lo:
                    yield plain[lo:hi + 1]

    def stream_all(self) -> Iterator[bytes]:
        """Yield the whole blob in chunks (still never whole-file-in-mem)."""
        total = self.size()
        if total == 0:
            return
        yield from self.stream_range(0, total - 1)


# ----------------------------------------------------------------------
# Writing blobs (streamed, content-addressed, capped, dedup)
# ----------------------------------------------------------------------

def write_blob_from_bytes(blobs_dir: Path, data: bytes) -> str:
    """Write bytes to the blob store, returning the content hash.

    For callers that already hold the full bytes in memory (e.g. a small
    upload already parsed). Still enforces the cap. For truly large
    streamed uploads use write_blob_streamed.
    """
    if len(data) > MAX_BLOB_BYTES:
        raise BlobTooLargeError(MAX_BLOB_BYTES)
    h = hashlib.sha256(data).hexdigest()
    blobs_dir.mkdir(parents=True, exist_ok=True)
    dest = blob_path(blobs_dir, h)
    if dest.exists():
        return h  # dedup: identical bytes already stored
    # Write to a temp then rename (atomic, avoids partial blobs under the
    # final hash-name if interrupted).
    tmp = dest.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dest)
    return h


def write_blob_streamed(blobs_dir: Path, chunks: Iterator[bytes]) -> tuple[str, int]:
    """Stream chunks to a temp file, hashing as we go, enforcing the cap
    against ACTUAL streamed bytes (not a declared length). Returns
    (content_hash, total_bytes). Renames temp -> blobs/<hash> at the end
    (dedup if it already exists).

    NEVER holds the whole file in memory.
    """
    blobs_dir.mkdir(parents=True, exist_ok=True)
    hasher = hashlib.sha256()
    total = 0
    # Write to a process-unique temp; we don't know the hash until done.
    tmp = blobs_dir / f".incoming-{os.getpid()}-{id(chunks)}.tmp"
    try:
        with open(tmp, "wb") as f:
            for chunk in chunks:
                total += len(chunk)
                if total > MAX_BLOB_BYTES:
                    raise BlobTooLargeError(MAX_BLOB_BYTES)
                hasher.update(chunk)
                f.write(chunk)
        h = hasher.hexdigest()
        dest = blob_path(blobs_dir, h)
        if dest.exists():
            os.remove(tmp)  # dedup
        else:
            os.replace(tmp, dest)
        return h, total
    finally:
        if tmp.exists():
            try:
                os.remove(tmp)
            except OSError:
                pass


def blob_exists(blobs_dir: Path, content_hash: str) -> bool:
    try:
        return blob_path(blobs_dir, content_hash).exists()
    except ValueError:
        return False


def verify_blob(blobs_dir: Path, content_hash: str) -> str:
    """Return the integrity tri-state for a blob (CAS form of the S2
    reader check):
      'verified' -- blob exists and re-hashes to its name
      'mismatch' -- blob exists but bytes don't hash to the name (corruption)
      'absent'   -- no blob with this hash in the local store

    NOTE: for ENCRYPTED blobs this checks the plaintext hash by
    decrypting+streaming (see EncryptedBlobReader). For plaintext blobs
    it hashes the on-disk bytes directly.
    """
    try:
        p = blob_path(blobs_dir, content_hash)
    except ValueError:
        return "absent"
    if not p.exists():
        # Maybe it's stored encrypted (sidecar .enc)
        enc = p.with_suffix(".enc")
        if not enc.exists():
            return "absent"
        # Decrypt-stream and hash the plaintext
        try:
            reader = EncryptedBlobReader(path=enc)
            hasher = hashlib.sha256()
            for chunk in reader.stream_all():
                hasher.update(chunk)
            return "verified" if hasher.hexdigest() == content_hash else "mismatch"
        except Exception:
            return "mismatch"
    hasher = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            chunk = f.read(CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
    return "verified" if hasher.hexdigest() == content_hash else "mismatch"


# ----------------------------------------------------------------------
# Encryption-at-rest (home1w): per-chunk AES-GCM, fills the GCM-shaped seam
# ----------------------------------------------------------------------
#
# Per Overwatch's v2 ruling: per-chunk AES-GCM, NOT CTR. Each chunk carries
# its own authentication tag, so a tampered ciphertext chunk fails
# authentication at decrypt time -- before the bytes reach the player. The
# CAS content-hash protects PLAINTEXT integrity; per-chunk GCM protects the
# encrypted-at-rest CIPHERTEXT integrity. Both, because they protect
# different things.
#
# On-disk encrypted blob format (.enc sidecar):
#   [4-byte magic 'HEB1'][1-byte version][8-byte plaintext-length LE]
#   then repeating frames, one per plaintext chunk:
#     [12-byte nonce][4-byte ciphertext-length LE][ciphertext incl 16B GCM tag]
# The nonce is random per chunk (stored), so seeking decrypts only the
# covering chunks. Chunk index is bound via GCM associated_data to defeat
# chunk-reordering.
#
# The content address (blob filename / sha256) is of the PLAINTEXT, so
# encryption-at-rest does not change content-addressing or break dedup.

_ENC_MAGIC = b"HEB1"
_ENC_VERSION = 1
_NONCE_LEN = 12
_GCM_TAG_LEN = 16


def _media_key_candidates() -> list[bytes]:
    """v6r: media keys, newest first. [0] = domain-separated subkey off the
    PIN-wrapped session vault key (used for all NEW blobs). A legacy key
    carried through the vault re-key rides second so blobs encrypted under
    the old .env master stay readable. Empty while the vault is locked --
    callers already treat that as fail-closed (locked / not set)."""
    keys: list[bytes] = []
    try:
        from app import secrets_vault
        k = secrets_vault.derive_subkey(b"home-media-blob-v1")
        if k:
            keys.append(k)
        legacy_hex = secrets_vault.get_secret_by_name(
            secrets_vault.LEGACY_MEDIA_KEY_NAME)
        if legacy_hex:
            try:
                keys.append(bytes.fromhex(legacy_hex))
            except ValueError:
                pass
    except Exception:
        pass
    return keys


def _media_key() -> bytes | None:
    c = _media_key_candidates()
    return c[0] if c else None


def encryption_available() -> bool:
    """True if a media key can be derived (Vault master key present)."""
    return _media_key() is not None


def write_encrypted_blob_streamed(
    blobs_dir: Path, chunks: Iterator[bytes],
) -> tuple[str, int]:
    """Encrypt-at-rest variant of write_blob_streamed. Hashes the
    PLAINTEXT (for the content address), encrypts each chunk under
    per-chunk AES-GCM, writes the .enc framed file named by the plaintext
    hash. Enforces the cap on actual plaintext bytes. Dedup by plaintext
    hash. NEVER whole-file-in-memory.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    import secrets as _secrets
    key = _media_key()
    if key is None:
        raise RuntimeError("media key unavailable (vault locked or master key unset)")
    aes = AESGCM(key)

    blobs_dir.mkdir(parents=True, exist_ok=True)
    hasher = hashlib.sha256()
    total = 0
    tmp = blobs_dir / f".incoming-{os.getpid()}-{id(chunks)}.enctmp"
    # We need fixed-size plaintext framing so reads are deterministic:
    # re-chunk the incoming stream to CHUNK_BYTES plaintext units.
    buf = bytearray()
    chunk_index = 0
    try:
        with open(tmp, "wb") as f:
            f.write(_ENC_MAGIC)
            f.write(bytes([_ENC_VERSION]))
            length_pos = f.tell()
            f.write((0).to_bytes(8, "little"))  # placeholder plaintext length

            def _emit(plain: bytes, idx: int):
                nonce = _secrets.token_bytes(_NONCE_LEN)
                ct = aes.encrypt(nonce, plain, idx.to_bytes(8, "little"))
                f.write(nonce)
                f.write(len(ct).to_bytes(4, "little"))
                f.write(ct)

            for chunk in chunks:
                buf.extend(chunk)
                total += len(chunk)
                if total > MAX_BLOB_BYTES:
                    raise BlobTooLargeError(MAX_BLOB_BYTES)
                hasher.update(chunk)
                while len(buf) >= CHUNK_BYTES:
                    plain = bytes(buf[:CHUNK_BYTES])
                    del buf[:CHUNK_BYTES]
                    _emit(plain, chunk_index)
                    chunk_index += 1
            if buf:
                _emit(bytes(buf), chunk_index)
            # backfill plaintext length
            f.seek(length_pos)
            f.write(total.to_bytes(8, "little"))

        h = hasher.hexdigest()
        dest = blob_path(blobs_dir, h).with_suffix(".enc")
        if dest.exists():
            os.remove(tmp)  # dedup
        else:
            os.replace(tmp, dest)
        return h, total
    finally:
        if tmp.exists():
            try:
                os.remove(tmp)
            except OSError:
                pass


@dataclass
class EncryptedBlobReader:
    """Range-aware reader over a per-chunk-GCM encrypted blob (.enc).

    Decrypts+authenticates only the chunks covering the requested range,
    then slices the sub-range. A tampered ciphertext chunk raises at
    decrypt (InvalidTag) before bytes are served. NEVER whole-file-in-mem.
    """
    path: Path
    chunk_bytes: int = CHUNK_BYTES

    def _frames(self):
        """Yield (chunk_index, plaintext_offset, plaintext_len, file_offset,
        ct_len) for each frame, without decrypting. Cheap header scan."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa
        with open(self.path, "rb") as f:
            magic = f.read(4)
            if magic != _ENC_MAGIC:
                raise ValueError("not a HOME encrypted blob")
            ver = f.read(1)
            total = int.from_bytes(f.read(8), "little")
            idx = 0
            pt_off = 0
            while pt_off < total:
                nonce = f.read(_NONCE_LEN)
                if len(nonce) < _NONCE_LEN:
                    break
                ct_len = int.from_bytes(f.read(4), "little")
                ct_pos = f.tell()
                pt_len = ct_len - _GCM_TAG_LEN
                yield (idx, pt_off, pt_len, ct_pos, ct_len, nonce)
                f.seek(ct_pos + ct_len)
                pt_off += pt_len
                idx += 1

    def size(self) -> int:
        with open(self.path, "rb") as f:
            f.seek(5)  # past magic+version
            return int.from_bytes(f.read(8), "little")

    def stream_range(self, start: int, end_inclusive: int) -> Iterator[bytes]:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        # v6r: candidate keys -- session subkey first, then the vault-carried
        # legacy key; GCM auth failure selects the right one per frame.
        _cands = _media_key_candidates()
        if not _cands:
            raise RuntimeError("media key unavailable (vault locked)")
        aes = AESGCM(_cands[0])
        _alt = [AESGCM(k) for k in _cands[1:]]
        with open(self.path, "rb") as f:
            for (idx, pt_off, pt_len, ct_pos, ct_len, nonce) in self._frames():
                chunk_lo = pt_off
                chunk_hi = pt_off + pt_len - 1
                if chunk_hi < start or chunk_lo > end_inclusive:
                    continue
                f.seek(ct_pos)
                ct = f.read(ct_len)
                try:
                    plain = aes.decrypt(nonce, ct, idx.to_bytes(8, "little"))
                except Exception:
                    plain = None
                    for _a in _alt:
                        try:
                            plain = _a.decrypt(nonce, ct,
                                               idx.to_bytes(8, "little"))
                            break
                        except Exception:
                            continue
                    if plain is None:
                        raise
                lo = max(start, chunk_lo) - chunk_lo
                hi = min(end_inclusive, chunk_hi) - chunk_lo
                if hi >= lo:
                    yield plain[lo:hi + 1]

    def stream_all(self) -> Iterator[bytes]:
        total = self.size()
        if total == 0:
            return
        yield from self.stream_range(0, total - 1)
