"""
meshtastic_wire -- HOM3's own reader and writer for what it exchanges with a
radio that runs Meshtastic firmware, over the device's stream API.

Written for HOM3 from the published layout of that API: the frame header,
and the field numbers and types of the few messages below. It holds no code
from the Meshtastic project and needs no protobuf package and no generated
files: the encoding is the Protocol Buffers wire format, which is small
enough to read and write here.

What HOM3 sends (a ToRadio):
    want_config_id                     field 3, a number
    packet                             field 1, a MeshPacket:
        to                             field 2, 32 bits fixed
        decoded                        field 4, a Data:
            portnum                    field 1, a number (PRIVATE_APP = 256)
            payload                    field 2, bytes
        id                             field 6, 32 bits fixed

What HOM3 reads (a FromRadio):
    id                                 field 1
    packet                             field 2, a MeshPacket: from (1), to (2),
                                       channel (3), decoded (4) or encrypted
                                       (5), id (6), rx_snr (8, a float),
                                       rx_rssi (12, signed)
    my_info.my_node_num                field 3, then field 1
    config.network.wifi_enabled        field 5, then 4, then 1
    config.lora.region                 field 5, then 6, then 7
    config_complete_id                 field 7
    moduleConfig.mqtt.enabled          field 9, then 1, then 1
    metadata.firmware_version          field 13, then field 1 (text)
Every other field is skipped unread. FromRadio, MeshPacket, Config and
ModuleConfig each carry one of several things at a time: where a body holds
more than one, the last wins, as in any Protocol Buffers reader.

A body is read only if every part of it that HOM3 looks into is well-formed:
one that is cut short, carries a length that runs past its end, a field key
that does not fit 32 bits, field number 0, text that is not UTF-8, or a wire
type this module does not read (groups) raises WireError, and app/mesh.py
drops that frame. Nothing here opens a port, keeps state or trusts what it
reads: app/mesh.py frames and unframes, and hands payloads up to be
verified. ASCII-only.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

MAGIC = bytes((0x94, 0xC3))      # every frame starts with these two bytes
MAX_FRAME = 512                  # the largest body a frame carries
BROADCAST = 0xFFFFFFFF           # MeshPacket.to: every node
PRIVATE_APP = 256                # the port for an application's own bytes

# the wire types of the Protocol Buffers encoding
_VARINT, _I64, _LEN, _I32 = 0, 1, 2, 5
_MASK64 = (1 << 64) - 1
_MASK32 = (1 << 32) - 1


class WireError(ValueError):
    """A body that is not well-formed, or holds what this module does not read."""


# --------------------------------------------------------------------------- writing

def _varint(n: int) -> bytes:
    if n < 0:
        n += 1 << 64             # a negative number is written as its 64-bit two's complement
    if not 0 <= n <= _MASK64:
        raise WireError("a number that does not fit 64 bits")
    out = bytearray()
    while True:
        low = n & 0x7F
        n >>= 7
        if n:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


def _key(number: int, wire_type: int) -> bytes:
    return _varint((number << 3) | wire_type)


def _len_field(number: int, body: bytes) -> bytes:
    return _key(number, _LEN) + _varint(len(body)) + body


def _fixed32_field(number: int, value: int) -> bytes:
    return _key(number, _I32) + struct.pack("<I", value & _MASK32)


def to_radio_want_config(nonce: int) -> bytes:
    """The ToRadio that asks the radio for its settings. It answers with
    them and then with config_complete_id set to the same number."""
    return _key(3, _VARINT) + _varint(nonce & _MASK32)


def to_radio_packet(*, to: int, packet_id: int, portnum: int, payload: bytes) -> bytes:
    """The ToRadio that hands the radio one packet to send: `payload` on
    port `portnum`, addressed to node `to` (BROADCAST for every node). A
    field whose value is zero or empty is left out, as the format has it."""
    data = b""
    if portnum:
        data += _key(1, _VARINT) + _varint(portnum)
    if payload:
        data += _len_field(2, bytes(payload))
    packet = b""
    if to & _MASK32:
        packet += _fixed32_field(2, to)
    packet += _len_field(4, data)
    if packet_id & _MASK32:
        packet += _fixed32_field(6, packet_id)
    return _len_field(1, packet)


# --------------------------------------------------------------------------- reading

def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    for _ in range(10):
        if pos >= len(buf):
            raise WireError("cut short inside a number")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result & _MASK64, pos
        shift += 7
    raise WireError("a number longer than ten bytes")


def fields(buf: bytes):
    """Each field of one message body, in order, as (number, wire type,
    value): an unsigned int for a number or a fixed-width value, bytes for
    a length-delimited one."""
    pos, end = 0, len(buf)
    while pos < end:
        key, pos = _read_varint(buf, pos)
        if key > _MASK32:
            raise WireError("a field key that does not fit 32 bits")
        number, wire_type = key >> 3, key & 7
        if number == 0:
            raise WireError("field number 0")
        if wire_type == _VARINT:
            value, pos = _read_varint(buf, pos)
        elif wire_type == _LEN:
            size, pos = _read_varint(buf, pos)
            if size > end - pos:
                raise WireError("a length that runs past the end")
            value = bytes(buf[pos:pos + size])
            pos += size
        elif wire_type == _I32:
            if pos + 4 > end:
                raise WireError("cut short inside a 32-bit value")
            value = int.from_bytes(buf[pos:pos + 4], "little")
            pos += 4
        elif wire_type == _I64:
            if pos + 8 > end:
                raise WireError("cut short inside a 64-bit value")
            value = int.from_bytes(buf[pos:pos + 8], "little")
            pos += 8
        else:
            raise WireError("wire type %d is not read here" % wire_type)
        yield number, wire_type, value


def _int32(value: int) -> int:
    value &= _MASK32
    return value - (1 << 32) if value & 0x80000000 else value


def _float32(value: int) -> float:
    return struct.unpack("<f", struct.pack("<I", value & _MASK32))[0]


def _one_of(body: bytes, members: dict) -> tuple[int, object, list]:
    """Read a body that carries one of `members` (field number -> wire
    type). Returns (the member that is set or 0, its value, the other
    fields). The last member present wins; a member that is a message and
    comes twice in a row is one message (the second read on from the
    first). A member sent with another wire type is not that member."""
    which, value, rest = 0, None, []
    for number, wire_type, v in fields(body):
        if members.get(number) == wire_type:
            if wire_type == _LEN and number == which:
                value = value + v
            else:
                which, value = number, v
        else:
            rest.append((number, wire_type, v))
    return which, value, rest


@dataclass
class Packet:
    """What HOM3 reads of a MeshPacket."""
    sender: int = 0              # the node it came from ("from")
    to: int = 0
    channel: int = 0
    id: int = 0
    decoded: bool = False        # it carries readable Data, not an encrypted blob
    portnum: int = 0
    payload: bytes = b""
    rx_rssi: int = 0
    rx_snr: float = 0.0


@dataclass
class FromRadio:
    """What HOM3 reads of one FromRadio. A field stays None when the frame
    does not carry it."""
    id: int = 0
    variant: int = 0             # the field number of the one thing it carries (0: none HOM3 knows)
    packet: Packet | None = None
    my_node_num: int | None = None
    firmware_version: str | None = None
    lora_region: int | None = None
    wifi_enabled: bool | None = None
    mqtt_enabled: bool | None = None
    config_complete_id: int | None = None


_PACKET_KINDS = {4: _LEN, 5: _LEN}                       # decoded, encrypted
_CONFIG_KINDS = {n: _LEN for n in range(1, 11)}          # device .. ; network is 4, lora is 6
_MODULE_KINDS = {n: _LEN for n in range(1, 14)}          # mqtt is 1
_FROM_RADIO_KINDS = {n: _LEN for n in range(2, 18)}      # packet (2) .. ; two are plain numbers:
_FROM_RADIO_KINDS[7] = _VARINT                           # config_complete_id
_FROM_RADIO_KINDS[8] = _VARINT                           # rebooted


def _packet(body: bytes) -> Packet:
    p = Packet()
    which, value, rest = _one_of(body, _PACKET_KINDS)
    for number, wire_type, v in rest:
        if number == 1 and wire_type == _I32:
            p.sender = v
        elif number == 2 and wire_type == _I32:
            p.to = v
        elif number == 3 and wire_type == _VARINT:
            p.channel = v & _MASK32
        elif number == 6 and wire_type == _I32:
            p.id = v
        elif number == 8 and wire_type == _I32:
            p.rx_snr = _float32(v)
        elif number == 12 and wire_type == _VARINT:
            p.rx_rssi = _int32(v)
    if which == 4:
        p.decoded = True
        for number, wire_type, v in fields(value):
            if number == 1 and wire_type == _VARINT:
                p.portnum = _int32(v)
            elif number == 2 and wire_type == _LEN:
                p.payload = v
    return p


# The length-delimited fields HOM3 looks inside, per message: a body is read
# only if every one of them is well-formed, including one that a later field
# of the same body replaces. Text that HOM3 reads must be UTF-8.
_INSIDE = {
    "from_radio": {2: "packet", 3: "leaf", 5: "config", 9: "module", 13: "metadata"},
    "packet": {4: "leaf"},               # decoded
    "config": {4: "leaf", 6: "leaf"},    # network, lora
    "module": {1: "leaf"},               # mqtt
    "metadata": {},
    "leaf": {},
}
_TEXT = {("metadata", 1)}                # firmware_version


def _text(value: bytes) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        raise WireError("text that is not UTF-8") from None


def _check(body: bytes, kind: str) -> None:
    inside = _INSIDE[kind]
    for number, wire_type, value in fields(body):
        if wire_type != _LEN:
            continue
        if number in inside:
            _check(value, inside[number])
        elif (kind, number) in _TEXT:
            _text(value)


def _first(body: bytes, number: int, wire_type: int, default):
    """The value of one plain field of a message (the last one sent)."""
    found = default
    for n, wt, v in fields(body):
        if n == number and wt == wire_type:
            found = v
    return found


def parse_from_radio(body: bytes) -> FromRadio:
    """Read one FromRadio body (a frame without its four-byte header)."""
    body = bytes(body)
    _check(body, "from_radio")
    out = FromRadio()
    which, value, rest = _one_of(body, _FROM_RADIO_KINDS)
    for number, wire_type, v in rest:
        if number == 1 and wire_type == _VARINT:
            out.id = v & _MASK32
    out.variant = which
    if which == 2:
        out.packet = _packet(value)
    elif which == 3:
        out.my_node_num = _first(value, 1, _VARINT, 0) & _MASK32
    elif which == 5:
        part, inner, _ = _one_of(value, _CONFIG_KINDS)
        if part == 6:
            out.lora_region = _int32(_first(inner, 7, _VARINT, 0))
        elif part == 4:
            out.wifi_enabled = bool(_first(inner, 1, _VARINT, 0))
    elif which == 7:
        out.config_complete_id = value & _MASK32
    elif which == 9:
        part, inner, _ = _one_of(value, _MODULE_KINDS)
        if part == 1:
            out.mqtt_enabled = bool(_first(inner, 1, _VARINT, 0))
    elif which == 13:
        out.firmware_version = _text(_first(value, 1, _LEN, b""))
    return out
