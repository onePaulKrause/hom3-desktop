"""
plainspeak: the human-only, verb-limited terminal.

Two steps, made structural:

  propose(text)  -> pure translation to a typed proposal (DATA). Zero side
                    effects: no filesystem writes, no logbook writes, no
                    execution. This is the ONLY thing a drafting party (human
                    typo or, later, a Mind proposal) can produce.
  confirm(pid)   -> Core's disposition path, the ONLY execution path:
                    validate -> execute -> ATTEST (signed plainspeak/v1 via
                    ops_chain.emit under the confirm-gated session signer).
                    Mutations REQUIRE an unlocked office so every action is
                    signed; refused while locked (A3: only Core writes the
                    logbook, only on confirm).
  reject(pid)    -> drop a pending proposal; nothing recorded, nothing run.

There is no verb for "sign", "append event", "read key" or "exec arbitrary
shell" -- those messages cannot be expressed (A2: no path from a draft to the
execution surface except through the human confirm gate).

Verbs operate ONLY inside a jailed workspace under the data dir. Every
mutation is reversible (write->remove, append->truncate, delete->trash->
restore) and every execution attests on-chain with its reversal handle, so
`undo` is derived from the signed history, not from hidden state.

Tamper-evident, not tamper-proof. ASCII-only.
"""
from __future__ import annotations

import os
import re
import time
import secrets
from typing import Any

KIND = "plainspeak/v1"

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_CONTENT = 8192
PENDING_TTL_S = 600
MUTATING = ("write", "append", "delete", "restore")
READ_ONLY = ("list", "read", "trash", "help")

_PENDING: dict[str, dict[str, Any]] = {}

# server-enforced confirm modes. The page shows them; the server decides.
#   PLAN   -- one confirm for the whole plan
#   STEP   -- (shown; the plan still runs as a whole under one attest)
#   HYBRID -- read-only autoruns; anything mutating requires confirm (default)
CONFIRM_MODES = ("PLAN", "STEP", "HYBRID")
DEFAULT_MODE = "HYBRID"


def normalize_mode(mode: str) -> str:
    m = str(mode or "").strip().upper()
    return m if m in CONFIRM_MODES else DEFAULT_MODE

HELP_TEXT = (
    "plainspeak verbs (workspace-jailed, human-confirmed, signed):\n"
    "  list / read <name> / write <name>: <text> / append <name>: <text>\n"
    "  delete <name> / restore <name> / trash / undo\n"
    "system intents (lowered to bash or PowerShell -- you never pick):\n"
    "  where am i / go into <dir> / go up / go home\n"
    "  list what's here / find files named <pat> / show file <name>\n"
    "  free space / disk usage / processes / system info\n"
    "  what's using port <n>\n"
    "  make directory <n> / remove empty directory <n>   [mutates]\n"
    "  copy file <a> to <b> / move <a> to <b>            [mutates]\n"
    "  kill process <name>                               [mutates]\n"
    "mutations preview the exact native command first; nothing runs until\n"
    "you CONFIRM; every mutating run attests on-chain with its real exit\n"
    "code, and an inverse is offered where one exists. no sudo, no raw\n"
    "shell, no secret surface, egress stays behind the guard."
)


class PlainspeakError(Exception):
    """Base error."""


class PlainspeakParseError(PlainspeakError):
    """Input did not translate to a known verb."""


class PlainspeakLocked(PlainspeakError):
    """Office locked -- mutations cannot be signed, so they are refused."""


class PlainspeakEmitFailed(PlainspeakError):
    """Attest did not persist; the action was reversed."""


# ---------------------------------------------------------------------------
# Workspace jail
# ---------------------------------------------------------------------------

def _roots() -> tuple[str, str]:
    from app.config import DATA_DIR
    ws = os.path.join(str(DATA_DIR), "plainspeak", "workspace")
    tr = os.path.join(str(DATA_DIR), "plainspeak", "trash")
    os.makedirs(ws, exist_ok=True)
    os.makedirs(tr, exist_ok=True)
    return ws, tr


def _jail(root: str, name: str) -> str:
    """Resolve name inside root or raise. Belt (regex) and braces (realpath)."""
    if not NAME_RE.match(name or ""):
        raise PlainspeakError("bad name: letters, digits, . _ - only (max 64, no leading dot)")
    p = os.path.realpath(os.path.join(root, name))
    if not p.startswith(os.path.realpath(root) + os.sep):
        raise PlainspeakError("path escapes the workspace")
    return p


# ---------------------------------------------------------------------------
# propose: pure translation (NO side effects, NO events)
# ---------------------------------------------------------------------------

def parse(text: str) -> dict[str, Any]:
    """Translate one line of plainspeak into a typed verb + args (pure)."""
    t = (text or "").strip()
    if not t:
        raise PlainspeakParseError("say something -- try: help")
    low = t.lower()
    if low == "help":
        return {"verb": "help", "args": {}}
    if low == "list":
        return {"verb": "list", "args": {}}
    if low == "trash":
        return {"verb": "trash", "args": {}}
    if low == "undo":
        return {"verb": "undo", "args": {}}
    m = re.match(r"^read\s+(\S+)$", t, re.I)
    if m:
        return {"verb": "read", "args": {"name": m.group(1)}}
    m = re.match(r"^write\s+(\S+?):\s?(.*)$", t, re.I | re.S)
    if m:
        return {"verb": "write", "args": {"name": m.group(1), "content": m.group(2)}}
    m = re.match(r"^append\s+(\S+?):\s?(.*)$", t, re.I | re.S)
    if m:
        return {"verb": "append", "args": {"name": m.group(1), "content": m.group(2)}}
    m = re.match(r"^delete\s+(\S+)$", t, re.I)
    if m:
        return {"verb": "delete", "args": {"name": m.group(1)}}
    m = re.match(r"^restore\s+(\S+)$", t, re.I)
    if m:
        return {"verb": "restore", "args": {"name": m.group(1)}}
    raise PlainspeakParseError("did not understand -- try: help")


def _validate(verb: str, args: dict[str, Any]) -> str:
    """Dry-run validation. Returns a human preview line. NO side effects."""
    ws, tr = _roots()
    if verb == "help":
        return HELP_TEXT
    if verb == "list":
        return "list the workspace"
    if verb == "trash":
        return "list the trash"
    if verb == "read":
        p = _jail(ws, args["name"])
        if not os.path.isfile(p):
            raise PlainspeakError("no such file: " + args["name"])
        return "read " + args["name"]
    if verb == "write":
        content = str(args.get("content", ""))
        if len(content) > MAX_CONTENT:
            raise PlainspeakError("content too large (max %d chars)" % MAX_CONTENT)
        p = _jail(ws, args["name"])
        if os.path.exists(p):
            raise PlainspeakError("refusing to overwrite existing file: " + args["name"]
                                  + " (append to it, or delete it first)")
        return ("create NEW file '%s' with %d chars -- reversible (remove)"
                % (args["name"], len(content)))
    if verb == "append":
        content = str(args.get("content", ""))
        if len(content) > MAX_CONTENT:
            raise PlainspeakError("content too large (max %d chars)" % MAX_CONTENT)
        p = _jail(ws, args["name"])
        if not os.path.isfile(p):
            raise PlainspeakError("no such file: " + args["name"] + " (write it first)")
        if os.path.getsize(p) + len(content.encode("utf-8")) > MAX_CONTENT * 4:
            raise PlainspeakError("file would exceed the workspace size cap")
        return ("append %d chars to '%s' -- reversible (truncate back)"
                % (len(content), args["name"]))
    if verb == "delete":
        p = _jail(ws, args["name"])
        if not os.path.isfile(p):
            raise PlainspeakError("no such file: " + args["name"])
        return "move '%s' to trash -- reversible (restore)" % args["name"]
    if verb == "restore":
        _jail(ws, args["name"])  # validates the target name
        if _latest_trash(args["name"]) is None:
            raise PlainspeakError("nothing in trash named: " + args["name"])
        if os.path.exists(_jail(ws, args["name"])):
            raise PlainspeakError("a file with that name already exists in the workspace")
        return "restore '%s' from trash -- reversible (delete again)" % args["name"]
    if verb == "undo":
        tgt = _last_reversible()
        if tgt is None:
            raise PlainspeakError("nothing reversible to undo")
        return ("undo action #%d (%s %s) -- runs its reversal"
                % (tgt["eid"], tgt["verb"], tgt.get("name", "")))
    raise PlainspeakParseError("unknown verb: " + str(verb))


def propose(text: str) -> dict[str, Any]:
    """Translate + validate. Read-only verbs answer immediately (no state
    touched, nothing to sign). Mutations return a PENDING proposal that only
    confirm() can execute. This function NEVER mutates and NEVER emits."""
    from app import plainspeak_sys as sysx
    try:
        p = parse(text)
    except PlainspeakParseError:
        # not a workspace verb -- try the system-layer vocabulary
        try:
            si = sysx.parse_intent(text)
            steps = sysx.plan(si["intent"], si["args"])
        except sysx.SysRefusal as exc:
            sysx.attest_refusal(text, str(exc))  # signed if unlocked; silent if not
            raise PlainspeakError(str(exc))
        except sysx.SysError:
            raise PlainspeakParseError("did not understand -- try: help")
        preview = sysx.native_preview(steps)
        if sysx.is_read_only(steps):
            r = sysx.run_steps(steps, text, attest=False)
            return {"kind": "result", "verb": "sys", "output": r["output"]}
        _gc_pending()
        pid = secrets.token_hex(8)
        irreversible = any(st.get("irreversible") for st in steps)
        admin = any(st.get("scope") == "admin" for st in steps)
        egress = any(st.get("egress") for st in steps)
        destructive = sysx.destructive_target(steps)
        _PENDING[pid] = {"verb": "sys", "args": {"intent": si["intent"],
                                                 "iargs": si["args"],
                                                 "text": text},
                         "preview": preview, "created": time.time(),
                         "irreversible": irreversible, "admin": admin,
                         "destructive": destructive}
        return {"kind": "proposal", "pid": pid, "verb": "sys",
                "args": {"intent": si["intent"]}, "preview": preview,
                "requires_confirm": True, "irreversible": irreversible,
                "admin": admin, "egress": egress,
                "destructive": bool(destructive),
                "destructive_target": destructive}
    verb, args = p["verb"], p["args"]
    preview = _validate(verb, args)
    if verb in READ_ONLY:
        return {"kind": "result", "verb": verb, "output": _run_read(verb, args)}
    _gc_pending()
    pid = secrets.token_hex(8)
    _PENDING[pid] = {"verb": verb, "args": args, "preview": preview,
                     "created": time.time()}
    return {"kind": "proposal", "pid": pid, "verb": verb, "args": args,
            "preview": preview, "requires_confirm": True}


def reject(pid: str) -> bool:
    """Drop a pending proposal. Nothing recorded, nothing run."""
    return _PENDING.pop(str(pid or ""), None) is not None


def pending() -> list[dict[str, Any]]:
    _gc_pending()
    return [{"pid": k, "verb": v["verb"], "preview": v["preview"]}
            for k, v in _PENDING.items()]


def _gc_pending() -> None:
    now = time.time()
    for k in [k for k, v in _PENDING.items() if now - v["created"] > PENDING_TTL_S]:
        del _PENDING[k]


# ---------------------------------------------------------------------------
# confirm: the ONLY execution path (Core, signed)
# ---------------------------------------------------------------------------

def confirm(pid: str, admin_ack: bool = False,
            destructive_ack: str = "", surface: str = "room") -> dict[str, Any]:
    """Execute a pending proposal: unlocked-check -> execute -> signed attest.
    If the attest cannot persist, the action is reversed and refused --
    nothing runs off the record. admin_ack is the separate, explicit consent
    an admin-scoped (escalated) plan requires. destructive_ack is the typed
    target string a DESTRUCTIVE plan requires -- it must equal the target the
    proposal named. surface records whether this came from the room UI or the
    script REST surface (attestation only; mutations never bypass confirm)."""
    _admin_ack = bool(admin_ack)
    _surface = "script" if str(surface) == "script" else "room"
    from app import ops_chain
    prop = _PENDING.get(str(pid or ""))
    if prop is None:
        raise PlainspeakError("no such (or expired) proposal -- propose again")
    if time.time() - prop["created"] > PENDING_TTL_S:
        _PENDING.pop(pid, None)
        raise PlainspeakError("proposal expired -- propose again")
    if not ops_chain.is_unlocked():
        raise PlainspeakLocked("office is locked -- unlock to sign executions")
    if prop["verb"] == "sys":
        from app import plainspeak_sys as sysx
        # Escalation contract: an admin-scoped plan requires its own explicit
        # confirmation flag, distinct from the ordinary mutation confirm.
        if prop.get("admin") and not _admin_ack:
            raise PlainspeakError("admin escalation needs explicit admin "
                                  "confirmation -- confirm again with admin_ack")
        # DESTRUCTIVE gate: never covered by plan confirm or session elevation.
        # The operator must type the exact target the proposal named. This is
        # checked HERE (Core), so the script surface cannot skip it either.
        _dtgt = str(prop.get("destructive") or "")
        if _dtgt and destructive_ack.strip() != _dtgt:
            raise PlainspeakError(
                "DESTRUCTIVE action -- retype the target to confirm: " + _dtgt)
        # re-plan against CURRENT system state (revalidates paths/emptiness)
        try:
            steps = sysx.plan(prop["args"]["intent"], prop["args"]["iargs"])
        except sysx.SysError as exc:
            _PENDING.pop(pid, None)
            raise PlainspeakError("no longer valid: " + str(exc))
        # A signed intent (the plan's SHA-256) goes first and must
        # reach the outside witness when one is on; else nothing runs and
        # the proposal stays (app/fail_closed.py). The result follows.
        from app import fail_closed as _fail_closed
        _gate = None
        if any(s.get("mutating") for s in steps):
            _gate = _fail_closed.begin(
                "a PlainSpeak command", route="PlainSpeak (" + _surface + ")",
                plan={"verb": "sys", "steps": [{"display": s.get("display"), "argv": s.get("argv"),
                                                "kind": s.get("kind")} for s in steps]},
                covers="the commands, exactly as they will run")
            if not _gate.ok:
                raise PlainspeakLocked(_gate.reason)
        _PENDING.pop(pid, None)
        r = sysx.run_steps(steps, prop["args"]["text"], attest=True,
                           surface=_surface)
        _fail_closed.finish(_gate, {"exit": int(r.get("exit") or 0),
                                    "entry": int(r.get("last_eid") or 0)})
        return {"ok": True, "verb": "sys", "eid": r.get("last_eid", 0),
                "surface": _surface,
                "summary": prop["preview"].split("\n")[0],
                "output": r["output"], "exit": r["exit"],
                "inverse_intent": r.get("inverse_intent"),
                "attest_warning": bool(r.get("attest_warning")),
                "reversible": False}
    # re-validate against CURRENT filesystem state (it may have changed
    # between propose and confirm), then consume the proposal.
    _validate(prop["verb"], prop["args"])
    # A signed intent (the action and its arguments' SHA-256) goes
    # first and must reach the outside witness when one is on; else
    # nothing runs and the proposal stays (app/fail_closed.py)
    from app import fail_closed as _fail_closed
    _gate = _fail_closed.begin(
        "a PlainSpeak file action", route="PlainSpeak (" + _surface + ")",
        plan={"verb": prop["verb"], "args": _public_args(prop["verb"], prop["args"])},
        covers="the action and its arguments, as the logbook shows them")
    if not _gate.ok:
        raise PlainspeakLocked(_gate.reason)
    _PENDING.pop(pid, None)
    summary, rev, undo_of = _execute(prop["verb"], prop["args"])
    payload = {"t": "attest", "verb": prop["verb"],
               "args": _public_args(prop["verb"], prop["args"]),
               "summary": summary, "rev": rev, "reverses": undo_of,
               "surface": _surface}
    eid = ops_chain.emit(KIND, payload)
    if eid is None:
        _reverse_now(rev)
        raise PlainspeakEmitFailed("attest did not persist -- action reversed")
    _fail_closed.finish(_gate, {"entry": int(eid)})
    return {"ok": True, "eid": eid, "verb": prop["verb"], "summary": summary,
            "reversible": rev is not None}


def _public_args(verb: str, args: dict[str, Any]) -> dict[str, Any]:
    """Args as recorded on-chain: sizes, not full content (the file itself
    holds the content; the chain holds the act)."""
    out = {k: v for k, v in args.items() if k != "content"}
    if "content" in args:
        out["chars"] = len(str(args["content"]))
    return out


def _execute(verb: str, args: dict[str, Any]) -> tuple[str, dict | None, int]:
    """Perform a mutating verb. Returns (summary, reversal-handle, reverses-eid)."""
    ws, tr = _roots()
    if verb == "write":
        p = _jail(ws, args["name"])
        data = str(args.get("content", ""))
        with open(p, "x", encoding="utf-8") as f:   # 'x': create-only, never clobber
            f.write(data)
        return ("wrote " + args["name"],
                {"verb": "unwrite", "name": args["name"]}, 0)
    if verb == "append":
        p = _jail(ws, args["name"])
        prior = os.path.getsize(p)
        with open(p, "a", encoding="utf-8") as f:
            f.write(str(args.get("content", "")))
        return ("appended to " + args["name"],
                {"verb": "truncate", "name": args["name"], "to": prior}, 0)
    if verb == "delete":
        p = _jail(ws, args["name"])
        slot = args["name"] + "." + str(int(time.time() * 1000))
        os.replace(p, _jail(tr, slot))
        return ("trashed " + args["name"],
                {"verb": "untrash", "name": args["name"], "slot": slot}, 0)
    if verb == "restore":
        slot = _latest_trash(args["name"])
        dst = _jail(ws, args["name"])
        if slot is None or os.path.exists(dst):
            raise PlainspeakError("restore no longer valid")
        os.replace(_jail(tr, slot), dst)
        return ("restored " + args["name"],
                {"verb": "retrash", "name": args["name"]}, 0)
    if verb == "undo":
        tgt = _last_reversible()
        if tgt is None:
            raise PlainspeakError("nothing reversible to undo")
        summary = _reverse_now(tgt["rev"])
        return ("undid #%d: %s" % (tgt["eid"], summary), None, tgt["eid"])
    raise PlainspeakError("verb is not executable: " + str(verb))


def _reverse_now(rev: dict | None) -> str:
    """Apply a reversal handle immediately (used by undo and emit-failure)."""
    if not rev:
        return "nothing to reverse"
    ws, tr = _roots()
    v = rev.get("verb")
    if v == "unwrite":
        p = _jail(ws, rev["name"])
        if os.path.isfile(p):
            os.remove(p)
        return "removed " + rev["name"]
    if v == "truncate":
        p = _jail(ws, rev["name"])
        if os.path.isfile(p):
            with open(p, "a", encoding="utf-8") as f:
                f.truncate(int(rev.get("to", 0)))
        return "truncated %s back to %d bytes" % (rev["name"], int(rev.get("to", 0)))
    if v == "untrash":
        src = _jail(tr, rev["slot"])
        dst = _jail(ws, rev["name"])
        if os.path.isfile(src) and not os.path.exists(dst):
            os.replace(src, dst)
        return "restored " + rev["name"] + " from trash"
    if v == "retrash":
        p = _jail(ws, rev["name"])
        if os.path.isfile(p):
            slot = rev["name"] + "." + str(int(time.time() * 1000))
            os.replace(p, _jail(tr, slot))
        return "re-trashed " + rev["name"]
    return "unknown reversal"


# ---------------------------------------------------------------------------
# read-only runners + chain-derived undo target
# ---------------------------------------------------------------------------

def _latest_trash(name: str) -> str | None:
    """Newest trash slot for a workspace name (slots are name.<ms>)."""
    if not NAME_RE.match(name or ""):
        return None
    _, tr = _roots()
    best, best_ts = None, -1
    prefix = name + "."
    for n in os.listdir(tr):
        if not n.startswith(prefix):
            continue
        suffix = n[len(prefix):]
        if suffix.isdigit() and int(suffix) > best_ts:
            best, best_ts = n, int(suffix)
    return best


def _run_read(verb: str, args: dict[str, Any]) -> str:
    ws, tr = _roots()
    if verb == "help":
        return HELP_TEXT
    if verb == "list":
        names = sorted(n for n in os.listdir(ws) if os.path.isfile(os.path.join(ws, n)))
        if not names:
            return "(workspace is empty)"
        return "\n".join("%s  (%d bytes)" % (n, os.path.getsize(os.path.join(ws, n)))
                         for n in names)
    if verb == "trash":
        names = sorted(n for n in os.listdir(tr) if os.path.isfile(os.path.join(tr, n)))
        return "\n".join(names) if names else "(trash is empty)"
    if verb == "read":
        p = _jail(ws, args["name"])
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            return f.read(MAX_CONTENT * 4)
    return ""


def _payload(r: dict[str, Any]) -> dict[str, Any]:
    import json
    try:
        return json.loads(r.get("payload_json") or "{}")
    except Exception:
        return {}


def _last_reversible() -> dict[str, Any] | None:
    """Derive the newest un-reversed reversible action from the SIGNED chain
    (not from hidden state)."""
    from app import db, logbook
    with db.connect() as conn:
        rows = logbook.list_events(conn, kind=KIND, limit=500)
    reversed_ids = set()
    for r in rows:
        d = _payload(r)
        if int(d.get("reverses", 0) or 0):
            reversed_ids.add(int(d["reverses"]))
    for r in rows:  # newest first
        d = _payload(r)
        rev = d.get("rev")
        if rev and int(r["id"]) not in reversed_ids:
            return {"eid": int(r["id"]), "verb": d.get("verb", "?"),
                    "name": (d.get("args") or {}).get("name", ""), "rev": rev}
    return None


def log(limit: int = 50) -> list[dict[str, Any]]:
    """Recent signed executions (the terminal's provable history): workspace
    attests (plainspeak/v1) merged with system attests (command_exec/v1)."""
    from app import db, logbook
    with db.connect() as conn:
        rows = logbook.list_events(conn, kind=KIND, limit=limit)
        rows += logbook.list_events(conn, kind="command_exec/v1", limit=limit)
    rows.sort(key=lambda r: int(r["id"]), reverse=True)
    out = []
    for r in rows[:limit]:
        d = _payload(r)
        if r.get("kind") == "command_exec/v1":
            summary = d.get("command", "")
            if d.get("refused"):
                summary = "REFUSED: " + d.get("reason", "")
            else:
                summary += "  (exit %s)" % d.get("exit", "?")
            out.append({"eid": int(r["id"]), "verb": d.get("intent", "sys")[:24],
                        "summary": summary, "ts": r.get("ts", ""),
                        "reversible": False, "reverses": 0})
        else:
            out.append({"eid": int(r["id"]), "verb": d.get("verb", "?"),
                        "summary": d.get("summary", ""), "ts": r.get("ts", ""),
                        "reversible": bool(d.get("rev")),
                        "reverses": int(d.get("reverses", 0) or 0)})
    return out
