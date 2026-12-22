"""The LAN door: messages from other HOM3 devices on this network.

HOM3 listens on 127.0.0.1 only, so nothing on the LAN can reach it. That
is by design. The LAN door is a second listener the operator opens on one
of this machine's LAN addresses. It does one thing: it takes a message by the same door and
with the same checks as the gateway (POST /api/comms/gateway/receive in
app/main.py -- a sealed message from a peer whose contact card is here
needs both signatures and opens only with this device's key; any other
needs a key in the trust ring), into the same inbox, sealed at rest the
same way (app/at_rest.py).

  * Closed until the operator opens it on the Comms page (WiFi Mesh);
    remembered across restarts (data/lan_door.json). Opening it is on the
    fail-closed list and signed into the logbook; closing it never waits.
  * It binds one address of this machine: private (RFC 1918 or IPv6
    unique-local), link-local or loopback; never every address (0.0.0.0).
    It takes connections from such addresses only.
  * It answers one path and one method: POST /api/comms/gateway/receive,
    with Content-Type application/json (a web page in a browser on the
    LAN cannot send that without asking first, and the door answers no
    question). Anything else is refused before the body is read.
  * At most 1,500,000 bytes (a sealed message with 1 MB of body), 60
    requests a minute from one address, 32 connections at a time, and
    5 seconds for a quiet connection to close.
  * While airgap is on it takes nothing (503), and the page says so; in
    demo mode it takes nothing either.

Sending to a peer's LAN door: Compose, "WiFi mesh (LAN)", a peer from the
trust ring and its LAN door address (host:port). The message is the one
Direct makes (sealed when the peer's card is here), queued in the outbox
and delivered by the outbox worker to
http://<host>:<port>/api/comms/gateway/receive. Under airgap it waits,
as any other does.

What this is not, said plainly.
  * The LAN is shared: anyone on it can see that two devices talk, when,
    and how much. A seal hides what a message says; a message to a peer
    without a contact card travels readable, on the LAN as anywhere.
  * There is no discovery: a peer's LAN door address is typed, or comes
    from the address on its contact card.
  * It is plain HTTP. What protects a message is the seal and the
    signatures, not the connection.
  * Windows asks once whether Python may take connections: allow it on
    Private networks only.

Standard library, and uvicorn (already what HOM3 runs on). ASCII-only.
"""
from __future__ import annotations

import asyncio
import collections
import ipaddress
import json
import os
import socket
import threading
import time
import types
from pathlib import Path
from typing import Any

DOOR_PATH = "/api/comms/gateway/receive"
DEFAULT_PORT = 59110
MAX_BYTES = 1_500_000
RATE_CALLS, RATE_SECONDS = 60, 60.0
MAX_SOURCES = 4096
CONCURRENCY = 32
KEEP_ALIVE_S = 5
SETTINGS_NAME = "lan_door.json"
START_WAIT_S = 5.0

_LOCK = threading.Lock()
_HANDLER = None
_S: dict = {"server": None, "thread": None, "sock": None, "host": "", "port": 0, "since": 0, "error": "",
            "taken": 0, "refused": 0, "last": ""}
_HITS: dict = collections.defaultdict(collections.deque)


class DoorError(Exception):
    """The door could not be opened: status for the page, and why."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = int(status), str(detail)


def set_handler(fn: Any) -> None:
    """app/main.py hands the gateway's own function here: the door takes a
    message with exactly the checks the gateway makes."""
    global _HANDLER
    _HANDLER = fn


# ---------------------------------------------------------------- addresses
def lan_ip(text: Any):
    """An address on this network (an ipaddress object), or None: private
    (RFC 1918, IPv6 unique-local), link-local or loopback; never one that
    means every address, a multicast or a reserved one; a literal address
    only, never a name."""
    t = str(text or "").strip()
    if t.startswith("[") and t.endswith("]"):
        t = t[1:-1]
    if "%" in t:                                   # an IPv6 zone: not part of the address
        t = t.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(t)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_unspecified or ip.is_multicast:
        return None
    if ip.is_loopback:
        return ip
    if ip.is_reserved or (ip.version == 4 and int(ip) == 0xFFFFFFFF):
        return None
    return ip if (ip.is_private or ip.is_link_local) else None


def is_lan_source(host: Any) -> bool:
    return lan_ip(host) is not None


def split_address(addr: Any) -> tuple:
    """("host", port) from "host:port" or "[v6]:port". Raises ValueError
    with the reason."""
    a = str(addr or "").strip()
    if not a:
        raise ValueError("give the peer's LAN door address: host:port")
    if a.lower().startswith(("http://", "https://")):
        raise ValueError("give the address as host:port, not a URL")
    if a.startswith("["):
        host, sep, rest = a[1:].partition("]")
        if not sep or not rest.startswith(":"):
            raise ValueError("an IPv6 address is written [address]:port")
        port_text = rest[1:]
    else:
        host, sep, port_text = a.rpartition(":")
        if not sep:
            raise ValueError("the address needs its port: host:port")
        if ":" in host:
            raise ValueError("an IPv6 address is written [address]:port")
    if lan_ip(host) is None:
        raise ValueError("%s is not an address on this network (private, link-local or loopback; a numeric "
                         "address, not a name): the LAN door is for this network only" % host[:64])
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise ValueError("the port must be a number from 1 to 65535")
    return host, int(port_text)


def door_url(addr: Any) -> str:
    """The URL a message to a peer's LAN door goes to. Raises ValueError."""
    host, port = split_address(addr)
    shown = "[%s]" % host if ":" in host else host
    return "http://%s:%d%s" % (shown, port, DOOR_PATH)


def lan_address_of(url: Any) -> str:
    """"host:port" when a gateway URL is a LAN door address, else ""."""
    from urllib.parse import urlparse
    try:
        u = urlparse(str(url or "").strip())
        if u.scheme != "http" or u.path != DOOR_PATH or u.port is None or lan_ip(u.hostname) is None:
            return ""
        return ("[%s]:%d" if ":" in u.hostname else "%s:%d") % (u.hostname, u.port)
    except ValueError:
        return ""


def candidates() -> list:
    """This machine's addresses on its networks, as the system gives them
    for its own name. Under airgap HOM3 looks up no name, not even this
    machine's own (the guard says no first): the list is empty, and the
    address is typed."""
    found = set()
    try:
        from app import egress_guard
        name = socket.gethostname()
        egress_guard.check_host(name, why="the LAN door's list of this machine's addresses")
        for info in socket.getaddrinfo(name, None):
            ip = lan_ip(info[4][0])
            if ip is not None and not ip.is_loopback:
                found.add(str(ip))
    except Exception:
        pass
    return sorted(found, key=lambda x: (":" in x, x))


# ---------------------------------------------------------------- settings
def _settings_path() -> Path:
    import app.config as app_config
    return Path(app_config.DATA_DIR) / SETTINGS_NAME


def load_settings() -> dict:
    out = {"open": False, "host": "", "port": DEFAULT_PORT}
    try:
        with open(_settings_path(), "r", encoding="ascii") as f:
            d = json.load(f)
        if isinstance(d, dict):
            out["open"] = bool(d.get("open"))
            out["host"] = str(d.get("host") or "")[:64]
            p = d.get("port")
            out["port"] = int(p) if isinstance(p, int) and 1 <= p <= 65535 else DEFAULT_PORT
    except (OSError, ValueError):
        pass
    return out


def _save_settings(d: dict) -> None:
    p = _settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(p) + ".tmp"
    with open(tmp, "w", encoding="ascii") as f:
        json.dump({"open": bool(d.get("open")), "host": str(d.get("host") or ""), "port": int(d.get("port") or 0)},
                  f, sort_keys=True)
    os.replace(tmp, p)


# ---------------------------------------------------------------- the door itself
def _airgap_on() -> bool:
    try:
        from app import sec_tools
        return bool(sec_tools.airgap_on())
    except Exception:
        return True                                # cannot tell: closed, not open


def _demo_on() -> bool:
    try:
        from app import demo_mode
        return bool(demo_mode.is_demo())
    except Exception:
        return False


def _rate_ok(src: str) -> bool:
    now = time.monotonic()
    if src not in _HITS and len(_HITS) >= MAX_SOURCES:   # never grows without bound
        for k in [k for k, v in _HITS.items() if not v or now - v[-1] > RATE_SECONDS]:
            _HITS.pop(k, None)
        if len(_HITS) >= MAX_SOURCES:
            return False
    q = _HITS[src]
    while q and now - q[0] > RATE_SECONDS:
        q.popleft()
    if len(q) >= RATE_CALLS:
        return False
    q.append(now)
    return True


def _header(scope: dict, name: bytes) -> str:
    for k, v in scope.get("headers") or []:
        if k.lower() == name:
            return v.decode("latin-1")
    return ""


async def _answer(send: Any, status: int, obj: Any) -> None:
    body = json.dumps(obj, default=str).encode("utf-8")
    await send({"type": "http.response.start", "status": int(status),
                "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store"),
                            (b"content-length", str(len(body)).encode("ascii"))]})
    await send({"type": "http.response.body", "body": body})


def _refused(why: str) -> None:
    with _LOCK:
        _S["refused"] += 1
        _S["last"] = why[:120]


async def door_app(scope: dict, receive: Any, send: Any) -> None:
    """The door: one path, one method, this network only; then the
    gateway's own function."""
    if scope.get("type") != "http":
        return
    src = (scope.get("client") or ("", 0))[0] or ""
    if not is_lan_source(src):
        _refused("a connection from outside this network")
        return await _answer(send, 403, {"detail": "this door takes messages from this network only"})
    if scope.get("path") != DOOR_PATH:
        _refused("another path")
        return await _answer(send, 404, {"detail": "this door has one path: " + DOOR_PATH})
    if scope.get("method") != "POST":
        _refused("another method")
        return await _answer(send, 405, {"detail": "this door takes POST only"})
    if _airgap_on():
        _refused("airgap is on")
        return await _answer(send, 503, {"detail": "this device is airgapped: it takes nothing now"})
    if _demo_on():
        _refused("demo mode")
        return await _answer(send, 503, {"detail": "this device is in demo mode: it takes nothing"})
    if not _header(scope, b"content-type").split(";")[0].strip().lower() == "application/json":
        _refused("not JSON")
        return await _answer(send, 415, {"detail": "a message is sent as application/json"})
    cl = _header(scope, b"content-length").strip()
    if cl and (not cl.isdigit() or int(cl) > MAX_BYTES):
        _refused("too large")
        return await _answer(send, 413, {"detail": "a message is at most %d bytes" % MAX_BYTES})
    if not _rate_ok(src):
        _refused("too many from one address")
        return await _answer(send, 429, {"detail": "too many requests from this address; wait a minute"})
    body, more = bytearray(), True
    while more:
        msg = await receive()
        if msg.get("type") == "http.disconnect":
            return
        body += msg.get("body") or b""
        if len(body) > MAX_BYTES:
            _refused("too large")
            return await _answer(send, 413, {"detail": "a message is at most %d bytes" % MAX_BYTES})
        more = bool(msg.get("more_body"))
    try:
        payload = json.loads(bytes(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        payload = None
    if not isinstance(payload, dict):
        _refused("not a JSON object")
        return await _answer(send, 400, {"detail": "the body is not a JSON object"})
    handler = _HANDLER
    if handler is None:
        _refused("not ready")
        return await _answer(send, 503, {"detail": "the message door is not ready"})
    request = types.SimpleNamespace(client=types.SimpleNamespace(host=src), headers={},
                                    url=types.SimpleNamespace(path=DOOR_PATH))
    try:
        out = await handler(request, payload)
    except Exception as exc:
        code = getattr(exc, "status_code", None)
        if isinstance(code, int):
            _refused("refused by the gateway's checks (%d)" % code)
            return await _answer(send, code, {"detail": getattr(exc, "detail", "") or "refused"})
        _refused("failed: " + type(exc).__name__)
        return await _answer(send, 500, {"detail": "the message could not be taken here"})
    with _LOCK:
        _S["taken"] += 1
    return await _answer(send, 200, out)


# ---------------------------------------------------------------- open and close
def _bind(host: str, port: int) -> socket.socket:
    ip = lan_ip(host)
    if ip is None:
        raise DoorError(400, "%s is not an address on this network (private, link-local or loopback): the LAN "
                             "door opens on this machine's LAN address only" % str(host)[:64])
    fam = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    sock = socket.socket(fam, socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((str(ip), int(port)))
        sock.listen(64)
        sock.setblocking(False)
    except OSError as exc:
        sock.close()
        raise DoorError(409, "the door cannot open at %s:%d: %s (is it an address of this machine, and is the port "
                             "free?)" % (ip, port, (exc.strerror or str(exc))[:120]))
    return sock


def _run(server: Any, sock: socket.socket) -> None:
    try:
        server.run(sockets=[sock])
    except BaseException as exc:                   # a server that stops is said on the page, never raised here
        with _LOCK:
            _S["error"] = "the door stopped: %s" % (str(exc)[:120] or type(exc).__name__)


def _start(host: str, port: int) -> None:
    import inspect
    import uvicorn
    sock = _bind(host, port)
    kw = dict(log_level="warning", access_log=False, lifespan="off", http="h11", loop="asyncio", ws="none",
              limit_concurrency=CONCURRENCY, timeout_keep_alive=KEEP_ALIVE_S, proxy_headers=False,
              server_header=False, date_header=False)
    if "timeout_graceful_shutdown" in inspect.signature(uvicorn.Config.__init__).parameters:
        kw["timeout_graceful_shutdown"] = 1        # a closing door waits for no slow sender
    cfg = uvicorn.Config(door_app, **kw)
    server = uvicorn.Server(cfg)
    th = threading.Thread(target=_run, args=(server, sock), name="hom3-lan-door", daemon=True)
    th.start()
    end = time.monotonic() + START_WAIT_S
    while time.monotonic() < end and th.is_alive() and not server.started:
        time.sleep(0.02)
    if not server.started:
        server.should_exit = True
        th.join(2.0)
        try:
            sock.close()
        except OSError:
            pass
        raise DoorError(500, _S.get("error") or "the door did not start in %d seconds" % START_WAIT_S)
    with _LOCK:
        _S.update({"server": server, "thread": th, "sock": sock, "host": str(lan_ip(host)), "port": int(port),
                   "since": int(time.time()), "error": "", "taken": 0, "refused": 0, "last": ""})


def _stop() -> None:
    with _LOCK:
        server, th, sock = _S["server"], _S["thread"], _S["sock"]
        _S.update({"server": None, "thread": None, "sock": None, "since": 0})
    if server is not None:
        server.should_exit = True
    if th is not None:
        th.join(3.0)
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass


def is_open() -> bool:
    with _LOCK:
        th = _S["thread"]
        return _S["server"] is not None and th is not None and th.is_alive()


def _entry(action: str, host: str, port: int) -> None:
    try:
        from app import ops_chain
        ops_chain.emit("lan_door/v1", {"action": action, "host": str(host), "port": int(port), "path": DOOR_PATH})
    except Exception:
        pass


def open_door(host: Any, port: Any = DEFAULT_PORT) -> dict:
    """Open the door at host:port (closing it first where it is open),
    remember it, and sign it into the logbook. Raises DoorError."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise DoorError(400, "the port must be a number")
    if not 1024 <= port <= 65535:
        raise DoorError(400, "the port must be from 1024 to 65535")
    if lan_ip(host) is None:
        raise DoorError(400, "%s is not an address on this network (private, link-local or loopback): the LAN "
                             "door opens on this machine's LAN address only" % str(host or "(none)")[:64])
    _stop()
    _start(str(host), port)
    _save_settings({"open": True, "host": _S["host"], "port": port})
    _entry("opened", _S["host"], port)
    return status()


def close_door() -> dict:
    """Close the door and remember it closed. Never waits on anything."""
    was = (_S["host"], _S["port"])
    running = is_open()
    _stop()
    s = load_settings()
    if s["open"] or running:
        _save_settings({"open": False, "host": s["host"] or was[0], "port": s["port"] or was[1]})
        _entry("closed", was[0] or s["host"], was[1] or s["port"])
    with _LOCK:
        _S["error"] = ""
    return status()


def stop() -> None:
    """HOM3 is shutting down: the door closes; it opens again at the next
    start if it was left open."""
    _stop()


def start_if_open() -> str:
    """At HOM3's start: open the door if the operator left it open."""
    s = load_settings()
    if not s["open"]:
        return "closed"
    try:
        _start(s["host"], s["port"])
        _entry("opened at start", s["host"], s["port"])
        return "open at %s:%d" % (s["host"], s["port"])
    except DoorError as exc:
        with _LOCK:
            _S["error"] = exc.detail
        return "left open, and could not open: " + exc.detail


def status() -> dict:
    """What the page shows about the door."""
    s = load_settings()
    on = is_open()
    with _LOCK:
        st = dict(_S)
    airgap = _airgap_on()
    host = st["host"] if on else (s["host"] or "")
    port = st["port"] if on else s["port"]
    url = ""
    if host:
        url = "http://%s:%d%s" % ("[%s]" % host if ":" in host else host, port, DOOR_PATH)
    out = {"ok": True, "open": on, "remembered_open": bool(s["open"]), "host": host, "port": port, "url": url,
           "since": st["since"] if on else 0, "taken": st["taken"] if on else 0,
           "refused": st["refused"] if on else 0, "last_refused": st["last"] if on else "",
           "error": st["error"], "airgap": airgap, "candidates": candidates(), "default_port": DEFAULT_PORT,
           "max_bytes": MAX_BYTES}
    if on:
        t = ("The LAN door is open at %s:%d. Devices on this network can send messages to %s (the gateway's own "
             "checks; sealed messages open only with this device's key). Since it opened: %d taken, %d refused."
             % (host, port, url, out["taken"], out["refused"]))
        if airgap:
            t += " Airgap is ON: it takes nothing until airgap is off."
    elif s["open"]:
        t = ("The LAN door was left open, and is not open now" + (": " + st["error"] if st["error"] else "") + ".")
    else:
        t = ("The LAN door is closed: no other device can reach HOM3 (it listens on 127.0.0.1 only). Open it to "
             "take messages from devices on this network.")
    out["text"] = t
    try:
        from app import db, peers, sealed_comms
        with db.connect() as conn:
            out["peers"] = [{"pubkey_hex": p["pubkey_hex"], "name": p["name"],
                             "lan": lan_address_of(sealed_comms.peer_url(p.get("notes")))}
                            for p in peers.list_peers(conn) if p.get("trust_level") != "revoked"]
    except Exception:
        out["peers"] = []
    return out
