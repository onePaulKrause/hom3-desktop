"""HOM3 overlay capability endpoint (v5a).

GET /api/caps -> device capability hint for the overlay loader.

Precedence on the Deck: hom3init/udev writes /etc/hom3/caps.json (or
/run/hom3/caps.json for volatile state) and this endpoint serves it
verbatim with source="hom3os". Off-Deck, a HOM3Deck UA token yields a
minimal deck hint; otherwise {"source": "none"} and the client heuristics
stand. The OS-side writer is specced as its own shipment next hom3os
session (operator Q10).

Privacy invariants: response is Cache-Control: no-store (no cached
detection, per Overwatch ruling), nothing is logged, nothing is stored,
no cookies are read or set. The user agent is inspected in-memory only.
"""

import json
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()

CAPS_PATHS = ("/run/hom3/caps.json", "/etc/hom3/caps.json")


@router.get("/api/caps")
async def get_caps(request: Request) -> JSONResponse:
    payload = {"source": "none"}

    for path in CAPS_PATHS:
        try:
            if os.path.isfile(path):
                with open(path, "r", encoding="ascii", errors="replace") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    data["source"] = "hom3os"
                    payload = data
                    break
        except Exception:
            # Malformed or unreadable caps file: fall through, never 500.
            continue

    if payload["source"] == "none":
        ua = request.headers.get("user-agent", "")
        if "HOM3Deck" in ua:
            payload = {
                "source": "ua",
                "deck": True,
                "touch": True,
                "physkbd": False,
            }

    return JSONResponse(payload, headers={"Cache-Control": "no-store"})
