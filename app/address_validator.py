"""
Address / xpub validator — the structural safety property of the watch-only
vault viewer (home2g).

Overwatch's constraint, verbatim: "the input field accepts only addresses/
xpubs and physically cannot take a private key -- validate input as an
address/xpub, reject anything shaped like a private key, and have no
import-private-key path anywhere in the build. If the box can't take a
private key, the dangerous version can't happen by accident later."

This module is that gate. It is REJECT-FIRST: anything that looks like a
private key (or a seed phrase) is rejected before any accept check runs.
There is no function here that accepts, derives from, or stores a private
key -- by construction.

Supported public identifiers (watch-only):
  - Bitcoin: legacy (1...), p2sh (3...), bech32 (bc1...), and xpub/ypub/zpub
    extended PUBLIC keys
  - Ethereum / EVM: 0x + 40 hex (also covers L2s that share the format)
  - Solana: base58, 32-44 chars

Rejected (shaped like secrets):
  - Bitcoin WIF private keys (5..., K..., L..., c... / 51-52 base58 chars)
  - Extended PRIVATE keys (xprv/yprv/zprv)
  - Raw 64-hex / 0x+64-hex private keys
  - BIP39 seed phrases (12-24 space-separated mnemonic words)
"""
from __future__ import annotations

import re

# --- private-key / secret shapes (REJECT these first) ---

# Extended PRIVATE keys
_XPRV_PREFIXES = ("xprv", "yprv", "zprv", "tprv", "uprv", "vprv")
# Extended PUBLIC keys (these are OK -- watch-only)
_XPUB_PREFIXES = ("xpub", "ypub", "zpub", "tpub", "upub", "vpub")

# Bitcoin WIF private key: base58, starts 5/K/L (mainnet) or c/9 (testnet),
# 51-52 chars. We reject on the prefix+length+charset shape.
_WIF_RE = re.compile(r"^[5KLc9][1-9A-HJ-NP-Za-km-z]{50,51}$")

# Raw private key: 64 hex chars, optionally 0x-prefixed.
_RAW_HEX_PRIV_RE = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")

# BIP39 mnemonic: 12/15/18/21/24 lowercase words separated by single spaces.
_MNEMONIC_RE = re.compile(r"^([a-z]+)(\s[a-z]+){11,23}$")


# --- public address shapes (ACCEPT these) ---

_BTC_LEGACY_RE = re.compile(r"^[13][1-9A-HJ-NP-Za-km-z]{25,33}$")
_BTC_BECH32_RE = re.compile(r"^bc1[0-9a-z]{11,71}$")
_EVM_RE        = re.compile(r"^0x[0-9a-fA-F]{40}$")
_SOL_RE        = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


class PrivateKeyRejected(ValueError):
    """Raised when input is shaped like a private key or seed phrase. This is
    the safety property firing -- never store, never derive, never proceed."""


class InvalidAddress(ValueError):
    """Input is neither a recognized public address/xpub nor a private key."""


def looks_like_secret(s: str) -> bool:
    """True if the input is shaped like a private key or seed phrase. Checked
    BEFORE any accept logic. Reject-first."""
    t = s.strip()
    low = t.lower()
    if any(low.startswith(p) for p in _XPRV_PREFIXES):
        return True
    if _WIF_RE.match(t):
        return True
    if _RAW_HEX_PRIV_RE.match(t):
        # A raw 64-hex is a private key shape. (Public addresses are never
        # bare 64-hex: EVM is 0x+40, BTC/SOL are base58/bech32.)
        return True
    if _MNEMONIC_RE.match(low):
        return True
    return False


def classify_address(s: str) -> dict:
    """Validate an input as a watch-only public identifier.

    Returns {ok: True, chain, kind, address} for a recognized address/xpub.
    Raises PrivateKeyRejected if it's shaped like a secret (the safety gate).
    Raises InvalidAddress if it's neither.

    kind is one of: btc_legacy, btc_bech32, xpub, evm, solana.
    """
    t = s.strip()
    if not t:
        raise InvalidAddress("empty input")

    # REJECT-FIRST: secrets never get past this point.
    if looks_like_secret(t):
        raise PrivateKeyRejected(
            "That looks like a private key or seed phrase. This is a "
            "WATCH-ONLY field -- it accepts public addresses and xpubs only, "
            "and will never accept a private key. Keep secrets cold and off "
            "this machine."
        )

    low = t.lower()

    # Extended PUBLIC key (xpub family) -- watch-only, fine.
    if any(low.startswith(p) for p in _XPUB_PREFIXES):
        # rough length sanity for base58 xpub
        if 100 <= len(t) <= 120:
            return {"ok": True, "chain": "bitcoin", "kind": "xpub", "address": t}
        raise InvalidAddress("xpub-shaped but wrong length")

    if _EVM_RE.match(t):
        return {"ok": True, "chain": "ethereum", "kind": "evm", "address": t}
    if _BTC_BECH32_RE.match(low):
        return {"ok": True, "chain": "bitcoin", "kind": "btc_bech32", "address": low}
    if _BTC_LEGACY_RE.match(t):
        return {"ok": True, "chain": "bitcoin", "kind": "btc_legacy", "address": t}
    if _SOL_RE.match(t):
        # base58 32-44 -- after BTC checks, treat as Solana
        return {"ok": True, "chain": "solana", "kind": "solana", "address": t}

    raise InvalidAddress(
        "Not a recognized public address or xpub. Supported: Bitcoin "
        "(1.../3.../bc1.../xpub), Ethereum/EVM (0x + 40 hex), Solana (base58)."
    )


def is_acceptable(s: str) -> bool:
    """Convenience boolean: True only for a valid watch-only public id."""
    try:
        classify_address(s)
        return True
    except (PrivateKeyRejected, InvalidAddress):
        return False
