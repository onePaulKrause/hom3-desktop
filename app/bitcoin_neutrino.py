"""
Bitcoin BIP158 (Neutrino-style) balance pull — LITE transport now, full
P2P Neutrino tracked as a future build aligned with the mesh/P2P model.

The SOVEREIGN CORE implemented here for real: BIP158 compact block filters
are matched LOCALLY. The filter for a block is a Golomb-Rice-coded set of
all the scriptPubKeys touched in that block. To check whether one of YOUR
addresses appears in a block, you decode the filter and test your address's
scriptPubKey against it ON YOUR MACHINE. The filter source never learns
which address you care about -- that's the privacy property BIP158 gives
Bitcoin that no EVM RPC can match. This module implements that local match.

What is LITE vs FULL (honest):
  - LITE (this build): the per-block compact filters are FETCHED from a
    configured filter source over the network, then matched locally. The
    source serves the same filters to everyone and learns nothing about
    which addresses you test -- so the privacy property holds at the
    matching layer. The trust property is partial in lite: a full Neutrino
    client also downloads the filter-header chain and verifies each filter
    against its committed header (so a lying source is caught). Lite mode
    does the local match but does not yet sync+verify the full header chain.
  - FULL (future, tracked): a real Neutrino P2P client -- connect to
    Bitcoin peers (getcfilters/getcfheaders), sync the filter-header chain,
    verify filters against headers, scan locally. After initial sync the
    ongoing cost is tiny (filter headers ~tens of MB/year, no 600GB chain).
    This is HOME peering with the Bitcoin node network and verifying
    locally -- the financial instance of the same sovereignty primitive as
    the Meshtastic presence-witness. See docs/VAULT_SOVEREIGNTY.md.

This module has NO private-key path. It works only with public addresses
(their scriptPubKey), same watch-only safety property as the rest of the
vault.
"""
from __future__ import annotations

import hashlib


# BIP158 parameters (Bitcoin basic filter)
GOLOMB_P = 19
GOLOMB_M = 784931


def _siphash_24(key: bytes, data: bytes) -> int:
    """SipHash-2-4, used by BIP158 to map items into the filter range.
    Pure-Python implementation (stdlib has no exposed siphash)."""
    def rotl(x, b): return ((x << b) | (x >> (64 - b))) & 0xFFFFFFFFFFFFFFFF
    k0 = int.from_bytes(key[0:8], "little")
    k1 = int.from_bytes(key[8:16], "little")
    v0 = 0x736f6d6570736575 ^ k0
    v1 = 0x646f72616e646f6d ^ k1
    v2 = 0x6c7967656e657261 ^ k0
    v3 = 0x7465646279746573 ^ k1

    def sipround():
        nonlocal v0, v1, v2, v3
        v0 = (v0 + v1) & 0xFFFFFFFFFFFFFFFF; v1 = rotl(v1, 13); v1 ^= v0; v0 = rotl(v0, 32)
        v2 = (v2 + v3) & 0xFFFFFFFFFFFFFFFF; v3 = rotl(v3, 16); v3 ^= v2
        v0 = (v0 + v3) & 0xFFFFFFFFFFFFFFFF; v3 = rotl(v3, 21); v3 ^= v0
        v2 = (v2 + v1) & 0xFFFFFFFFFFFFFFFF; v1 = rotl(v1, 17); v1 ^= v2; v2 = rotl(v2, 32)

    b = (len(data) & 0xFF) << 56
    i = 0
    while i + 8 <= len(data):
        m = int.from_bytes(data[i:i+8], "little")
        v3 ^= m; sipround(); sipround(); v0 ^= m
        i += 8
    tail = data[i:]
    for j, byte in enumerate(tail):
        b |= byte << (8 * j)
    v3 ^= b; sipround(); sipround(); v0 ^= b
    v2 ^= 0xFF
    sipround(); sipround(); sipround(); sipround()
    return (v0 ^ v1 ^ v2 ^ v3) & 0xFFFFFFFFFFFFFFFF


def _hash_to_range(item: bytes, f: int, key: bytes) -> int:
    """BIP158 map: hash item into [0, f) via SipHash, fastrange-style."""
    h = _siphash_24(key, item)
    return (h * f) >> 64


class GCSFilter:
    """A decoded BIP158 Golomb-Coded-Set filter for one block. Supports the
    local membership test: does this scriptPubKey appear in the block?"""

    def __init__(self, n: int, p: int, m: int, key: bytes, encoded: bytes):
        self.n = n
        self.p = p
        self.m = m
        self.key = key
        self.f = n * m
        self._values = self._decode(encoded, n, p)

    @staticmethod
    def _decode(data: bytes, n: int, p: int) -> list[int]:
        """Decode the Golomb-Rice stream into the sorted set of values."""
        bits = _BitReader(data)
        values = []
        last = 0
        for _ in range(n):
            # quotient: count of 1-bits until a 0
            q = 0
            while bits.read(1) == 1:
                q += 1
            r = bits.read(p)
            delta = (q << p) + r
            last += delta
            values.append(last)
        return values

    def match(self, script_pubkey: bytes) -> bool:
        """Local membership test -- the sovereign core. The filter source
        never sees this query; it happens entirely on this machine."""
        target = _hash_to_range(script_pubkey, self.f, self.key)
        # binary search the sorted values
        lo, hi = 0, len(self._values)
        while lo < hi:
            mid = (lo + hi) // 2
            if self._values[mid] == target:
                return True
            if self._values[mid] < target:
                lo = mid + 1
            else:
                hi = mid
        return False

    def match_any(self, script_pubkeys: list[bytes]) -> bool:
        targets = sorted(_hash_to_range(s, self.f, self.key) for s in script_pubkeys)
        i = j = 0
        vals = self._values
        while i < len(vals) and j < len(targets):
            if vals[i] == targets[j]:
                return True
            if vals[i] < targets[j]:
                i += 1
            else:
                j += 1
        return False


class _BitReader:
    def __init__(self, data: bytes):
        self.data = data
        self.byte_pos = 0
        self.bit_pos = 0

    def read(self, nbits: int) -> int:
        val = 0
        for _ in range(nbits):
            if self.byte_pos >= len(self.data):
                bit = 0
            else:
                bit = (self.data[self.byte_pos] >> (7 - self.bit_pos)) & 1
            val = (val << 1) | bit
            self.bit_pos += 1
            if self.bit_pos == 8:
                self.bit_pos = 0
                self.byte_pos += 1
        return val


def address_to_script_pubkey(address: str) -> bytes | None:
    """Derive the scriptPubKey for a Bitcoin address (for filter matching).
    Public-data only -- no private key involved. Supports bech32 v0
    (P2WPKH/P2WSH) and base58 (P2PKH/P2SH). Returns None if unparseable."""
    a = address.strip()
    try:
        if a.lower().startswith("bc1"):
            return _bech32_to_spk(a.lower())
        return _base58_to_spk(a)
    except Exception:
        return None


_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _base58_decode(s: str) -> bytes:
    num = 0
    for ch in s:
        num = num * 58 + _B58.index(ch)
    full = num.to_bytes((num.bit_length() + 7) // 8, "big")
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + full


def _base58_to_spk(address: str) -> bytes | None:
    raw = _base58_decode(address)
    if len(raw) < 5:
        return None
    ver, payload = raw[0], raw[1:-4]
    if ver == 0x00:  # P2PKH mainnet
        return b"\x76\xa9\x14" + payload + b"\x88\xac"
    if ver == 0x05:  # P2SH mainnet
        return b"\xa9\x14" + payload + b"\x87"
    return None


_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32_to_spk(address: str) -> bytes | None:
    pos = address.rfind("1")
    data_part = address[pos + 1:]
    decoded = [_BECH32_CHARSET.find(c) for c in data_part]
    if any(d == -1 for d in decoded):
        return None
    data = decoded[:-6]  # strip checksum
    witver = data[0]
    # convert 5-bit groups (after witver) to 8-bit program
    prog = _convertbits(data[1:], 5, 8, False)
    if prog is None:
        return None
    program = bytes(prog)
    op = 0x00 if witver == 0 else (0x50 + witver)
    return bytes([op, len(program)]) + program


def _convertbits(data, frombits, tobits, pad):
    acc = 0; bits = 0; ret = []
    maxv = (1 << tobits) - 1
    for value in data:
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad and bits:
        ret.append((acc << (tobits - bits)) & maxv)
    return ret


# Transport status -- lite now, full Neutrino P2P tracked.
NEUTRINO_MODE = "lite"   # 'lite' = fetch filters from a source, match locally
                         # 'full' = P2P Neutrino with header-chain verification (future)


def mode_status() -> dict:
    return {
        "mode": NEUTRINO_MODE,
        "local_matching": True,   # the sovereign core: matching is local
        "header_chain_verified": NEUTRINO_MODE == "full",
        "note": ("Lite: filters fetched from a configured source, matched "
                 "LOCALLY (source never learns which address). Full Neutrino "
                 "P2P with header-chain verification is a tracked future build "
                 "aligned with the mesh/P2P model."),
    }
