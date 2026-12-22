"""
RootOfTrust — silicon-anchored identity (the final architecture build).

As it stands: the TPM backend is not built. It detects a TPM 2.0 and
stops there (generate_device_key and sign raise), so every device key is a
software key, PIN-encrypted on disk, and nothing is silicon-anchored yet;
backend_status() says so.

The plan: HOME's per-device IDENTITY/SIGNING key is made inside the
hardware secure element and cannot be copied out. Anything running on the
PC could still ask the chip to sign while it runs; what it cannot do is
take the key away. It strengthens the signature under everything; it does
NOT change the architecture.

The fences:
  1. Per-device sub-key is silicon-bound; the BIP39 MASTER stays
     Shamir-recoverable and NEVER goes in the chip. Dead chip -> recover
     master -> provision a new device key. Lost device key != lost identity.
  2. No master re-run: migration to silicon is a device-key ROTATION
     authorized by the CURRENT live device key. Master/Shamir is the
     catastrophic-recovery path only.
  3. Multi-algorithm from the start: the chain accepts BOTH Ed25519 and
     ECDSA-P256 device signatures, with an algorithm tag. Master/identity
     stays Ed25519; the silicon device key is whatever the element supports.
  4. Never-custody holds: the secure element holds the IDENTITY/SIGNING key
     ONLY -- never a fund-moving key. Fund keys stay on the user's external
     signer (PSBT). No path from the RootOfTrust to a fund key.
  5. Honest trust-dependency, named (see TRUST_DEPENDENCY_NOTE).

The interface: the key NEVER leaves the backend.
  generate_device_key() -> handle    # generated IN the element, non-extractable
  sign(data) -> signature            # signs inside the element
  public_key() -> (pubkey, algorithm)
  is_present() -> bool

Backends:
  - TPM 2.0 (the canonical/sovereign reference -- open multi-vendor standard)
  - Software fallback (clearly LOWER-SECURITY; surfaces the external signer
    as the better option)
  - (Secure Enclave on macOS is a clean future backend, not built here)

Built today: detecting the chip, the multi-algorithm verification, the
rotation and recovery logic and the software fallback. Making and using a key
inside the chip is not built, and HOM3 says so.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


ALGO_ED25519 = "ed25519"
ALGO_ECDSA_P256 = "ecdsa-p256"

TRUST_DEPENDENCY_NOTE = (
    "Silicon-anchored identity trades 'trust the OS not to extract the key' "
    "for 'trust the chip vendor didn't backdoor it', plus a physical-lab-"
    "extraction residual. Favorable trade: it defeats the realistic remote/"
    "software attacker entirely; the lab attack needs physical possession + "
    "specialist equipment AND is recoverable via device-key rotation (the "
    "master stays Shamir-recoverable, never in the chip). Named, not hidden."
)


@dataclass
class DeviceKeyHandle:
    """An opaque handle to a key living inside a backend. The private key
    material is NOT here -- only a reference + the public half."""
    backend: str                 # "tpm2" | "software" | "enclave"
    key_id: str
    public_key_hex: str
    algorithm: str               # ALGO_ED25519 | ALGO_ECDSA_P256
    extractable: bool            # True only for the software fallback


class RootOfTrust(Protocol):
    def generate_device_key(self) -> DeviceKeyHandle: ...
    def sign(self, data: bytes) -> bytes: ...
    def public_key(self) -> tuple[bytes, str]: ...   # (pubkey_bytes, algorithm)
    def is_present(self) -> bool: ...


# ---- multi-algorithm verification (CONTRACT test #1) ----

def verify_signature(pubkey_hex: str, algorithm: str, signature: bytes,
                     data: bytes) -> bool:
    """Verify a device-key signature under the declared algorithm. The chain
    verifier uses this so it accepts BOTH Ed25519 and ECDSA-P256 device
    signatures. The algorithm tag travels alongside signer_pubkey."""
    try:
        if algorithm == ALGO_ED25519:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey_hex)).verify(signature, data)
            return True
        if algorithm == ALGO_ECDSA_P256:
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.hazmat.primitives.serialization import load_der_public_key
            from cryptography.hazmat.primitives import hashes
            pub = load_der_public_key(bytes.fromhex(pubkey_hex))
            pub.verify(signature, data, ec.ECDSA(hashes.SHA256()))
            return True
    except Exception:
        return False
    return False


# ---- TPM 2.0 backend (the canonical/sovereign reference) ----

class Tpm2RootOfTrust:
    """TPM 2.0 backend — the canonical/sovereign reference (open multi-vendor
    standard, not a single vendor's chip). On Windows 11 via CNG/TBS;
    on Linux via tpm2-tss. The device key is generated IN the TPM,
    non-extractable; sign() runs inside the chip.

    is_present() detects a usable TPM; generate/sign are not built and raise
    a clear error rather than faking it."""
    backend = "tpm2"

    def __init__(self):
        self._handle: DeviceKeyHandle | None = None

    def is_present(self) -> bool:
        # Detect a usable TPM 2.0. On the operator's Windows box this probes
        # CNG/TBS; here (no TPM) it returns False honestly.
        try:
            import platform
            if platform.system() == "Windows":
                # presence probe: the Platform Crypto Provider exists if a TPM
                # is usable. The real probe runs on the box; conservatively
                # report via an env hint the installer can set after detection.
                import os
                return os.environ.get("HOME_TPM_PRESENT") == "1"
            # Linux: /dev/tpmrm0 indicates a usable TPM resource manager
            import os
            return os.path.exists("/dev/tpmrm0")
        except Exception:
            return False

    def generate_device_key(self) -> DeviceKeyHandle:
        if not self.is_present():
            raise RuntimeError(
                "no usable TPM 2.0 on this box — generate runs on the "
                "operator's hardware; use the software fallback or an "
                "external signer where no TPM is available")
        # Real implementation calls the TPM to create a non-extractable
        # primary/child key (ECDSA-P256 is the broadest TPM 2.0 support;
        # some chips also do Ed25519).
        raise RuntimeError("TPM key generation is not built yet: HOM3 detects the "
                           "TPM and stops there; the device key stays a software key")

    def sign(self, data: bytes) -> bytes:
        raise RuntimeError("TPM signing is not built yet: the device key is a software key")

    def public_key(self) -> tuple[bytes, str]:
        if self._handle is None:
            raise RuntimeError("no device key generated")
        return bytes.fromhex(self._handle.public_key_hex), self._handle.algorithm


# ---- Software fallback (clearly LOWER-SECURITY) ----

class SoftwareRootOfTrust:
    """Software fallback for boxes without a usable secure element. CLEARLY
    LOWER-SECURITY: the key is in software (extractable), so it does NOT
    provide the silicon non-extractability property. For these boxes the
    EXTERNAL HARDWARE SIGNER (Ledger/equivalent) is the better option — it
    gives the silicon property even where the machine's own chip isn't
    usable. This fallback exists so HOME runs everywhere; it's marked, and
    the better option is surfaced."""
    backend = "software"
    LOWER_SECURITY = True
    BETTER_OPTION = ("This box has no usable secure element. The software "
                     "key is extractable (lower security). For the silicon "
                     "property, use an external hardware signer (Ledger/"
                     "equivalent) as HOM3's signing device.")

    def __init__(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self._key = None
        self._Ed = Ed25519PrivateKey

    def is_present(self) -> bool:
        return True   # software is always "present" (the universal fallback)

    def generate_device_key(self) -> DeviceKeyHandle:
        self._key = self._Ed.generate()
        pub = self._key.public_key().public_bytes_raw()
        import secrets as _s
        return DeviceKeyHandle(
            backend=self.backend, key_id=_s.token_hex(8),
            public_key_hex=pub.hex(), algorithm=ALGO_ED25519,
            extractable=True)   # honestly marked extractable

    def sign(self, data: bytes) -> bytes:
        if self._key is None:
            raise RuntimeError("no device key generated")
        return self._key.sign(data)

    def public_key(self) -> tuple[bytes, str]:
        if self._key is None:
            raise RuntimeError("no device key generated")
        return self._key.public_key().public_bytes_raw(), ALGO_ED25519


# ---- backend selection ----

def get_root_of_trust(prefer_silicon: bool = True) -> RootOfTrust:
    """Return the best available RootOfTrust backend. Prefers the TPM
    (silicon) when present; falls back to software (clearly lower-security)
    otherwise. The external-signer option is surfaced for fallback boxes."""
    if prefer_silicon:
        tpm = Tpm2RootOfTrust()
        if tpm.is_present():
            return tpm
    return SoftwareRootOfTrust()


def backend_status() -> dict:
    """Report which backend is available, without generating a key."""
    tpm = Tpm2RootOfTrust()
    tpm_present = tpm.is_present()
    return {
        "tpm2_present": tpm_present,
        "active_backend": "tpm2" if tpm_present else "software",
        # The TPM backend is not built, so nothing is silicon-anchored
        "silicon_anchored": False,
        "tpm2_backend_built": False,
        "note": ("A TPM 2.0 is present, but HOM3's TPM backend is not built: it detects "
                 "the chip and stops there. HOM3 signs with a software key, "
                 "PIN-encrypted on disk.") if tpm_present else None,
        "fallback_is_lower_security": not tpm_present,
        "external_signer_recommended": not tpm_present,
        "external_signer_note": SoftwareRootOfTrust.BETTER_OPTION if not tpm_present else None,
        "supported_algorithms": [ALGO_ED25519, ALGO_ECDSA_P256],
        "trust_dependency": TRUST_DEPENDENCY_NOTE,
        "never_custody": "identity/signing key only; never a fund-moving key",
    }
