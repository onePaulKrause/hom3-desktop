"""
app.mesh_vendor -- pinned, vendored third-party artifacts for the LEAN LoRa
transport (Overwatch dependency ruling: pyserial + official Meshtastic
protobufs ONLY; no full meshtastic lib, no bleak, no pypubsub, no MQTT).

Nothing here is a runtime dependency of the tree. The LoRa transport
(app/mesh.py :: _MeshtasticLink) imports from here LAZILY; if the vendored
protobufs and pyserial are absent, the transport is inert (is_available()
False) and HOM3 runs normally with no radio.

See README_LEAN_LORA.md for the bench vendoring + install steps and
DEPENDENCY_AUDIT.md for the four-question dependency policy.
"""

# v6j: the generated *_pb2.py files import each other as
# `from meshtastic import ...`, which only resolves if THIS directory is on
# sys.path. The vendoring script used to write this line itself -- which
# meant every subsequent zip overwrote it and silently broke the link
# (observed on H2 after v6f-v6i). It lives in the shipped file now, so
# vendoring and updating cannot fight each other. Harmless when no
# protobufs are vendored: it just adds an ordinary directory to the path.
import os as _os
import sys as _sys

_here = _os.path.dirname(_os.path.abspath(__file__))
if _here not in _sys.path:
    _sys.path.insert(0, _here)
