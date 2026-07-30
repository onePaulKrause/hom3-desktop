"""
charthouse_routes (v4j): HOM3 sovereign memory console. JSON API plus a
self-contained fragment mounted at the top of the Vault page (existing
vault tools remain below). Registered by the apply hook. ASCII-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import charthouse_engine as ch

router = APIRouter()


@router.get("/charthouse/state")
async def ch_state(request: Request):
    return {"state": ch.state(), "strata": ch.list_strata(),
            "verify": ch.verify()}


@router.get("/charthouse/muster")
async def ch_muster(request: Request, agent: str = "", cat: str = "",
                    minw: str = ""):
    return {"memories": ch.muster(agent or None, cat or None,
                                  int(minw) if minw else None)}


@router.post("/charthouse/recall")
async def ch_recall(request: Request):
    try:
        b = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    agent = str(b.get("agent", "operator")).strip() or "operator"
    q = str(b.get("q", "")).strip()
    if not q:
        return JSONResponse({"ok": False, "error": "q required"}, 400)
    return {"ok": True, "hits": ch.recall(agent, q,
            int(b.get("k", 5) or 5), b.get("cat") or None)}


@router.post("/charthouse/add")
async def ch_add(request: Request):
    try:
        b = await request.json()
        r = ch.add(b.get("txt", ""), b.get("agent", "operator"),
                   b.get("cat", "fact"), int(b.get("w", 400) or 400),
                   b.get("scope", "private"), b.get("app", ""))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "memory": r}


@router.post("/charthouse/reweight")
async def ch_reweight(request: Request):
    try:
        b = await request.json()
        r = ch.reweight(b.get("id", ""), int(b.get("w", 400)),
                        b.get("reason", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad request"}, 400)
    return {"ok": True, "memory": r}


@router.post("/charthouse/revise")
async def ch_revise(request: Request):
    try:
        b = await request.json()
        r = ch.revise(b.get("id", ""), b.get("txt", ""),
                      b.get("reason", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad request"}, 400)
    return {"ok": True, "memory": r}


@router.post("/charthouse/ferry")
async def ch_ferry(request: Request):
    try:
        b = await request.json()
        r = ch.ferry(b.get("id", ""), b.get("to", ""),
                     b.get("reason", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad request"}, 400)
    return {"ok": True, "memory": r}


@router.post("/charthouse/tombstone")
async def ch_tombstone(request: Request):
    try:
        b = await request.json()
        r = ch.tombstone(b.get("id", ""), b.get("reason", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad request"}, 400)
    return {"ok": True, "memory": r}


@router.get("/charthouse/manifest")
async def ch_manifest(request: Request, agent: str = "operator"):
    return ch.boot_manifest(agent or "operator")


@router.post("/charthouse/layer0/register")
async def ch_l0_register(request: Request):
    try:
        b = await request.json()
        r = ch.register_stratum(b.get("path", ""), b.get("tbl", ""),
                                b.get("col", ""))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad request"}, 400)
    return {"ok": True, "stratum": r}


@router.post("/charthouse/layer0/query")
async def ch_l0_query(request: Request):
    try:
        b = await request.json()
        r = ch.layer0_query(b.get("path", ""), b.get("tbl", ""),
                            b.get("col", ""), b.get("q", ""),
                            int(b.get("limit", 25) or 25))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad request"}, 400)
    return {"ok": True, "result": r}


@router.post("/charthouse/verify")
async def ch_verify(request: Request):
    return {"verify": ch.verify(), "rebuild": ch.rebuild()}


@router.get("/charthouse/fragment")
async def ch_fragment(request: Request):
    return HTMLResponse(render_charthouse_fragment())


def render_charthouse_fragment() -> str:
    return (
        '<link rel="stylesheet" href="/static/css/charthouse.css">'
        '<section class="charthouse" id="hom3-charthouse">'
        '<div class="cht-bar"><span class="cht-brand">CHARTHOUSE</span>'
        '<span class="cht-sub">sovereign memory</span>'
        '<span class="cht-chain" id="cht-chain"></span></div>'
        '<div class="cht-counters" id="cht-counters"></div>'
        '<div class="cht-add">'
        '<input id="cht-txt" placeholder="new memory text">'
        '<input id="cht-agent" placeholder="agent" value="operator">'
        '<select id="cht-cat">'
        '<option>fact</option><option>decision</option>'
        '<option>invariant</option><option>preference</option>'
        '<option>task</option><option>identity</option>'
        '<option>episode</option><option>artifact</option>'
        '<option>contact</option><option>credentialref</option>'
        '</select>'
        '<input id="cht-w" type="number" min="0" max="1000" value="400"'
        ' title="weight 0-1000">'
        '<select id="cht-scope"><option>private</option>'
        '<option>fleet</option></select>'
        '<button type="button" id="cht-add" class="cht-mini">REMEMBER'
        '</button></div>'
        '<div class="cht-add">'
        '<input id="cht-rq" placeholder="recall query">'
        '<input id="cht-ragent" placeholder="as agent" value="operator">'
        '<button type="button" id="cht-recall" class="cht-mini">RECALL'
        '</button>'
        '<button type="button" id="cht-verify" class="cht-mini">'
        'VERIFY CHAIN</button></div>'
        '<div id="cht-recall-out" class="cht-scroll"></div>'
        '<div class="cht-h">Muster (every memory is visible and yours to'
        ' change)</div>'
        '<div id="cht-muster" class="cht-scroll cht-tall"></div>'
        '</section>'
        '<script src="/static/js/charthouse.js"></script>')
