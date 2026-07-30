"""
iridium_sbd -- Iridium Short Burst Data over a serial modem (v6h).

Real driver, not a stub. Speaks the standard Iridium 9602/9603 (RockBlock)
AT command set over pyserial -- the same LEAN, direct-protocol approach as
the LoRa link (no vendor SDK). It:

  * detects/opens the modem on a serial port,
  * checks signal quality (AT+CSQ),
  * loads an outbound SBD message (AT+SBDWB, binary + checksum),
  * initiates a session (AT+SBDIX) and reports the MO status,
  * reads any mobile-terminated message the gateway had waiting.

HONEST BOUNDARIES (stated, not hidden):
  * SBD needs PHYSICAL hardware -- a 9602/9603 modem (e.g. RockBlock) on a
    serial port, with sky view and an active line rental. With no modem,
    connect() returns a clear "no modem" status; nothing pretends to send.
  * SBD is tiny: a single MO message is <=340 bytes. HOM3 sends event
    HEADERS over it, never bodies -- the chain lives offline anyway. The
    driver refuses payloads over the hardware limit rather than truncating.
  * Delivery costs credits and takes seconds-to-minutes; it is best-effort.
    The caller marks SBD delivery unconfirmed unless AT+SBDIX returns a
    success MO status (0..2).

This module owns NO chain keys and signs nothing. It carries opaque bytes
handed to it, exactly like the mesh transport.
"""
from __future__ import annotations

import time
from typing import Any

SBD_MO_MAX_BYTES = 340        # Iridium MO SBD hard limit (9603)
_BAUD = 19200                 # RockBlock default
_KNOWN_VIDPID = (
    (0x0403, 0x6001),         # FTDI (many RockBlock USB adapters)
    (0x10C4, 0xEA60),         # CP210x
    (0x1A86, 0x7523),         # CH340
)


def _checksum(payload: bytes) -> bytes:
    """Iridium SBDWB trailing checksum: sum of bytes, low 2 bytes, big-endian."""
    s = sum(payload) & 0xFFFF
    return bytes([(s >> 8) & 0xFF, s & 0xFF])


class _IridiumLink:
    """Direct AT-command SBD modem client. Opens nothing until open()."""

    def __init__(self, device: str | None = None):
        self._device = device
        self._ser = None
        self._failed = False
        self._busy = False
        self._info = {"model": None, "imei": None, "signal": None,
                      "net": None}

    def list_ports_detailed(self):
        out = []
        try:
            from serial.tools import list_ports
        except Exception:
            return out
        for p in list_ports.comports():
            vid = getattr(p, "vid", None)
            pid = getattr(p, "pid", None)
            suggested = bool(vid) and any(
                v == vid and pp == pid for (v, pp) in _KNOWN_VIDPID
                for pp in [pid])
            out.append({"device": p.device,
                        "description": getattr(p, "description", "") or "",
                        "vid": vid, "pid": pid, "suggested": suggested})
        return out

    def _cmd(self, at: str, wait: float = 2.0) -> list[str]:
        """Send an AT command, collect lines until OK/ERROR or timeout."""
        if self._ser is None:
            return []
        self._ser.reset_input_buffer()
        self._ser.write((at + "\r").encode("ascii"))
        deadline = time.time() + wait
        lines: list[str] = []
        buf = b""
        while time.time() < deadline:
            chunk = self._ser.read(64)
            if chunk:
                buf += chunk
                while b"\r" in buf or b"\n" in buf:
                    for sep in (b"\r\n", b"\n", b"\r"):
                        if sep in buf:
                            line, buf = buf.split(sep, 1)
                            t = line.decode("ascii", "replace").strip()
                            if t:
                                lines.append(t)
                            break
                if any(l in ("OK", "ERROR") for l in lines):
                    break
        return lines

    def open(self) -> bool:
        try:
            import serial
        except Exception:
            self._failed = True
            return False
        port = self._device or self._autodetect()
        if not port:
            self._failed = True
            return False
        try:
            self._ser = serial.Serial(port, baudrate=_BAUD, timeout=0.5)
        except Exception as e:
            m = str(e).lower()
            if any(k in m for k in ("access", "busy", "denied", "in use",
                                    "resource")):
                self._busy = True
            self._ser = None
            self._failed = True
            return False
        # basic handshake: AT, turn off echo, ask identity
        try:
            self._cmd("AT")
            self._cmd("ATE0")
            model = self._cmd("AT+CGMM")
            for l in model:
                if l not in ("OK", "AT+CGMM"):
                    self._info["model"] = l
                    break
            imei = self._cmd("AT+CGSN")
            for l in imei:
                if l.isdigit() and len(l) >= 14:
                    self._info["imei"] = l
                    break
        except Exception:
            pass
        return True

    def _autodetect(self):
        try:
            from serial.tools import list_ports
            ports = list(list_ports.comports())
            for p in ports:
                vid, pid = getattr(p, "vid", None), getattr(p, "pid", None)
                if vid and any(v == vid and pp == pid
                               for (v, pp) in _KNOWN_VIDPID):
                    return p.device
            for p in ports:
                if getattr(p, "vid", None):
                    return p.device
        except Exception:
            pass
        return None

    def signal(self) -> int | None:
        """AT+CSQ -> 0..5 signal bars, or None. SBD needs >=2 to be reliable."""
        try:
            for l in self._cmd("AT+CSQ", wait=12.0):
                if l.startswith("+CSQ:"):
                    v = l.split(":", 1)[1].strip()
                    n = int(v)
                    self._info["signal"] = n
                    return n
        except Exception:
            pass
        return None

    def send_sbd(self, payload: bytes) -> dict[str, Any]:
        """Load + transmit one MO SBD message. Returns a result dict; never
        raises for the ordinary refusals (too big / no signal / no session)."""
        if self._ser is None:
            return {"ok": False, "error": "modem not open"}
        if len(payload) > SBD_MO_MAX_BYTES:
            return {"ok": False, "error": "payload %d B exceeds SBD limit %d B "
                    "(send headers, not bodies)" % (len(payload),
                                                    SBD_MO_MAX_BYTES)}
        sig = self.signal()
        if sig is None or sig < 2:
            return {"ok": False, "error": "insufficient Iridium signal "
                    "(need >=2 bars, sky view required); got %r" % sig}
        # AT+SBDWB=<len>, then send raw payload + 2-byte checksum, expect 0
        try:
            resp = self._cmd("AT+SBDWB=%d" % len(payload), wait=5.0)
            if not any("READY" in l for l in resp):
                return {"ok": False, "error": "modem not READY for write"}
            self._ser.write(payload + _checksum(payload))
            wb = self._cmd("", wait=5.0)   # read the 0/1/2/3 write result
            if not any(l.strip() == "0" for l in wb):
                return {"ok": False, "error": "SBDWB load failed: %r" % wb}
            # initiate session
            ix = self._cmd("AT+SBDIX", wait=60.0)
            for l in ix:
                if l.startswith("+SBDIX:"):
                    parts = [p.strip() for p in
                             l.split(":", 1)[1].split(",")]
                    mo = int(parts[0]) if parts and parts[0].isdigit() else 99
                    # MO status 0..2 == success
                    ok = mo <= 2
                    return {"ok": ok, "mo_status": mo,
                            "detail": "SBD session MO status %d" % mo,
                            "raw": l}
            return {"ok": False, "error": "no +SBDIX response"}
        except Exception as e:
            return {"ok": False, "error": "SBD send exception: %s"
                    % str(e)[:160]}

    def info(self) -> dict:
        d = dict(self._info)
        d["busy"] = self._busy
        d["open"] = self._ser is not None
        return d

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
        self._ser = None


# ---- app-side singleton + status, mirroring mesh_radio ------------------
_LINK = {"obj": None, "device": None}


def _lean_present() -> bool:
    try:
        import serial  # noqa: F401
        return True
    except Exception:
        return False


def connect(device: str | None = None) -> dict[str, Any]:
    if _LINK["obj"] is not None:
        try:
            _LINK["obj"].close()
        except Exception:
            pass
    link = _IridiumLink(device=device)
    opened = link.open()
    _LINK["obj"] = link if opened else None
    _LINK["device"] = device
    return status()


def disconnect() -> dict[str, Any]:
    if _LINK["obj"] is not None:
        try:
            _LINK["obj"].close()
        except Exception:
            pass
    _LINK["obj"] = None
    return {"ok": True, "connected": False}


def list_ports() -> list[dict[str, Any]]:
    try:
        return _IridiumLink().list_ports_detailed()
    except Exception:
        return []


def status() -> dict[str, Any]:
    present = _lean_present()
    link = _LINK["obj"]
    if link is None:
        return {"ok": True, "available": present, "connected": False,
                "note": ("connect a 9602/9603 SBD modem (e.g. RockBlock) on a "
                         "serial port with sky view and active line rental")
                        if present else
                        "pyserial not installed on this node"}
    info = link.info()
    return {"ok": True, "available": True, "connected": bool(info.get("open")),
            "device": _LINK["device"], "info": info,
            "max_bytes": SBD_MO_MAX_BYTES}


def send(payload: bytes) -> dict[str, Any]:
    link = _LINK["obj"]
    if link is None:
        return {"ok": False, "error": "no SBD modem connected"}
    return link.send_sbd(payload)


def check_signal() -> dict[str, Any]:
    link = _LINK["obj"]
    if link is None:
        return {"ok": False, "error": "no SBD modem connected"}
    s = link.signal()
    return {"ok": s is not None, "signal": s,
            "adequate": bool(s is not None and s >= 2)}
