#!/usr/bin/env python3
"""
check_release.py -- check a release stamped in HOM3 Studio. ASCII-only.

Put this file next to release.json and the files/ folder (it ships that way
in every proof kit) and run:

    python3 check_release.py            (Windows: py check_release.py)
    python3 check_release.py <folder>   (the kit's folder, if elsewhere)

It needs Python 3.6 or newer and nothing else. It uses the "cryptography"
package for the signatures when it is installed (and new enough), and its
own code when it is not: Ed25519 (RFC 8032) and ML-DSA-87 checking (FIPS
204). SLH-DSA (FIPS 205) is always checked with its own code. It checks,
and says plainly:

  1. the signature: release.json > entry is a logbook entry signed with
     Ed25519 by entry.signer_pubkey; the signed bytes are the entry with
     "signature" set to "" (empty), in canonical JSON (keys sorted by code
     point, no spaces, UTF-8, integers only -- RFC 8785 style, as HOM3
     signs it)
     and, when the kit carries one, the entry's second signature:
     ML-DSA-87, a post-quantum signature, over b"HOM3 logbook entry pq v1\n"
     plus the entry in the same canonical JSON with its signature. Its
     public key comes in the signer's pq-key/v1 entry (release.json >
     post_quantum > key_entry), itself signed with both keys. Both
     signatures must check. A kit without one is signed with Ed25519 only,
     and the checker says so
     and, when that key entry names its home's root, the root's
     certificate for this key (release.json > post_quantum >
     root_certificate): it is the one the key entry names by its SHA-256,
     it is for this key, and all three of the root's signatures check
     (Ed25519, ML-DSA-87 and SLH-DSA-SHA2-256s, each over b"HOM3 device
     certificate v1\n" plus the certificate's statement in canonical
     JSON). The checker prints the root's identity; one root stands for
     every device key made from the maker's 24 words
  2. every file: files/<name> has the size and the SHA-256 the entry gives
  3. the anchor, when the kit has one: sha256(signature) folds up the
     Merkle path to the batch's root. When the kit carries a calendar's
     finished OpenTimestamps proof, its steps lead from that root to a
     Bitcoin block's Merkle root. When it carries that block's header, the
     header's proof-of-work holds at Bitcoin's difficulty. That the block
     is in the chain is yours to look up: the checker prints its height
     and its hash (or the Merkle root it must have).

Exit status 0 when everything checks, 1 when anything does not, 2 when the
kit cannot be read. In HOM3 this file is app/creator_check.py; nothing in
it talks to a network.
"""
import base64
import hashlib
import io
import json
import os
import sys

FORMAT = "hom3-creator-proof/1"
KIND = "creator_release/v1"
PQ_ALG = "ML-DSA-87"
PQ_KIND = "pq-key/v1"
PQ_DOMAIN = b"HOM3 logbook entry pq v1\n"
PQ_IDENTITY = b"HOM3 signer identity v1\n"
ROOT_WHAT = "HOM3 device certificate"
ROOT_DOMAIN = b"HOM3 device certificate v1\n"
ROOT_IDENTITY = b"HOM3 root identity v1\n"
ROOT_ALGS = "Ed25519 + ML-DSA-87 + SLH-DSA-SHA2-256s"
ENTRY_KEYS = ("client_event_id", "kind", "payload", "prev_hash", "signer_pubkey",
              "timestamp_unix_seconds", "signature")


# ------------------------------------------------- canonical JSON (signing form)
class CanonicalError(ValueError):
    pass


_SHORT = {0x08: b"\\b", 0x09: b"\\t", 0x0A: b"\\n", 0x0C: b"\\f", 0x0D: b"\\r",
          0x22: b"\\\"", 0x5C: b"\\\\"}


def canonical(value):
    buf = io.BytesIO()
    _write(value, buf)
    return buf.getvalue()


def _write(v, buf):
    if v is None:
        buf.write(b"null")
    elif v is True:
        buf.write(b"true")
    elif v is False:
        buf.write(b"false")
    elif isinstance(v, int):
        if v < -(2 ** 63) or v > 2 ** 63 - 1:
            raise CanonicalError("integer out of range")
        buf.write(str(v).encode("ascii"))
    elif isinstance(v, float):
        raise CanonicalError("a number with a fraction: the signing form has integers only")
    elif isinstance(v, str):
        buf.write(b"\"")
        for ch in v:
            cp = ord(ch)
            if cp in _SHORT:
                buf.write(_SHORT[cp])
            elif cp < 0x20:
                buf.write(("\\u%04x" % cp).encode("ascii"))
            else:
                buf.write(ch.encode("utf-8"))
        buf.write(b"\"")
    elif isinstance(v, (list, tuple)):
        buf.write(b"[")
        for i, item in enumerate(v):
            if i:
                buf.write(b",")
            _write(item, buf)
        buf.write(b"]")
    elif isinstance(v, dict):
        buf.write(b"{")
        for i, k in enumerate(sorted(v)):
            if not isinstance(k, str):
                raise CanonicalError("an object key that is not text")
            if i:
                buf.write(b",")
            _write(k, buf)
            buf.write(b":")
            _write(v[k], buf)
        buf.write(b"}")
    else:
        raise CanonicalError("a value JSON does not have")


# ---------------------------------------------------- Ed25519 (RFC 8032), verify
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _inv(x):
    return pow(x, _P - 2, _P)


def _xrecover(y, sign):
    xx = (y * y - 1) * _inv(_D * y * y + 1) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P:
        x = x * _I % _P
    if (x * x - xx) % _P:
        return None
    if x == 0 and sign:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _add(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    aa = (y1 - x1) * (y2 - x2) % _P
    bb = (y1 + x1) * (y2 + x2) % _P
    cc = t1 * 2 * _D * t2 % _P
    dd = z1 * 2 * z2 % _P
    e, f, g, h = bb - aa, dd - cc, dd + cc, bb + aa
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s, pt):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _encode(pt):
    x, y, z, _t = pt
    zi = _inv(z)
    x, y = x * zi % _P, y * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _decode(b):
    n = int.from_bytes(b, "little")
    sign, y = n >> 255, n & ((1 << 255) - 1)
    if y >= _P:
        return None
    x = _xrecover(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


_BY = 4 * _inv(5) % _P
_BX = _xrecover(_BY, 0)
_BASE = (_BX, _BY, 1, _BX * _BY % _P)


def verify_pure(pub, msg, sig):
    """Ed25519 verify, RFC 8032 section 5.1.7 (cofactorless, R compared as bytes)."""
    if len(pub) != 32 or len(sig) != 64:
        return False
    a = _decode(pub)
    if a is None:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + pub + msg).digest(), "little") % _L
    neg_a = ((_P - a[0]) % _P, a[1], a[2], (_P - a[3]) % _P)
    return _encode(_add(_mul(s, _BASE), _mul(h, neg_a))) == sig[:32]


def verify(pub, msg, sig, force_pure=False):
    """(ok, how): with the cryptography package when it is there."""
    if not force_pure:
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        except Exception:
            pass
        else:
            try:
                Ed25519PublicKey.from_public_bytes(pub).verify(sig, msg)
                return True, "cryptography"
            except InvalidSignature:
                return False, "cryptography"
            except Exception:
                return False, "cryptography"
    return verify_pure(pub, msg, sig), "built-in Ed25519"


# ------------------------------------------------------------------- checks
# ---- BEGIN ML-DSA-87 VERIFY (FIPS 204) -- the same block, byte for byte, is in app/creator_check.py ----
_MLQ = 8380417                      # q
_MLD = 13                           # d: bits dropped from t
_MLTAU = 60                         # tau: nonzero coefficients of c
_MLCT = 64                          # bytes of c~ (lambda / 4)
_MLG1 = 1 << 19                     # gamma1
_MLG2 = (_MLQ - 1) // 32            # gamma2
_MLK, _MLL = 8, 7                   # rows and columns of A
_MLBETA = 120                       # tau * eta
_MLOMEGA = 75                       # most hints
MLDSA87_PUBLIC_KEY_BYTES = 32 + _MLK * 320                      # 2592
MLDSA87_SIGNATURE_BYTES = _MLCT + _MLL * 640 + _MLOMEGA + _MLK  # 4627
_MLZETAS = [pow(1753, int("{:08b}".format(_i)[::-1], 2), _MLQ) for _i in range(256)]
_MLKEYS = {}                        # public key -> (A in NTT form, t1 * 2^d in NTT form, tr)


def _ml_ntt(w):
    """FIPS 204 Algorithm 41."""
    w = list(w)
    q, zetas, m, ln = _MLQ, _MLZETAS, 0, 128
    while ln >= 1:
        start = 0
        while start < 256:
            m += 1
            z = zetas[m]
            for j in range(start, start + ln):
                t = z * w[j + ln] % q
                w[j + ln] = (w[j] - t) % q
                w[j] = (w[j] + t) % q
            start += 2 * ln
        ln //= 2
    return w


def _ml_intt(w):
    """FIPS 204 Algorithm 42."""
    w = list(w)
    q, zetas, m, ln = _MLQ, _MLZETAS, 256, 1
    while ln < 256:
        start = 0
        while start < 256:
            m -= 1
            z = q - zetas[m]
            for j in range(start, start + ln):
                t = w[j]
                w[j] = (t + w[j + ln]) % q
                w[j + ln] = (t - w[j + ln]) * z % q
            start += 2 * ln
        ln *= 2
    return [x * 8347681 % q for x in w]


def _ml_unpack(buf, bits):
    """256 unsigned values of `bits` bits each, little-endian (SimpleBitUnpack)."""
    v, mask = int.from_bytes(buf, "little"), (1 << bits) - 1
    return [(v >> (bits * i)) & mask for i in range(256)]


def _ml_rej_ntt_poly(seed):
    """FIPS 204 Algorithm 30: a polynomial of A from SHAKE128, three bytes a try."""
    n = 894
    while True:
        buf = hashlib.shake_128(seed).digest(n)
        out = []
        for i in range(0, n - 2, 3):
            z = buf[i] | (buf[i + 1] << 8) | ((buf[i + 2] & 0x7F) << 16)
            if z < _MLQ:
                out.append(z)
                if len(out) == 256:
                    return out
        n *= 2


def _ml_sample_in_ball(ctilde):
    """FIPS 204 Algorithm 29: the challenge c, tau coefficients of +1 or -1."""
    n = 8 + 272
    while True:
        buf = hashlib.shake_256(ctilde).digest(n)
        signs = int.from_bytes(buf[:8], "little")
        c, pos, short = [0] * 256, 8, False
        for i in range(256 - _MLTAU, 256):
            while True:
                if pos >= n:
                    short = True
                    break
                j = buf[pos]
                pos += 1
                if j <= i:
                    break
            if short:
                break
            c[i] = c[j]
            c[j] = _MLQ - 1 if (signs >> (i + _MLTAU - 256)) & 1 else 1
        if not short:
            return c
        n *= 2


def _ml_hints(y):
    """FIPS 204 Algorithm 21 (HintBitUnpack): None when the encoding is not
    the one and only encoding of its hints."""
    h = [[0] * 256 for _ in range(_MLK)]
    index = 0
    for i in range(_MLK):
        end = y[_MLOMEGA + i]
        if end < index or end > _MLOMEGA:
            return None
        first = index
        while index < end:
            if index > first and y[index - 1] >= y[index]:
                return None
            h[i][y[index]] = 1
            index += 1
    for i in range(index, _MLOMEGA):
        if y[i] != 0:
            return None
    return h


def _ml_use_hint(h, r):
    """FIPS 204 Algorithms 36 and 40: the high bits of r, moved by its hint."""
    g2 = 2 * _MLG2
    r0 = r % g2
    if r0 > _MLG2:
        r0 -= g2
    if r - r0 == _MLQ - 1:
        r1, r0 = 0, r0 - 1
    else:
        r1 = (r - r0) // g2
    if h:
        return (r1 + 1) % 16 if r0 > 0 else (r1 - 1) % 16
    return r1


def _ml_key(pk):
    got = _MLKEYS.get(pk)
    if got is None:
        rho = pk[:32]
        a = [[_ml_rej_ntt_poly(rho + bytes((s, r))) for s in range(_MLL)] for r in range(_MLK)]
        t1 = [_ml_ntt([(c << _MLD) % _MLQ for c in _ml_unpack(pk[32 + 320 * i:352 + 320 * i], 10)])
              for i in range(_MLK)]
        got = (a, t1, hashlib.shake_256(pk).digest(64))
        if len(_MLKEYS) >= 8:
            _MLKEYS.clear()
        _MLKEYS[pk] = got
    return got


def mldsa87_verify(public_key, message, signature, context=b""):
    """True when `signature` is an ML-DSA-87 signature of `message` (with
    the FIPS 204 context string `context`) under `public_key`."""
    pk, sig, ctx = bytes(public_key), bytes(signature), bytes(context)
    if len(pk) != MLDSA87_PUBLIC_KEY_BYTES or len(sig) != MLDSA87_SIGNATURE_BYTES or len(ctx) > 255:
        return False
    q = _MLQ
    ctilde = sig[:_MLCT]
    z = []
    for i in range(_MLL):
        zi = [_MLG1 - v for v in _ml_unpack(sig[_MLCT + 640 * i:_MLCT + 640 * (i + 1)], 20)]
        if max(zi) >= _MLG1 - _MLBETA or min(zi) <= -(_MLG1 - _MLBETA):
            return False
        z.append(zi)
    h = _ml_hints(sig[_MLCT + 640 * _MLL:])
    if h is None:
        return False
    a, t1, tr = _ml_key(pk)
    mu = hashlib.shake_256(tr + bytes((0, len(ctx))) + ctx + bytes(message)).digest(64)
    c = _ml_ntt(_ml_sample_in_ball(ctilde))
    zh = [_ml_ntt([v % q for v in zi]) for zi in z]
    w1 = bytearray()
    for i in range(_MLK):
        row, ti = a[i], t1[i]
        acc = [0] * 256
        for j in range(_MLL):
            aj, zj = row[j], zh[j]
            for n in range(256):
                acc[n] += aj[n] * zj[n]
        w = _ml_intt([(acc[n] - c[n] * ti[n]) % q for n in range(256)])
        hi = h[i]
        hb = [_ml_use_hint(hi[n], w[n]) for n in range(256)]
        w1 += bytes(hb[n] | (hb[n + 1] << 4) for n in range(0, 256, 2))
    return hashlib.shake_256(mu + bytes(w1)).digest(_MLCT) == ctilde
# ---- END ML-DSA-87 VERIFY (FIPS 204) ----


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


def verify_pq(pub, msg, sig, force_pure=False):
    """(ok, how) for an ML-DSA-87 signature: with the cryptography package
    when it knows ML-DSA (48 or newer), else with the code above."""
    if not force_pure:
        try:
            from cryptography.hazmat.primitives.asymmetric import mldsa
            key = mldsa.MLDSA87PublicKey.from_public_bytes(pub)
        except Exception:
            key = None
        if key is not None:
            try:
                key.verify(sig, msg)
                return True, "cryptography"
            except Exception:
                return False, "cryptography"
    return mldsa87_verify(pub, msg, sig), "built-in ML-DSA-87"


def _b64(s, what):
    if not isinstance(s, str) or not s:
        raise ValueError("%s is missing" % what)
    return base64.b64decode(s.encode("ascii"), validate=True)


def check_pq(doc, e, force_pure=False):
    """The kit's post-quantum part: (facts or None, problems). None with no
    problems = the kit carries none (an Ed25519-only key)."""
    pq = doc.get("post_quantum")
    if pq is None:
        return None, []
    try:
        if not isinstance(pq, dict) or pq.get("alg") != PQ_ALG:
            raise ValueError("it is not %s" % PQ_ALG)
        ke = pq.get("key_entry")
        if not isinstance(ke, dict) or sorted(ke) != sorted(ENTRY_KEYS):
            raise ValueError("its key entry does not have exactly the fields a logbook entry has")
        if ke["kind"] != PQ_KIND or ke["signer_pubkey"] != e["signer_pubkey"]:
            raise ValueError("its key entry is not this key's %s entry" % PQ_KIND)
        if not _hex(ke["signature"], 128) or not verify(bytes.fromhex(ke["signer_pubkey"]),
                                                       canonical(dict(ke, signature="")),
                                                       bytes.fromhex(ke["signature"]), force_pure)[0]:
            raise ValueError("its key entry's Ed25519 signature does not check")
        p = ke["payload"]
        if not isinstance(p, dict) or p.get("alg") != PQ_ALG:
            raise ValueError("its key entry names another algorithm")
        pub = _b64(p.get("pub"), "its public key")
        if len(pub) != MLDSA87_PUBLIC_KEY_BYTES:
            raise ValueError("its public key is not %d bytes" % MLDSA87_PUBLIC_KEY_BYTES)
        ke_sig = _b64(pq.get("key_entry_signature"), "its key entry's post-quantum signature")
        sig = _b64(pq.get("signature"), "the entry's post-quantum signature")
    except (ValueError, KeyError, TypeError) as exc:
        return None, ["the post-quantum part of release.json cannot be used: %s" % exc]
    ok1, how = verify_pq(pub, PQ_DOMAIN + canonical(ke), ke_sig, force_pure)
    ok2, how = verify_pq(pub, PQ_DOMAIN + canonical(e), sig, force_pure)
    problems = []
    if not ok1:
        problems.append("the key entry's post-quantum signature does not check: the %s key in it is not "
                        "shown to be this signer's" % PQ_ALG)
    if not ok2:
        problems.append("the post-quantum signature (%s) does not match the entry: the entry was changed, or "
                        "it was not signed by this key" % PQ_ALG)
    if problems:
        return None, problems
    fp = hashlib.sha256(PQ_IDENTITY + bytes.fromhex(e["signer_pubkey"]) + PQ_ALG.encode("ascii") + b"\n"
                        + pub).hexdigest()
    return {"alg": PQ_ALG, "how": how, "fingerprint": fp}, []


def check_root(doc, e, pq_facts, force_pure=False):
    """The kit's root part: (facts or None, problems). The signer's
    key entry (checked by check_pq) may name its home's root and a
    certificate's SHA-256; the kit then carries that certificate, and it
    must be the one named, for this key, from that root, with all three of
    the root's signatures checking. None with no problems = the key entry
    names no root (a key made before root certificates)."""
    pq = doc["post_quantum"]
    p = pq["key_entry"]["payload"]
    cert = pq.get("root_certificate")
    if "root" not in p and "root_cert_sha256" not in p:
        if cert is not None:
            return None, ["release.json carries a root certificate and the signer's key entry names no root"]
        return None, []
    try:
        if not isinstance(cert, dict):
            raise ValueError("the key entry names one and the kit does not carry it")
        if hashlib.sha256(canonical(cert)).hexdigest() != p.get("root_cert_sha256"):
            raise ValueError("it is not the certificate the key entry names")
        st, sigs = cert["statement"], cert["signatures"]
        if not isinstance(st, dict) or not isinstance(sigs, dict) or st.get("v") != 1 or st.get("what") != ROOT_WHAT:
            raise ValueError("it is not a HOM3 device certificate, version 1")
        root, dev = st["root"], st["device"]
        ed = bytes.fromhex(root["ed25519"])
        ml = _b64(root["ml_dsa_87"], "the root's ML-DSA-87 key")
        slh = bytes.fromhex(root["slh_dsa_sha2_256s"])
        if len(ed) != 32 or len(ml) != MLDSA87_PUBLIC_KEY_BYTES or len(slh) != slh_sizes("SLH-DSA-SHA2-256s")[0]:
            raise ValueError("a root key has the wrong length")
        rid = hashlib.sha256(ROOT_IDENTITY + ed + b"ML-DSA-87\n" + ml + b"SLH-DSA-SHA2-256s\n" + slh).hexdigest()
        if st.get("root_identity") != rid or p.get("root") != rid:
            raise ValueError("it is not from the root the key entry names")
        if dev.get("ed25519") != e["signer_pubkey"] or dev.get("identity") != pq_facts["fingerprint"]:
            raise ValueError("it is for another key")
        message = ROOT_DOMAIN + canonical(st)
        s_ed = bytes.fromhex(sigs["ed25519"])
        s_ml = _b64(sigs["ml_dsa_87"], "the root's ML-DSA-87 signature")
        s_slh = _b64(sigs["slh_dsa_sha2_256s"], "the root's SLH-DSA signature")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return None, ["the root certificate in release.json cannot be used: %s" % exc]
    problems = []
    if not verify(ed, message, s_ed, force_pure)[0]:
        problems.append("the root's Ed25519 signature on its certificate does not check")
    if not verify_pq(ml, message, s_ml, force_pure)[0]:
        problems.append("the root's ML-DSA-87 signature on its certificate does not check")
    if not slh_verify("SLH-DSA-SHA2-256s", slh, message, s_slh):
        problems.append("the root's SLH-DSA-SHA2-256s signature on its certificate does not check")
    if problems:
        return None, problems
    return {"identity": rid, "algs": ROOT_ALGS, "made": st.get("made_unix")}, []


def _say(text=""):
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        sys.stdout.write(text + "\n")
    except UnicodeEncodeError:
        sys.stdout.write(text.encode(enc, "replace").decode(enc) + "\n")


def _no_floats(s):
    raise CanonicalError("a number with a fraction (%s): the signing form has integers only" % s)


def _pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise CanonicalError("the key %r appears twice" % k)
        out[k] = v
    return out


def _hex(s, n):
    return isinstance(s, str) and len(s) == n and all(c in "0123456789abcdef" for c in s)


# --- the Bitcoin part of an anchor: a calendar's steps, a block header ---

MIN_DIFFICULTY = 10 ** 13          # Bitcoin's has been above this since 2020
MAX_TARGET = 0xFFFF << 208         # the easiest target a Bitcoin header may state (difficulty 1)
_OPS = ("append", "prepend", "sha256", "sha1", "ripemd160", "reverse", "hexlify")


def run_steps(steps, msg):
    """Take a calendar proof's steps (as release.json writes them)."""
    if not isinstance(steps, list) or len(steps) > 2000:
        raise ValueError("its steps are not a list this checker can take")
    for s in steps:
        if not isinstance(s, list) or not s or s[0] not in _OPS:
            raise ValueError("it has a step this checker does not know: %r" % (s,))
        if s[0] in ("append", "prepend"):
            if len(s) != 2 or not isinstance(s[1], str) or not 0 < len(s[1]) <= 8192:
                raise ValueError("a step's bytes are missing or too long")
            arg = bytes.fromhex(s[1])
            msg = msg + arg if s[0] == "append" else arg + msg
        elif len(s) != 1:
            raise ValueError("a step has more than it needs")
        elif s[0] == "sha256":
            msg = hashlib.sha256(msg).digest()
        elif s[0] == "sha1":
            msg = hashlib.sha1(msg).digest()
        elif s[0] == "ripemd160":
            msg = hashlib.new("ripemd160", msg).digest()
        elif s[0] == "reverse":
            msg = msg[::-1]
        else:
            msg = msg.hex().encode("ascii")
        if not 0 < len(msg) <= 4096:
            raise ValueError("a step makes the message empty or too long")
    return msg


def header_facts(header_hex, want_root, floor=None):
    """(hash, time, difficulty) of an 80-byte Bitcoin block header, after
    checking that its hash meets the difficulty it states, that this
    difficulty is Bitcoin's, and that it holds the Merkle root `want_root`
    (hex, as block explorers show it). Raises ValueError."""
    header = bytes.fromhex(header_hex)
    if len(header) != 80:
        raise ValueError("a block header is 80 bytes; the kit's is %d" % len(header))
    bits = int.from_bytes(header[72:76], "little")
    exp, mant = bits >> 24, bits & 0x007FFFFF
    top = MAX_TARGET
    if bits & 0x00800000 or mant == 0 or exp > 32:
        raise ValueError("the block header's difficulty field is not valid")
    target = mant >> (8 * (3 - exp)) if exp <= 3 else mant << (8 * (exp - 3))
    if target <= 0 or target > top:
        raise ValueError("the block header's difficulty field is out of range")
    h = hashlib.sha256(hashlib.sha256(header).digest()).digest()
    if int.from_bytes(h, "little") > target:
        raise ValueError("the block header's proof-of-work does not hold")
    difficulty = top // target
    if difficulty < (MIN_DIFFICULTY if floor is None else floor):
        raise ValueError("the block header's difficulty (%d) is far below Bitcoin's" % difficulty)
    if header[36:68][::-1].hex() != want_root:
        raise ValueError("the block header does not hold the Merkle root the proof ends at")
    return h[::-1].hex(), int.from_bytes(header[68:72], "little"), difficulty


def _sha256_of(path):
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


def check(folder, force_pure=False, floor=None, sha256_of=None):
    """Returns (problems, notes, facts); problems empty = everything checks.
    floor: the least difficulty taken for a Bitcoin block (tests only; the
    command line always uses Bitcoin's). sha256_of: a function path ->
    (sha256 hex, size) used instead of reading each file here (HOM3 passes
    one that remembers a file it has read and that has not changed since)."""
    problems, notes, facts = [], [], {}
    path = os.path.join(folder, "release.json")
    with open(path, "rb") as f:
        doc = json.loads(f.read().decode("utf-8"), parse_float=_no_floats,
                         parse_constant=_no_floats, object_pairs_hook=_pairs)
    if not isinstance(doc, dict) or not isinstance(doc.get("entry"), dict):
        raise CanonicalError("release.json has no entry")
    if doc.get("format") != FORMAT:
        notes.append("release.json says format %r; this checker reads %s" % (doc.get("format"), FORMAT))
    e = doc["entry"]
    if sorted(e) != sorted(ENTRY_KEYS):
        raise CanonicalError("the entry does not have exactly the fields a logbook entry has")
    payload = e["payload"]
    if e["kind"] != KIND or not isinstance(payload, dict):
        problems.append("the entry is not a HOM3 Studio release (kind %r)" % e["kind"])
        return problems, notes, facts
    facts.update(title=payload.get("title", ""), artist=payload.get("artist", ""),
                 signed=e["timestamp_unix_seconds"], key=e["signer_pubkey"], number=doc.get("entry_number"))

    # 1. the signature
    if not (_hex(e["signer_pubkey"], 64) and _hex(e["signature"], 128)):
        problems.append("the key or the signature is not the right length of hex")
    else:
        unsigned = dict(e, signature="")
        ok, how = verify(bytes.fromhex(e["signer_pubkey"]), canonical(unsigned),
                         bytes.fromhex(e["signature"]), force_pure)
        facts["how"] = how
        if ok:
            facts["signature"] = True
        else:
            problems.append("the signature does not match the entry: the entry was changed, or it was "
                            "not signed by this key")
    # 1b. the post-quantum signature, when the kit carries one
    if _hex(e["signer_pubkey"], 64) and _hex(e["signature"], 128):
        facts["pq"], pq_problems = check_pq(doc, e, force_pure)
        problems.extend(pq_problems)
        facts["pq_given"] = doc.get("post_quantum") is not None
        # 1c. the root's certificate for this key, when its key entry names a root
        if facts["pq"]:
            facts["root"], root_problems = check_root(doc, e, facts["pq"], force_pure)
            problems.extend(root_problems)
            facts["root_named"] = bool(root_problems) or facts["root"] is not None
    full = hashlib.sha256(canonical(e)).hexdigest()
    facts["entry_sha256"] = full
    if doc.get("entry_sha256") not in (None, full):
        notes.append("release.json gives entry_sha256 %s; the entry's is %s" % (doc.get("entry_sha256"), full))

    # 2. the files
    listed = payload.get("files")
    if not isinstance(listed, list) or not listed:
        problems.append("the entry lists no files")
        listed = []
    fdir = os.path.join(folder, "files")
    names = set()
    for item in listed:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name or os.path.basename(name) != name or name in (".", "..") \
                or "/" in name or "\\" in name:
            problems.append("the entry lists a file with an unusable name: %r" % (name,))
            continue
        names.add(name)
        p = os.path.join(fdir, name)
        if not os.path.isfile(p):
            problems.append("missing: files/%s" % name)
            continue
        sha, size = (sha256_of or _sha256_of)(p)
        if sha != item.get("sha256") or size != item.get("bytes"):
            problems.append("does not match the stamp: files/%s (SHA-256 %s, %d bytes; the entry says %s, %s bytes)"
                            % (name, sha, size, item.get("sha256"), item.get("bytes")))
        else:
            facts.setdefault("files_ok", []).append((name, sha))
    if os.path.isdir(fdir):
        extra = sorted(set(os.listdir(fdir)) - names)
        if extra:
            notes.append("in files/ but not in the stamp (not checked): " + ", ".join(extra))

    # 3. the anchor path
    a = doc.get("anchor")
    if isinstance(a, dict) and isinstance(a.get("proof"), list) and _hex(e["signature"], 128):
        leaf = hashlib.sha256(bytes.fromhex(e["signature"])).hexdigest()
        try:
            h = anchor_path_end(leaf, a["proof"], a.get("merkle_tree", 1), a.get("leaf_index"), a.get("tree_size"))
            good = leaf == a.get("leaf") and h.hex() == a.get("merkle_root")
        except (KeyError, TypeError, ValueError):
            good = False
        if good:
            facts["anchor"] = (a.get("batch"), a.get("merkle_root"))
            _bitcoin(a, problems, facts, floor)
        else:
            problems.append("the anchor path does not lead from this entry to the batch's root")
    return problems, notes, facts


def rfc6962_sides(index, size):
    """The sides an RFC 6962 path for leaf `index` of `size` leaves takes,
    from the leaf up: the tree splits at the largest power of two below
    its size."""
    if not 0 <= index < size:
        raise ValueError("the leaf's place is outside the tree")
    if size == 1:
        return []
    k = 1
    while k * 2 < size:
        k *= 2
    if index < k:
        return rfc6962_sides(index, k) + ["right"]
    return rfc6962_sides(index - k, size - k) + ["left"]


def anchor_path_end(leaf_hex, steps, tree=1, index=None, size=None):
    """Where an entry's path ends: the batch's Merkle root when all is well.
    tree 2 is RFC 6962: leaf = SHA-256(0x00 || leaf),
    node = SHA-256(0x01 || left || right), and the sides must fit the
    leaf's place. tree 1: node = SHA-256(left || right)."""
    if tree == 2:
        if [s["side"] for s in steps] != rfc6962_sides(int(index), int(size)):
            raise ValueError("the path's sides do not fit the leaf's place")
        h = hashlib.sha256(b"\x00" + bytes.fromhex(leaf_hex)).digest()
        for s in steps:
            sib = bytes.fromhex(s["sibling"])
            h = hashlib.sha256(b"\x01" + (h + sib if s["side"] == "right" else sib + h)).digest()
        return h
    if tree != 1:
        raise ValueError("unknown tree %r" % (tree,))
    h = bytes.fromhex(leaf_hex)
    for s in steps:
        sib = bytes.fromhex(s["sibling"])
        h = hashlib.sha256(h + sib).digest() if s["side"] == "right" else hashlib.sha256(sib + h).digest()
    return h


def _bitcoin(a, problems, facts, floor):
    """The calendars' finished proofs in the kit: from the batch's root to a
    Bitcoin block's Merkle root, and the block's header when it is here."""
    btc = a.get("bitcoin") if isinstance(a.get("bitcoin"), dict) else {}
    blocks = btc.get("blocks") if isinstance(btc.get("blocks"), dict) else {}
    for p in btc.get("proofs") or []:
        try:
            end = run_steps(p["steps"], bytes.fromhex(a["merkle_root"]))
            if len(end) != 32 or end[::-1].hex() != p["block_merkle_root"]:
                raise ValueError("its steps do not end at the Merkle root it names")
            item = {"height": int(p["block_height"]), "merkle_root": p["block_merkle_root"],
                    "sent_utc": str(p.get("sent_utc", "")), "sent_again": bool(p.get("sent_again"))}
            blk = blocks.get(str(item["height"]))
            if isinstance(blk, dict) and blk.get("header"):
                item["hash"], item["time"], item["difficulty"] = header_facts(
                    blk["header"], p["block_merkle_root"], floor)
            facts.setdefault("bitcoin", []).append(item)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            problems.append("the Bitcoin proof in the kit does not hold: %s" % exc)


def _utc(unix):
    import time as _t
    try:
        return _t.strftime("%Y-%m-%d %H:%M:%S UTC", _t.gmtime(int(unix)))
    except (TypeError, ValueError, OverflowError, OSError):
        return str(unix)


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    folder = args[0] if args else os.path.dirname(os.path.abspath(__file__))
    force_pure = "--pure" in argv          # check with the built-in Ed25519 even if cryptography is there
    try:
        problems, notes, facts = check(folder, force_pure)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _say("CANNOT CHECK: %s" % exc)
        return 2
    title = facts.get("title") or "(no title)"
    if facts.get("artist"):
        title += " by " + facts["artist"]
    _say("Release: " + title)
    if facts.get("signed") is not None:
        import time as _t
        try:
            when = _t.strftime("%Y-%m-%d %H:%M:%S UTC", _t.gmtime(int(facts["signed"])))
        except (TypeError, ValueError, OverflowError, OSError):
            when = str(facts["signed"])
        _say("Entry:   no. %s, signed %s (the signing device's clock)" % (facts.get("number"), when))
    if facts.get("key"):
        _say("Key:     " + facts["key"])
    _say("")
    if facts.get("signature"):
        _say("OK   signature (Ed25519, checked with %s)" % facts.get("how"))
    if facts.get("pq"):
        _say("OK   post-quantum signature (%s, checked with %s)" % (facts["pq"]["alg"], facts["pq"]["how"]))
        _say("     This key signs twice and both signatures check. Its identity, both keys'")
        _say("     fingerprint (match it against the one the maker published):")
        _say("       " + facts["pq"]["fingerprint"])
        if facts.get("root"):
            _say("OK   root certificate (%s; all three signatures check)" % facts["root"]["algs"])
            _say("     The maker's root, made from their 24 words, says this key is one of its")
            _say("     devices. One root stands for every device key made from those words. Its")
            _say("     identity (match it against the one the maker published):")
            _say("       " + facts["root"]["identity"])
        elif not facts.get("root_named"):
            _say("     (No root certificate: this key was made before root certificates.)")
    elif facts.get("signature") and not facts.get("pq_given"):
        _say("     (Ed25519 only: this kit carries no post-quantum signature.)")
    for name, sha in facts.get("files_ok", []):
        _say("OK   files/%s  %s" % (name, sha))
    if facts.get("anchor"):
        _say("OK   anchor path to batch %s's root %s" % facts["anchor"])
    seen = set()
    for b in sorted(facts.get("bitcoin", []), key=lambda x: x["height"]):
        if b["height"] in seen:
            continue
        seen.add(b["height"])
        _say("OK   the anchor's proof ends at Bitcoin block %d" % b["height"])
        if b.get("hash"):
            _say("OK   block %d's header: its proof-of-work holds at Bitcoin's difficulty" % b["height"])
            _say("       hash   " + b["hash"])
            _say("       mined  %s (the block's own time)" % _utc(b["time"]))
            _say("     The entry existed by then. To be certain this is the real block, compare")
            _say("     that hash at height %d in any block explorer or your own node." % b["height"])
        else:
            _say("     Look block %d up in any block explorer or your own node. Its Merkle root" % b["height"])
            _say("     must be " + b["merkle_root"])
            _say("     The entry existed by that block's time.")
        if b.get("sent_again"):
            _say("     (This batch was sent to the calendars again on %s; the Bitcoin date counts" % b["sent_utc"])
            _say("     from then, not from the entry's own date.)")
    for p in problems:
        _say("FAIL " + p)
    for n in notes:
        _say("note " + n)
    _say("")
    if problems:
        _say("NOT OK: %d problem%s above." % (len(problems), "" if len(problems) == 1 else "s"))
        return 1
    _say("ALL OK: these files are exactly the ones in the signed entry.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
