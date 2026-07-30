"""
studio_routes: the merged Social + Content Creation surface (v4h).
One pipeline, one POST gate. Registered by the apply hook; the panel
embeds at the top of BOTH the social and content pages so they are one
experience -- nothing removed. ASCII-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import studio_store as st

router = APIRouter()


@router.get("/studio/state")
async def studio_state(request: Request):
    return st.list_state()


@router.post("/studio/item")
async def studio_item(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    try:
        if body.get("id"):
            it = st.update_item(body["id"], body)
        else:
            it = st.create_item(body)
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    return {"ok": True, "item": it}


@router.post("/studio/post")
async def studio_post(request: Request):
    try:
        body = await request.json()
        it = st.post_item(body.get("id"))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "item": it}


@router.post("/studio/delete")
async def studio_delete(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    st.delete_item(body.get("id", 0))
    return {"ok": True}


@router.post("/studio/workflow")
async def studio_workflow(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    if body.get("delete"):
        st.delete_workflow(body.get("id", ""))
        return {"ok": True}
    try:
        wf = st.save_workflow(body)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    return {"ok": True, "workflow": wf}


@router.post("/studio/project")
async def studio_project(request: Request):
    try:
        body = await request.json()
        out = st.spin_project(body.get("id"), body.get("name", ""))
    except KeyError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 404)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, 400)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad json"}, 400)
    return {"ok": True, "project": out["project"],
            "bound": out["bound"], "item": out["item"]}


@router.get("/studio/fragment")
async def studio_fragment(request: Request):
    return HTMLResponse(render_fragment())


def render_fragment() -> str:
    """Markup shells; studio.js renders the pipeline from state."""
    return (
        '<link rel="stylesheet" href="/static/css/studio.css">'
        '<section class="studio" id="hom3-studio">'
        '<div class="st-bar"><span class="st-brand">STUDIO</span>'
        '<span class="st-sub">creations -&gt; drafts -&gt; posted --'
        ' one gate, everything registered</span></div>'
        '<form class="st-compose" id="st-compose">'
        '<input type="hidden" id="st-id">'
        '<input id="st-title" placeholder="title" maxlength="160"'
        ' autocomplete="off">'
        '<textarea id="st-body" rows="4"'
        ' placeholder="the work itself..."></textarea>'
        '<div class="st-plats" id="st-plats"></div>'
        '<div class="st-adv-toggle"><button type="button" id="st-more"'
        ' class="st-ghost">MORE OPTIONS</button></div>'
        '<div class="st-adv st-hidden" id="st-adv">'
        '<div class="st-row"><input id="st-tags"'
        ' placeholder="tags (comma separated)">'
        '<input id="st-project" placeholder="project"></div>'
        '<div class="st-row"><select id="st-assign">'
        '<option value="">assign: none</option></select>'
        '<select id="st-workflow">'
        '<option value="">workflow: none</option></select></div>'
        '</div>'
        '<div class="st-actions">'
        '<button type="button" id="st-stash" class="st-ghost">'
        'STASH CREATION</button>'
        '<button type="button" id="st-draft" class="st-secondary">'
        'SAVE DRAFT</button>'
        '<button type="submit" id="st-gate" class="st-gate">'
        'POST</button></div>'
        '</form>'
        '<div class="st-board">'
        '<div class="st-col" data-kind="creation"><div class="st-head">'
        'Creations <span id="st-n-creation"></span></div>'
        '<div class="st-list" id="st-list-creation"></div></div>'
        '<div class="st-col" data-kind="draft"><div class="st-head">'
        'Drafts <span id="st-n-draft"></span></div>'
        '<div class="st-list" id="st-list-draft"></div></div>'
        '<div class="st-col" data-kind="posted"><div class="st-head">'
        'Posted <span id="st-n-posted"></span></div>'
        '<div class="st-list" id="st-list-posted"></div></div>'
        '</div>'
        '<div class="st-wf"><div class="st-head">Registered workflows'
        '</div><div id="st-wf-list"></div>'
        '<div class="st-row"><input id="st-wf-name"'
        ' placeholder="workflow name">'
        '<input id="st-wf-plats" placeholder="default platforms'
        ' (comma)"></div>'
        '<textarea id="st-wf-steps" rows="3" placeholder="steps, one'
        ' per line"></textarea>'
        '<button type="button" id="st-wf-save" class="st-secondary">'
        'REGISTER WORKFLOW</button></div>'
        '</section>'
        '<script src="/static/js/studio.js"></script>')
