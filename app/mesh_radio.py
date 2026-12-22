"""
mesh_radio -- LoRa mesh CONTROL PLANE.

This is the caller layer above the transport. It owns NO wire
bytes and NO crypto; it schedules announce()/poll() on the injected
transport and enforces the operate-time gates. Every invariant lives in the
transport already (mesh.MeshtasticSerialTransport); this module refuses
BEFORE calling it, so the fail-closed property holds at two layers.

S4  presence_loop: announce the signed presence envelope, but ONLY when
    (broadcast gate ON) AND (transport.is_available()) AND (radio config
    verified green, S5). Cadence 15 min +/- jitter; announce_now() action;
    fragments via mesh_message BEFORE announce; hard airtime cap.
S4  poll_loop: drain transport.poll() -> ingest_presence_announcement
    (verification stays upstream). Verified peers marked via peers.
S5  verify_radio_config: region unset -> refuse; MQTT on -> refuse;
    firmware out of declared range -> warn only. HOM3 writes no radio config.
S7  set_message_carrying(on): turning it on is refused, and the
    answer says why (LORA_MESSAGES_WHY); turning it off always works.

Vendor-neutral: this module speaks only the mesh.MeshTransport Protocol.
Nothing Meshtastic-specific appears here.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any

# ---- declared support range: the connect flow WARNS outside it, it never
# refuses. ---------------------------------------------------------------
# Checked against 2.7.26 (Heltec V3). The 2.x line shares
# framing, portnums and the config handshake, so the whole line is supported;
# anything outside it WARNS (never refuses).
SUPPORTED_FIRMWARE_PREFIXES = ("2.",)

# Meshtastic LoRa region enum: 0 == UNSET. We only need "is it set".
_REGION_UNSET = 0

# ---- airtime budget (S4): hard cap on TX seconds/hour. LoRa airtime is a
# shared, legally-limited resource; we self-throttle and log. A presence
# frame at typical SF is well under a second; this bounds a stuck loop.
_AIRTIME_CAP_S_PER_HOUR = 30.0
_LORA_FRAME_AIRTIME_EST_S = 0.5           # conservative per-frame estimate

# ---- presence cadence (S4) ----
_BASE_INTERVAL_S = 15 * 60
_JITTER_S = 90


class _AirtimeBudget:
    """Rolling one-hour TX-seconds accounting. Refuses when the cap is hit."""
    def __init__(self, cap_s: float = _AIRTIME_CAP_S_PER_HOUR):
        self._cap = cap_s
        self._events: list[tuple[float, float]] = []   # (ts, seconds)

    def _prune(self, now: float) -> None:
        cutoff = now - 3600.0
        self._events = [(t, s) for (t, s) in self._events if t >= cutoff]

    def used(self, now: float | None = None) -> float:
        now = now if now is not None else time.time()
        self._prune(now)
        return sum(s for (_, s) in self._events)

    def can_spend(self, seconds: float, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        return (self.used(now) + seconds) <= self._cap

    def spend(self, seconds: float, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        self._events.append((now, seconds))


_budget = _AirtimeBudget()


# ---- S5: config verification (verify, do not manage) -------------------

class ConfigVerdict:
    def __init__(self, ok: bool, reason: str = "", warnings: list[str] | None = None,
                 fields: dict[str, Any] | None = None):
        self.ok = ok
        self.reason = reason
        self.warnings = warnings or []
        self.fields = fields or {}

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "reason": self.reason,
                "warnings": self.warnings, "fields": self.fields}


def verify_radio_config(info: dict[str, Any]) -> ConfigVerdict:
    """S5. From the handshake dump, decide whether broadcast is PERMITTED.
    Refuse (ok=False) on region-unset or MQTT-enabled. Firmware out of the
    declared range is a WARNING, never a refusal. HOM3 writes no config --
    the reason strings tell the operator what to fix with Meshtastic tooling.
    """
    warnings: list[str] = []
    region = info.get("region")
    mqtt = info.get("mqtt")
    fw = info.get("firmware")

    if region is None:
        return ConfigVerdict(
            False, "Region not read from the device yet -- connect and wait "
            "for the config dump, or set it with the Meshtastic app/CLI.",
            warnings, info)
    if int(region) == _REGION_UNSET:
        return ConfigVerdict(
            False, "Region not set -- configure your country's region with "
            "the Meshtastic app or CLI. Broadcast is refused until set "
            "(transmitting on the wrong band is illegal).",
            warnings, info)
    if mqtt is True:
        return ConfigVerdict(
            False, "MQTT is enabled on this radio -- that is an internet "
            "uplink and breaks HOM3's carrier-free rule. Turn MQTT off in "
            "the Meshtastic app/CLI. Broadcast is refused until off.",
            warnings, info)
    if info.get("wifi") is True:
        return ConfigVerdict(
            False, "WiFi is enabled on this radio -- that is a network path "
            "off the mesh and breaks HOM3's carrier-free rule. Turn WiFi off "
            "under Config > Network in the Meshtastic app/CLI. Broadcast is "
            "refused until off.",
            warnings, info)

    if fw and not any(str(fw).startswith(p) for p in SUPPORTED_FIRMWARE_PREFIXES):
        warnings.append(
            "Device firmware %s is outside the tested range (%s). It may "
            "work; if the handshake looks wrong, update via Meshtastic."
            % (fw, ", ".join(SUPPORTED_FIRMWARE_PREFIXES)))
    return ConfigVerdict(True, "", warnings, info)


# ---- S4: presence send + poll on the injected transport ----------------

def _link_info(transport) -> dict[str, Any]:
    """Best-effort device facts from the underlying link (if it exposes
    info()). The mock/fake transports may not; return {} then."""
    link = getattr(transport, "_link", None)
    if link is not None and hasattr(link, "info"):
        try:
            return dict(link.info())
        except Exception:
            return {}
    return {}


async def announce_now(transport, build_signed_envelope) -> dict[str, Any]:
    """Send ONE presence announcement immediately, subject to every gate.
    build_signed_envelope() -> bytes is supplied by the caller (it holds the
    signing key; this module never does). Returns a result dict; never
    raises for an ordinary refusal.
    """
    from app import mesh, mesh_message
    # Gate 1: broadcast gate (also enforced in the transport; belt + braces).
    if not mesh.is_broadcast_enabled():
        return {"ok": False, "refused": "gate_off",
                "detail": "broadcast gate is OFF"}
    # Gate 2: radio present/powered.
    if not transport.is_available():
        return {"ok": False, "refused": "unavailable",
                "detail": "radio not available (absent or powered down)"}
    # Gate 3: S5 config verdict.
    verdict = verify_radio_config(_link_info(transport))
    if not verdict.ok:
        return {"ok": False, "refused": "config", "detail": verdict.reason,
                "warnings": verdict.warnings}
    # Build the signed envelope (caller-provided), fragment BEFORE announce.
    try:
        blob = build_signed_envelope()
    except Exception as e:
        return {"ok": False, "refused": "envelope", "detail": str(e)[:200]}
    frags = mesh_message.fragment(int.from_bytes(os.urandom(4), "big"), blob)
    # Gate 4: airtime budget.
    cost = _LORA_FRAME_AIRTIME_EST_S * len(frags)
    if not _budget.can_spend(cost):
        return {"ok": False, "refused": "airtime",
                "detail": "hourly airtime cap reached (%.0fs) -- throttled"
                          % _AIRTIME_CAP_S_PER_HOUR,
                "used_s": round(_budget.used(), 1)}
    sent = 0
    for f in frags:
        await transport.announce(f)
        sent += 1
    _budget.spend(cost)
    return {"ok": True, "fragments": sent, "airtime_used_s": round(_budget.used(), 1)}


async def presence_loop(transport, build_signed_envelope,
                        stop_event: asyncio.Event | None = None) -> None:
    """S4 scheduler. Every ~15 min (+/- jitter) attempt announce_now(); all
    gates apply each cycle, so a config change or a flipped gate takes effect
    without a restart. Silent when refused (logged, not raised)."""
    import random
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        try:
            r = await announce_now(transport, build_signed_envelope)
            if not r.get("ok") and r.get("refused") == "airtime":
                print("[mesh_radio] presence throttled (airtime cap)", flush=True)
        except Exception as e:
            print("[mesh_radio] presence cycle error: %s" % str(e)[:160],
                  flush=True)
        delay = _BASE_INTERVAL_S + random.randint(-_JITTER_S, _JITTER_S)
        try:
            if stop_event is not None:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
                return
            await asyncio.sleep(delay)
        except asyncio.TimeoutError:
            continue


async def poll_once(transport, conn_factory=None) -> dict[str, Any]:
    """Drain inbound announcements and hand each UP to ingest (verification
    stays upstream, untouched). Verified peers get last-seen updated."""
    from app import mesh
    got = 0
    verified = 0
    try:
        anns = await transport.poll()
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    for ann in anns:
        got += 1
        try:
            # ingest takes the ReceivedAnnouncement OBJECT and owns all
            # verification; it returns {ok, chained, ...}. A verified peer
            # announcement is one that chained.
            res = mesh.ingest_presence_announcement(ann)
            if isinstance(res, dict) and res.get("ok") and res.get("chained"):
                verified += 1
        except Exception:
            # a bad announcement is dropped by ingest, not fatal here
            continue
    return {"ok": True, "received": got, "chained": verified}


async def poll_loop(transport, interval_s: float = 20.0,
                    stop_event: asyncio.Event | None = None) -> None:
    """Periodic poll -> ingest. Short interval; poll() is cheap when idle."""
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        try:
            await poll_once(transport)
        except Exception as e:
            print("[mesh_radio] poll error: %s" % str(e)[:160], flush=True)
        try:
            if stop_event is not None:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_s)
                return
            await asyncio.sleep(interval_s)
        except asyncio.TimeoutError:
            continue


# ---- S7: Phase B gate-flip path (default OFF; prerequisites-gated) ------

def message_carrying_prerequisites(transport) -> ConfigVerdict:
    """Phase B may only be ARMED when the presence prerequisites are green:
    broadcast gate on, radio available, config verified. Returns the verdict
    so the UI can show exactly what is missing."""
    from app import mesh
    if not mesh.is_broadcast_enabled():
        return ConfigVerdict(False, "enable the broadcast gate first")
    if not transport.is_available():
        return ConfigVerdict(False, "radio not available")
    return verify_radio_config(_link_info(transport))


# Why messages do not go by LoRa. Measured: a sealed
# message with a two-letter body is 9,545 bytes as the gateway carries it
# (an ML-KEM-1024 ciphertext, a P-384 point, an Ed25519 and an ML-DSA-87
# signature, in base64), 54 frames of FRAGMENT_PAYLOAD_BYTES (180). At this
# module's own estimate of 0.5 s of airtime a frame that is 27 s of the
# 30 s an hour this radio may send; a 1,000-character one is over the hour.
# The frames go unacknowledged and nothing resends one, so a lost frame
# loses the message; and the radio loop on the other side takes presence
# lines only, so nothing there puts frames back into an inbox.
LORA_MESSAGES_WHY = (
    "Messages do not go by LoRa. A short sealed message is about 9,500 bytes: 54 radio frames, about 27 s "
    "of the 30 s an hour this radio may send (a longer one is over the hour). Frames go unacknowledged and "
    "nothing resends one, so one lost frame loses the message, and the device it is for takes presence "
    "lines only from its radio. Messages go by Direct, WiFi mesh (the LAN door) or a USB bundle.")


def set_message_carrying(transport, on: bool,
                         operator_confirmed: bool = False) -> dict[str, Any]:
    """S7. Messages over LoRa: turning it on is refused, and the answer
    says why (LORA_MESSAGES_WHY). Turning it off is always allowed.
    """
    from app import mesh_message
    if not on:
        mesh_message.enable_message_carrying(False)
        return {"ok": True, "message_carrying": False}
    mesh_message.enable_message_carrying(False)
    return {"ok": False, "message_carrying": False, "error": LORA_MESSAGES_WHY}


# ---- introspection for the status card ---------------------------------

def airtime_status() -> dict[str, Any]:
    return {"used_s": round(_budget.used(), 1),
            "cap_s": _AIRTIME_CAP_S_PER_HOUR}


def _reset_airtime_for_tests() -> None:
    global _budget
    _budget = _AirtimeBudget()


# ---- shared transport singleton (app-side) -----------------------------
# One owner of the serial port per node. The panel connects/disconnects
# through here; the scheduler loops bind to the same instance. Absent the
# lean stack, connect() reports inert and the tree is unaffected.

_TRANSPORT = {"obj": None, "device": None}


def get_transport():
    return _TRANSPORT["obj"]


def connect(device: str | None = None) -> dict[str, Any]:
    """Open (or re-open) the shared LoRa transport on an optional device
    path. Returns a status dict the panel renders. Never raises for the
    ordinary 'no radio / busy / not vendored' cases."""
    from app import mesh
    # close any prior instance cleanly before re-opening
    if _TRANSPORT["obj"] is not None:
        try:
            _TRANSPORT["obj"].close()
        except Exception:
            pass
        _TRANSPORT["obj"] = None
    t = mesh.MeshtasticSerialTransport(device=device)
    _TRANSPORT["obj"] = t
    _TRANSPORT["device"] = device
    avail = False
    try:
        avail = bool(t.is_available())
    except Exception:
        avail = False
    return status()


def disconnect() -> dict[str, Any]:
    if _TRANSPORT["obj"] is not None:
        try:
            _TRANSPORT["obj"].close()
        except Exception:
            pass
    _TRANSPORT["obj"] = None
    return {"ok": True, "connected": False}


def list_ports() -> list[dict[str, Any]]:
    """Serial ports for the Connect UI, with an auto-detect suggestion. Works
    (returns []) when pyserial is absent."""
    from app import mesh
    link = _MeshtasticLink_probe()
    try:
        return link.list_ports_detailed()
    except Exception:
        return []


def _MeshtasticLink_probe():
    """A throwaway link solely to enumerate ports without opening one."""
    from app import mesh
    return mesh._MeshtasticLink()


def status() -> dict[str, Any]:
    """Full Radio panel status: presence of the lean stack, connection,
    handshake facts, S5 verdict, gate + message-carrying state, airtime."""
    from app import mesh, mesh_message
    t = _TRANSPORT["obj"]
    # Is the lean stack even installed/vendored? Probe an unopened link.
    vendored = _lean_stack_present()
    if t is None:
        return {"ok": True, "vendored": vendored, "connected": False,
                "broadcast_enabled": mesh.is_broadcast_enabled(),
                "message_carrying": mesh_message.is_message_carrying_enabled(),
                "message_carrying_why": LORA_MESSAGES_WHY,
                "airtime": airtime_status(),
                "note": ("radio support installed" if vendored else
                         "radio support needs the pyserial package, which "
                         "is not installed on this node")}
    connected = False
    try:
        connected = bool(t.is_open() or t.is_available())
    except Exception:
        connected = False
    info = _link_info(t)
    verdict = verify_radio_config(info) if info else ConfigVerdict(
        False, "no handshake yet")
    return {"ok": True, "vendored": vendored, "connected": connected,
            "device": _TRANSPORT["device"],
            "info": info,
            "config_ok": verdict.ok, "config_reason": verdict.reason,
            "config_warnings": verdict.warnings,
            "broadcast_enabled": mesh.is_broadcast_enabled(),
            "message_carrying": mesh_message.is_message_carrying_enabled(),
            "message_carrying_why": LORA_MESSAGES_WHY,
            "airtime": airtime_status()}


def _lean_stack_present() -> bool:
    """True iff pyserial imports (it is all the radio link needs; the
    device's messages are HOM3's own code, app/meshtastic_wire.py). Pure
    probe, opens nothing. This is what decides whether the panel shows the
    operate surface (S6 omit-if-inert)."""
    try:
        import serial  # noqa: F401
        return True
    except Exception:
        return False
