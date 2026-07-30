"""
Bitcoin P2P wire protocol — native pure-Python (Neutrino N1).

The transport layer for the watch-only Neutrino client: TCP to Bitcoin
nodes, the version/verack handshake, and serialization for the messages the
light client needs (getheaders/headers, getcfheaders/cfheaders,
getcfilters/cfilter, getdata/block, ping/pong, inv).

No keys, no signing, no spending -- watch-only. This module is pure wire
protocol + the message codecs; verification (PoW, checkpoints, cfheader
commitments) lives in bitcoin_neutrino. Pure-Python, no dependency
(operator's pick): no-dep + fully auditable.

Mainnet magic + DNS seeds bundled. The sandbox has no network/peer, so the
codecs are unit-tested against fixtures; the live socket round-trip
verifies on the operator's box.
"""
from __future__ import annotations

import hashlib
import socket
import struct
import time
from dataclasses import dataclass, field


# Bitcoin mainnet
MAGIC_MAINNET = 0xD9B4BEF9
DEFAULT_PORT = 8333
PROTOCOL_VERSION = 70016          # supports compact filters (BIP157/158)
SERVICE_NODE_COMPACT_FILTERS = 1 << 6   # NODE_COMPACT_FILTERS (BIP157)
USER_AGENT = b"/HOME-neutrino:0.1/"

# DNS seeds for peer discovery (operator's box resolves these).
DNS_SEEDS_MAINNET = (
    "seed.bitcoin.sipa.be",
    "dnsseed.bluematt.me",
    "seed.bitcoinstats.com",
    "seed.bitcoin.jonasschnelli.ch",
    "seed.btc.petertodd.org",
)


def dsha256(b: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


# ---- varint / varstr codecs ----

def encode_varint(n: int) -> bytes:
    if n < 0xFD:
        return struct.pack("<B", n)
    if n <= 0xFFFF:
        return b"\xfd" + struct.pack("<H", n)
    if n <= 0xFFFFFFFF:
        return b"\xfe" + struct.pack("<I", n)
    return b"\xff" + struct.pack("<Q", n)


def read_varint(data: bytes, offset: int = 0) -> tuple[int, int]:
    """Return (value, new_offset)."""
    first = data[offset]
    if first < 0xFD:
        return first, offset + 1
    if first == 0xFD:
        return struct.unpack_from("<H", data, offset + 1)[0], offset + 3
    if first == 0xFE:
        return struct.unpack_from("<I", data, offset + 1)[0], offset + 5
    return struct.unpack_from("<Q", data, offset + 1)[0], offset + 9


def encode_varstr(b: bytes) -> bytes:
    return encode_varint(len(b)) + b


# ---- message envelope ----

def build_message(command: str, payload: bytes, magic: int = MAGIC_MAINNET) -> bytes:
    """Wrap a payload in the Bitcoin P2P message header."""
    cmd = command.encode("ascii")
    if len(cmd) > 12:
        raise ValueError("command too long")
    cmd_padded = cmd + b"\x00" * (12 - len(cmd))
    checksum = dsha256(payload)[:4]
    return (struct.pack("<I", magic) + cmd_padded
            + struct.pack("<I", len(payload)) + checksum + payload)


@dataclass
class P2PMessage:
    command: str
    payload: bytes


def parse_message(buf: bytes, magic: int = MAGIC_MAINNET) -> tuple[P2PMessage | None, bytes]:
    """Parse one message from the front of buf. Returns (msg|None, remaining).
    None if not enough bytes yet (caller reads more). Raises on bad magic or
    checksum mismatch (a corrupt/hostile peer)."""
    if len(buf) < 24:
        return None, buf
    msg_magic, = struct.unpack_from("<I", buf, 0)
    if msg_magic != magic:
        raise ValueError(f"bad network magic {msg_magic:#x}")
    command = buf[4:16].rstrip(b"\x00").decode("ascii", errors="replace")
    length, = struct.unpack_from("<I", buf, 16)
    checksum = buf[20:24]
    if len(buf) < 24 + length:
        return None, buf  # need more bytes
    payload = buf[24:24 + length]
    if dsha256(payload)[:4] != checksum:
        raise ValueError(f"checksum mismatch on {command!r}")
    return P2PMessage(command, payload), buf[24 + length:]


# ---- version / verack handshake ----

def _net_addr(services: int, ip: str, port: int) -> bytes:
    # 8 services + 16 IP (IPv4-mapped) + 2 port (big-endian)
    try:
        packed = socket.inet_pton(socket.AF_INET, ip)
        ip16 = b"\x00" * 10 + b"\xff\xff" + packed
    except OSError:
        ip16 = b"\x00" * 16
    return struct.pack("<Q", services) + ip16 + struct.pack(">H", port)


def build_version(peer_ip: str, peer_port: int,
                  services: int = SERVICE_NODE_COMPACT_FILTERS) -> bytes:
    """version message. We advertise wanting compact filters."""
    payload = b""
    payload += struct.pack("<i", PROTOCOL_VERSION)
    payload += struct.pack("<Q", services)
    payload += struct.pack("<q", int(time.time()))
    payload += _net_addr(0, peer_ip, peer_port)          # addr_recv
    payload += _net_addr(services, "0.0.0.0", 0)          # addr_from
    payload += struct.pack("<Q", int.from_bytes(hashlib.sha256(
        str(time.time()).encode()).digest()[:8], "little"))  # nonce
    payload += encode_varstr(USER_AGENT)
    payload += struct.pack("<i", 0)                       # start_height
    payload += struct.pack("<?", False)                   # relay = false (we don't want tx flood)
    return build_message("version", payload)


def parse_version(payload: bytes) -> dict:
    """Parse a peer's version to confirm it serves compact filters."""
    ver, = struct.unpack_from("<i", payload, 0)
    services, = struct.unpack_from("<Q", payload, 4)
    return {
        "version": ver,
        "services": services,
        "serves_compact_filters": bool(services & SERVICE_NODE_COMPACT_FILTERS),
    }


# ---- getheaders / headers (BIP) ----

def build_getheaders(block_locator_hashes: list[bytes],
                     hash_stop: bytes = b"\x00" * 32) -> bytes:
    payload = struct.pack("<I", PROTOCOL_VERSION)
    payload += encode_varint(len(block_locator_hashes))
    for h in block_locator_hashes:
        payload += h           # 32 bytes, internal byte order
    payload += hash_stop
    return build_message("getheaders", payload)


@dataclass
class BlockHeader:
    version: int
    prev_hash: bytes      # internal byte order (little-endian display reversed)
    merkle_root: bytes
    timestamp: int
    bits: int
    nonce: int
    raw: bytes = b""

    def hash(self) -> bytes:
        return dsha256(self.raw[:80])

    def hash_hex(self) -> str:
        return self.hash()[::-1].hex()


def parse_headers(payload: bytes) -> list[BlockHeader]:
    """Parse a headers message: varint count, then 80-byte headers each
    followed by a varint tx count (0 for headers msg)."""
    count, off = read_varint(payload, 0)
    out = []
    for _ in range(count):
        raw = payload[off:off + 80]
        if len(raw) < 80:
            break
        version, = struct.unpack_from("<i", raw, 0)
        prev_hash = raw[4:36]
        merkle_root = raw[36:68]
        timestamp, bits, nonce = struct.unpack_from("<III", raw, 68)
        out.append(BlockHeader(version, prev_hash, merkle_root, timestamp,
                               bits, nonce, raw=raw))
        off += 80
        _txcount, off = read_varint(payload, off)  # 0 in headers msgs
    return out


# ---- BIP157 compact filter messages ----

def build_getcfheaders(filter_type: int, start_height: int, stop_hash: bytes) -> bytes:
    payload = struct.pack("<B", filter_type)
    payload += struct.pack("<I", start_height)
    payload += stop_hash
    return build_message("getcfheaders", payload)


def parse_cfheaders(payload: bytes) -> dict:
    filter_type = payload[0]
    stop_hash = payload[1:33]
    prev_filter_header = payload[33:65]
    count, off = read_varint(payload, 65)
    hashes = []
    for _ in range(count):
        hashes.append(payload[off:off + 32])
        off += 32
    return {"filter_type": filter_type, "stop_hash": stop_hash,
            "prev_filter_header": prev_filter_header, "filter_hashes": hashes}


def build_getcfilters(filter_type: int, start_height: int, stop_hash: bytes) -> bytes:
    payload = struct.pack("<B", filter_type)
    payload += struct.pack("<I", start_height)
    payload += stop_hash
    return build_message("getcfilters", payload)


def parse_cfilter(payload: bytes) -> dict:
    filter_type = payload[0]
    block_hash = payload[1:33]
    flen, off = read_varint(payload, 33)
    filter_bytes = payload[off:off + flen]
    return {"filter_type": filter_type, "block_hash": block_hash,
            "filter_bytes": filter_bytes}


# ---- getdata / block (matched-block pull) ----

INV_BLOCK = 2

def build_getdata_block(block_hash: bytes) -> bytes:
    payload = encode_varint(1)
    payload += struct.pack("<I", INV_BLOCK) + block_hash
    return build_message("getdata", payload)


# ---- ping / pong ----

def build_pong(nonce_payload: bytes) -> bytes:
    return build_message("pong", nonce_payload)


# ---- filter header commitment (BIP157) ----

def filter_header(filter_bytes: bytes, prev_filter_header: bytes) -> bytes:
    """BIP157 filter header = dsha256(dsha256(filter) || prev_filter_header).
    The cfheader chain commits each filter to the prior header -- this is
    what catches a peer serving a forged filter (its computed header won't
    match the committed cfheader chain)."""
    filter_hash = dsha256(filter_bytes)
    return dsha256(filter_hash + prev_filter_header)


# ---- live connection (verifies on operator's box; sandbox has no peer) ----

@dataclass
class PeerConnection:
    """A live TCP connection to a Bitcoin peer. Thin synchronous socket
    wrapper; the Neutrino client drives the message flow. Not exercised in
    the sandbox (no network); validated on the operator's box.

    home2r: optional Tor (SOCKS5) connect, off by default. Tor gives
    IP-level privacy AND peer diversity (peers from diverse exit nodes makes
    a colluding peer set harder -- the second reason Overwatch wanted the
    toggle, beyond privacy)."""
    host: str
    port: int = DEFAULT_PORT
    timeout: float = 15.0
    use_tor: bool = False                      # off by default
    tor_socks: tuple[str, int] = ("127.0.0.1", 9050)
    sock: socket.socket | None = field(default=None, repr=False)
    _buf: bytes = field(default=b"", repr=False)

    def connect(self) -> None:
        if self.use_tor:
            self.sock = self._connect_via_tor()
        else:
            self.sock = socket.create_connection((self.host, self.port), self.timeout)

    def _connect_via_tor(self) -> socket.socket:
        """SOCKS5 connect through a local Tor proxy (default 127.0.0.1:9050).
        Minimal SOCKS5 (no auth, CONNECT to host:port). Pure-Python, no dep."""
        s = socket.create_connection(self.tor_socks, self.timeout)
        # greeting: version 5, 1 method, no-auth (0x00)
        s.sendall(b"\x05\x01\x00")
        resp = s.recv(2)
        if resp != b"\x05\x00":
            s.close()
            raise RuntimeError("SOCKS5 no-auth not accepted by Tor proxy")
        # CONNECT (0x01) to domain/ip:port
        try:
            socket.inet_pton(socket.AF_INET, self.host)
            atyp = b"\x01"
            addr = socket.inet_pton(socket.AF_INET, self.host)
        except OSError:
            atyp = b"\x03"
            host_b = self.host.encode("idna")
            addr = bytes([len(host_b)]) + host_b
        req = b"\x05\x01\x00" + atyp + addr + struct.pack(">H", self.port)
        s.sendall(req)
        rep = s.recv(4)
        if len(rep) < 2 or rep[1] != 0x00:
            s.close()
            raise RuntimeError(f"SOCKS5 connect failed (rep={rep[1] if len(rep)>1 else '?'})")
        # drain bound addr
        if len(rep) >= 4:
            atyp_r = rep[3]
            if atyp_r == 0x01:
                s.recv(4 + 2)
            elif atyp_r == 0x03:
                ln = s.recv(1)[0]; s.recv(ln + 2)
            elif atyp_r == 0x04:
                s.recv(16 + 2)
        return s

    def send(self, msg_bytes: bytes) -> None:
        if self.sock is None:
            raise RuntimeError("not connected")
        self.sock.sendall(msg_bytes)

    def recv_message(self) -> P2PMessage | None:
        """Read one message (blocking up to timeout). Returns None on EOF."""
        while True:
            try:
                msg, self._buf = parse_message(self._buf)
            except ValueError:
                raise
            if msg is not None:
                return msg
            if self.sock is None:
                return None
            chunk = self.sock.recv(65536)
            if not chunk:
                return None
            self._buf += chunk

    def handshake(self) -> dict:
        """version/verack. Returns the peer's parsed version. Raises if the
        peer doesn't serve compact filters (we need BIP157)."""
        self.connect()
        self.send(build_version(self.host, self.port))
        peer_version = None
        got_verack = False
        for _ in range(10):
            msg = self.recv_message()
            if msg is None:
                break
            if msg.command == "version":
                peer_version = parse_version(msg.payload)
                self.send(build_message("verack", b""))
            elif msg.command == "verack":
                got_verack = True
            elif msg.command == "ping":
                self.send(build_pong(msg.payload))
            if peer_version and got_verack:
                break
        if not peer_version:
            raise RuntimeError("no version from peer")
        if not peer_version["serves_compact_filters"]:
            raise RuntimeError("peer does not serve NODE_COMPACT_FILTERS (BIP157)")
        return peer_version

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


def discover_peers(max_peers: int = 8) -> list[str]:
    """Resolve DNS seeds to candidate peer IPs (operator's box does DNS)."""
    ips: list[str] = []
    for seed in DNS_SEEDS_MAINNET:
        try:
            for info in socket.getaddrinfo(seed, DEFAULT_PORT, socket.AF_INET,
                                           socket.SOCK_STREAM):
                ip = info[4][0]
                if ip not in ips:
                    ips.append(ip)
                if len(ips) >= max_peers:
                    return ips
        except (socket.gaierror, OSError):
            continue
    return ips
