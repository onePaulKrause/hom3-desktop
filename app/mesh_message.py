"""
Pieces for the radio: a presence note is cut into pieces that fit one LoRa
frame, and pieces that arrive are put back together.

No messages go by LoRa: a sealed message is too long for the radio's
airtime (app/mesh_radio.py says how long). A listener on the air sees who
sends, when, and how much.
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field


# A LoRa frame has about 200 usable bytes.
FRAGMENT_PAYLOAD_BYTES = 180

# ---- fragmentation framing ----
# Each fragment: [4B msg_id][2B index][2B total][payload]. Tiny header so it
# fits the LoRa MTU; reassembly keys on msg_id + index/total.

_FRAG_HEADER = struct.Struct(">IHH")


def fragment(msg_id: int, blob: bytes) -> list[bytes]:
    """Split a blob into MTU-sized fragments."""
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
                        this, every lost fragment would keep a dict entry
                        forever and a reused msg_id could merge with a stale
                        partial.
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
