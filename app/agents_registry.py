"""
agents_registry: named agents, custom teams, context assignments (v4g).

The operator specs an agent -- name it, pick its model (local / cloud /
custom endpoint), write its system prompt, grant its tools -- spawns
it, and adds it to teams. Teams are ordered rosters with a lead.
Assignments bind a team or single agent to a CONTEXT ("default",
"tab:projects", "tab:research", "project:<id>", or any custom key), and
any run-site resolves its context to concrete agent specs through
resolve(). Unlimited agents and teams -- counts are not a limit here;
only value lengths are sanitized.

Storage: data/agents.json, operator-private sidecar, atomic writes,
str/int payloads only (temperature stored as temp_e2 centi-units per
the no-floats discipline). Seeds a small starter roster ONLY when the
file does not exist; operator data is never overwritten.

ASCII-only. Stdlib only. Soli Deo Gloria.
"""
from __future__ import annotations

import json
import os
import time

PATH = os.environ.get("HOM3_AGENTS", os.path.join("data", "agents.json"))

KNOWN_TOOLS = ("web", "files", "shell", "code_exec", "search_local",
               "helm", "library", "comms", "solana_paper", "calendar")

MODELS = ("local", "cloud")   # plus any custom string with endpoint

_COLORS = ("#d9a441", "#5da9e0", "#6fd0a8", "#e2685f", "#b98ad4",
           "#e0b35d", "#7fc4e8", "#9ad06f")


def _now() -> int:
    return int(time.time())


def _slug(s: str) -> str:
    out = "".join(c if (c.isalnum() or c in "-_") else "-"
                  for c in str(s).lower()).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return out[:32] or "agent"


def _load() -> dict:
    try:
        with open(PATH, "r", encoding="ascii") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d.setdefault("agents", {})
            d.setdefault("teams", {})
            d.setdefault("assignments", {})
            return d
    except FileNotFoundError:
        return _seed()
    except Exception:
        pass
    return {"agents": {}, "teams": {}, "assignments": {}}


def _save(d: dict) -> None:
    os.makedirs(os.path.dirname(PATH) or ".", exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="ascii") as f:
        json.dump(d, f, ensure_ascii=True, separators=(",", ":"),
                  sort_keys=True)
    os.replace(tmp, PATH)


def _seed() -> dict:
    """First-run starter roster. Only when data/agents.json is absent."""
    d = {"agents": {}, "teams": {}, "assignments": {}}
    fm = _mk_agent(d, {"name": "firstmate", "role": "general counsel",
                       "model": "cloud",
                       "system": "You are the first mate: direct,"
                                 " terse, sovereign-minded.",
                       "tools": ["web", "files", "search_local"]})
    bd = _mk_agent(d, {"name": "builder", "role": "build agent",
                       "model": "cloud",
                       "system": "You build. Working code over"
                                 " analysis; artifacts over talk.",
                       "tools": ["files", "shell", "code_exec"]})
    ds = _mk_agent(d, {"name": "designer", "role": "design agent",
                       "model": "local",
                       "system": "You design. Bold, native, one"
                                 " strong concept per screen.",
                       "tools": ["files", "library"]})
    t = _mk_team(d, {"name": "bridge",
                     "members": [fm["id"], bd["id"], ds["id"]],
                     "lead": fm["id"]})
    d["assignments"]["default"] = "team:" + t["id"]
    _save(d)
    return d


# --------------------------------------------------------------------
# agents
# --------------------------------------------------------------------

def _clean_tools(tools) -> list:
    out = []
    if not isinstance(tools, (list, tuple)):
        return out
    for t in tools[:64]:
        tok = _slug(t)[:24]
        if tok and tok not in out:
            out.append(tok)
    return out


def _mk_agent(d: dict, spec: dict) -> dict:
    name = str(spec.get("name", "")).strip()[:48] or "agent"
    base = _slug(name)
    aid = base
    n = 2
    while aid in d["agents"]:
        aid = "%s-%d" % (base, n)
        n += 1
    try:
        temp_e2 = int(spec.get("temp_e2", 70))
    except Exception:
        temp_e2 = 70
    agent = {
        "id": aid,
        "name": name,
        "role": str(spec.get("role", ""))[:64],
        "model": str(spec.get("model", "local"))[:48] or "local",
        "endpoint": str(spec.get("endpoint", ""))[:200],
        "system": str(spec.get("system", ""))[:4000],
        "tools": _clean_tools(spec.get("tools", [])),
        "temp_e2": max(0, min(temp_e2, 200)),
        "color": spec.get("color") if str(spec.get("color", ""))
        .startswith("#") else _COLORS[len(d["agents"]) % len(_COLORS)],
        "created": _now(),
    }
    d["agents"][aid] = agent
    return agent


def list_agents() -> list:
    d = _load()
    return sorted(d["agents"].values(), key=lambda a: a["created"])


def spawn_agent(spec: dict) -> dict:
    """Spec it, spawn it, name it. Unlimited."""
    d = _load()
    a = _mk_agent(d, spec)
    _save(d)
    return a


def update_agent(aid: str, spec: dict) -> dict:
    d = _load()
    a = d["agents"].get(str(aid))
    if not a:
        raise KeyError("no such agent")
    for k in ("name", "role", "model", "endpoint", "system"):
        if k in spec:
            cap = {"name": 48, "role": 64, "model": 48,
                   "endpoint": 200, "system": 4000}[k]
            a[k] = str(spec[k])[:cap]
    if "tools" in spec:
        a["tools"] = _clean_tools(spec["tools"])
    if "temp_e2" in spec:
        try:
            a["temp_e2"] = max(0, min(int(spec["temp_e2"]), 200))
        except Exception:
            pass
    if "color" in spec and str(spec["color"]).startswith("#"):
        a["color"] = str(spec["color"])[:9]
    _save(d)
    return a


def clone_agent(aid: str, new_name: str = "") -> dict:
    d = _load()
    src = d["agents"].get(str(aid))
    if not src:
        raise KeyError("no such agent")
    spec = dict(src)
    spec["name"] = (new_name or src["name"] + " copy")[:48]
    a = _mk_agent(d, spec)
    _save(d)
    return a


def delete_agent(aid: str) -> None:
    d = _load()
    aid = str(aid)
    d["agents"].pop(aid, None)
    for t in d["teams"].values():
        t["members"] = [m for m in t.get("members", []) if m != aid]
        if t.get("lead") == aid:
            t["lead"] = t["members"][0] if t["members"] else ""
    _save(d)


# --------------------------------------------------------------------
# teams
# --------------------------------------------------------------------

def _mk_team(d: dict, spec: dict) -> dict:
    name = str(spec.get("name", "")).strip()[:48] or "team"
    base = _slug(name)
    tid = base
    n = 2
    while tid in d["teams"]:
        tid = "%s-%d" % (base, n)
        n += 1
    members = [m for m in (spec.get("members") or [])
               if m in d["agents"]][:200]
    lead = spec.get("lead") if spec.get("lead") in members else \
        (members[0] if members else "")
    team = {"id": tid, "name": name, "members": members,
            "lead": lead, "created": _now()}
    d["teams"][tid] = team
    return team


def list_teams() -> list:
    d = _load()
    return sorted(d["teams"].values(), key=lambda t: t["created"])


def create_team(spec: dict) -> dict:
    d = _load()
    t = _mk_team(d, spec)
    _save(d)
    return t


def update_team(tid: str, spec: dict) -> dict:
    d = _load()
    t = d["teams"].get(str(tid))
    if not t:
        raise KeyError("no such team")
    if "name" in spec:
        t["name"] = str(spec["name"])[:48] or t["name"]
    if "members" in spec:
        t["members"] = [m for m in spec["members"]
                        if m in d["agents"]][:200]
    if "lead" in spec:
        t["lead"] = spec["lead"] if spec["lead"] in t["members"] else \
            t.get("lead", "")
    if t.get("lead") not in t["members"]:
        t["lead"] = t["members"][0] if t["members"] else ""
    _save(d)
    return t


def delete_team(tid: str) -> None:
    d = _load()
    tid = str(tid)
    d["teams"].pop(tid, None)
    d["assignments"] = {k: v for k, v in d["assignments"].items()
                        if v != "team:" + tid}
    _save(d)


# --------------------------------------------------------------------
# assignments + resolution
# --------------------------------------------------------------------

def assignments() -> dict:
    return dict(_load()["assignments"])


def assign(context: str, ref: str) -> dict:
    """Bind a context key to 'team:<id>' or 'agent:<id>' ('' clears)."""
    d = _load()
    ctx = _slug(context)[:48] if not str(context).startswith(
        ("tab:", "project:")) else str(context)[:64]
    ref = str(ref)
    if ref:
        kind, _, rid = ref.partition(":")
        ok = (kind == "team" and rid in d["teams"]) or \
             (kind == "agent" and rid in d["agents"])
        if not ok:
            raise KeyError("bad ref: " + ref)
        d["assignments"][ctx] = ref
    else:
        d["assignments"].pop(ctx, None)
    _save(d)
    return dict(d["assignments"])


def resolve(context: str) -> dict:
    """Concrete specs for a context: lead-first ordered agents. Falls
    back to the 'default' assignment; empty roster if nothing bound."""
    d = _load()
    ref = d["assignments"].get(str(context)) or \
        d["assignments"].get("default") or ""
    kind, _, rid = ref.partition(":")
    if kind == "agent" and rid in d["agents"]:
        return {"context": context, "team": None,
                "agents": [d["agents"][rid]]}
    if kind == "team" and rid in d["teams"]:
        t = d["teams"][rid]
        order = ([t["lead"]] if t.get("lead") in t["members"] else []) + \
            [m for m in t["members"] if m != t.get("lead")]
        return {"context": context,
                "team": {"id": t["id"], "name": t["name"],
                         "lead": t.get("lead", "")},
                "agents": [d["agents"][m] for m in order
                           if m in d["agents"]]}
    return {"context": context, "team": None, "agents": []}


# --------------------------------------------------------------------
# token budgets: global caps + per-agent overrides + daily spend
# --------------------------------------------------------------------

DEFAULT_BUDGET = {"round_tokens": 8000, "day_tokens": 200000,
                  "day_rounds": 200}


def _today() -> str:
    return time.strftime("%Y%m%d", time.gmtime())


def _budgets(d: dict) -> dict:
    b = d.get("budgets")
    if not isinstance(b, dict):
        b = {}
    b.setdefault("global", dict(DEFAULT_BUDGET))
    b.setdefault("agents", {})
    sp = b.get("spend")
    if not isinstance(sp, dict) or sp.get("date") != _today():
        sp = {"date": _today(), "agents": {},
              "total": {"tokens": 0, "rounds": 0}}
    b["spend"] = sp
    d["budgets"] = b
    return b


def _ints(spec: dict, base: dict) -> dict:
    out = dict(base)
    for k in ("round_tokens", "day_tokens", "day_rounds"):
        if k in spec:
            try:
                out[k] = max(0, min(int(spec[k]), 100000000))
            except Exception:
                pass
    return out


def get_budgets() -> dict:
    d = _load()
    b = _budgets(d)
    return {"global": b["global"], "agents": b["agents"],
            "spend": b["spend"], "defaults": DEFAULT_BUDGET}


def set_budget(scope: str, spec: dict) -> dict:
    """scope='global' or an agent id. Operator adjusts up or down in
    Settings; values are ints, clamped sane, never floats."""
    d = _load()
    b = _budgets(d)
    if scope == "global":
        b["global"] = _ints(spec, b["global"])
    else:
        if scope not in d["agents"]:
            raise KeyError("no such agent")
        if spec.get("clear"):
            b["agents"].pop(scope, None)
        else:
            base = b["agents"].get(scope, b["global"])
            b["agents"][scope] = _ints(spec, base)
    _save(d)
    return get_budgets()


def budget_for(agent_id: str = "") -> dict:
    """Effective limits for an agent (override wins, else global),
    plus what remains today."""
    d = _load()
    b = _budgets(d)
    eff = dict(b["global"])
    if agent_id and agent_id in b["agents"]:
        eff.update(b["agents"][agent_id])
    a_sp = b["spend"]["agents"].get(agent_id,
                                    {"tokens": 0, "rounds": 0})
    return {"agent": agent_id, "limits": eff,
        "spent_today": a_sp,
        "total_today": b["spend"]["total"],
        "remaining_day_tokens": max(
            0, eff["day_tokens"] - a_sp["tokens"]),
        "remaining_day_rounds": max(
            0, eff["day_rounds"] - a_sp["rounds"])}


def record_spend(agent_id: str, tokens: int, rounds: int = 1) -> dict:
    """Run-sites call this per round. Returns the effective state and
    an OVER flag; also flags when a single round exceeded round_tokens.
    Recording is truthful even when over -- enforcement is the run
    loop's job, informed by this rail."""
    d = _load()
    b = _budgets(d)
    tokens = max(0, int(tokens))
    rounds = max(0, int(rounds))
    a = b["spend"]["agents"].setdefault(
        str(agent_id), {"tokens": 0, "rounds": 0})
    a["tokens"] += tokens
    a["rounds"] += rounds
    b["spend"]["total"]["tokens"] += tokens
    b["spend"]["total"]["rounds"] += rounds
    _save(d)
    eff = budget_for(agent_id)
    lim = eff["limits"]
    over_day = a["tokens"] > lim["day_tokens"] or         a["rounds"] > lim["day_rounds"]
    over_round = tokens > lim["round_tokens"]
    return {**eff, "over_day": over_day, "over_round": over_round,
            "over": over_day or over_round}
