"""
JCS Compatible Subset canonicalizer for constellation wire format.

Per docs/CONSTELLATION.md v1 Section 4 (Canonical Serialization).
Reference: RFC 8785 (JSON Canonicalization Scheme); this is a Compatible
Subset that forbids floats (v0.1 has no float payloads).

Rules (extracted from spec + locked by canonical_bytes_corpus_v1.json):

1. UTF-8 encoding, no BOM, no trailing whitespace.
2. No whitespace between tokens. Compact form.
3. Object keys sorted lexicographically by Unicode code point (NOT UTF-16
   code unit). Sort applies recursively at every nesting level.
4. No duplicate keys.
5. Strings:
   - Open and close with U+0022 quotation mark.
   - Five short escapes for specific control characters:
     U+0008 -> \\b, U+0009 -> \\t, U+000A -> \\n, U+000C -> \\f, U+000D -> \\r
   - Quote and backslash: \\" and \\\\
   - Other C0 controls (U+0000-U+001F not in the above five): \\u00XX
     with LOWERCASE hex.
   - Forward solidus '/' is NOT escaped.
   - DEL (U+007F) appears as the literal byte 0x7F, NOT escaped.
   - BMP non-ASCII chars (above U+001F, not '"' or '\\\\'): UTF-8 literal.
   - Supplementary-plane chars (U+10000 and above): UTF-8 multi-byte
     literal, NOT as surrogate-pair JSON escape.
6. Numbers: integers only in v0.1. Decimal, no exponent, no leading
   zeros (except literal 0), no leading '+', no '-0'. Must support
   signed 64-bit range [-2^63, 2^63-1]. Out-of-range -> raise.
7. Booleans and null: lowercase (true, false, null).
8. Empty object: {}. Empty array: [].

The function `canonicalize(value)` accepts any Python object built from
dict, list, tuple, str, int, bool, None and returns UTF-8 bytes. Floats
raise CanonicalSerializationError. Out-of-range ints raise. Duplicate
keys cannot happen with Python dict input (dict semantics dedupe),
but if input comes from JSON parsing with strict mode, callers should
verify upstream.
"""
from __future__ import annotations

import io


class CanonicalSerializationError(ValueError):
    """Raised when input cannot be canonically serialized under v0.1 rules.

    Cases:
      - float values present (forbidden in v0.1)
      - int values outside signed 64-bit range
      - dict keys that are not strings
      - non-JSON types (e.g. bytes, set, custom objects without conversion)
    """


# Signed 64-bit boundaries per spec.
_INT64_MIN = -(2 ** 63)
_INT64_MAX = (2 ** 63) - 1


def canonicalize(value) -> bytes:
    """Serialize `value` to canonical bytes per v0.1 spec.

    Returns UTF-8 bytes. Raises CanonicalSerializationError on input
    that cannot be canonicalized (floats, out-of-range ints, etc.).
    """
    buf = io.BytesIO()
    _write_value(value, buf)
    return buf.getvalue()


def _write_value(v, buf: io.BytesIO) -> None:
    # Order of checks matters: bool is a subclass of int in Python.
    if v is None:
        buf.write(b"null")
    elif v is True:
        buf.write(b"true")
    elif v is False:
        buf.write(b"false")
    elif isinstance(v, bool):
        # Defensive — should be caught above.
        buf.write(b"true" if v else b"false")
    elif isinstance(v, int):
        _write_int(v, buf)
    elif isinstance(v, float):
        raise CanonicalSerializationError(
            "floats are forbidden in v0.1 canonical form; "
            "convert to integer (arcseconds, milliturns, etc.) at the boundary"
        )
    elif isinstance(v, str):
        _write_string(v, buf)
    elif isinstance(v, (list, tuple)):
        _write_array(v, buf)
    elif isinstance(v, dict):
        _write_object(v, buf)
    else:
        raise CanonicalSerializationError(
            f"unsupported type for canonical serialization: {type(v).__name__}"
        )


def _write_int(v: int, buf: io.BytesIO) -> None:
    if v < _INT64_MIN or v > _INT64_MAX:
        raise CanonicalSerializationError(
            f"integer {v} outside signed 64-bit range "
            f"[{_INT64_MIN}, {_INT64_MAX}]; v0.1 implementations "
            f"may reject out-of-range values"
        )
    # Python's str(int) gives the canonical decimal form: no leading
    # zeros except for 0 itself, '-' for negatives, no '+' for positives,
    # no -0 (Python int has no negative zero).
    buf.write(str(v).encode("ascii"))


# Lookup table for short escapes (RFC 8785).
_SHORT_ESCAPES = {
    0x08: b"\\b",
    0x09: b"\\t",
    0x0A: b"\\n",
    0x0C: b"\\f",
    0x0D: b"\\r",
    0x22: b"\\\"",
    0x5C: b"\\\\",
}


def _write_string(s: str, buf: io.BytesIO) -> None:
    buf.write(b"\"")
    for ch in s:
        cp = ord(ch)
        if cp in _SHORT_ESCAPES:
            buf.write(_SHORT_ESCAPES[cp])
        elif cp < 0x20:
            # Other C0 control: \u00XX with lowercase hex.
            buf.write(b"\\u00")
            buf.write(f"{cp:02x}".encode("ascii"))
        else:
            # Literal UTF-8 byte(s). Includes:
            #   - Forward solidus '/' (NOT escaped per JCS)
            #   - DEL (U+007F) — literal, not control for JCS purposes
            #   - BMP non-ASCII (UTF-8 2-3 bytes)
            #   - Supplementary plane (UTF-8 4 bytes, NOT surrogate pair)
            buf.write(ch.encode("utf-8"))
    buf.write(b"\"")


def _write_array(items, buf: io.BytesIO) -> None:
    buf.write(b"[")
    first = True
    for item in items:
        if not first:
            buf.write(b",")
        _write_value(item, buf)
        first = False
    buf.write(b"]")


def _write_object(d: dict, buf: io.BytesIO) -> None:
    # Validate all keys are strings; collect for sort.
    pairs = []
    for k, v in d.items():
        if not isinstance(k, str):
            raise CanonicalSerializationError(
                f"object keys must be strings; got {type(k).__name__}"
            )
        pairs.append((k, v))

    # Sort keys lexicographically by Unicode code point.
    # Python's default str sort IS code-point order — `sorted()` on
    # strings compares them by Unicode scalar value, NOT by UTF-16
    # code unit. This is exactly what the spec requires.
    # The adversarial test corpus (sort-004) discriminates against
    # implementations that fall back to UTF-16 code-unit order.
    pairs.sort(key=lambda kv: kv[0])

    buf.write(b"{")
    first = True
    for k, v in pairs:
        if not first:
            buf.write(b",")
        _write_string(k, buf)
        buf.write(b":")
        _write_value(v, buf)
        first = False
    buf.write(b"}")


def sha256_canonical(value) -> str:
    """Convenience: return lowercase hex SHA-256 of canonical bytes."""
    import hashlib
    return hashlib.sha256(canonicalize(value)).hexdigest()
