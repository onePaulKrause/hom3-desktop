"""campaigns (homev2j) — the marketing workstation registry.

Harry's flow: ideate -> plan -> create -> schedule -> manage. This module
holds clients + campaigns (plain JSON registry, exportable, no lock-in)
and drives ideation/planning through the SAME model_router office role
the rest of the house uses — Claude, OpenClaw gateway, local model:
whatever the operator bound. Plans are drafts; publishing stays behind
the social gate ceremony. Prepare freely, commit through the gate.
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

_FILE = Path(__file__).resolve().parent.parent / "data" / "campaigns.json"


def _load() -> dict:
    try:
        return json.loads(_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"clients": []}


def _save(d: dict) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    _FILE.write_text(json.dumps(d, indent=1), encoding="utf-8")


def list_clients() -> list[dict]:
    return _load()["clients"]


def add_client(name: str, notes: str = "") -> dict:
    d = _load()
    c = {"id": uuid.uuid4().hex[:8], "name": name.strip()[:80],
         "notes": notes.strip()[:2000], "created": int(time.time()),
         "campaigns": []}
    d["clients"].append(c)
    _save(d)
    return c


def add_campaign(client_id: str, title: str, goal: str = "") -> dict:
    d = _load()
    for c in d["clients"]:
        if c["id"] == client_id:
            camp = {"id": uuid.uuid4().hex[:8], "title": title.strip()[:120],
                    "goal": goal.strip()[:2000], "plan": "", "ideas": "",
                    "created": int(time.time())}
            c["campaigns"].append(camp)
            _save(d)
            return camp
    raise RuntimeError("client not found")


def _campaign(d: dict, client_id: str, campaign_id: str) -> dict:
    for c in d["clients"]:
        if c["id"] == client_id:
            for k in c["campaigns"]:
                if k["id"] == campaign_id:
                    return k
    raise RuntimeError("campaign not found")


def draft(client_id: str, campaign_id: str, what: str) -> dict:
    """Ideate ('ideas') or plan ('plan') via the office model role."""
    d = _load()
    camp = _campaign(d, client_id, campaign_id)
    client = next(c for c in d["clients"] if c["id"] == client_id)
    if what not in ("ideas", "plan"):
        raise RuntimeError("what must be 'ideas' or 'plan'")
    if what == "ideas":
        prompt = (f"You are a senior social media strategist. Client: "
                  f"{client['name']}. Notes: {client['notes']}\nCampaign: "
                  f"{camp['title']}. Goal: {camp['goal']}\n\nGenerate 10 "
                  f"sharp, distinct content ideas (organic posts; mix of "
                  f"formats — short video, carousel, single image, text). "
                  f"One line each: hook + format + platform fit.")
    else:
        prompt = (f"You are a senior social media strategist. Client: "
                  f"{client['name']}. Notes: {client['notes']}\nCampaign: "
                  f"{camp['title']}. Goal: {camp['goal']}\nIdeas so far:\n"
                  f"{camp['ideas'] or '(none yet)'}\n\nWrite a 4-week "
                  f"posting plan: cadence per platform, content pillars, "
                  f"what to film/edit each week, and a simple ads note "
                  f"(audience + budget split) the team can execute.")
    from app import model_router
    text = str(model_router.generate("office", prompt,
                                     max_tokens=1400, timeout=300))
    camp[what] = text[:20000]
    _save(d)
    return {"ok": True, what: camp[what]}
