"""SLH-DSA signature checking in plain Python.

SLH-DSA is NIST's hash-based post-quantum signature standard, FIPS 205
(August 2024). It stands on its hash function and nothing else: no
lattices, no curves. HOM3 uses one parameter set, SLH-DSA-SHA2-256s
(security category 5; a 64-byte public key and a 29,792-byte signature),
for a home's root identity (app/root_sign.py): the key that says which
device keys belong to a home's 24 words. HOM3 makes those signatures with
its own code (app/slhdsa_sign.py), because the `cryptography` package has
no SLH-DSA. This file only CHECKS one, with nothing but the standard
library: in the app, in the proof package's verifier, in the Helm bundle
reader and in a Studio kit's checker (which carries its own copy of the
block below).

Checking uses public values only (the public key, the message, the
signature): there is no secret here to leak through timing. It follows
FIPS 205 Algorithm 24 (slh_verify) and Algorithm 20 (slh_verify_internal)
with the SHA-2 functions of section 11.2, step by step. The block knows
all six SHA-2 parameter sets so that the one code path can be held
against another implementation on trees of several shapes;
tests/test_slhdsa.py holds it against signatures OpenSSL 3.5 made (one is
kept in the test, so it runs on any machine).

    verify(public_key, message, signature, context=b"") -> bool

for SLH-DSA-SHA2-256s. Standard library only. ASCII-only.
"""
from __future__ import annotations

import hashlib

# ---- BEGIN SLH-DSA VERIFY (FIPS 205) -- the same block, byte for byte, is in app/creator_check.py ----
_SLH_SETS = {
    # FIPS 205 Table 2:      n   h   d  h'  a   k   m      (lg_w = 4 in every set)
    "SLH-DSA-SHA2-128s": (16, 63, 7, 9, 12, 14, 30),
    "SLH-DSA-SHA2-128f": (16, 66, 22, 3, 6, 33, 34),
    "SLH-DSA-SHA2-192s": (24, 63, 7, 9, 14, 17, 39),
    "SLH-DSA-SHA2-192f": (24, 66, 22, 3, 8, 33, 42),
    "SLH-DSA-SHA2-256s": (32, 64, 8, 8, 14, 22, 47),
    "SLH-DSA-SHA2-256f": (32, 68, 17, 4, 9, 35, 49),
}
_SLH_W4 = tuple(_i.to_bytes(4, "big") for _i in range(16))     # a chain step's number, as the address holds it
# address types (FIPS 205 section 4.2)
_SLH_WOTS_HASH, _SLH_WOTS_PK, _SLH_TREE = b"\x00", b"\x01", b"\x02"
_SLH_FORS_TREE, _SLH_FORS_ROOTS = b"\x03", b"\x04"
_SLH_WOTS_PRF, _SLH_FORS_PRF = b"\x05", b"\x06"


def slh_sizes(name):
    """(public key bytes, signature bytes) of a parameter set."""
    n, h, d, hp, a, k, m = _SLH_SETS[name]
    return 2 * n, (1 + k * (1 + a) + h + d * (2 * n + 3)) * n


class _SlhHash(object):
    """The SHA-2 functions of FIPS 205 section 11.2 for one public seed.
    Every F, H and T starts with the same block (the seed, padded), so it
    is absorbed once and copied. An address is given compressed (22
    bytes): layer (1), tree (8), type (1), then three 4-byte words."""

    def __init__(self, name, pk_seed):
        self.n, self.h, self.d, self.hp, self.a, self.k, self.m = _SLH_SETS[name]
        if len(pk_seed) != self.n:
            raise ValueError("the public seed is not %d bytes" % self.n)
        self.len1 = 2 * self.n                  # message digits (base 16)
        self.len = 2 * self.n + 3               # with the 3 checksum digits
        self.pk_seed = bytes(pk_seed)
        self.f0 = hashlib.sha256(self.pk_seed + bytes(64 - self.n))
        if self.n == 16:                        # category 1: SHA-256 throughout
            self.big = hashlib.sha256
            self.h0 = self.f0
        else:                                   # categories 3 and 5: SHA-512 for H, T, H_msg, PRF_msg
            self.big = hashlib.sha512
            self.h0 = hashlib.sha512(self.pk_seed + bytes(128 - self.n))

    def F(self, adrs, m1):                      # also PRF, with the secret seed as m1
        x = self.f0.copy()
        x.update(adrs + m1)
        return x.digest()[:self.n]

    def H(self, adrs, m2):                      # also T_l, with the l values joined
        x = self.h0.copy()
        x.update(adrs + m2)
        return x.digest()[:self.n]

    def h_msg(self, r, pk_root, message):
        seed = r + self.pk_seed + self.big(r + self.pk_seed + pk_root + message).digest()
        out, count = b"", 0
        while len(out) < self.m:                # MGF1
            out += self.big(seed + count.to_bytes(4, "big")).digest()
            count += 1
        return out[:self.m]

    def split(self, digest):
        """A message digest as (md, tree index, leaf index): Algorithm 20, steps 7 to 12."""
        ka = (self.k * self.a + 7) // 8
        t1 = (self.h - self.hp + 7) // 8
        t2 = (self.hp + 7) // 8
        tree = int.from_bytes(digest[ka:ka + t1], "big") & ((1 << (self.h - self.hp)) - 1)
        leaf = int.from_bytes(digest[ka + t1:ka + t1 + t2], "big") & ((1 << self.hp) - 1)
        return digest[:ka], tree, leaf


def _slh_base2b(x, b, out_len):
    """Algorithm 4: the first out_len b-bit numbers of the bytes x."""
    out, total, bits, at = [], 0, 0, 0
    for _ in range(out_len):
        while bits < b:
            total = (total << 8) | x[at]
            at += 1
            bits += 8
        bits -= b
        out.append(total >> bits)
        total &= (1 << bits) - 1
    return out


def _slh_wots_digits(c, message):
    """The len base-16 digits WOTS+ signs: the message's, then its checksum's (Algorithm 7, steps 1 to 7)."""
    digits = _slh_base2b(message, 4, c.len1)
    csum = sum(15 - x for x in digits) << 4     # 3 digits of 4 bits: 12 bits, left-aligned in 2 bytes
    return digits + _slh_base2b(csum.to_bytes(2, "big"), 4, 3)


def _slh_chain(c, x, start, steps, prefix):
    """Algorithm 5. prefix is the address up to and with the chain's index (18 bytes)."""
    f0, n = c.f0, c.n
    for j in range(start, start + steps):
        s = f0.copy()
        s.update(prefix + _SLH_W4[j] + x)
        x = s.digest()[:n]
    return x


def _slh_wots_pk_from_sig(c, sig, message, layer, tree, keypair):
    """Algorithm 8."""
    n = c.n
    head = bytes((layer,)) + tree.to_bytes(8, "big")
    kp = keypair.to_bytes(4, "big")
    ends = []
    for i, digit in enumerate(_slh_wots_digits(c, message)):
        ends.append(_slh_chain(c, sig[i * n:(i + 1) * n], digit, 15 - digit,
                               head + _SLH_WOTS_HASH + kp + i.to_bytes(4, "big")))
    return c.H(head + _SLH_WOTS_PK + kp + bytes(8), b"".join(ends))


def _slh_xmss_root_from_sig(c, leaf, sig_xmss, message, layer, tree):
    """Algorithm 11."""
    n = c.n
    wots = c.len * n
    node = _slh_wots_pk_from_sig(c, sig_xmss[:wots], message, layer, tree, leaf)
    head = bytes((layer,)) + tree.to_bytes(8, "big") + _SLH_TREE + bytes(4)
    for z in range(c.hp):
        auth = sig_xmss[wots + z * n:wots + (z + 1) * n]
        adrs = head + (z + 1).to_bytes(4, "big") + (leaf >> (z + 1)).to_bytes(4, "big")
        node = c.H(adrs, auth + node) if (leaf >> z) & 1 else c.H(adrs, node + auth)
    return node


def _slh_fors_pk_from_sig(c, sig_fors, md, tree, keypair):
    """Algorithm 17."""
    n, a = c.n, c.a
    where = bytes(1) + tree.to_bytes(8, "big")              # FORS trees are under layer 0
    head = where + _SLH_FORS_TREE + keypair.to_bytes(4, "big")
    roots, at = [], 0
    for i, index in enumerate(_slh_base2b(md, a, c.k)):
        t = (i << a) + index
        node = c.F(head + bytes(4) + t.to_bytes(4, "big"), sig_fors[at:at + n])
        at += n
        for z in range(a):
            auth = sig_fors[at:at + n]
            at += n
            adrs = head + (z + 1).to_bytes(4, "big") + (t >> (z + 1)).to_bytes(4, "big")
            node = c.H(adrs, auth + node) if (index >> z) & 1 else c.H(adrs, node + auth)
        roots.append(node)
    return c.H(where + _SLH_FORS_ROOTS + keypair.to_bytes(4, "big") + bytes(8), b"".join(roots))


def slh_verify_internal(name, public_key, message, signature):
    """FIPS 205 Algorithm 20 (slh_verify_internal) for a SHA-2 parameter
    set: message is taken as it is, with no context string in front.
    Anything that does not check is False, never an exception."""
    try:
        if name not in _SLH_SETS:
            return False
        pk, sig = bytes(public_key), bytes(signature)
        pk_len, sig_len = slh_sizes(name)
        if len(pk) != pk_len or len(sig) != sig_len:
            return False
        c = _SlhHash(name, pk[:pk_len // 2])
        n, pk_root = c.n, pk[pk_len // 2:]
        md, tree, leaf = c.split(c.h_msg(sig[:n], pk_root, bytes(message)))
        fors = c.k * (1 + c.a) * n
        node = _slh_fors_pk_from_sig(c, sig[n:n + fors], md, tree, leaf)
        at, xmss = n + fors, (c.hp + c.len) * n
        for layer in range(c.d):                            # Algorithm 13: up the hypertree
            node = _slh_xmss_root_from_sig(c, leaf, sig[at:at + xmss], node, layer, tree)
            at += xmss
            leaf = tree & ((1 << c.hp) - 1)
            tree >>= c.hp
        return node == pk_root
    except Exception:
        return False


def slh_verify(name, public_key, message, signature, context=b""):
    """FIPS 205 Algorithm 24 (slh_verify): True only when signature is
    that parameter set's signature of message under public_key, with
    that context string (255 bytes at most)."""
    try:
        ctx = bytes(context)
        if len(ctx) > 255:
            return False
        return slh_verify_internal(name, public_key, bytes((0, len(ctx))) + ctx + bytes(message), signature)
    except Exception:
        return False
# ---- END SLH-DSA VERIFY (FIPS 205) ----


ALG = "SLH-DSA-SHA2-256s"
PUBLIC_KEY_BYTES, SIGNATURE_BYTES = slh_sizes(ALG)          # 64, 29792


def verify(public_key, message, signature, context=b""):
    return slh_verify(ALG, public_key, message, signature, context)
