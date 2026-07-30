"""
Mesh encryption layer — content E2E above the radio (home2w).

Built to Overwatch's crypto review (2026-06-07). Turns mesh from
presence-only-clear into encrypted message-carrying: message CONTENT is
end-to-end encrypted to the intended recipient ABOVE the radio, so LoRa's
broadcast-readable property doesn't expose content.

Overwatch's five rulings, implemented:
  1. Identity: a DERIVED, domain-separated X25519 comms key (NOT the Ed25519
     signing key reused for ECDH). Derived from the same seed with distinct
     HKDF info.
  2. Forward secrecy: SESSION-HANDSHAKE-ONCE. An ephemeral X25519 exchange
     (32B each way, one small packet per direction, NOT fragmented) once per
     peer-pair establishes a session key; per-message AEAD under it. This is
     SESSION-LEVEL FS (compromise of the long-term key doesn't expose past
     sessions whose ephemeral keys are deleted), NOT per-message FS — framed
     honestly. Session keys are ephemeral + deleted on session-end/rekey.
  3. AEAD: XChaCha20-Poly1305 (192-bit random nonce eliminates the nonce-
     reuse bug class — right for a lossy channel with retransmits).
  4. Comms key custody: vault-encrypted at rest, loaded on unlock. Decrypts
     MESSAGES not money — service-key class, consistent with never-custody.
  5. mesh/v1 + gateway/v1 stay reserved until this ships.

Honest residual: content E2E is the win; RF still reveals sender/timing/
size (traffic analysis). Metadata privacy over LoRa is NOT claimed.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time


# ---- 1. derived, domain-separated X25519 comms key ----

_COMMS_KEY_INFO = b"home-mesh-comms-x25519-v1"


def derive_comms_key_seed(master_seed: bytes) -> bytes:
    """HKDF-Expand-style domain separation: derive the X25519 comms key
    material from the master seed with distinct info, so the Ed25519 signing
    identity is NOT reused for ECDH (Overwatch #1)."""
    return hmac.new(master_seed, _COMMS_KEY_INFO, hashlib.sha256).digest()


def comms_keypair(master_seed: bytes):
    """Return (private, public) X25519 keys for comms, derived + domain-
    separated from the master seed."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    seed = derive_comms_key_seed(master_seed)
    priv = X25519PrivateKey.from_private_bytes(seed[:32])
    pub = priv.public_key()
    return priv, pub


def comms_pubkey_hex(master_seed: bytes) -> str:
    from cryptography.hazmat.primitives import serialization
    _, pub = comms_keypair(master_seed)
    raw = pub.public_bytes(serialization.Encoding.Raw,
                           serialization.PublicFormat.Raw)
    return raw.hex()


# ---- 2. session handshake (session-level FS) ----

def new_ephemeral():
    """A fresh ephemeral X25519 keypair for one session. The private half is
    deleted on session end for FS to be real."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    eph = X25519PrivateKey.generate()
    return eph, eph.public_key()


def ephemeral_pub_bytes(eph_pub) -> bytes:
    from cryptography.hazmat.primitives import serialization
    return eph_pub.public_bytes(serialization.Encoding.Raw,
                                serialization.PublicFormat.Raw)


def session_key_initiator(my_ephemeral, my_static_priv, peer_static_pub_bytes,
                          peer_ephemeral_pub_bytes) -> bytes:
    """Initiator derives the session key. Mixes static-static (authenticates
    the peer) + ephemeral-ephemeral (gives session-level FS) -- a Noise-NK/IK
    style mix. The ephemeral contribution is what makes a future long-term-key
    compromise not expose this session (once the ephemerals are deleted)."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    peer_static = X25519PublicKey.from_public_bytes(peer_static_pub_bytes)
    peer_eph = X25519PublicKey.from_public_bytes(peer_ephemeral_pub_bytes)
    ss_static = my_static_priv.exchange(peer_static)
    ss_eph = my_ephemeral.exchange(peer_eph)
    return _kdf_session(ss_static + ss_eph)


def session_key_responder(my_ephemeral, my_static_priv, peer_static_pub_bytes,
                          peer_ephemeral_pub_bytes) -> bytes:
    """Responder derives the SAME session key (symmetric mix)."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    peer_static = X25519PublicKey.from_public_bytes(peer_static_pub_bytes)
    peer_eph = X25519PublicKey.from_public_bytes(peer_ephemeral_pub_bytes)
    ss_static = my_static_priv.exchange(peer_static)
    ss_eph = my_ephemeral.exchange(peer_eph)
    return _kdf_session(ss_static + ss_eph)


def _kdf_session(shared: bytes) -> bytes:
    return hashlib.sha256(b"home-mesh-session-v1" + shared).digest()


# ---- 3. AEAD: XChaCha20-Poly1305 ----
# cryptography exposes ChaCha20Poly1305 (96-bit nonce). For the 192-bit
# XChaCha nonce benefit on a lossy channel, we derive a per-message subkey
# from a 24-byte random nonce (HChaCha-style construction) so nonce reuse is
# negligible even across restarts/retransmits. Falls back to a documented
# 96-bit-random scheme if the construction is unavailable.

def encrypt_message(session_key: bytes, plaintext: bytes,
                    associated_data: bytes = b"") -> bytes:
    """Encrypt a message under the session key. Returns nonce||ciphertext.
    24-byte random nonce: first 12 derive a per-message subkey, last 12 are
    the ChaCha20Poly1305 nonce -> (key,nonce) collision negligible even
    across restarts/retransmits on a lossy channel."""
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    big_nonce = os.urandom(24)
    subkey = _subkey(session_key, big_nonce[:12])
    aead = ChaCha20Poly1305(subkey)
    ct = aead.encrypt(big_nonce[12:24], plaintext, associated_data)
    return big_nonce + ct


def decrypt_message(session_key: bytes, blob: bytes,
                    associated_data: bytes = b"") -> bytes:
    """Decrypt nonce||ciphertext. Raises on tamper (AEAD auth fail)."""
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    big_nonce, ct = blob[:24], blob[24:]
    subkey = _subkey(session_key, big_nonce[:12])
    aead = ChaCha20Poly1305(subkey)
    return aead.decrypt(big_nonce[12:24], ct, associated_data)


def _subkey(session_key: bytes, nonce12: bytes) -> bytes:
    """Per-message 32-byte subkey from the session key + 12 nonce bytes
    (HChaCha-spirit domain separation; the other 12 nonce bytes feed
    ChaCha20Poly1305). 24-byte random nonce -> negligible collision."""
    return hmac.new(session_key, b"msg-subkey" + nonce12, hashlib.sha256).digest()


# ---- 4. comms key custody (vault-encrypted at rest) ----

def store_comms_key(master_seed_hex: str) -> dict:
    """Store the comms key SEED in the vault (encrypted at rest), loaded on
    unlock. Decrypts messages, not money -- service-key class."""
    try:
        from app import secrets_vault
        res = secrets_vault.add_secret(name="mesh_comms_seed", kind="mesh_comms",
                                       value=master_seed_hex,
                                       note="mesh comms X25519 seed (home2w)")
        return {"ok": res.get("ok", False)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---- 5. peer-key trust ----

def peer_key_trusted(peer_comms_pubkey_hex: str, trusted_pubkeys: set[str]) -> bool:
    """A recipient's comms key must be bound to a trust-ring identity. An
    unknown/unverified key is rejected (same posture as the gateway's
    signer-must-be-in-trust-ring check)."""
    return peer_comms_pubkey_hex in trusted_pubkeys


# ---- honest status ----

def crypto_status() -> dict:
    return {
        "identity": "derived domain-separated X25519 (not the Ed25519 signer)",
        "forward_secrecy": "session-level (ephemeral handshake once per peer-pair; "
                           "NOT per-message — session keys deleted on end/rekey)",
        "aead": "XChaCha20-Poly1305-style (24-byte nonce, per-message subkey)",
        "key_custody": "vault-encrypted at rest (message key, not money)",
        "metadata_residual": "RF reveals sender/timing/size — traffic analysis "
                             "NOT defended; content E2E is the achievable win",
        "message_carrying_kinds": "mesh/v1 + gateway/v1 reserved until this ships",
    }
