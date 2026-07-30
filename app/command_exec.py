"""
Command executor (home3m, C2) — routes an APPROVED command to the GATED
room path that performs it. This is the layer below the CommandRouter
(home3k): the router authorizes WHO may dispatch WHAT (origin + commit
gate); this executor actually invokes the room's gated entry point for the
prepare/draft/queue verbs.

Sharpening #1 (gated-entry-not-primitive) lives here in practice: each
executor calls the SAME gated function a human's UI hits — never a lower
un-gated primitive:
  create_project    -> the projects.create path
  add_artifact      -> library.ingest_file (the gated ingest)
  draft_email       -> stores a DRAFT (does NOT send; send is a commit verb)
  queue_social      -> social_publish.queue_post (queues; does NOT publish)
  draft_run_config  -> stores a run-config DRAFT (does NOT start; start is
                       operator-only commit)

Commit verbs (send_email, publish_social, send_bitcoin, start_run,
open_social_gate) are NOT executed here — they go through their own room
endpoints where the per-action human gate fires (the second layer). The
executor only performs the prepare/draft/queue side.
"""
from __future__ import annotations

import time


def execute_prepare_verb(verb: str, params: dict, origin: str) -> dict:
    """Execute a prepare/draft/queue verb by routing to its gated room path.
    Only non-commit verbs reach here (the router already refused commit
    verbs from agents and routes operator commits to the room endpoints).
    Returns the room's result."""
    params = params or {}
    try:
        if verb == "create_project":
            from app import agents
            name = (params.get("name") or "").strip()
            if not name:
                return {"ok": False, "error": "project name required"}
            proj = agents.projects.create(name=name,
                                          description=params.get("description", ""))
            return {"ok": True, "verb": verb, "project_id": getattr(proj, "id", None),
                    "name": name}

        if verb == "add_artifact":
            from app import library
            content = params.get("content", "")
            filename = params.get("filename", "note.txt")
            if isinstance(content, str):
                content = content.encode("utf-8")
            art = library.ingest_file(
                file_bytes=content, filename=filename,
                kind=params.get("kind", "other"),
                tags=params.get("tags", ["command-created"]),
                origin="command")
            return {"ok": True, "verb": verb, "artifact_id": art.id}

        if verb == "queue_social":
            from app import social_publish
            res = social_publish.queue_post(
                draft_text=params.get("text", ""),
                platforms=params.get("platforms", ["twitter"]),
                project_id=params.get("project_id"))
            return {"ok": res.get("ok", False), "verb": verb,
                    "queue_id": res.get("queue_id"), "status": res.get("status")}

        if verb == "draft_email":
            # a DRAFT only — never sends (send_email is the commit verb that
            # goes through the gated email path with the linked-provider gate).
            return _store_draft("email", {
                "to": params.get("to", ""),
                "subject": params.get("subject", ""),
                "body": params.get("body", ""),
            }, origin)

        if verb == "draft_run_config":
            # a run-config DRAFT — never starts (start_run is operator-only).
            return _store_draft("run_config", {
                "name": params.get("name", ""),
                "project_id": params.get("project_id", ""),
                "team_id": params.get("team_id", ""),
                "goal": params.get("goal", ""),
            }, origin)

        return {"ok": False, "error": f"verb {verb!r} is not a prepare verb "
                                      "(commit verbs go through their room gate)"}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _store_draft(kind: str, payload: dict, origin: str) -> dict:
    """Store a draft (email/run-config) for operator review. Drafts are
    inert — they carry no authority to send/start; the operator commits
    them later through the room's gated action."""
    try:
        from app import db
        with db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS command_drafts ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, payload_json TEXT, "
                "origin TEXT, created_unix INTEGER, committed INTEGER DEFAULT 0)")
            import json
            cur = conn.execute(
                "INSERT INTO command_drafts (kind, payload_json, origin, created_unix) "
                "VALUES (?,?,?,?)",
                (kind, json.dumps(payload), origin, int(time.time())))
            conn.commit()
            return {"ok": True, "verb": f"draft_{kind}", "draft_id": cur.lastrowid,
                    "note": "draft stored for operator review; not sent/started"}
    except Exception as e:
        return {"ok": False, "error": f"draft store failed: {e}"}


def list_drafts(kind: str | None = None) -> list[dict]:
    try:
        from app import db
        import json
        with db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS command_drafts ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, payload_json TEXT, "
                "origin TEXT, created_unix INTEGER, committed INTEGER DEFAULT 0)")
            q = "SELECT id, kind, payload_json, origin, created_unix, committed FROM command_drafts WHERE committed=0"
            args = ()
            if kind:
                q += " AND kind=?"; args = (kind,)
            q += " ORDER BY created_unix DESC LIMIT 100"
            rows = conn.execute(q, args).fetchall()
        return [{"id": r[0], "kind": r[1], "payload": json.loads(r[2]),
                 "origin": r[3], "created_unix": r[4]} for r in rows]
    except Exception:
        return []
