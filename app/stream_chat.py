"""Stream chat, read-only, platform-agnostic.

Same shape as the model router: PLATFORMS ARE ADAPTERS, selection is data.
Shipped adapters:
  "twitch"  — anonymous IRC (justinfan nick): no account, no OAuth, no key.
  "irc"     — ANY IRC server/channel ("host:port/#chan"): covers self-hosted
              chats and every IRC-speaking platform, forever. The sovereign
              floor: a protocol, not a company.
Adapter seams declared for the next push (each is one function here):
  "kick"    — Pusher websocket feed (needs a small ws client; verified
              on-box before shipping, not faked here).
  "youtube" — live-chat polling (keyless InnerTube is fragile; keyed API is
              the reliable path — operator's key, operator's choice).
Switching platforms = changing one request field. The co-host outlives any
single company's chat.
"""
from __future__ import annotations

import random
import re
import socket
import threading
import time
from collections import deque

_LOCK = threading.Lock()
_STATE = {"platform": None, "channel": None, "connected": False, "stop": None}
_RECENT: deque = deque(maxlen=50)
_PRIV = re.compile(r"^:(\S+?)!\S+ PRIVMSG (#\S+) :(.*)$")

PLATFORMS = ("twitch", "irc")  # live today; kick/youtube are declared seams


def set_source(platform: str | None, channel: str | None) -> dict:
    with _LOCK:
        if _STATE["stop"]:
            _STATE["stop"].set()
        _RECENT.clear()
        _STATE.update({"platform": platform, "channel": channel,
                       "connected": False, "stop": None})
        if platform and channel:
            try:
                from app import sec_tools
                if sec_tools.airgap_on():
                    _STATE["stop"] = None
                    return {"ok": False, "error": "airgap is ON: chat egress "
                            "refused until you switch it off (Security tab)"}
            except ImportError:
                pass
            if platform not in PLATFORMS:
                return {"ok": False,
                        "error": f"HOM3 cannot join '{platform}' chat; "
                                 f"it joins {', '.join(PLATFORMS)} only"}
            stop = threading.Event()
            _STATE["stop"] = stop
            threading.Thread(target=_run, args=(platform, channel, stop),
                             daemon=True).start()
    return {"ok": True, "platform": platform, "channel": channel}


def status_and_recent() -> dict:
    with _LOCK:
        return {"platform": _STATE["platform"], "channel": _STATE["channel"],
                "connected": _STATE["connected"], "messages": list(_RECENT),
                "platforms_live": list(PLATFORMS)}


def _endpoint(platform: str, channel: str):
    """Resolve (host, port, join_channel, nick) per adapter."""
    if platform == "twitch":
        ch = channel.lstrip("#").lower()
        # Twitch chat over TLS (port 6697), not in the clear (6667)
        return ("irc.chat.twitch.tv", 6697, "#" + ch,
                f"justinfan{random.randint(10000, 99999)}")
    if platform == "irc":
        # "host[:port]/#channel" — any IRC network, no company in the loop.
        m = re.fullmatch(r"([\w.-]+)(?::(\d{1,5}))?/(#?[\w.-]{1,40})", channel)
        if not m:
            raise ValueError("irc source must look like host[:port]/#channel")
        chan = m.group(3) if m.group(3).startswith("#") else "#" + m.group(3)
        from app.net import ascii_host
        return (ascii_host(m.group(1)), int(m.group(2) or 6667), chan,
                f"firstmate{random.randint(1000, 9999)}")
    raise ValueError(f"unknown platform {platform}")


def _connect(host: str, port: int, tls_first: bool = False):
    """Chat is read over TLS where the server offers it. Port 6697 is
    TLS, with the server's certificate checked, and never falls back. An
    IRC source given without a port is tried on 6697 with TLS first and
    reached in the clear only if that fails. A source given with any
    other port is reached as given. The egress guard is asked first."""
    import ssl
    from app import egress_guard
    egress_guard.check_host(host, why="stream chat")
    if port == 6697 or tls_first:
        raw = None
        try:
            raw = socket.create_connection((host, 6697), timeout=15 if port == 6697 else 8)
            return ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        except (OSError, ssl.SSLError):
            if raw is not None:
                raw.close()
            if port == 6697:
                raise
    return socket.create_connection((host, port), timeout=15)


def _run(platform: str, channel: str, stop: threading.Event) -> None:
    while not stop.is_set():
        sock = None
        try:
            host, port, chan, nick = _endpoint(platform, channel)
            from app import egress_guard
            egress_guard.check_host(host, why="stream chat")
            sock = _connect(host, port, tls_first=(
                platform == "irc" and not re.search(r":\d{1,5}/", channel)))
            sock.settimeout(360)
            sock.sendall(f"NICK {nick}\r\nUSER {nick} 0 * :{nick}\r\nJOIN {chan}\r\n".encode())
            with _LOCK:
                _STATE["connected"] = True
            buf = b""
            while not stop.is_set():
                data = sock.recv(4096)
                if not data:
                    break
                buf += data
                while b"\r\n" in buf:
                    line, buf = buf.split(b"\r\n", 1)
                    text = line.decode("utf-8", "replace")
                    if text.startswith("PING"):
                        sock.sendall(b"PONG " + text[5:].encode() + b"\r\n")
                        continue
                    m = _PRIV.match(text)
                    if m:
                        with _LOCK:
                            _RECENT.append({"user": m.group(1)[:40],
                                            "text": m.group(3)[:300],
                                            "ts": int(time.time())})
        except Exception:
            pass
        finally:
            with _LOCK:
                _STATE["connected"] = False
            try:
                if sock:
                    sock.close()
            except Exception:
                pass
        if not stop.is_set():
            time.sleep(5)
