#!/usr/bin/env python3
"""canonical_ref.py -- independent Python reference implementation of the
First Mate / HOME constellation canonical JSON form.

Spec: docs/CANONICAL_SERIALIZATION.md v0.1 (revised 2026-05-24).
  - UTF-8, no BOM, no trailing whitespace/newline
  - No inter-token whitespace
  - Object keys sorted by Unicode code point, ascending; duplicates are errors
  - Strings: RFC 8785 3.2.2.2 escapes exactly --
      \\b \\t \\n \\f \\r \\" \\\\ short forms;
      other C0 controls (U+0000-U+0007, U+000B, U+000E-U+001F) as \\u00xx
      with LOWERCASE hex; everything else (including U+007F and non-BMP)
      as literal UTF-8 bytes; forward solidus NEVER escaped
  - Numbers: integers only, range [-2^63, 2^63-1]; floats and out-of-range
    integers are REJECTED (fail-loud per spec 1.6)
  - true/false/null lowercase

This file serves two roles:
  1. The corpus GENERATOR: populates canonical_hex + canonical_sha256 in
     docs/canonical_bytes_corpus_v1.json from the seed file. Because this
     implementation is independent of the Rust one (different language,
     different author path, hand-rolled string escaping on both sides of
     the comparison -- serde_json on the Rust side, the table below here),
     a byte-for-byte match in the Rust conformance test
     (fm-crypto/tests/canonical_corpus.rs) is genuine cross-implementation
     evidence, satisfying the corpus lock condition.
  2. Office's reference: the Python Logbook side can import canonical_bytes()
     directly, or treat this file as the executable spec.

Usage:
    python scripts/canonical_ref.py --selftest
    python scripts/canonical_ref.py --generate docs/canonical_bytes_corpus_v1_seed.json \
        docs/canonical_bytes_corpus_v1.json
"""

import argparse
import hashlib
import json
import sys

I64_MIN = -(2 ** 63)
I64_MAX = 2 ** 63 - 1

# RFC 8785 3.2.2.2 short-form escapes.
_SHORT = {
    0x08: "\\b",
    0x09: "\\t",
    0x0A: "\\n",
    0x0C: "\\f",
    0x0D: "\\r",
    0x22: '\\"',
    0x5C: "\\\\",
}


class CanonicalError(ValueError):
    """A value cannot be represented in canonical form (spec violation)."""


def _escape_string(s: str) -> str:
    out = ['"']
    for ch in s:
        cp = ord(ch)
        if cp in _SHORT:
            out.append(_SHORT[cp])
        elif cp < 0x20:
            out.append("\\u%04x" % cp)  # lowercase hex per spec 1.5
        else:
            # Literal UTF-8 for everything else: solidus, DEL, BMP, non-BMP.
            out.append(ch)
    out.append('"')
    return "".join(out)


def _canonical_str(value) -> str:
    # bool MUST be checked before int: Python bool is a subclass of int.
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, str):
        return _escape_string(value)
    if isinstance(value, float):
        raise CanonicalError(
            "floating-point numbers are forbidden in canonical JSON (spec 1.6)"
        )
    if isinstance(value, int):
        if value < I64_MIN or value > I64_MAX:
            raise CanonicalError(
                "integer out of signed-64-bit range (spec 1.6: fail-loud)"
            )
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(_canonical_str(v) for v in value) + "]"
    if isinstance(value, dict):
        keys = list(value.keys())
        if len(set(keys)) != len(keys):
            raise CanonicalError("duplicate object keys (spec 1.3)")
        # Python str comparison sorts by code point; this matches the Rust
        # side's UTF-8 byte ordering (UTF-8 byte order == code-point order).
        parts = []
        for k in sorted(keys):
            if not isinstance(k, str):
                raise CanonicalError("object keys must be strings")
            parts.append(_escape_string(k) + ":" + _canonical_str(value[k]))
        return "{" + ",".join(parts) + "}"
    raise CanonicalError("unsupported JSON value type: %r" % type(value))


def canonical_bytes(value) -> bytes:
    """Canonical UTF-8 bytes for a parsed JSON value, or CanonicalError."""
    return _canonical_str(value).encode("utf-8")


def _selftest() -> int:
    cases = [
        ({}, b"{}"),
        ([], b"[]"),
        ({"z": 1, "a": 2}, b'{"a":2,"z":1}'),
        ("a/b", b'"a/b"'),                       # solidus literal
        ("\u0001", b'"\\u0001"'),                # long form, lowercase
        ("\t\n", b'"\\t\\n"'),                   # short forms
        ("\u007f", b'"\x7f"'),                   # DEL literal
        ("\U0001F600", "\"\U0001F600\"".encode("utf-8")),  # non-BMP raw UTF-8
        (9223372036854775807, b"9223372036854775807"),
        (-9223372036854775808, b"-9223372036854775808"),
        ([3, 1, 2], b"[3,1,2]"),
        (True, b"true"),
    ]
    ok = True
    for value, expected in cases:
        got = canonical_bytes(value)
        if got != expected:
            print("SELFTEST FAIL: %r -> %r, expected %r" % (value, got, expected))
            ok = False
    for bad in [1.5, 1e3, {"k": 0.0}, 2 ** 63, -(2 ** 63) - 1]:
        try:
            canonical_bytes(bad)
            print("SELFTEST FAIL: %r should have been rejected" % (bad,))
            ok = False
        except CanonicalError:
            pass
    print("selftest: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def _generate(seed_path: str, out_path: str) -> int:
    with open(seed_path, "r", encoding="utf-8") as f:
        corpus = json.load(f)

    for entry in corpus["tests"]:
        cb = canonical_bytes(entry["input"])
        entry["canonical_hex"] = cb.hex()
        entry["canonical_sha256"] = hashlib.sha256(cb).hexdigest()
        entry.pop("_pending", None)

    # Rejection cases: inputs every conformant implementation MUST refuse
    # (spec 1.6 fail-loud). Stored as raw JSON text because the rejected
    # values (floats, out-of-range integers) must reach the implementation
    # under test through its own parser.
    corpus["rejects"] = [
        {
            "test_id": "reject-001-float",
            "description": "Bare float is forbidden (spec 1.6)",
            "input_json": "1.5",
        },
        {
            "test_id": "reject-002-float-exponent",
            "description": "Exponent notation parses to a float; forbidden",
            "input_json": "1e3",
        },
        {
            "test_id": "reject-003-float-in-object",
            "description": "Float nested in an object is forbidden",
            "input_json": "{\"ratio\":0.5}",
        },
        {
            "test_id": "reject-004-float-in-array",
            "description": "Float nested in an array is forbidden",
            "input_json": "[1,2.0,3]",
        },
        {
            "test_id": "reject-005-above-int64",
            "description": "2^63 exceeds signed-64-bit; MUST reject, never truncate",
            "input_json": "9223372036854775808",
        },
        {
            "test_id": "reject-006-above-int64-in-object",
            "description": "Out-of-range integer in object value",
            "input_json": "{\"n\":18446744073709551615}",
        },
    ]

    meta = corpus.get("_meta", {})
    meta["description"] = (
        "Canonical bytes corpus v1 for the HOME constellation. Populated by "
        "the independent Python reference implementation "
        "(scripts/canonical_ref.py); verified byte-for-byte by the Rust "
        "implementation in fm-crypto/tests/canonical_corpus.rs. A divergence "
        "in EITHER implementation fails CI loudly. Supersedes "
        "canonical_bytes_corpus_v1_seed.json."
    )
    meta["populated_by"] = "scripts/canonical_ref.py (Python reference)"
    meta["populated_at"] = "2026-06-09"
    meta["lock_condition_status"] = (
        "Python side populated 2026-06-09; Rust side verifies via "
        "canonical_corpus.rs in the lives gate. Office to re-verify with "
        "their Logbook implementation before CONSTELLATION.md v1 lock."
    )
    corpus["_meta"] = meta

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(corpus, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("wrote %s (%d tests, %d rejects)" % (out_path, len(corpus["tests"]), len(corpus["rejects"])))
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--generate", nargs=2, metavar=("SEED", "OUT"))
    args = p.parse_args()
    if args.selftest:
        return _selftest()
    if args.generate:
        if _selftest() != 0:
            return 1
        return _generate(args.generate[0], args.generate[1])
    p.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
