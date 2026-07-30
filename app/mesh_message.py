"""
Mesh message-carrying (mesh/v1) — home3b. Built against the MOCK transport,
GATED-OFF until a real transport carries it + Overwatch's final
message-carrying sign-off (the on-the-wire review).

Overwatch (2026-06-08): "Build the full pipeline now against the mock
transport, plug-in-ready for LoRa or WiFi. mesh/v1 stays gated-off until
(a) a real transport carries it and (b) a final message-carrying sign-off."

The pipeline:
  send:    plaintext -> ENCRYPT (home2v mesh_crypto, session key) ->
           FRAGMENT into transport-MTU chunks -> announce each chunk
  receive: collect chunks -> REASSEMBLE -> DECRYPT (+ AEAD auth) ->
           the recipient reads plaintext
Content is E2E-encrypted ABOVE the transport (home2v), so it's identical
over LoRa or WiFi -- the transport moves opaque ciphertext.

Honest residual (Overwatch's required disclosure): content-E2E does NOT
hide traffic analysis -- a passive observer sees sender/timing/size/the
fragment count. Metadata privacy over a broadcast medium is not provided.

GATE: send_message refuses unless message-carrying is explicitly enabled
(off by default) -- the final on-the-wire sign-off flips it. This keeps the
pipeline built + testable (mock) without it going live prematurely.
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field


# LoRa is the tightest MTU (~200B usable); fragment to fit the smallest
# transport so the same framing works on LoRa AND WiFi.
FRAGMENT_PAYLOAD_BYTES = 180

# Message-carrying gate: OFF by default. Flipped only after a real transport
# + Overwatch's final on-the-wire sign-off. (Not a sticky UI toggle — a
# deliberate enable, like the other gates.)
_message_carrying_enabled = {"on": False}


def enable_message_carrying(on: bool) -> None:
    """Flip the message-carrying gate. Stays OFF until a real transport
    carries it + the final sign-off. Tests enable it explicitly."""
    _message_carrying_enabled["on"] = bool(on)


def is_message_carrying_enabled() -> bool:
    return _message_carrying_enabled["on"]


# ---- fragmentation framing ----
# Each fragment: [4B msg_id][2B index][2B total][payload]. Tiny header so it
# fits the LoRa MTU; reassembly keys on msg_id + index/total.

_FRAG_HEADER = struct.Struct(">IHH")


def fragment(msg_id: int, blob: bytes) -> list[bytes]:
    """Split an (already-encrypted) blob into MTU-sized fragments."""
    chunks = [blob[i:i + FRAGMENT_PAYLOAD_BYTES]
              for i in range(0, len(blob), FRAGMENT_PAYLOAD_BYTES)] or [b""]
    total = len(chunks)
    return [_FRAG_HEADER.pack(msg_id & 0xFFFFFFFF, idx, total) + chunk
            for idx, chunk in enumerate(chunks)]


@dataclass
class Reassembler:
    """Collects fragments and reassembles a complete message. Bounded three
    ways, because this runs BEFORE any signature check -- anyone in radio
    range can feed it fragments:

      max_fragments  -- caps fragments within one message (anti-DoS)
      ttl_seconds    -- a partial whose remaining fragments never arrive is
                        evicted. On real LoRa, fragment loss is normal; without
                        this, every lost fragment leaked a dict entry forever
                        and a reused msg_id could merge with a stale partial
                        and silently corrupt a legitimate announcement.
      max_partials   -- caps how many incomplete messages are tracked at once,
                        so a hostile node cannot exhaust memory pre-auth by
                        spamming distinct msg_ids. Oldest is evicted first.
    """
    _partial: dict = field(default_factory=dict)
    _started: dict = field(default_factory=dict)
    max_fragments: int = 4096
    ttl_seconds: float = 120.0
    max_partials: int = 64

    def _evict(self, now: float) -> None:
        # time-based: drop partials that can no longer plausibly complete
        stale = [m for m, t0 in self._started.items()
                 if (now - t0) > self.ttl_seconds]
        for m in stale:
            self._partial.pop(m, None)
            self._started.pop(m, None)
        # count-based: keep the newest max_partials
        if len(self._partial) > self.max_partials:
            oldest = sorted(self._started.items(), key=lambda kv: kv[1])
            for m, _ in oldest[:len(self._partial) - self.max_partials]:
                self._partial.pop(m, None)
                self._started.pop(m, None)

    def add(self, frag: bytes) -> bytes | None:
        if len(frag) < _FRAG_HEADER.size:
            return None
        msg_id, idx, total = _FRAG_HEADER.unpack(frag[:_FRAG_HEADER.size])
        payload = frag[_FRAG_HEADER.size:]
        if total == 0 or total > self.max_fragments:
            return None
        now = time.time()
        self._evict(now)
        slot = self._partial.setdefault(msg_id, {})
        self._started.setdefault(msg_id, now)
        slot[idx] = payload
        if len(slot) == total:
            # complete -> reassemble in order
            blob = b"".join(slot[i] for i in range(total))
            del self._partial[msg_id]
            self._started.pop(msg_id, None)
            return blob
        self._evict(now)
        return None

    def pending_count(self) -> int:
        """Incomplete messages currently held (diagnostics / tests)."""
        return len(self._partial)


# ---- send / receive (encrypt + fragment / reassemble + decrypt) ----

def build_message_fragments(session_key: bytes, plaintext: bytes,
                            msg_id: int | None = None) -> list[bytes]:
    """ENCRYPT (home2v) then FRAGMENT. Returns the list of fragments to
    announce over the transport. Content is opaque ciphertext on the wire."""
    from app import mesh_crypto
    ct = mesh_crypto.encrypt_message(session_key, plaintext)
    mid = msg_id if msg_id is not None else (int(time.time() * 1000) & 0xFFFFFFFF)
    return fragment(mid, ct)


def receive_message(session_key: bytes, reassembler: Reassembler,
                    frag: bytes) -> bytes | None:
    """Feed a received fragment. When the message is complete, REASSEMBLE +
    DECRYPT (+ AEAD auth) and return the plaintext; else None. A tampered
    ciphertext fails AEAD auth -> raises (the recipient never sees forged
    content)."""
    blob = reassembler.add(frag)
    if blob is None:
        return None
    from app import mesh_crypto
    return mesh_crypto.decrypt_message(session_key, blob)


async def send_message(transport, session_key: bytes, plaintext: bytes) -> dict:
    """Full send: gate-check -> encrypt -> fragment -> announce each fragment
    over the transport. GATED: refuses unless message-carrying is enabled
    (off by default, awaiting the real-transport + final sign-off)."""
    if not is_message_carrying_enabled():
        return {"ok": False, "error": (
            "message-carrying is gated OFF -- awaiting a real transport + the "
            "final on-the-wire sign-off (Overwatch). The pipeline is built + "
            "mock-tested; it goes live when a transport carries it.")}
    frags = build_message_fragments(session_key, plaintext)
    sent = 0
    for f in frags:
        await transport.announce(f)
        sent += 1
    return {"ok": True, "fragments_sent": sent,
            "metadata_residual": ("a passive observer sees sender/timing/size/"
                                  "fragment-count -- content is encrypted, "
                                  "traffic analysis is not defended")}


def metadata_residual_disclosure() -> str:
    """Overwatch's required honest disclosure for the final sign-off."""
    return ("Content is end-to-end encrypted (home2v). The metadata residual "
            "is NOT defended: a passive observer of the medium sees the "
            "sender, timing, message size, and fragment count. Content-E2E "
            "does not hide traffic analysis. This is disclosed, not claimed "
            "away.")
