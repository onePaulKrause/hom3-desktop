"""
KeyStore — PIN-derived at-rest encryption for the device sub-key(s).

Cross-platform, OS-vendor-independent. Replaces the Sprint 1 design that
used Windows Credential Manager / DPAPI, per Overwatch patch 2026-05-21.

Sovereignty principle (the boat scenario):
    If H2 is reformatted to Ubuntu mid-voyage, the encrypted device
    sub-key file from the Windows install can be carried to the new
    OS install and unlocked with the same Home PIN.

Architecture:
    Layer 0: BIP39 master mnemonic (cold, paper)
    Layer 1: BIP32-derived device sub-key, encrypted at-rest by
                 Argon2id(PIN, device_salt) -> 32-byte at-rest key
                 AES-256-GCM(at-rest_key, device_sub_key) -> .enc file
             Cross-platform; one file per (device_index, purpose).
    Layer 2: PIN — same PIN protects the at-rest key. They are ONE
             password, not two. Overwatch's patch collapsed the
             previously-separate concern.

Files written (in `data/` by default):

    device-0-0.enc    Encrypted device sub-key for (index=0, purpose=0)
    device-0-0.salt   Per-device salt (32 bytes, not secret)

Multiple devices (after rotation or per-purpose keys) → multiple files
with distinct names. The salt is stored separately from the .enc for
operator transparency — they can inspect or copy each independently.

File format for .enc (binary, self-describing):

    Offset  Bytes   Field
    ------  -----   -----
    0       4       magic 'HOMK' (HOME Key)
    4       2       format version (uint16 BE, currently 1)
    6       1       cipher id (0x01 = AES-256-GCM)
    7       1       kdf id (0x01 = Argon2id)
    8       4       memory_cost (uint32 BE) — KB
    12      4       time_cost (uint32 BE)
    16      1       parallelism (uint8)
    17      1       reserved (0)
    18      2       salt length (uint16 BE) — should be 32
    20      N       salt bytes (also written separately to .salt)
    20+N    12      AES-GCM nonce (random per encrypt, must be unique)
    32+N    M       ciphertext + 16-byte GCM tag

The header includes the salt for self-contained portability — an
operator who only has the .enc file (lost the .salt) can still unlock
with the PIN. The separate .salt file is operational convenience and
the Overwatch patch's explicit "stored alongside" requirement.

Memory hygiene:
    Python bytes are immutable, so true zero-on-free isn't possible
    without ctypes. We drop references promptly. Cold-boot resistance
    requires full-disk-encryption at the OS layer.
"""
from __future__ import annotations

import os
import secrets
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


SALT_LEN = 32
NONCE_LEN = 12
GCM_TAG_LEN = 16

FILE_MAGIC = b"HOMK"
FILE_FORMAT_VERSION = 1
CIPHER_ID_AES_GCM = 0x01
KDF_ID_ARGON2ID = 0x01

DEFAULT_MEMORY_COST = 65536   # 64 MB in KB
DEFAULT_TIME_COST = 3
DEFAULT_PARALLELISM = 4
DERIVED_KEY_LEN = 32


class KeyStoreError(Exception):
    pass


class KeyStoreNotFoundError(KeyStoreError):
    pass


class KeyStoreBadPinError(KeyStoreError):
    pass


class KeyStoreFormatError(KeyStoreError):
    pass


# Alias for keys.py compatibility
KeyStoreLockedError = KeyStoreBadPinError


def _argon2id(
    pin: str,
    salt: bytes,
    memory_cost: int = DEFAULT_MEMORY_COST,
    time_cost: int = DEFAULT_TIME_COST,
    parallelism: int = DEFAULT_PARALLELISM,
    hash_len: int = DERIVED_KEY_LEN,
) -> bytes:
    try:
        from argon2.low_level import Type, hash_secret_raw
    except ImportError as exc:
        raise RuntimeError(
            "argon2-cffi not installed. pip install argon2-cffi"
        ) from exc
    return hash_secret_raw(
        secret=pin.encode("utf-8"),
        salt=salt,
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=hash_len,
        type=Type.ID,
    )


def _pack_header(
    salt: bytes,
    memory_cost: int,
    time_cost: int,
    parallelism: int,
) -> bytes:
    return (
        FILE_MAGIC
        + struct.pack(">H", FILE_FORMAT_VERSION)
        + bytes([CIPHER_ID_AES_GCM, KDF_ID_ARGON2ID])
        + struct.pack(">I", memory_cost)
        + struct.pack(">I", time_cost)
        + bytes([parallelism, 0])
        + struct.pack(">H", len(salt))
        + salt
    )


def _unpack_header(blob: bytes) -> tuple[dict, int]:
    if len(blob) < 20:
        raise KeyStoreFormatError("file too short for header")
    if blob[:4] != FILE_MAGIC:
        raise KeyStoreFormatError(f"bad magic; expected {FILE_MAGIC!r}")
    version = struct.unpack(">H", blob[4:6])[0]
    if version != FILE_FORMAT_VERSION:
        raise KeyStoreFormatError(f"unsupported format version {version}")
    cipher_id = blob[6]
    kdf_id = blob[7]
    if cipher_id != CIPHER_ID_AES_GCM:
        raise KeyStoreFormatError(f"unknown cipher id 0x{cipher_id:02x}")
    if kdf_id != KDF_ID_ARGON2ID:
        raise KeyStoreFormatError(f"unknown kdf id 0x{kdf_id:02x}")
    memory_cost = struct.unpack(">I", blob[8:12])[0]
    time_cost = struct.unpack(">I", blob[12:16])[0]
    parallelism = blob[16]
    salt_len = struct.unpack(">H", blob[18:20])[0]
    if len(blob) < 20 + salt_len:
        raise KeyStoreFormatError("file truncated in salt region")
    salt = blob[20:20 + salt_len]
    return ({
        "version": version, "cipher_id": cipher_id, "kdf_id": kdf_id,
        "memory_cost": memory_cost, "time_cost": time_cost,
        "parallelism": parallelism, "salt": salt,
    }, 20 + salt_len)


@runtime_checkable
class KeyStore(Protocol):
    def store(self, name: str, secret: bytes, pin: str) -> None: ...
    def retrieve(self, name: str, pin: str) -> bytes: ...
    def exists(self, name: str) -> bool: ...
    def delete(self, name: str) -> None: ...
    def backend_name(self) -> str: ...
    def list_keys(self) -> list[str]: ...


def _name_to_filename(name: str) -> str:
    """Turn 'device/0/0/v1' into 'device-0-0-v1' for filesystem safety."""
    return name.replace("/", "-")


@dataclass
class FileKeyStore:
    """File-backed KeyStore. One .enc and one .salt per stored name."""

    base_dir: Path
    memory_cost: int = DEFAULT_MEMORY_COST
    time_cost: int = DEFAULT_TIME_COST
    parallelism: int = DEFAULT_PARALLELISM

    def _enc_path(self, name: str) -> Path:
        return self.base_dir / f"{_name_to_filename(name)}.enc"

    def _salt_path(self, name: str) -> Path:
        return self.base_dir / f"{_name_to_filename(name)}.salt"

    def store(self, name: str, secret: bytes, pin: str) -> None:
        if not pin or len(pin) < 4:
            raise KeyStoreError("PIN must be at least 4 characters")
        if not isinstance(secret, (bytes, bytearray)):
            raise TypeError("secret must be bytes")

        self.base_dir.mkdir(parents=True, exist_ok=True)
        salt = secrets.token_bytes(SALT_LEN)
        nonce = secrets.token_bytes(NONCE_LEN)

        at_rest_key = _argon2id(
            pin, salt, self.memory_cost, self.time_cost, self.parallelism
        )
        try:
            header = _pack_header(
                salt, self.memory_cost, self.time_cost, self.parallelism
            )
            aead = AESGCM(at_rest_key)
            ciphertext = aead.encrypt(nonce, bytes(secret), header)
            blob = header + nonce + ciphertext

            enc_path = self._enc_path(name)
            salt_path = self._salt_path(name)

            # Atomic .enc write
            tmp_enc = enc_path.with_suffix(enc_path.suffix + ".tmp")
            tmp_enc.write_bytes(blob)
            try:
                os.chmod(tmp_enc, 0o600)
            except OSError:
                pass
            os.replace(tmp_enc, enc_path)

            # Salt also written separately (Overwatch patch §2)
            tmp_salt = salt_path.with_suffix(salt_path.suffix + ".tmp")
            tmp_salt.write_bytes(salt)
            try:
                os.chmod(tmp_salt, 0o600)
            except OSError:
                pass
            os.replace(tmp_salt, salt_path)
        finally:
            at_rest_key = b"\x00" * len(at_rest_key)
            del at_rest_key

    def retrieve(self, name: str, pin: str) -> bytes:
        enc_path = self._enc_path(name)
        if not enc_path.exists():
            raise KeyStoreNotFoundError(
                f"no encrypted key at {enc_path}. "
                f"Run setup_keys.py to provision this device."
            )
        blob = enc_path.read_bytes()
        params, header_len = _unpack_header(blob)
        if len(blob) < header_len + NONCE_LEN + GCM_TAG_LEN:
            raise KeyStoreFormatError("file truncated in ciphertext region")
        nonce = blob[header_len:header_len + NONCE_LEN]
        ciphertext = blob[header_len + NONCE_LEN:]
        header = blob[:header_len]

        at_rest_key = _argon2id(
            pin, params["salt"],
            params["memory_cost"], params["time_cost"], params["parallelism"],
        )
        try:
            aead = AESGCM(at_rest_key)
            try:
                return aead.decrypt(nonce, ciphertext, header)
            except Exception as exc:
                raise KeyStoreBadPinError(
                    "PIN did not decrypt the key file. If you're sure "
                    "the PIN is correct, the file may be corrupted; "
                    "recover from a Shamir share quorum via rotate_keys.py."
                ) from exc
        finally:
            at_rest_key = b"\x00" * len(at_rest_key)
            del at_rest_key

    def exists(self, name: str) -> bool:
        return self._enc_path(name).exists()

    def delete(self, name: str) -> None:
        for p in [self._enc_path(name), self._salt_path(name)]:
            try:
                p.unlink()
            except FileNotFoundError:
                pass

    def backend_name(self) -> str:
        return "FileKeyStore (Argon2id + AES-256-GCM)"

    def list_keys(self) -> list[str]:
        if not self.base_dir.exists():
            return []
        return [
            p.stem.replace("-", "/")
            for p in self.base_dir.glob("*.enc")
        ]


@dataclass
class InMemoryKeyStore:
    """Test-only KeyStore — same crypto, in-memory dict instead of files."""

    _blobs: dict[str, bytes] = field(default_factory=dict)
    memory_cost: int = 1024
    time_cost: int = 1
    parallelism: int = 1

    def store(self, name: str, secret: bytes, pin: str) -> None:
        if not pin or len(pin) < 4:
            raise KeyStoreError("PIN must be at least 4 characters")
        salt = secrets.token_bytes(SALT_LEN)
        nonce = secrets.token_bytes(NONCE_LEN)
        at_rest_key = _argon2id(
            pin, salt, self.memory_cost, self.time_cost, self.parallelism
        )
        header = _pack_header(
            salt, self.memory_cost, self.time_cost, self.parallelism
        )
        aead = AESGCM(at_rest_key)
        ciphertext = aead.encrypt(nonce, bytes(secret), header)
        self._blobs[name] = header + nonce + ciphertext

    def retrieve(self, name: str, pin: str) -> bytes:
        if name not in self._blobs:
            raise KeyStoreNotFoundError(f"no key '{name}'")
        blob = self._blobs[name]
        params, header_len = _unpack_header(blob)
        nonce = blob[header_len:header_len + NONCE_LEN]
        ciphertext = blob[header_len + NONCE_LEN:]
        header = blob[:header_len]
        at_rest_key = _argon2id(
            pin, params["salt"],
            params["memory_cost"], params["time_cost"], params["parallelism"],
        )
        aead = AESGCM(at_rest_key)
        try:
            return aead.decrypt(nonce, ciphertext, header)
        except Exception as exc:
            raise KeyStoreBadPinError("bad pin") from exc

    def exists(self, name: str) -> bool:
        return name in self._blobs

    def delete(self, name: str) -> None:
        self._blobs.pop(name, None)

    def backend_name(self) -> str:
        return "InMemoryKeyStore (TEST-ONLY)"

    def list_keys(self) -> list[str]:
        return list(self._blobs.keys())


def get_keystore(backend: str = "file", base_dir: Path | str = None) -> KeyStore:
    """Return the appropriate KeyStore.

    `backend`:  'file' (default, production) or 'memory' (tests)
    `base_dir`: only used by 'file' — defaults to ./data
    """
    if backend == "memory":
        return InMemoryKeyStore()
    if backend == "file":
        if base_dir is None:
            base_dir = Path("data")
        return FileKeyStore(base_dir=Path(base_dir))
    raise ValueError(f"unknown backend: {backend}")
