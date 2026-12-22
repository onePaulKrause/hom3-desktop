"""
agents_routes: agents/teams/assignments API + Settings fragment.
Registered by the apply hook; the boot script mounts the fragment into
Settings and a team pill onto run pages. ASCII-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import agents_registry as ar

router = APIRouter()


@router.get("/agents/state")
async def agents_state(request: Request):
    return {"agents": ar.list_agents(), "teams": ar.list_teams(),
            "assignments": ar.assignments(),
            "known_tools": list(ar.KNOWN_TOOLS),
            "models": list(ar.MODELS)}


@router.get("/agents/resolve")
async def agents_resolve(request: Request, context: str = "default"):
    return ar.resolve(context)


@router.post("/agents/agent")
async def agents_agent(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    try:
        if body.get("id"):
            a = ar.update_agent(body["id"], body)
        else:
            a = ar.spawn_agent(body)
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    return {"ok": True, "agent": a}


@router.post("/agents/agent/clone")
async def agents_clone(request: Request):
    try:
        body = await request.json()
        a = ar.clone_agent(body.get("id", ""), body.get("name", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "agent": a}


@router.post("/agents/agent/delete")
async def agents_delete(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    ar.delete_agent(body.get("id", ""))
    return {"ok": True}


@router.post("/agents/team")
async def agents_team(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    try:
        if body.get("id"):
            t = ar.update_team(body["id"], body)
        else:
            t = ar.create_team(body)
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    return {"ok": True, "team": t}


@router.post("/agents/team/delete")
async def agents_team_delete(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    ar.delete_team(body.get("id", ""))
    return {"ok": True}


@router.post("/agents/assign")
async def agents_assign(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    try:
        out = ar.assign(body.get("context", ""), body.get("ref", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    return {"ok": True, "assignments": out}


@router.get("/agents/budgets")
async def agents_budgets(request: Request):
    return ar.get_budgets()


@router.post("/agents/budget")
async def agents_budget(request: Request):
    try:
        body = await request.json()
        out = ar.set_budget(body.get("scope", "global"), body)
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "budgets": out}


@router.get("/agents/budget")
async def agents_budget_for(request: Request, agent: str = ""):
    return ar.budget_for(agent)


@router.post("/agents/spend")
async def agents_spend(request: Request):
    try:
        body = await request.json()
        out = ar.record_spend(body.get("agent", ""),
                              body.get("tokens", 0),
                              body.get("rounds", 1))
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "state": out}


@router.get("/agents/fragment")
async def agents_fragment(request: Request):
    return HTMLResponse(render_fragment())


def render_fragment() -> str:
    """Markup shells only; agents.js renders the live lists."""
    parts = [
        '<link rel="stylesheet" href="/static/css/agents.css">',
        '<section class="agents" id="hom3-agents">',
        '<h2 class="ag-title">Agents</h2>',
        '<div class="agb-note">This version keeps what you define here and'
        ' does not run it. Runs use the built-in bots and teams, with the'
        ' limits you give the run.</div>',
        '<div class="ag-grid">',
        # ---- left column: roster + spawn form ----
        '<div class="ag-col">',
        '<div class="ag-head">Roster ',
        '<span class="ag-count" id="ag-count"></span></div>',
        '<div id="ag-roster" class="ag-roster"></div>',
        '<form id="ag-form" class="ag-form">',
        '<input type="hidden" id="ag-id">',
        '<div class="ag-row"><input id="ag-name" placeholder="name"'
        ' maxlength="48"><input id="ag-role" placeholder="role"'
        ' maxlength="64"></div>',
        '<div class="ag-row"><select id="ag-model"></select>'
        '<input id="ag-endpoint" placeholder="custom endpoint"'
        ' class="ag-hidden"></div>',
        '<textarea id="ag-system" rows="3"'
        ' placeholder="system prompt"></textarea>',
        '<div class="ag-tools" id="ag-tools"></div>',
        '<div class="ag-row"><input id="ag-newtool"'
        ' placeholder="custom tool"><button type="button"'
        ' id="ag-addtool" class="ag-mini">+TOOL</button>'
        '<label class="ag-temp">temp <input id="ag-temp" type="number"'
        ' min="0" max="200" value="70"> /100</label></div>',
        '<div class="ag-row"><button type="submit" class="ag-primary"'
        ' id="ag-spawn">SPAWN AGENT</button>'
        '<button type="button" id="ag-clear" class="ag-ghost">'
        'CLEAR</button></div>',
        '</form></div>',
        # ---- right column: teams + assignments + budgets ----
        '<div class="ag-col">',
        '<div class="ag-head">Teams</div>',
        '<div id="ag-teams" class="ag-teams"></div>',
        '<div class="ag-row"><input id="ag-teamname"'
        ' placeholder="new team name" maxlength="48">'
        '<button type="button" id="ag-newteam" class="ag-primary">'
        'CREATE TEAM</button></div>',
        '<div class="ag-head">Assignments</div>',
        '<div id="ag-assign" class="ag-assign"></div>',
        '<div class="ag-row"><input id="ag-ctx"'
        ' placeholder="custom context (e.g. project:helm)">'
        '<button type="button" id="ag-addctx" class="ag-mini">'
        '+CONTEXT</button></div>',
        # ---- token budgets ----
        '<div class="ag-head">Token budgets '
        '<span class="ag-count" id="agb-today"></span></div>',
        '<div class="ag-budget">',
        '<div class="ag-row"><span class="agb-scope">GLOBAL</span>'
        '<label>round <input type="number" min="0" id="agb-g-round">'
        '</label>'
        '<label>day tokens <input type="number" min="0" id="agb-g-day">'
        '</label>'
        '<label>day rounds <input type="number" min="0"'
        ' id="agb-g-rounds"></label>'
        '<button type="button" id="agb-g-save" class="ag-mini">SAVE'
        '</button></div>',
        '<div class="ag-row"><select id="agb-agent"></select>'
        '<label>round <input type="number" min="0" id="agb-a-round">'
        '</label>'
        '<label>day tokens <input type="number" min="0" id="agb-a-day">'
        '</label>'
        '<label>day rounds <input type="number" min="0"'
        ' id="agb-a-rounds"></label>'
        '<button type="button" id="agb-a-save" class="ag-mini">'
        'OVERRIDE</button></div>',
        '<div id="agb-overrides"></div>',
        '<div class="agb-meter"><div id="agb-bar"></div></div>',
        '</div>',   # ag-budget
        '</div>',   # right col
        '</div>',   # ag-grid
        '</section>',
        '<script src="/static/js/agents.js"></script>',
    ]
    return "".join(parts)
