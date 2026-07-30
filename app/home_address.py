"""
home:// address grammar + canonicalizer (R1).

Overwatch's CONTRACT (§1): the address grammar, canonical form, and the
fail-closed validation order are fixed. One address <-> exactly one
canonical string, so it's deterministically signable + comparable (same
discipline as the canonical-bytes serializer).

    home://<authority>/<path>

authority is a CLOSED set (unknown -> reject):
  you   - the operator's own namespace (the sovereign root)
  local - disk transport
  web   - web transport
  peer/<id>, asset/<id> - RESERVED (grammar forward-compat, not implemented)

Validation order (fail closed on any miss):
  parse -> canonicalize -> known-authority check -> traversal/charset/length
"""
from __future__ import annotations

import re
from dataclasses import dataclass


SCHEME = "home://"

# Closed authority set. `peer`/`asset` are reserved (grammar-valid prefix,
# but not resolvable yet — registering them is rejected at the resolver).
KNOWN_AUTHORITIES = ("you", "local", "web")
RESERVED_AUTHORITY_PREFIXES = ("peer", "asset")

# Safe charset for path segments (ASCII for v1). Letters, digits, and a
# small punctuation set. No traversal, no whitespace, no control chars.
_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9._\-~]+$")
MAX_ADDRESS_LENGTH = 1024
MAX_SEGMENTS = 32


class AddressError(ValueError):
    """Address failed parse/canonicalize/validation. Fail closed."""


@dataclass(frozen=True)
class HomeAddress:
    authority: str            # "you" | "local" | "web" (lowercased)
    path: str                 # canonical, "/"-joined, no leading/trailing slash
    canonical: str            # the one canonical string for this address

    @property
    def segments(self) -> list[str]:
        return [s for s in self.path.split("/") if s]


def _percent_normalize(seg: str) -> str:
    """Normalize percent-encoding to a canonical form: decode unreserved
    chars, uppercase the hex of any remaining percent-escapes. For v1 we
    reject any literal '%' that isn't a valid %XX, and decode %XX of
    unreserved chars so two encodings of the same segment canonicalize
    identically."""
    out = []
    i = 0
    while i < len(seg):
        c = seg[i]
        if c == "%":
            if i + 2 >= len(seg):
                raise AddressError("truncated percent-encoding")
            hexpair = seg[i+1:i+3]
            if not re.match(r"^[0-9a-fA-F]{2}$", hexpair):
                raise AddressError("invalid percent-encoding")
            val = int(hexpair, 16)
            ch = chr(val)
            # decode unreserved; keep others as uppercase %XX
            if re.match(r"[a-zA-Z0-9._\-~]", ch):
                out.append(ch)
            else:
                out.append("%" + hexpair.upper())
            i += 3
        else:
            out.append(c)
            i += 1
    return "".join(out)


def parse(addr: str) -> HomeAddress:
    """Parse + canonicalize + validate a home:// address. Raises
    AddressError on any failure (fail closed). Returns a HomeAddress whose
    .canonical is the one canonical string."""
    if not isinstance(addr, str):
        raise AddressError("address must be a string")
    if len(addr) > MAX_ADDRESS_LENGTH:
        raise AddressError("address too long")
    raw = addr.strip()
    # scheme (case-insensitive) -> lowercased
    if not raw.lower().startswith(SCHEME):
        raise AddressError("missing home:// scheme")
    rest = raw[len(SCHEME):]
    if not rest:
        raise AddressError("empty authority")

    # split authority / path
    if "/" in rest:
        authority_part, path_part = rest.split("/", 1)
    else:
        authority_part, path_part = rest, ""
    authority = authority_part.lower()

    # known-authority check (closed set). reserved prefixes parse but are
    # flagged so the resolver can reject registration explicitly.
    if authority not in KNOWN_AUTHORITIES:
        if authority in RESERVED_AUTHORITY_PREFIXES:
            raise AddressError(f"authority '{authority}' is reserved, not yet resolvable")
        raise AddressError(f"unknown authority '{authority}'")

    # path: split, normalize, validate each segment
    raw_segments = [s for s in path_part.split("/")]
    # reject empty segments (e.g. "you//x" or trailing slash producing "")
    segments = []
    for s in raw_segments:
        if s == "":
            continue  # collapse empty (no empty segments, no trailing slash)
        if s in ("..", "."):
            raise AddressError("path traversal rejected")
        s_norm = _percent_normalize(s)
        if not _SEGMENT_RE.match(s_norm):
            raise AddressError(f"illegal characters in path segment {s!r}")
        segments.append(s_norm)

    if len(segments) > MAX_SEGMENTS:
        raise AddressError("too many path segments")

    path = "/".join(segments)
    canonical = SCHEME + authority + (("/" + path) if path else "")
    return HomeAddress(authority=authority, path=path, canonical=canonical)


def is_valid(addr: str) -> bool:
    try:
        parse(addr)
        return True
    except AddressError:
        return False


def canonicalize(addr: str) -> str:
    """Return the one canonical string for an address (raises on invalid)."""
    return parse(addr).canonical
