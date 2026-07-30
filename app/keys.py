"""
Sovereign key infrastructure.

Three layers, per Home v0 addendum §1:

    Layer 0: BIP39 master mnemonic (cold, paper, inheritance-ready)
             Generated once at first-install ceremony, never touches
             a hot device after the ceremony.

    Layer 1: Device-derived sub-key (warm, encrypted-at-rest)
             BIP32 + SLIP-0010 Ed25519 derivation from master.
             Each device gets its own path m/HOME'/device_index'/key_purpose'.
             Stored encrypted via the platform KeyStore (Windows Credential
             Manager today; macOS/Linux when those devices come online).

    Layer 2: PIN gating (hot, per-session, per-device) — see app/pin.py

Coin type:
    HOME = 0x484F4D45 (ASCII 'HOME' as 4 bytes)
    Path components are hardened (BIP32 hardened derivation, required
    by SLIP-0010 Ed25519): index | 0x80000000.

Shamir mode (operator picks at ceremony time, per addendum decision 3):
    'slip39' — SLIP-39 (Trezor spec). Shares are word mnemonics.
               Quorum reconstruction produces the master secret directly.
               Recommended for inheritance UX.

    'bip39_entropy' — Generate BIP39 mnemonic, Shamir-split the raw
                      entropy bytes, encode shares as hex. Shares are
                      hex blobs, not word lists. Use this if you have
                      existing 3-of-5 hex shares from a prior ceremony.

The ceremony runs on the operator's H2 (or any device being provisioned).
It MUST be run in a console environment (not over HTTP) — the BIP39
words and Shamir shares are read aloud from the screen and transcribed
to paper. They never leave device memory through any other channel.
"""
from __future__ import annotations

import getpass
import hashlib
import secrets as py_secrets
import sys
from dataclasses import dataclass
from typing import Any, Literal

from app import keystore as keystore_mod
from app.keystore import KeyStore


# ---------------------------------------------------------------------------
# Path constants
# ---------------------------------------------------------------------------

# 'HOME' in ASCII as a 4-byte unsigned int.
HOME_COIN_TYPE = 0x484F4D45  # 1,213,742,917

# Purpose codes used in the third path component.
# Locked positions per Overwatch's PIN architecture clarification + First
# Mate Architect v0.2 cross-process coordination notes (2026-05-22):
#
#   m/HOME'/<device_index>'/<purpose>'
#
#   purpose 0  PURPOSE_SIGNING     — device Ed25519 chain-signing key (Office)
#   purpose 1  PURPOSE_ENCRYPTION  — per-device encryption key (future)
#   purpose 2  PURPOSE_FIRST_MATE  — First Mate's delegate signing key
#                                    (parlor / mobile avatar; signs through
#                                    operator's root via delegate/v1)
#   purpose 3  PURPOSE_MESH        — LoRa mesh transport authentication key
#                                    (Sprint 4 lights up actual peering)
#
# Higher purpose codes reserved for future rooms/agents per the
# "device sub-tree, numbered slots" convention.
PURPOSE_SIGNING = 0       # the Ed25519 chain-signing key for this device
PURPOSE_ENCRYPTION = 1    # future: per-device encryption key
PURPOSE_FIRST_MATE = 2    # reserved: First Mate delegate (cross-agent)
PURPOSE_MESH = 3          # reserved: LoRa mesh transport key (Sprint 4)

# Set of currently-implemented purpose codes
ACTIVE_PURPOSES: tuple[int, ...] = (PURPOSE_SIGNING,)

# Set of reserved-for-future purpose codes (names known, not yet derived)
RESERVED_PURPOSES: tuple[int, ...] = (PURPOSE_ENCRYPTION, PURPOSE_FIRST_MATE, PURPOSE_MESH)


def derivation_path(device_index: int, purpose: int = PURPOSE_SIGNING) -> str:
    """Compose the BIP32 derivation path string.

    All components are hardened (apostrophe-suffixed). SLIP-0010 Ed25519
    requires this; soft derivation is not defined for Ed25519.
    """
    return f"m/{HOME_COIN_TYPE}'/{device_index}'/{purpose}'"


# ---------------------------------------------------------------------------
# KeyStore entry names
# ---------------------------------------------------------------------------

def ks_name_for_device(device_index: int, purpose: int) -> str:
    """The KeyStore entry name for a device's derived sub-key."""
    return f"device/{device_index}/{purpose}/v1"


# ---------------------------------------------------------------------------
# Mnemonic ceremony
# ---------------------------------------------------------------------------

@dataclass
class CeremonyResult:
    """Returned by run_ceremony() so the caller can persist what it needs.
    The mnemonic itself is NOT in here — it lives only inside the ceremony
    function's local scope and is overwritten before return."""

    shamir_mode: str
    share_count: int
    threshold: int
    device_index: int
    device_pubkey_hex: str
    derivation_path: str


def _generate_bip39_mnemonic(word_count: int = 24) -> str:
    """Generate a fresh BIP39 mnemonic with the given word count.

    Requires bip-utils. Raises RuntimeError if not installed."""
    try:
        from bip_utils import Bip39MnemonicGenerator, Bip39WordsNum
    except ImportError as exc:
        raise RuntimeError(
            "bip-utils not installed. pip install bip-utils"
        ) from exc

    words_enum = {
        12: Bip39WordsNum.WORDS_NUM_12,
        15: Bip39WordsNum.WORDS_NUM_15,
        18: Bip39WordsNum.WORDS_NUM_18,
        21: Bip39WordsNum.WORDS_NUM_21,
        24: Bip39WordsNum.WORDS_NUM_24,
    }.get(word_count)
    if words_enum is None:
        raise ValueError(f"invalid word_count: {word_count}")

    return Bip39MnemonicGenerator().FromWordsNumber(words_enum).ToStr()


def _seed_from_mnemonic(mnemonic: str, passphrase: str = "") -> bytes:
    """BIP39 mnemonic → 64-byte seed via PBKDF2."""
    try:
        from bip_utils import Bip39SeedGenerator
    except ImportError as exc:
        raise RuntimeError(
            "bip-utils not installed. pip install bip-utils"
        ) from exc
    return Bip39SeedGenerator(mnemonic).Generate(passphrase)


def _derive_ed25519_from_seed(
    seed: bytes, device_index: int, purpose: int = PURPOSE_SIGNING
) -> tuple[bytes, bytes, str]:
    """Derive an Ed25519 keypair from the master seed at the HOME path.

    Returns (private_key_bytes, public_key_bytes, path_str).
    """
    try:
        from bip_utils import (
            Bip32Slip10Ed25519,
            Bip32KeyIndex,
        )
    except ImportError as exc:
        raise RuntimeError(
            "bip-utils not installed. pip install bip-utils"
        ) from exc

    path = derivation_path(device_index, purpose)
    master = Bip32Slip10Ed25519.FromSeed(seed)
    derived = master.DerivePath(path)

    priv_bytes = derived.PrivateKey().Raw().ToBytes()
    pub_bytes = derived.PublicKey().RawCompressed().ToBytes()
    # SLIP-0010 Ed25519 public key has a 0x00 prefix byte; strip it for
    # canonical 32-byte Ed25519 pubkey form.
    if len(pub_bytes) == 33 and pub_bytes[0] == 0x00:
        pub_bytes = pub_bytes[1:]
    return priv_bytes, pub_bytes, path


# ---------------------------------------------------------------------------
# Shamir mode A: SLIP-39
# ---------------------------------------------------------------------------

def _slip39_split(
    mnemonic: str, threshold: int, share_count: int, passphrase: str = ""
) -> list[str]:
    """SLIP-39 split. Each share is itself a word mnemonic.

    Requires shamir-mnemonic. Note: SLIP-39 doesn't split a BIP39 mnemonic
    directly — it operates on the seed. The standard practice when "BIP39 +
    Shamir" is the policy is: derive the seed from the BIP39 mnemonic,
    then SLIP-39 split the seed bytes. Recovery is: collect threshold
    shares, reconstruct the seed, then re-derive directly (the BIP39
    mnemonic is no longer needed for recovery once shares are in hand).

    This means in slip39 mode, the BIP39 mnemonic is essentially a one-time
    convenience — the operator could also write it on paper as a single
    backup. The 3-of-5 shares are the inheritance-grade artifacts.
    """
    try:
        from shamir_mnemonic import generate_mnemonics
    except ImportError as exc:
        raise RuntimeError(
            "shamir-mnemonic not installed. pip install shamir-mnemonic"
        ) from exc

    # Generate seed from BIP39, split that
    seed = _seed_from_mnemonic(mnemonic, passphrase)
    # SLIP-39 spec: master_secret must be 128 or 256 bits. Take first 32 bytes.
    master_secret = seed[:32]
    group_threshold = 1
    groups = [(threshold, share_count)]  # single group, T-of-N
    shares_groups = generate_mnemonics(
        group_threshold=group_threshold,
        groups=groups,
        master_secret=master_secret,
        passphrase=b"",
        iteration_exponent=1,
    )
    return shares_groups[0]  # list of share mnemonics


def _slip39_combine(shares: list[str], passphrase: bytes = b"") -> bytes:
    """Reconstruct the master secret from a quorum of SLIP-39 shares."""
    try:
        from shamir_mnemonic import combine_mnemonics
    except ImportError as exc:
        raise RuntimeError(
            "shamir-mnemonic not installed. pip install shamir-mnemonic"
        ) from exc
    return combine_mnemonics(shares, passphrase=passphrase)


# ---------------------------------------------------------------------------
# Shamir mode B: BIP39 entropy + standalone Shamir
# ---------------------------------------------------------------------------

def _entropy_from_mnemonic(mnemonic: str) -> bytes:
    """Recover the raw entropy bytes from a BIP39 mnemonic (16 or 32 bytes)."""
    try:
        from bip_utils import Bip39MnemonicDecoder
    except ImportError as exc:
        raise RuntimeError(
            "bip-utils not installed. pip install bip-utils"
        ) from exc
    return Bip39MnemonicDecoder().Decode(mnemonic)


def _shamir_split_entropy(
    entropy: bytes, threshold: int, share_count: int
) -> list[str]:
    """Shamir-split raw entropy bytes; each share encoded as hex.

    Uses GF(256) Shamir as a pure-Python implementation. For inheritance-
    grade use, prefer the SLIP-39 mode (which has spec-defined recovery
    and word-list encoding). This mode is intended for operators with
    existing hex-format shares from prior ceremonies.

    Pure-Python implementation avoids adding a runtime dep beyond what
    SLIP-39 mode already needs.
    """
    if not (1 <= threshold <= share_count <= 255):
        raise ValueError("invalid Shamir parameters")
    shares: list[list[int]] = [[i] for i in range(1, share_count + 1)]
    for b in entropy:
        coeffs = [b] + [py_secrets.randbelow(256) for _ in range(threshold - 1)]
        for share in shares:
            x = share[0]
            y = _gf256_poly_eval(coeffs, x)
            share.append(y)
    # Each share = x-coordinate byte || y-coordinate bytes
    return [bytes(s).hex() for s in shares]


def _shamir_combine_entropy(shares_hex: list[str]) -> bytes:
    """Recombine Shamir shares (hex-encoded) back into entropy."""
    if not shares_hex:
        raise ValueError("no shares provided")
    shares = [bytes.fromhex(s) for s in shares_hex]
    n_bytes = len(shares[0]) - 1
    for s in shares:
        if len(s) - 1 != n_bytes:
            raise ValueError("shares have inconsistent length")
    xs = [s[0] for s in shares]
    if len(set(xs)) != len(xs):
        raise ValueError("shares have duplicate x-coordinates")
    out = bytearray()
    for i in range(n_bytes):
        ys = [s[1 + i] for s in shares]
        out.append(_gf256_lagrange(xs, ys, 0))
    return bytes(out)


# GF(256) arithmetic for Shamir over bytes -----------------------------------
# Generator polynomial x^8 + x^4 + x^3 + x + 1 (0x11B). Lookup tables built
# once at module import.

def _build_gf256_tables() -> tuple[list[int], list[int]]:
    """Build log/exp tables for GF(2^8) with reducing polynomial 0x11B.

    Uses the standard Rijndael generator (0x03). NOTE: 0x02 is NOT a
    primitive element of this field — it has order 51 — so using 0x02
    leaves holes in the log table. 0x03 generates the full multiplicative
    group of order 255.
    """
    exp_table = [0] * 512
    log_table = [0] * 256
    x = 1
    for i in range(255):
        exp_table[i] = x
        log_table[x] = i
        # Multiply by 0x03 = (x XOR (x << 1)), reduce mod 0x11B
        x_shifted = x << 1
        if x_shifted & 0x100:
            x_shifted ^= 0x11B
        x = x ^ x_shifted   # x * 3 = x + x*2
    for i in range(255, 512):
        exp_table[i] = exp_table[i - 255]
    return exp_table, log_table


_GF_EXP, _GF_LOG = _build_gf256_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _gf_div(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError
    if a == 0:
        return 0
    return _GF_EXP[(_GF_LOG[a] - _GF_LOG[b]) % 255]


def _gf256_poly_eval(coeffs: list[int], x: int) -> int:
    result = 0
    for c in reversed(coeffs):
        result = _gf_mul(result, x) ^ c
    return result


def _gf256_lagrange(xs: list[int], ys: list[int], x: int) -> int:
    """Lagrange interpolation in GF(256) at point x given (xs, ys)."""
    out = 0
    n = len(xs)
    for i in range(n):
        num = ys[i]
        den = 1
        for j in range(n):
            if i == j:
                continue
            num = _gf_mul(num, x ^ xs[j])
            den = _gf_mul(den, xs[i] ^ xs[j])
        out ^= _gf_div(num, den)
    return out


# ---------------------------------------------------------------------------
# Ceremony — the interactive paper-write + recall-verify flow
# ---------------------------------------------------------------------------

def _read_line(prompt: str) -> str:
    """Console line read. Visible (PIN goes through getpass, not this)."""
    sys.stdout.write(prompt)
    sys.stdout.flush()
    return sys.stdin.readline().rstrip("\r\n")


def _read_pin(prompt: str) -> str:
    return getpass.getpass(prompt)


def _print(msg: str = "") -> None:
    print(msg, flush=True)


def _clear_terminal() -> None:
    """Best-effort terminal clear. Doesn't guarantee scrollback flush.
    Operator should run the ceremony in a fresh terminal session and
    close the window after."""
    import os as _os
    if _os.name == "nt":
        _os.system("cls")
    else:
        _os.system("clear")


def run_ceremony(
    *,
    device_index: int = 0,
    word_count: int = 24,
    shamir_mode: Literal["slip39", "bip39_entropy", "none"] = "slip39",
    shamir_threshold: int = 3,
    shamir_share_count: int = 5,
    ks_backend: str = "file",
    home_pin: str | None = None,
) -> CeremonyResult:
    """Run the first-install BIP39 + device-key ceremony.

    PATCH (2026-05-21): PIN setup happens DURING the ceremony, not after.
    The device sub-key has nowhere safe to live until the PIN exists, so
    we set the PIN here, derive the at-rest encryption key, and write the
    device-key.enc + device-salt.bin atomically.

    If home_pin is None, the ceremony prompts for it interactively.
    """
    if shamir_mode != "none" and not (
        2 <= shamir_threshold <= shamir_share_count <= 16
    ):
        raise ValueError("invalid shamir threshold/share_count")

    ks: KeyStore = keystore_mod.get_keystore(backend=ks_backend)

    _print("=" * 70)
    _print("HOME — FIRST-INSTALL KEY CEREMONY")
    _print("=" * 70)
    _print()
    _print(f"Device index:    {device_index}")
    _print(f"Word count:      {word_count}")
    _print(f"Shamir mode:     {shamir_mode}")
    if shamir_mode != "none":
        _print(f"Threshold:       {shamir_threshold} of {shamir_share_count}")
    _print(f"KeyStore:        {ks.backend_name()}")
    _print(f"Derivation path: {derivation_path(device_index)}")
    _print()
    _print("This ceremony generates your master mnemonic in memory only.")
    _print("You will transcribe it to paper. The system will then ask you")
    _print("to type back specific words to confirm correct transcription.")
    _print("After verification, the mnemonic is overwritten in memory.")
    _print()
    _print("REQUIREMENTS BEFORE PROCEEDING:")
    _print("  - Paper and pen ready")
    _print("  - Quiet room, no cameras, no recording")
    _print("  - You will not be interrupted for ~30 minutes")
    _print("  - You have read docs/PASSWORDS.md (recommended)")
    _print()
    confirm = _read_line("Type 'ready' to continue: ")
    if confirm.strip().lower() != "ready":
        _print("Aborted.")
        raise SystemExit(1)

    # 0) PIN setup FIRST (Overwatch patch §2 — ordering critical)
    if home_pin is None:
        _print()
        _print("=" * 70)
        _print("STEP 0 — SET YOUR HOME PIN")
        _print("=" * 70)
        _print()
        _print("This PIN encrypts your device sub-key at rest using AES-256-GCM.")
        _print("It must be at least 4 characters. Long > complex (a four-word")
        _print("passphrase is stronger than 'P@ssw0rd!').")
        _print()
        _print("You'll need this PIN every time the app launches.")
        _print("Forgot PIN? Recover with your master mnemonic or Shamir shares.")
        _print()
        for attempt in range(3):
            p1 = _read_pin("Enter home PIN: ")
            if len(p1) < 4:
                _print("  PIN too short (minimum 4 characters)")
                continue
            p2 = _read_pin("Confirm home PIN: ")
            if p1 != p2:
                _print("  PINs don't match, try again")
                continue
            home_pin = p1
            break
        else:
            _print("CEREMONY ABORTED — PIN setup failed.")
            raise SystemExit(3)

    # 1) Generate mnemonic
    mnemonic = _generate_bip39_mnemonic(word_count)
    words = mnemonic.split()

    try:
        # 2) Display for paper-write
        _clear_terminal()
        _print("=" * 70)
        _print("WRITE THESE WORDS ON PAPER — IN ORDER, ONE TO A LINE")
        _print("=" * 70)
        _print()
        for i, w in enumerate(words, 1):
            _print(f"  {i:2d}. {w}")
        _print()
        _print("Number them. Double-check spelling. Use printed letters,")
        _print("not cursive. Each word should be unambiguously readable.")
        _print()
        _read_line("Press ENTER when you've transcribed all words: ")

        # 3) Recall verification — random subset
        _clear_terminal()
        _print("=" * 70)
        _print("VERIFICATION — type back the requested words from your paper")
        _print("=" * 70)
        _print()
        challenges = sorted(py_secrets.SystemRandom().sample(
            range(len(words)), min(4, len(words))
        ))
        for idx in challenges:
            for attempt in range(3):
                got = _read_line(f"  Word #{idx + 1}: ").strip().lower()
                if got == words[idx]:
                    _print("    ✓")
                    break
                _print(f"    × not what we generated — {2 - attempt} attempts left")
            else:
                _print()
                _print("CEREMONY ABORTED — transcription verification failed.")
                _print("Tear up the paper, re-run the ceremony.")
                raise SystemExit(2)

        # 4) Optional Shamir
        shares: list[str] = []
        if shamir_mode == "slip39":
            _print()
            _print("Generating SLIP-39 shares...")
            shares = _slip39_split(
                mnemonic, shamir_threshold, shamir_share_count
            )
        elif shamir_mode == "bip39_entropy":
            _print()
            _print("Generating BIP39-entropy Shamir shares (hex format)...")
            entropy = _entropy_from_mnemonic(mnemonic)
            shares = _shamir_split_entropy(
                entropy, shamir_threshold, shamir_share_count
            )

        if shares:
            _clear_terminal()
            _print("=" * 70)
            _print(f"SHAMIR SHARES — write each on its own paper")
            _print(f"({shamir_threshold} of {shamir_share_count} required for recovery)")
            _print("=" * 70)
            for i, share in enumerate(shares, 1):
                _print()
                _print(f"--- SHARE {i} of {len(shares)} ---")
                if shamir_mode == "slip39":
                    for j, w in enumerate(share.split(), 1):
                        _print(f"  {j:2d}. {w}")
                else:
                    _print(f"  {share}")
            _print()
            _print("Distribute to your custody locations per inheritance")
            _print("discipline. PAPER-ONLY. Verify each share is legible")
            _print("before sealing. NEVER transmit a share through any channel.")
            _print()
            _read_line("Press ENTER when shares are transcribed and sealed: ")

        # 5) Derive device sub-key from master mnemonic
        seed = _seed_from_mnemonic(mnemonic)
        priv_bytes, pub_bytes, path = _derive_ed25519_from_seed(
            seed, device_index, PURPOSE_SIGNING
        )

        # 6) PIN-encrypted at-rest storage (Overwatch patch §2)
        #    Argon2id(home_pin, device_salt) → AES-256-GCM key
        #    Encrypted blob goes to data/<name>.enc, salt to data/<name>.salt
        ks_name = ks_name_for_device(device_index, PURPOSE_SIGNING)
        ks.store(ks_name, priv_bytes, home_pin)

        # 7) Wipe in-memory copies — best-effort
        seed_ba = bytearray(seed)
        for i in range(len(seed_ba)):
            seed_ba[i] = 0
        del seed_ba
        seed = b"\x00" * len(seed)
        del seed

        priv_ba = bytearray(priv_bytes)
        for i in range(len(priv_ba)):
            priv_ba[i] = 0
        del priv_ba
        priv_bytes = b"\x00" * len(priv_bytes)
        del priv_bytes

        _clear_terminal()
        _print("=" * 70)
        _print("CEREMONY COMPLETE")
        _print("=" * 70)
        _print()
        _print(f"Device pubkey:   {pub_bytes.hex()}")
        _print(f"Stored at:       data/{ks_name}.enc")
        _print(f"Salt at:         data/{ks_name}.salt")
        _print(f"KeyStore:        {ks.backend_name()}")
        _print()
        _print("ARCHITECTURE NOTE:")
        _print("  Your device sub-key is encrypted with AES-256-GCM.")
        _print("  The encryption key is derived from your home PIN via")
        _print("  Argon2id. No OS vendor holds any part of your key material.")
        _print("  The .enc and .salt files are safe to back up — without")
        _print("  your PIN they reveal nothing.")
        _print()
        _print("NEXT STEPS:")
        _print("  1. Close this terminal window (clears scrollback)")
        _print("  2. Seal your paper backups in their custody locations")
        _print("  3. Run setup_pin.py --scope room:office to set the office PIN")
        _print()

        return CeremonyResult(
            shamir_mode=shamir_mode,
            share_count=len(shares),
            threshold=shamir_threshold if shares else 0,
            device_index=device_index,
            device_pubkey_hex=pub_bytes.hex(),
            derivation_path=path,
        )
    finally:
        # Best-effort: overwrite the mnemonic and home_pin variables.
        # Python strings are immutable so the bytes may persist until GC,
        # but the binding is gone and the values are not referenced again.
        if 'mnemonic' in dir():
            mnemonic = "X" * len(mnemonic)
        if home_pin is not None:
            home_pin = "X" * len(home_pin)


# ---------------------------------------------------------------------------
# Recovery flow
# ---------------------------------------------------------------------------

def recover_from_shamir_shares(
    shares: list[str],
    shamir_mode: Literal["slip39", "bip39_entropy"],
    device_index: int,
    home_pin: str,
    *,
    ks_backend: str = "file",
) -> CeremonyResult:
    """Reconstruct master secret from a quorum of Shamir shares, derive
    the device sub-key, store it encrypted with the provided PIN.

    Used when:
      - Setting up a new device (e.g. Overwatch's Linux box, Ty's Mac)
      - Recovering after device loss
      - Operator forgot their PIN (need master to reset)
    """
    ks: KeyStore = keystore_mod.get_keystore(backend=ks_backend)

    if shamir_mode == "slip39":
        master_secret = _slip39_combine(shares)
        seed = master_secret
        if len(seed) < 32:
            raise ValueError("recovered master secret too short")
    elif shamir_mode == "bip39_entropy":
        entropy = _shamir_combine_entropy(shares)
        try:
            from bip_utils import Bip39MnemonicEncoder
        except ImportError as exc:
            raise RuntimeError("bip-utils not installed") from exc
        mnemonic = Bip39MnemonicEncoder().Encode(entropy).ToStr()
        seed = _seed_from_mnemonic(mnemonic)
    else:
        raise ValueError(f"unknown shamir_mode: {shamir_mode}")

    priv_bytes, pub_bytes, path = _derive_ed25519_from_seed(
        seed, device_index, PURPOSE_SIGNING
    )
    ks_name = ks_name_for_device(device_index, PURPOSE_SIGNING)
    ks.store(ks_name, priv_bytes, home_pin)

    # Wipe
    seed_ba = bytearray(seed)
    for i in range(len(seed_ba)):
        seed_ba[i] = 0
    seed = b"\x00" * len(seed)
    del seed

    return CeremonyResult(
        shamir_mode=shamir_mode,
        share_count=len(shares),
        threshold=len(shares),
        device_index=device_index,
        device_pubkey_hex=pub_bytes.hex(),
        derivation_path=path,
    )


def recover_from_master_mnemonic(
    mnemonic: str,
    device_index: int,
    home_pin: str,
    *,
    ks_backend: str = "file",
    passphrase: str = "",
) -> CeremonyResult:
    """Reconstruct device sub-key directly from the 24-word master mnemonic.

    home0h hotfix: previously the only recovery path required Shamir shares.
    But the system's design always intended master-mnemonic recovery as the
    primary path — Shamir is for SPLITTING the master across trustees, not
    for being the only way back in.

    Use this when:
      - Operator has the master paper but no Shamir shares
      - Operator has both but doesn't want to type 60+ words
      - First-time-recovery on a new device where master is the only auth

    Args:
      mnemonic: space-separated BIP39 mnemonic (12/15/18/21/24 words)
      device_index: which device slot (0 for primary)
      home_pin: PIN to encrypt the device sub-key at rest
      passphrase: optional BIP39 passphrase (defaults to empty)

    Returns: CeremonyResult with derivation path + pubkey.
    Raises: ValueError on invalid mnemonic.
    """
    # Validate mnemonic word count
    words = mnemonic.strip().split()
    if len(words) not in (12, 15, 18, 21, 24):
        raise ValueError(
            f"master mnemonic must be 12/15/18/21/24 words, got {len(words)}"
        )

    # Validate against BIP39 wordlist before doing any disk operations
    try:
        from bip_utils import Bip39MnemonicValidator
        if not Bip39MnemonicValidator().IsValid(mnemonic):
            raise ValueError("master mnemonic failed BIP39 checksum validation")
    except ImportError as exc:
        raise RuntimeError("bip-utils not installed") from exc

    ks: KeyStore = keystore_mod.get_keystore(backend=ks_backend)

    # Derive seed from mnemonic (BIP39 standard PBKDF2-HMAC-SHA512)
    seed = _seed_from_mnemonic(mnemonic, passphrase=passphrase)

    # Derive device sub-key from seed (same path as forward ceremony)
    priv_bytes, pub_bytes, path = _derive_ed25519_from_seed(
        seed, device_index, PURPOSE_SIGNING
    )

    # Store encrypted with PIN
    ks_name = ks_name_for_device(device_index, PURPOSE_SIGNING)
    ks.store(ks_name, priv_bytes, home_pin)

    # Wipe seed from memory
    seed_ba = bytearray(seed)
    for i in range(len(seed_ba)):
        seed_ba[i] = 0
    seed = b"\x00" * len(seed)
    del seed

    return CeremonyResult(
        shamir_mode="none",
        share_count=0,
        threshold=0,
        device_index=device_index,
        device_pubkey_hex=pub_bytes.hex(),
        derivation_path=path,
    )


# ---------------------------------------------------------------------------
# Runtime: load the device sub-key for signing
# ---------------------------------------------------------------------------

def load_device_private_key(
    home_pin: str,
    device_index: int = 0,
    purpose: int = PURPOSE_SIGNING,
    *,
    ks_backend: str = "file",
) -> bytes:
    """Retrieve the device's Ed25519 private key bytes from PIN-encrypted
    at-rest storage.

    Requires the operator's home PIN to derive the AES key that decrypts
    the .enc blob. Raises KeyStoreBadPinError on wrong PIN or corrupted
    blob.
    """
    ks = keystore_mod.get_keystore(backend=ks_backend)
    name = ks_name_for_device(device_index, purpose)
    if not ks.exists(name):
        raise RuntimeError(
            f"no device sub-key found for {name}. "
            f"Run scripts/setup_keys.py to provision this device."
        )
    return ks.retrieve(name, home_pin)
