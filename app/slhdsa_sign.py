"""SLH-DSA key generation and signing in plain Python.

FIPS 205 (SLH-DSA, hash-based signatures). HOM3 signs with one parameter
set, SLH-DSA-SHA2-256s, and only for a home's root identity
(app/root_sign.py): once per device key, at the ceremony, while the 24
words are in memory. The `cryptography` package has no SLH-DSA, so this
is HOM3's own code: FIPS 205 Algorithm 18 (slh_keygen_internal),
Algorithm 19 (slh_sign_internal) and Algorithm 22 (slh_sign), with the
SHA-2 functions of section 11.2 from app/slhdsa_verify.py.

What to know about it.
  * It is slow by design of the scheme, and slower in Python: one
    signature is about 3.3 million hash calls (seconds, not
    milliseconds). That is why it signs a root's few statements and
    nothing else.
  * The secrets (SK.seed, SK.prf) only ever enter SHA-2 and HMAC, which
    are the standard library's C code. Which hashes are made, and in
    what order, depends on public values only (the message digest), so
    there is no secret-dependent branch or table here.
  * Signing is hedged (FIPS 205's default): fresh random bytes go into
    the signature's randomizer, so two signatures of one message differ.
    deterministic=True gives the standard's deterministic variant.
  * Every signature is checked before it is returned (and the tree root
    it computes on the way must be the public key's). A hash-based
    signature made on a faulty computation can give away more than it
    should; one that does not check is never handed out.
  * tests/test_slhdsa.py holds it against OpenSSL 3.5's SLH-DSA: keys
    made from the same seeds are the same keys, and signatures made here
    check there (recorded in the test, which runs on any machine).

    keygen(sk_seed, sk_prf, pk_seed) -> (secret_key, public_key)
    sign(secret_key, message, context=b"", deterministic=False) -> bytes

for SLH-DSA-SHA2-256s: three 32-byte seeds, a 128-byte secret key, a
64-byte public key, a 29,792-byte signature. Standard library only.
ASCII-only.
"""
from __future__ import annotations

import hmac
import os

from app.slhdsa_verify import (
    ALG, _SLH_FORS_PRF, _SLH_FORS_ROOTS, _SLH_FORS_TREE, _SLH_SETS, _SLH_TREE, _SLH_WOTS_HASH,
    _SLH_WOTS_PK, _SLH_WOTS_PRF, _SlhHash, _slh_base2b, _slh_chain, _slh_wots_digits, slh_sizes,
    slh_verify_internal,
)


class SlhError(RuntimeError):
    """A key or a signature could not be made. Nothing was handed out."""


def _wots_public_key(c, sk_seed, layer, tree, keypair):
    """Algorithm 6 (wots_pkGen): one WOTS+ public key, an XMSS leaf."""
    head = bytes((layer,)) + tree.to_bytes(8, "big")
    kp = keypair.to_bytes(4, "big")
    ends = []
    for i in range(c.len):
        i4 = i.to_bytes(4, "big")
        sk = c.F(head + _SLH_WOTS_PRF + kp + i4 + bytes(4), sk_seed)
        ends.append(_slh_chain(c, sk, 0, 15, head + _SLH_WOTS_HASH + kp + i4))
    return c.H(head + _SLH_WOTS_PK + kp + bytes(8), b"".join(ends))


def _xmss_tree(c, sk_seed, layer, tree):
    """Every node of one XMSS tree (Algorithm 9, bottom up): levels[z][i]
    is the node at height z, index i; levels[h'][0] is the root."""
    levels = [[_wots_public_key(c, sk_seed, layer, tree, i) for i in range(1 << c.hp)]]
    head = bytes((layer,)) + tree.to_bytes(8, "big") + _SLH_TREE + bytes(4)
    for z in range(1, c.hp + 1):
        below = levels[-1]
        z4 = z.to_bytes(4, "big")
        levels.append([c.H(head + z4 + i.to_bytes(4, "big"), below[2 * i] + below[2 * i + 1])
                       for i in range(len(below) // 2)])
    return levels


def _xmss_sign(c, message, sk_seed, leaf, layer, tree):
    """Algorithm 10 (xmss_sign) with Algorithm 7 (wots_sign): the XMSS
    signature of message by leaf, and the tree's root."""
    levels = _xmss_tree(c, sk_seed, layer, tree)
    head = bytes((layer,)) + tree.to_bytes(8, "big")
    kp = leaf.to_bytes(4, "big")
    parts = []
    for i, digit in enumerate(_slh_wots_digits(c, message)):
        i4 = i.to_bytes(4, "big")
        sk = c.F(head + _SLH_WOTS_PRF + kp + i4 + bytes(4), sk_seed)
        parts.append(_slh_chain(c, sk, 0, digit, head + _SLH_WOTS_HASH + kp + i4))
    for z in range(c.hp):
        parts.append(levels[z][(leaf >> z) ^ 1])
    return b"".join(parts), levels[c.hp][0]


def _fors_sign(c, md, sk_seed, tree, keypair):
    """Algorithm 16 (fors_sign): the FORS signature of md, and the FORS
    public key it stands for (what Algorithm 17 computes from it)."""
    a = c.a
    where = bytes(1) + tree.to_bytes(8, "big")
    kp = keypair.to_bytes(4, "big")
    head, prf_head = where + _SLH_FORS_TREE + kp, where + _SLH_FORS_PRF + kp
    parts, roots = [], []
    for i, index in enumerate(_slh_base2b(md, a, c.k)):
        base = i << a
        at = [(base + j).to_bytes(4, "big") for j in range(1 << a)]
        secrets = [c.F(prf_head + bytes(4) + x, sk_seed) for x in at]            # Algorithm 14
        level = [c.F(head + bytes(4) + x, s) for x, s in zip(at, secrets)]
        parts.append(secrets[index])
        for z in range(1, a + 1):                                               # Algorithm 15, bottom up
            parts.append(level[(index >> (z - 1)) ^ 1])
            z4, first = z.to_bytes(4, "big"), base >> z
            level = [c.H(head + z4 + (first + j).to_bytes(4, "big"), level[2 * j] + level[2 * j + 1])
                     for j in range(len(level) // 2)]
        roots.append(level[0])
    return b"".join(parts), c.H(where + _SLH_FORS_ROOTS + kp + bytes(8), b"".join(roots))


def slh_keygen(name, sk_seed, sk_prf, pk_seed):
    """Algorithm 18 (slh_keygen_internal): (secret key, public key) from
    three n-byte values. The public root is the top XMSS tree's root."""
    n = _SLH_SETS[name][0]
    sk_seed, sk_prf, pk_seed = bytes(sk_seed), bytes(sk_prf), bytes(pk_seed)
    if not (len(sk_seed) == len(sk_prf) == len(pk_seed) == n):
        raise SlhError("each of the three seeds must be %d bytes" % n)
    c = _SlhHash(name, pk_seed)
    pk_root = _xmss_tree(c, sk_seed, c.d - 1, 0)[c.hp][0]
    return sk_seed + sk_prf + pk_seed + pk_root, pk_seed + pk_root


def slh_sign_internal(name, secret_key, message, addrnd=None):
    """Algorithm 19 (slh_sign_internal): message is signed as it is, with
    no context string in front. addrnd is the n random bytes of a hedged
    signature; None gives the deterministic variant (the public seed in
    their place). The signature is checked before it is returned."""
    n = _SLH_SETS[name][0]
    sk, message = bytes(secret_key), bytes(message)
    if len(sk) != 4 * n:
        raise SlhError("the secret key is not %d bytes" % (4 * n))
    sk_seed, sk_prf, pk_seed, pk_root = sk[:n], sk[n:2 * n], sk[2 * n:3 * n], sk[3 * n:]
    opt_rand = pk_seed if addrnd is None else bytes(addrnd)
    if len(opt_rand) != n:
        raise SlhError("the random bytes of a signature must be %d" % n)
    c = _SlhHash(name, pk_seed)
    r = hmac.new(sk_prf, opt_rand + message, c.big).digest()[:n]                # PRF_msg
    md, tree, leaf = c.split(c.h_msg(r, pk_root, message))
    sig_fors, node = _fors_sign(c, md, sk_seed, tree, leaf)
    parts = [r, sig_fors]
    for layer in range(c.d):                                                    # Algorithm 12 (ht_sign)
        sig_xmss, node = _xmss_sign(c, node, sk_seed, leaf, layer, tree)
        parts.append(sig_xmss)
        leaf = tree & ((1 << c.hp) - 1)
        tree >>= c.hp
    signature = b"".join(parts)
    if (node != pk_root or len(signature) != slh_sizes(name)[1]
            or not slh_verify_internal(name, pk_seed + pk_root, message, signature)):
        raise SlhError("the signature just made does not check; it was not handed out")
    return signature


def slh_sign(name, secret_key, message, context=b"", deterministic=False):
    """Algorithm 22 (slh_sign): hedged unless deterministic is asked for.
    The context string is 255 bytes at most."""
    ctx = bytes(context)
    if len(ctx) > 255:
        raise SlhError("the context string is longer than 255 bytes")
    n = _SLH_SETS[name][0]
    return slh_sign_internal(name, secret_key, bytes((0, len(ctx))) + ctx + bytes(message),
                             None if deterministic else os.urandom(n))


SEED_BYTES = _SLH_SETS[ALG][0]                              # 32


def keygen(sk_seed, sk_prf, pk_seed):
    return slh_keygen(ALG, sk_seed, sk_prf, pk_seed)


def sign(secret_key, message, context=b"", deterministic=False):
    return slh_sign(ALG, secret_key, message, context, deterministic)
