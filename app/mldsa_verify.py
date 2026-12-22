"""ML-DSA-87 signature checking in plain Python.

ML-DSA is NIST's post-quantum signature standard, FIPS 204 (August 2024);
ML-DSA-87 is its largest parameter set (security category 5). HOM3 makes
these signatures with the `cryptography` package (OpenSSL's code). This
file only CHECKS one, with nothing but the standard library, so a
signature can be checked where that package is missing or too old to know
ML-DSA: in the proof package's verifier, the Helm bundle reader and a
Studio kit's checker (which carries its own copy of the block below).

Checking uses public values only (the public key, the message, the
signature): there is no secret here to leak through timing. It follows
FIPS 204 Algorithm 3 (ML-DSA.Verify) and Algorithm 8 (Verify_internal)
step by step. tests/test_mldsa_verify.py holds it against a signature
OpenSSL made (kept in the test, so it runs on any machine) and, where
the package knows ML-DSA, against OpenSSL's implementation: signatures
made there check here, and what one refuses the other refuses.

    verify(public_key, message, signature, context=b"") -> bool

public_key is the 2,592-byte encoding, signature the 4,627-byte one.
Standard library only. ASCII-only.
"""
from __future__ import annotations

import hashlib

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


ALG = "ML-DSA-87"
PUBLIC_KEY_BYTES = MLDSA87_PUBLIC_KEY_BYTES
SIGNATURE_BYTES = MLDSA87_SIGNATURE_BYTES


def verify(public_key, message, signature, context=b""):
    return mldsa87_verify(public_key, message, signature, context)
