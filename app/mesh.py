"""
Mesh presence-witness (mesh_witness/v1) — narrow presence-only scope.

Per the spec (SPEC-mesh-presence-witness.md) and Overwatch's review:
a peer's signed announcement that a subject was within LoRa radio range
at a time T is a witness. This module is PRESENCE ONLY -- it carries no
message payloads, no file transfer, no comms content. The schema is
closed (no field a message body could ride in) AND byte-capped on its
free-text fields (so an allowed field cannot be abused as a content
channel).

Overwatch rulings folded in:
  Q1: consent gate is mesh_gate/v1 (HIGH_STAKES), distinct from social.
  Q2: replay freshness window = 120s default (configurable).
  Q3: byte caps on free-text fields (location_ref, mesh_channel = 64B
      each) + total payload cap, as defense-in-depth beyond closed schema.
  Q4: self-attestation allowed ONLY with explicit self_attested=True;
      treated as a lower-grade claim than peer-witnessed presence.

Conditions folded in:
  C1: per-announcement nonce + seen-set (scoped to freshness window) ships
      NOW -- window+nonce together close the replay hole.
  C2: precise location requires per-session re-consent (not a sticky
      flag); each precise emission is itself a consented act.
  C3: gate-off fails CLOSED at the transport layer -- announce() raises
      if the gate is off, regardless of UI.

NOT in scope (Sprint 4 / comms-privacy layer): mesh/v1 + gateway/v1
message-carrying, payload encryption, peer discovery beyond presence,
satellite, real LoRa hardware (mock ships; serial transport is a stub).
"""
from __future__ import annotations
from app.net import guarded_async_client, guarded_client

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from app import db


# ---- Config (Overwatch rulings) --------------------------------------
FRESHNESS_WINDOW_SECONDS = 120          # Q2: replay window, configurable
LOCATION_REF_MAX_BYTES = 64             # Q3: free-text byte cap
MESH_CHANNEL_MAX_BYTES = 64             # Q3: free-text byte cap
PAYLOAD_TOTAL_MAX_BYTES = 512           # Q3: total payload cap
TRANSPORT_LORA = "lora"

_MESH_GATE_SETTING_KEY = "mesh_presence_broadcast_enabled"
# C2: precise-location consent is per-session, NOT a sticky setting.
# Held in process memory only; cleared on restart. Never persisted.
_PRECISE_LOCATION_SESSION_CONSENT = {"granted": False, "granted_at": 0.0}

# C1: replay nonce seen-set, scoped to the freshness window. Maps
# nonce -> first_seen_ts. Pruned on each check.
_SEEN_NONCES: dict[str, float] = {}


# ---- Schema validation (closed field set + byte caps) ----------------

# The CLOSED set of allowed payload fields. Anything else -> reject.
_ALLOWED_FIELDS = {
    "witness_pubkey",
    "subject_pubkey",
    "observed_at_unix_seconds",
    "transport",
    "rssi_dbm",
    "location_ref",
    "mesh_channel",
    "self_attested",     # Q4
    "nonce",             # C1
}
_REQUIRED_FIELDS = {
    "witness_pubkey", "subject_pubkey", "observed_at_unix_seconds",
    "transport", "nonce",
}


class MeshValidationError(Exception):
    pass


def validate_presence_payload(payload: dict[str, Any]) -> None:
    """Enforce the closed schema + byte caps. Raises MeshValidationError.

    This is the structural 'presence only' guarantee: no unknown field
    (closed set) AND no allowed free-text field large enough to smuggle
    message content (byte caps).
    """
    if not isinstance(payload, dict):
        raise MeshValidationError("payload must be an object")

    # Closed field set
    extra = set(payload.keys()) - _ALLOWED_FIELDS
    if extra:
        raise MeshValidationError(
            f"unknown field(s) {sorted(extra)} -- mesh_witness is presence-only, "
            f"closed schema"
        )
    missing = _REQUIRED_FIELDS - set(payload.keys())
    if missing:
        raise MeshValidationError(f"missing required field(s) {sorted(missing)}")

    # transport must be lora
    if payload["transport"] != TRANSPORT_LORA:
        raise MeshValidationError(
            f"transport must be {TRANSPORT_LORA!r}, got {payload['transport']!r}"
        )

    # Byte caps on free-text fields (Q3)
    loc = payload.get("location_ref")
    if loc is not None:
        if not isinstance(loc, str):
            raise MeshValidationError("location_ref must be a string or null")
        if len(loc.encode("utf-8")) > LOCATION_REF_MAX_BYTES:
            raise MeshValidationError(
                f"location_ref exceeds {LOCATION_REF_MAX_BYTES} bytes "
                f"(free-text fields are byte-capped to prevent content smuggling)"
            )
    ch = payload.get("mesh_channel")
    if ch is not None:
        if not isinstance(ch, str):
            raise MeshValidationError("mesh_channel must be a string or null")
        if len(ch.encode("utf-8")) > MESH_CHANNEL_MAX_BYTES:
            raise MeshValidationError(
                f"mesh_channel exceeds {MESH_CHANNEL_MAX_BYTES} bytes"
            )

    # Integer fields
    if not isinstance(payload["observed_at_unix_seconds"], int) or \
            isinstance(payload["observed_at_unix_seconds"], bool):
        raise MeshValidationError("observed_at_unix_seconds must be an integer")
    rssi = payload.get("rssi_dbm")
    if rssi is not None and (not isinstance(rssi, int) or isinstance(rssi, bool)):
        raise MeshValidationError("rssi_dbm must be an integer or null")

    # self_attested (Q4): if witness == subject, self_attested MUST be true
    witness = payload["witness_pubkey"]
    subject = payload["subject_pubkey"]
    self_attested = payload.get("self_attested", False)
    if not isinstance(self_attested, bool):
        raise MeshValidationError("self_attested must be a boolean")
    if witness == subject and not self_attested:
        raise MeshValidationError(
            "witness_pubkey == subject_pubkey requires self_attested=true "
            "(a self-claim is not an independent witness)"
        )
    if witness != subject and self_attested:
        raise MeshValidationError(
            "self_attested=true requires witness_pubkey == subject_pubkey"
        )

    # nonce (C1): non-empty string
    nonce = payload["nonce"]
    if not isinstance(nonce, str) or not nonce:
        raise MeshValidationError("nonce must be a non-empty string")

    # Total payload cap (Q3 defense-in-depth)
    import json as _json
    approx = len(_json.dumps(payload).encode("utf-8"))
    if approx > PAYLOAD_TOTAL_MAX_BYTES:
        raise MeshValidationError(
            f"payload {approx}B exceeds total cap {PAYLOAD_TOTAL_MAX_BYTES}B"
        )


# ---- Freshness + replay-nonce (C1, Q2) -------------------------------

def _prune_nonces(now: float) -> None:
    cutoff = now - FRESHNESS_WINDOW_SECONDS
    stale = [n for n, ts in _SEEN_NONCES.items() if ts < cutoff]
    for n in stale:
        del _SEEN_NONCES[n]


def check_freshness_and_replay(payload: dict[str, Any], now: float | None = None) -> None:
    """Reject stale announcements (outside window) and replays (nonce
    already seen within window). Window + nonce together (Overwatch C1).
    Raises MeshValidationError.
    """
    now = now if now is not None else time.time()
    _prune_nonces(now)

    observed = payload["observed_at_unix_seconds"]
    age = now - observed
    if age > FRESHNESS_WINDOW_SECONDS:
        raise MeshValidationError(
            f"announcement is stale ({int(age)}s old > {FRESHNESS_WINDOW_SECONDS}s "
            f"window); not chained as a presence witness"
        )
    if age < -FRESHNESS_WINDOW_SECONDS:
        raise MeshValidationError(
            "announcement observed_at is in the future beyond clock-skew tolerance"
        )

    nonce = payload["nonce"]
    if nonce in _SEEN_NONCES:
        raise MeshValidationError(
            "replay detected: nonce already seen within freshness window"
        )
    _SEEN_NONCES[nonce] = now


def make_nonce() -> str:
    return uuid.uuid4().hex


# ---- Consent gate (C3 fail-closed) -----------------------------------

def is_broadcast_enabled() -> bool:
    """Read the mesh presence-broadcast gate. Default False (fail closed)."""
    try:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT value FROM ops_settings WHERE key = ?",
                (_MESH_GATE_SETTING_KEY,),
            ).fetchone()
            if row is None:
                return False
            val = row[0] if not hasattr(row, "keys") else row["value"]
            return str(val).strip().lower() in ("1", "true", "yes", "on")
    except Exception:
        return False


def set_broadcast_gate(enabled: bool, operator_confirmed: bool = False) -> dict:
    """Flip the mesh broadcast gate. HIGH_STAKES; emits mesh_gate/v1.

    Enabling exposes location pattern-of-life over unencrypted RF, so it
    requires explicit operator confirmation and is recorded on-chain.
    """
    if not operator_confirmed:
        return {"ok": False, "error": "operator confirmation required for mesh gate"}
    try:
        with db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ops_settings "
                "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO ops_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (_MESH_GATE_SETTING_KEY, "true" if enabled else "false"),
            )
            conn.commit()
    except Exception as e:
        return {"ok": False, "error": f"failed to set gate: {e}"}

    # If disabling broadcast, also drop precise-location session consent.
    if not enabled:
        revoke_precise_location_consent()

    try:
        from app import ops_chain
        ops_chain.emit("mesh_gate/v1", {
            "action": "broadcast_enabled" if enabled else "broadcast_disabled",
            "enabled": enabled,
            "changed_at_unix_seconds": int(time.time()),
            "note": "RF presence broadcast exposes location pattern-of-life in the clear",
        })
    except Exception:
        pass
    return {"ok": True, "broadcast_enabled": enabled}


# ---- Per-session precise-location consent (C2) -----------------------

def grant_precise_location_consent(operator_confirmed: bool = False) -> dict:
    """C2: precise location is a per-SESSION re-consent, not a sticky flag.
    Held in memory only, cleared on restart or gate-off. Each grant is
    recorded on-chain as a consented act."""
    if not operator_confirmed:
        return {"ok": False, "error": "operator confirmation required"}
    _PRECISE_LOCATION_SESSION_CONSENT["granted"] = True
    _PRECISE_LOCATION_SESSION_CONSENT["granted_at"] = time.time()
    try:
        from app import ops_chain
        ops_chain.emit("mesh_gate/v1", {
            "action": "precise_location_consent_granted",
            "enabled": True,
            "changed_at_unix_seconds": int(time.time()),
            "note": "per-session consent to include precise location in presence; "
                    "cleared on restart",
        })
    except Exception:
        pass
    return {"ok": True, "precise_location_consent": True}


def revoke_precise_location_consent() -> None:
    _PRECISE_LOCATION_SESSION_CONSENT["granted"] = False
    _PRECISE_LOCATION_SESSION_CONSENT["granted_at"] = 0.0


def has_precise_location_consent() -> bool:
    return bool(_PRECISE_LOCATION_SESSION_CONSENT["granted"])


# ---- Transport interface (mock ships; serial is a stub) --------------

@dataclass
class ReceivedAnnouncement:
    payload: dict[str, Any]
    signature_hex: str
    raw: bytes = b""


class MeshTransport(Protocol):
    async def announce(self, signed_announcement: bytes) -> None: ...
    async def poll(self) -> list[ReceivedAnnouncement]: ...
    def is_available(self) -> bool: ...


class MockMeshTransport:
    """In-memory deterministic transport for tests + demo. No hardware.

    C3: announce() fails CLOSED -- if the broadcast gate is off, it
    raises rather than broadcasting, regardless of any UI state.
    """
    def __init__(self):
        self._outbox: list[bytes] = []
        self._inbox: list[ReceivedAnnouncement] = []

    async def announce(self, signed_announcement: bytes) -> None:
        # C3: structural fail-closed. Gate off => nothing leaves the radio.
        if not is_broadcast_enabled():
            raise MeshValidationError(
                "mesh broadcast gate is OFF -- announce() refuses to broadcast "
                "(fail-closed at transport layer)"
            )
        self._outbox.append(signed_announcement)

    async def poll(self) -> list[ReceivedAnnouncement]:
        out, self._inbox = self._inbox, []
        return out

    def is_available(self) -> bool:
        return True

    # test/demo helper: inject an inbound announcement
    def _inject(self, ann: ReceivedAnnouncement) -> None:
        self._inbox.append(ann)


class _MeshtasticLink:
    """QUARANTINED radio adapter -- the ONLY code that touches the radio
    dependency. Per Overwatch's LEAN dependency ruling (mesh/LoRa handoff):
    pyserial + the official Meshtastic protobufs ONLY. NOT the full
    'meshtastic' package; NO bleak, NO pypubsub, NO MQTT/cloud uplink path --
    none of it is installed, so none of it can be left on, carry a bug, or
    surprise us (sovereign-by-absence; simplicity-as-hardening).

    Serial-only, by ruling. BLE is never inherited here transitively -- if
    BLE becomes a mobile-HOM3 feature it is its own designed-and-gated
    capability (mobile core brief), with its own audit + kill-switch.

    Imported LAZILY; the pinned lean stack (pyserial + protobuf) is NOT in
    requirements.txt and the vendored protobufs live under app/mesh_vendor/.
    Absent any of them, open() returns False and the transport is inert, so
    the tree imports and runs with no radio. This keeps the sovereignty-
    critical control logic in MeshtasticSerialTransport dependency-free and
    fake-link-testable.

    Wire: Meshtastic stream framing [0x94 0xC3][len BE16][ToRadio/FromRadio
    protobuf]. Opaque app bytes ride the PRIVATE_APP port so presence/mesh
    traffic never collides with the device's text channel. No content is
    parsed/trusted here; received PRIVATE_APP payloads are only buffered for
    poll(), which hands them UP to ingest for verification.

    MERGE GATE: the protobuf/serial surface (ToRadio/FromRadio fields,
    PRIVATE_APP portnum, framing, config handshake) is firmware/version
    dependent and is confirmed by the operator on real hardware before merge.
    Fake-link tests prove the control logic; the radio proves the wire.
    """
    _MAGIC = b"\x94\xc3"
    _BROADCAST = 0xFFFFFFFF
    _MAX_FRAME = 512                     # protobuf frame ceiling on the stream

    def __init__(self, device: str | None = None):
        self._device = device
        self._ser = None
        self._mesh_pb2 = None
        self._pn = None
        self._thread = None
        self._running = False
        self._lock = None
        self._buf: list[bytes] = []
        self._failed = False
        # S3 handshake capture: filled by the reader loop from the FromRadio
        # config dump. Read via info() once config_complete arrives.
        self._info = {"node_id": None, "firmware": None, "region": None,
                      "mqtt": None, "wifi": None, "channel": None,
                      "config_complete": False}
        self._last_rssi = None
        self._last_snr = None
        self._busy = False        # port existed but was already owned

    # S3: known Meshtastic USB serial VID/PID pairs, richer than "any vid".
    _KNOWN_VIDPID = (
        (0x10C4, 0xEA60),   # CP210x (Heltec V3 bench reference)
        (0x1A86, 0x55D4),   # CH9102
        (0x1A86, 0x7523),   # CH340 (older boards)
        (0x239A, None),     # Adafruit (RAK etc.)
    )

    def list_ports_detailed(self):
        """Full serial port list with an auto-detect suggestion flag, for the
        Connect UI. No side effects; safe when pyserial is absent."""
        out = []
        try:
            from serial.tools import list_ports
        except Exception:
            return out
        for p in list_ports.comports():
            vid = getattr(p, "vid", None)
            pid = getattr(p, "pid", None)
            suggested = any(
                v == vid and (pp is None or pp == pid)
                for (v, pp) in self._KNOWN_VIDPID
                for pp in [pid]) if vid else False
            out.append({"device": p.device,
                        "description": getattr(p, "description", "") or "",
                        "vid": vid, "pid": pid, "suggested": bool(suggested)})
        return out

    def _autodetect(self, serial_mod):
        if self._device:
            return self._device
        # Prefer a known Meshtastic VID/PID; fall back to first USB serial.
        try:
            from serial.tools import list_ports
            ports = list(list_ports.comports())
            for p in ports:
                vid = getattr(p, "vid", None)
                pid = getattr(p, "pid", None)
                if vid and any(v == vid and (pp is None or pp == pid)
                               for (v, pp) in self._KNOWN_VIDPID):
                    return p.device
            for p in ports:
                if getattr(p, "vid", None):
                    return p.device
        except Exception:
            pass
        return None

    def info(self) -> dict:
        """S3: handshake-captured device facts (node id, firmware, region,
        MQTT flag, channel) plus last RX signal. Copy, never the live dict."""
        d = dict(self._info)
        d["last_rssi"] = self._last_rssi
        d["last_snr"] = self._last_snr
        d["busy"] = self._busy
        return d

    def open(self) -> bool:
        if self._ser is not None:
            return True
        if self._failed:
            return False
        try:
            import threading
            import struct  # noqa: F401  (used by reader/sender)
            import serial
            from app.mesh_vendor.meshtastic import mesh_pb2, portnums_pb2
        except Exception:
            # lean stack not installed/vendored -> inert (sovereign-by-absence)
            self._failed = True
            return False
        port = self._autodetect(serial)
        if not port:
            self._failed = True
            return False
        try:
            self._ser = serial.Serial(port, baudrate=115200, timeout=0.2)
        except Exception as e:
            # A port that exists but is owned by another process reports a
            # distinct error family; surface it so the UI says "busy", not
            # "no device". (S3 single-owner rule.)
            msg = str(e).lower()
            if "access" in msg or "busy" in msg or "denied" in msg or \
                    "resource" in msg or "in use" in msg:
                self._busy = True
            self._ser = None
            self._failed = True
            return False
        try:
            self._mesh_pb2 = mesh_pb2
            self._pn = portnums_pb2
            self._lock = threading.Lock()
            self._running = True
            self._thread = threading.Thread(target=self._reader_loop, daemon=True)
            self._thread.start()
            self._kick_stream()              # ask the device to start streaming
        except Exception:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
            self._failed = True
            return False
        return True

    def is_open(self) -> bool:
        return self._ser is not None

    def _frame(self, raw: bytes) -> bytes:
        import struct
        return self._MAGIC + struct.pack(">H", len(raw)) + raw

    def _kick_stream(self) -> None:
        # A want_config_id ToRadio tells the device to begin streaming
        # FromRadio packets. Best-effort; harmless if firmware differs.
        import os
        try:
            tr = self._mesh_pb2.ToRadio()
            tr.want_config_id = int.from_bytes(os.urandom(4), "big")
            self._ser.write(self._frame(tr.SerializeToString()))
            self._ser.flush()
        except Exception:
            pass

    def _reader_loop(self) -> None:
        mesh_pb2, pn = self._mesh_pb2, self._pn
        buf = bytearray()
        while self._running:
            try:
                chunk = self._ser.read(256)
            except Exception:
                break
            if not chunk:
                continue
            buf.extend(chunk)
            while True:
                i = buf.find(self._MAGIC)
                if i < 0:
                    if len(buf) > 1:             # keep a trailing 0x94 maybe
                        del buf[:-1]
                    break
                if i > 0:
                    del buf[:i]                  # discard pre-magic debug text
                if len(buf) < 4:
                    break
                ln = (buf[2] << 8) | buf[3]
                if ln > self._MAX_FRAME:
                    del buf[:2]                  # bad length -> resync past magic
                    continue
                if len(buf) < 4 + ln:
                    break                        # wait for the full frame
                frame = bytes(buf[4:4 + ln])
                del buf[:4 + ln]
                try:
                    fr = mesh_pb2.FromRadio()
                    fr.ParseFromString(frame)
                    # S3: harvest handshake facts from the config dump. Each
                    # is best-effort and firmware-shape tolerant -- absent
                    # fields simply stay None (HIL confirms the real shape).
                    self._capture_config(fr)
                    if fr.HasField("packet"):
                        pkt = fr.packet
                        # capture signal quality when present (status card)
                        try:
                            if pkt.rx_rssi:
                                self._last_rssi = int(pkt.rx_rssi)
                            if pkt.rx_snr:
                                self._last_snr = float(pkt.rx_snr)
                        except Exception:
                            pass
                        if pkt.HasField("decoded") and \
                                pkt.decoded.portnum == pn.PRIVATE_APP:
                            data = bytes(pkt.decoded.payload)
                            with self._lock:
                                if len(self._buf) < 8192:   # bounded (anti-DoS)
                                    self._buf.append(data)
                except Exception:
                    continue

    def _capture_config(self, fr) -> None:
        """S3: pull node id / firmware / region / MQTT / channel out of the
        FromRadio config dump. Tolerant of firmware field-shape differences;
        anything not present stays None. Sets config_complete on the
        config_complete_id marker so the caller knows the dump finished."""
        try:
            if fr.HasField("my_info"):
                mi = fr.my_info
                nid = getattr(mi, "my_node_num", None)
                if nid:
                    self._info["node_id"] = int(nid)
                # Legacy path: firmware_version rode my_info on early 2.x and
                # is empty on current firmware. Kept as a fallback only.
                fw = getattr(mi, "firmware_version", "")
                if fw:
                    self._info["firmware"] = str(fw)
        except Exception:
            pass
        try:
            # Current path (>=2.2-ish, verified on 2.7.26): firmware version
            # arrives in DeviceMetadata, not my_info.
            if fr.HasField("metadata"):
                md = fr.metadata
                fw = getattr(md, "firmware_version", "")
                if fw:
                    self._info["firmware"] = str(fw)
        except Exception:
            pass
        try:
            if fr.HasField("node_info"):
                ni = fr.node_info
                # firmware sometimes rides node_info.user; leave node_id as
                # my_info's authoritative value.
                _ = ni
        except Exception:
            pass
        try:
            if fr.HasField("config"):
                cfg = fr.config
                if cfg.HasField("lora"):
                    reg = getattr(cfg.lora, "region", None)
                    if reg is not None:
                        # region is an enum int; 0 == UNSET on Meshtastic.
                        self._info["region"] = int(reg)
                if cfg.HasField("network"):
                    wifi = getattr(cfg.network, "wifi_enabled", None)
                    if wifi is not None:
                        self._info["wifi"] = bool(wifi)
        except Exception:
            pass
        try:
            if fr.HasField("moduleConfig"):
                mc = fr.moduleConfig
                if mc.HasField("mqtt"):
                    en = getattr(mc.mqtt, "enabled", None)
                    if en is not None:
                        self._info["mqtt"] = bool(en)
        except Exception:
            pass
        try:
            if fr.HasField("config_complete_id"):
                self._info["config_complete"] = True
        except Exception:
            pass

    def send(self, data: bytes) -> None:
        import os
        tr = self._mesh_pb2.ToRadio()
        pkt = tr.packet
        pkt.to = self._BROADCAST
        pkt.want_ack = False
        pkt.id = int.from_bytes(os.urandom(4), "big")
        pkt.decoded.portnum = self._pn.PRIVATE_APP
        pkt.decoded.payload = bytes(data)
        self._ser.write(self._frame(tr.SerializeToString()))
        self._ser.flush()

    def drain(self) -> list[bytes]:
        if self._lock is None:
            return []
        with self._lock:
            out, self._buf = self._buf, []
            return out

    def close(self) -> None:
        self._running = False
        try:
            if self._thread is not None:
                self._thread.join(timeout=1.0)
        except Exception:
            pass
        try:
            if self._ser is not None:
                self._ser.close()
        except Exception:
            pass
        self._ser = None


class MeshtasticSerialTransport:
    """Real LoRa transport over a Meshtastic device on a serial port.

    Implements the MeshTransport Protocol (announce/poll/is_available) and
    NOTHING else. It moves opaque, already-signed presence bytes and hands
    received bytes UP to ingest_presence_announcement for verification. It
    does NOT verify, trust, chain, decrypt, or trigger anything itself.

    Invariants enforced here (Overwatch mesh/LoRa handoff):
      I2 fail-closed: announce() checks is_broadcast_enabled() FIRST -- gate
         off => not one byte reaches the radio.
      I3 transmit surface under the airgap: is_available() reflects REAL
         device state. If the airgap layer powered the radio down (or no
         device/lib is present) is_available() is False and announce()
         refuses. This code never forces the radio on and never fights the
         power-cut gate.
      I4 verification is not ours: poll() returns ReceivedAnnouncement and
         hands UP. Unsigned/unverifiable RF is data, never a witness.
      I1 presence-only: carries opaque presence envelopes (and, only when the
         SEPARATE mesh/v1 gate is later flipped, opaque ciphertext fragments).
         It adds no fields, relaxes no caps, opens no content path; this
         landing does NOT flip is_message_carrying_enabled().
      I5 no custody/authority/trigger: nothing inbound from the radio can
         cause a privileged action; no fund-controlling key is wired here.
      I6 carrier-free: serial to a local radio. No network, no cloud relay,
         no net.py client.

    DEPENDENCY (Overwatch LEAN ruling): pyserial + the official Meshtastic
    protobufs ONLY (vendored under app/mesh_vendor/), quarantined in
    _MeshtasticLink, imported lazily, pinned for bench install, NOT in
    requirements.txt -- the tree never depends on it. No full meshtastic lib,
    no bleak, no pypubsub, no MQTT path. The radio backend is injectable
    (link=) so this control logic is testable without the dependency.
    """

    # A presence envelope above this cannot be valid (payload cap 512B + a
    # 128-hex-char signature + small JSON framing). Bounds the parser.
    _MAX_ENVELOPE_BYTES = PAYLOAD_TOTAL_MAX_BYTES + 256
    # One LoRa frame ceiling. The caller fragments to FRAGMENT_PAYLOAD_BYTES
    # (mesh_message) BEFORE announce(); we transmit one frame, never
    # re-fragment, and refuse anything that would not fit.
    _MAX_FRAME_BYTES = 240

    def __init__(self, device: str | None = None, link=None, *,
                 max_fragments: int = 256):
        # device: serial path (e.g. "/dev/ttyUSB0"); None lets meshtastic
        # autodetect. link: injectable backend for tests/hardware. The port
        # is NOT opened here -- opening is lazy so the tree runs with no radio.
        self._link = link if link is not None else _MeshtasticLink(device)
        self._reassembler = None
        self._max_fragments = max_fragments

    def _ensure(self) -> bool:
        ok = self._link.open()
        if ok and self._reassembler is None:
            from app import mesh_message
            self._reassembler = mesh_message.Reassembler(
                max_fragments=self._max_fragments)
        return ok

    def is_available(self) -> bool:
        # I3: real device/power state. False => announce() refuses.
        try:
            return bool(self._ensure())
        except Exception:
            return False

    async def announce(self, signed_announcement: bytes) -> None:
        # I2: structural fail-closed, BEFORE any byte reaches the radio.
        if not is_broadcast_enabled():
            raise MeshValidationError(
                "mesh broadcast gate is OFF -- announce() refuses to broadcast "
                "(fail-closed at transport layer)")
        # I3: the radio must actually be present/powered.
        if not self._ensure():
            raise MeshValidationError(
                "LoRa radio is not available (no device, or powered down by "
                "the airgap gate) -- announce() refuses")
        # The caller sizes bytes to the MTU; we do not re-fragment.
        if len(signed_announcement) > self._MAX_FRAME_BYTES:
            raise MeshValidationError(
                "announcement exceeds one LoRa frame; caller must fragment to "
                "FRAGMENT_PAYLOAD_BYTES (mesh_message) before announce()")
        try:
            self._link.send(bytes(signed_announcement))
        except Exception as e:
            raise MeshValidationError(f"LoRa transmit failed: {e}")

    async def poll(self) -> list[ReceivedAnnouncement]:
        # Drain raw frames, reassemble multi-frame presence envelopes, parse
        # each COMPLETE blob into a ReceivedAnnouncement, hand UP. NO verify /
        # trust / chaining here -- that is ingest_presence_announcement's job.
        if not self._link.is_open():
            return []
        frames = self._link.drain()
        out: list[ReceivedAnnouncement] = []
        for frame in frames:
            try:
                blob = self._reassembler.add(frame)
            except Exception:
                blob = None
            if blob is None:
                continue
            ann = self._parse_presence_envelope(blob)
            if ann is not None:
                out.append(ann)
        return out

    def is_open(self) -> bool:
        return self._link.is_open()

    def close(self) -> None:
        self._link.close()

    @classmethod
    def _parse_presence_envelope(cls, blob: bytes):
        """Reassembled opaque blob -> ReceivedAnnouncement(payload, sig).
        Bounded + strict (listener-hardening analog): reject oversized /
        malformed BEFORE handing up. Does NOT verify the signature -- ingest
        does. Anything that is not a presence envelope (e.g. a gated mesh/v1
        ciphertext fragment, which this presence path does not route) is
        dropped, not mis-handled."""
        if not blob or len(blob) > cls._MAX_ENVELOPE_BYTES:
            return None
        try:
            import json
            obj = json.loads(blob.decode("utf-8"))
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        payload = obj.get("p")
        sig = obj.get("s")
        if not isinstance(payload, dict) or not isinstance(sig, str):
            return None
        return ReceivedAnnouncement(payload=payload, signature_hex=sig, raw=blob)

    @staticmethod
    def serialize_presence_envelope(payload: dict, signature_hex: str) -> bytes:
        """Presence-only envelope: canonical JSON {"p":payload,"s":sig}.
        Provided so the (separate, not-yet-built) presence-SEND path and
        poll() agree on ONE format. Adds NO fields and enforces the SAME
        total cap; it is not a content channel. NOTE for Overwatch: this is
        a new on-the-wire detail -- bless it (or point to the canonical
        envelope) when the presence-send path lands."""
        import json
        if not isinstance(payload, dict) or not isinstance(signature_hex, str):
            raise MeshValidationError("invalid presence envelope inputs")
        blob = json.dumps({"p": payload, "s": signature_hex},
                          separators=(",", ":"), sort_keys=True).encode("utf-8")
        if len(blob) > MeshtasticSerialTransport._MAX_ENVELOPE_BYTES:
            raise MeshValidationError("presence envelope exceeds total cap")
        return blob


# ---- WiFi/LAN mesh transport (home3b) -------------------------------------
#
# Overwatch-approved (2026-06-08) with conditions: explicit-peer ONLY (no
# mDNS in v1), LAN-only boundary ENFORCED IN CODE (rejects non-RFC1918/
# link-local), trust-ring gating + listener hardening. Drops into the same
# MeshTransport seam. Content privacy is INHERITED from the home2v
# encryption layer -- this moves opaque ciphertext, adds no content surface.

import ipaddress as _ipaddress

# listener-hardening bounds (Overwatch condition 4): reject malformed/oversized
MAX_LAN_ENVELOPE_BYTES = 64 * 1024   # a mesh envelope is small; reject oversized


def is_lan_target(host: str) -> bool:
    """Structural LAN-only boundary (Overwatch condition 3): only RFC1918 /
    link-local / loopback targets. A misconfig or injection CANNOT turn
    WiFi-mesh into an arbitrary-internet POST. Cross-network is the
    (already-gated) broadband gateway's job, not this transport."""
    try:
        ip = _ipaddress.ip_address(host)
    except ValueError:
        # not a bare IP (e.g. a hostname) -> reject; explicit-peer uses IPs
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


class WifiMeshTransport:
    """HOME-to-HOME mesh over the local network. Explicit-peer (operator
    enters host:port -- no broadcast/discovery). LAN-only enforced in code.
    Carries the SAME encrypted envelope as LoRa (privacy inherited).

    announce() POSTs the (already-encrypted) envelope to each configured
    LAN peer's listener; poll() returns envelopes the local listener
    received (after listener-hardening + trust-ring check, done at ingest).
    """
    def __init__(self, peers: list[str] | None = None):
        # peers: list of "host:port" on the LAN, explicitly configured.
        self._peers = peers or []
        self._inbox: list[ReceivedAnnouncement] = []

    def _validate_peers(self) -> list[tuple[str, int]]:
        valid = []
        for p in self._peers:
            if ":" not in p:
                continue
            host, _, port = p.rpartition(":")
            if not is_lan_target(host):
                raise MeshValidationError(
                    f"peer {host} is not a LAN address (RFC1918/link-local "
                    f"only) -- WiFi-mesh is local-only; use the gateway for "
                    f"cross-network")
            try:
                valid.append((host, int(port)))
            except ValueError:
                continue
        return valid

    async def announce(self, signed_announcement: bytes) -> None:
        # fail-closed like the other transports: gate off => nothing leaves
        if not is_broadcast_enabled():
            raise MeshValidationError(
                "mesh broadcast gate is OFF -- announce() refuses (fail-closed)")
        if len(signed_announcement) > MAX_LAN_ENVELOPE_BYTES:
            raise MeshValidationError("envelope exceeds LAN size cap")
        peers = self._validate_peers()  # raises on a non-LAN target
        if not peers:
            return
        try:
            import httpx
        except ImportError:
            raise MeshValidationError("httpx unavailable for LAN delivery")
        import base64
        for host, port in peers:
            url = f"http://{host}:{port}/api/mesh/lan_receive"
            try:
                async with guarded_async_client(timeout=5.0) as client:
                    await client.post(url, json={
                        "envelope_b64": base64.b64encode(signed_announcement).decode()})
            except Exception:
                continue  # a peer being down isn't fatal; others still get it

    async def poll(self) -> list[ReceivedAnnouncement]:
        out, self._inbox = self._inbox, []
        return out

    def is_available(self) -> bool:
        return bool(self._peers)

    def _deliver_local(self, ann: ReceivedAnnouncement) -> None:
        """The LAN listener calls this AFTER listener-hardening +
        trust-ring/signature check at ingest."""
        self._inbox.append(ann)


def lan_listener_hardening_check(envelope_bytes: bytes) -> tuple[bool, str]:
    """Listener-hardening (Overwatch condition 4): the LAN is a shared
    medium -- anyone on the WiFi can POST to the listener. Validate +
    bound BEFORE any processing: reject malformed / oversized. The
    trust-ring + signature check (the accept-gate) happens after, in the
    normal ingest pipeline. This is the don't-get-popped-by-a-malformed-
    packet defense. Returns (ok, reason)."""
    if not envelope_bytes:
        return False, "empty"
    if len(envelope_bytes) > MAX_LAN_ENVELOPE_BYTES:
        return False, "oversized"
    return True, "ok"

def ingest_presence_announcement(
    ann: ReceivedAnnouncement, now: float | None = None,
) -> dict[str, Any]:
    """Verify + chain an inbound presence announcement.

    Steps:
      1. Validate closed schema + byte caps
      2. Check freshness window + replay nonce
      3. Verify the witness's Ed25519 signature over the canonical payload
      4. Confirm witness is a known trusted peer (unless self_attested)
      5. Update peer last_seen; emit mesh_witness/v1

    Returns {ok, ...} or {ok: False, error}. An announcement that fails
    any check is NOT chained (logged only).
    """
    payload = ann.payload
    try:
        validate_presence_payload(payload)
        check_freshness_and_replay(payload, now=now)
    except MeshValidationError as e:
        return {"ok": False, "error": str(e), "chained": False}

    witness = payload["witness_pubkey"]
    subject = payload["subject_pubkey"]
    self_attested = payload.get("self_attested", False)

    # location_ref precise-consent enforcement (C2): if a location_ref is
    # present AND looks like precise coords, require session consent. We
    # treat presence of digits-with-decimal-pair as "precise"; coarse
    # labels (text) pass. Conservative: if it contains a comma and a
    # decimal point, treat as precise.
    loc = payload.get("location_ref")
    if loc and _looks_like_precise_location(loc) and not has_precise_location_consent():
        return {
            "ok": False,
            "error": "location_ref looks like precise coordinates but no "
                     "per-session precise-location consent is active",
            "chained": False,
        }

    # Verify signature
    try:
        from app import canonical
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.exceptions import InvalidSignature
        signing_bytes = canonical.canonicalize(payload)
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(witness))
        pub.verify(bytes.fromhex(ann.signature_hex), signing_bytes)
    except InvalidSignature:
        return {"ok": False, "error": "invalid witness signature", "chained": False}
    except Exception as e:
        return {"ok": False, "error": f"signature verify error: {e}", "chained": False}

    # Trusted-peer check (peer-witnessed presence only; self-attested is
    # the operator's own node and does not require peer registration).
    if not self_attested:
        try:
            with db.connect() as conn:
                peer = None
                try:
                    from app import peers
                    peer = peers.get_peer(conn, witness)
                except Exception:
                    peer = None
            if peer is None:
                return {
                    "ok": False,
                    "error": "witness is not a registered trusted peer "
                             "(unknown-signer presence is logged, not chained)",
                    "chained": False,
                }
        except Exception:
            pass

    # Update peer last_seen (best effort)
    try:
        with db.connect() as conn:
            from app import peers
            peers.update_last_seen(conn, witness, transport=TRANSPORT_LORA)
            conn.commit()
    except Exception:
        pass

    # Emit mesh_witness/v1
    chain_event_id = None
    try:
        from app import ops_chain
        chain_event_id = ops_chain.emit("mesh_witness/v1", {
            "witness_pubkey": witness,
            "subject_pubkey": subject,
            "observed_at_unix_seconds": payload["observed_at_unix_seconds"],
            "transport": TRANSPORT_LORA,
            "rssi_dbm": payload.get("rssi_dbm"),
            "location_ref": loc,
            "mesh_channel": payload.get("mesh_channel"),
            "self_attested": self_attested,
            "grade": "self_attested" if self_attested else "peer_witnessed",
        })
    except Exception as e:
        return {"ok": False, "error": f"chain emit failed: {e}", "chained": False}

    return {
        "ok": True,
        "chained": True,
        "chain_event_id": chain_event_id,
        "grade": "self_attested" if self_attested else "peer_witnessed",
        "witness_pubkey": witness,
        "subject_pubkey": subject,
    }


def _looks_like_precise_location(loc: str) -> bool:
    """Heuristic: a coarse label is text; precise coords contain a
    comma-separated decimal pair like '37.77,-122.41'. Conservative."""
    import re
    return bool(re.search(r"-?\d+\.\d+\s*,\s*-?\d+\.\d+", loc))


def self_witness(location_ref: str | None = None, now: float | None = None) -> dict[str, Any]:
    """Emit a self-attested presence witness signed by the operator's own
    session signer. This is the 'my node was here at T' self-record --
    graded below peer-witnessed presence (a signed self-claim is not
    independent corroboration, per Overwatch Q4).

    Used by the comms UI 'TEST SELF-PRESENCE' button so the operator can
    see the presence pipeline work today via the mock transport, before
    any LoRa hardware exists. Does NOT require the broadcast gate (this
    is a local self-record, not an RF broadcast) -- but if location_ref
    looks precise, it still requires per-session precise-location consent.
    """
    from app import ops_chain, canonical
    signer = ops_chain._get_session_signer()
    if signer is None:
        return {"ok": False, "error": "chain is locked; unlock to self-witness"}

    now = now if now is not None else time.time()
    pub = signer.pubkey_hex
    payload = {
        "witness_pubkey": pub,
        "subject_pubkey": pub,
        "observed_at_unix_seconds": int(now),
        "transport": TRANSPORT_LORA,
        "nonce": make_nonce(),
        "self_attested": True,
    }
    if location_ref:
        payload["location_ref"] = location_ref

    # Sign the canonical payload exactly as a real announcement would be.
    signing_bytes = canonical.canonicalize(payload)
    sig = signer.private_key.sign(signing_bytes).hex()
    ann = ReceivedAnnouncement(payload=payload, signature_hex=sig)
    return ingest_presence_announcement(ann, now=now)


def build_presence_envelope(location_ref: str | None = None,
                            now: float | None = None) -> bytes:
    """S4 presence-SEND: build + sign a self-attested presence envelope and
    return the {"p":payload,"s":sig} wire bytes for broadcast over a real
    transport. This is the signing caller mesh_radio.presence_loop uses --
    the SIGNING KEY STAYS HERE, never in the scheduler. Identical payload +
    canonicalization + signature to self_witness(); the only difference is
    this returns bytes to transmit instead of ingesting locally.

    Raises MeshValidationError if the chain is locked (no signer) or if a
    precise location_ref lacks per-session consent -- the caller treats a
    raise as 'skip this cycle', never as a crash.
    """
    from app import ops_chain, canonical
    signer = ops_chain._get_session_signer()
    if signer is None:
        raise MeshValidationError("chain is locked; cannot sign presence")
    if location_ref and _looks_like_precise_location(location_ref) and \
            not has_precise_location_consent():
        raise MeshValidationError(
            "precise location_ref requires per-session precise-location consent")
    now = now if now is not None else time.time()
    pub = signer.pubkey_hex
    payload = {
        "witness_pubkey": pub,
        "subject_pubkey": pub,
        "observed_at_unix_seconds": int(now),
        "transport": TRANSPORT_LORA,
        "nonce": make_nonce(),
        "self_attested": True,
    }
    if location_ref:
        payload["location_ref"] = location_ref
    signing_bytes = canonical.canonicalize(payload)
    sig = signer.private_key.sign(signing_bytes).hex()
    return MeshtasticSerialTransport.serialize_presence_envelope(payload, sig)
