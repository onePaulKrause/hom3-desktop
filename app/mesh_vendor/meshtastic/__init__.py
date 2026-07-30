"""
Vendored Meshtastic protobufs -- LEAN LoRa transport.

This package is intentionally EMPTY in the shipped tree. The two generated
modules the transport needs:

    mesh_pb2.py        (ToRadio, FromRadio, MeshPacket, Data)
    portnums_pb2.py    (PortNum, incl. PRIVATE_APP)

are GENERATED AND VENDORED HERE AT BENCH from the official Meshtastic .proto
definitions, pinned to the exact tag matching the firmware on the device.
See ../README_LEAN_LORA.md for the protoc command and version pins.

Until they are vendored, `from app.mesh_vendor.meshtastic import mesh_pb2,
portnums_pb2` raises ImportError, _MeshtasticLink.open() returns False, and
the LoRa transport stays inert. That is the intended shipped state: code in
hand, nothing live, nothing depended on.
"""
