"""HOM3 logbook anchor routes: what the calendars' proofs say, and the
one thing done only on a click -- checking a Bitcoin block. ASCII-only.

Every route sits behind the office browser gate like the rest of HOM3, and
applies the same-origin rule (app/music_routes.py keeps it identical to
app/main.py's). The .ots download is a plain link, which sends no Origin
header; for it the office cookie (HttpOnly, SameSite=Strict) is the gate.

  GET  /api/logbook/anchors?page=N        the counts, the block sources and
                                          one page of batches, newest first
  GET  /api/logbook/anchors/{id}          one batch, with its finished
                                          proofs' steps
  GET  /api/logbook/anchors/{id}/ots      the batch's proofs as one standard
                                          OpenTimestamps file
  POST /api/logbook/anchors               {op: "ask_now"}        one pass now
                                          {op: "check_block", height}
                                          {op: "set_sources", sources: [..]}

"ask_now" asks the calendars (the same hosts the scheduler asks). Only
"check_block" contacts a block source, and only for the block named:
that is the operator's click. Under airgap both refuse.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, Response

from app import anchor_proofs as ap
from app.music_routes import _same_origin

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}


def _connect():
    from app import db
    return db.connect()


def _json(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=_NO_STORE)


def _guard(request: Request):
    if _same_origin(request):
        return None
    return _json({"ok": False, "error": "same-origin only"}, 403)


@router.get("/api/logbook/anchors")
def anchors_page(request: Request, page: int = 1):
    bad = _guard(request)
    if bad:
        return bad
    with _connect() as conn:
        out = ap.batches(conn, page)
        out["summary"] = ap.summary(conn)
        conn.commit()
    out.update(ok=True, settings=ap.settings(),
               rules={"confirmations": ap.MIN_CONFIRMATIONS, "asks_per_minute": ap.ASKS_PER_TICK,
                      "proofs_wanted": ap.PROOFS_WANTED})
    return _json(out)


@router.get("/api/logbook/anchors/{batch_id}")
def anchors_one(batch_id: int, request: Request):
    bad = _guard(request)
    if bad:
        return bad
    with _connect() as conn:
        view = ap.batch(conn, batch_id)
        parts = ap.proof_parts(conn, batch_id) if view is not None else None
        conn.commit()
    if view is None:
        return _json({"ok": False, "error": "the logbook has no anchor batch %d" % batch_id}, 404)
    parts.pop("ots_hex", None)
    return _json({"ok": True, "batch": view, "proof": parts})


@router.get("/api/logbook/anchors/{batch_id}/ots")
def anchors_ots(batch_id: int):
    with _connect() as conn:
        parts = ap.proof_parts(conn, batch_id)
        conn.commit()
    if parts is None or not parts["ots_hex"]:
        return _json({"ok": False, "error": "batch %d has no proof to download yet" % batch_id}, 404)
    return Response(bytes.fromhex(parts["ots_hex"]), media_type="application/octet-stream",
                    headers={"Content-Disposition": 'attachment; filename="hom3-anchor-batch-%d.ots"' % batch_id,
                             "X-Content-Type-Options": "nosniff", **_NO_STORE})


@router.post("/api/logbook/anchors")
async def anchors_do(request: Request, body: dict = Body(default={})):
    bad = _guard(request)
    if bad:
        return bad
    op = str((body or {}).get("op") or "")
    try:
        if op == "ask_now":
            out = await ap.tick(force=True)
            if out.get("network") == "airgap":
                return _json({"ok": False, "error": "Airgap is on, so HOM3 is not asking the calendars. Turn "
                                                    "airgap off in Security to complete the proofs."}, 423)
            if out.get("skipped"):
                return _json({"ok": False, "error": "A pass is running right now; try again in a moment."}, 409)
            if out.get("error"):
                return _json({"ok": False, "error": out["error"]}, 500)
            return _json({"ok": True, "pass": out, "note": ap._note(out)})
        if op == "check_block":
            return _json(await ap.check_block(body.get("height")))
        if op == "set_sources":
            return _json({"ok": True, "settings": ap.set_block_sources(body.get("sources"))})
    except ap.AnchorError as e:
        return _json({"ok": False, "error": e.message}, e.status)
    return _json({"ok": False, "error": "unknown op"}, 400)
