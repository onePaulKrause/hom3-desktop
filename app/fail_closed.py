"""Fail closed: the actions that run only after a signed record of
what is about to happen has reached the outside witness.

The list: actions that make HIGH_STAKES entries, a
mutating command, an agent's action, the outside witness's settings, PIN
and key operations, and log export and deletion. ROUTES below names each
route; PlainSpeak's mutating commands are gated in app/plainspeak.py.
For each one, in order:
  1. the logbook must be unlocked (the record has to be signed);
  2. each witness that is on (app/head_witness.py) must be taking heads:
     whatever waits for it is sent first;
  3. an action_intent/v1 entry is signed: the action, the route, and the
     SHA-256 of the plan (the request, with any PIN, passphrase, words or
     secret left out before hashing; the entry says what was left out);
  4. its head must reach every witness that is on (one being turned off
     or moved is not waited for, so a dead witness can be turned off);
  5. only then does the action run; an action_result/v1 entry follows.
If 1, 2, 3 or 4 fails the action does not run, and the answer says why.
With no witness on, steps 2 and 4 have nothing to wait for: the intent
is signed, not witnessed, and Security says so.

Never wait (they run locked, and with the witness down): power down,
kill, force-kill, every lock, airgap on and off, closing the mesh or
social gate, closing the LAN door and sealing messages again,
stopping an agent run, and
unlocking. Their entries are
written at once when the logbook is unlocked; when it is locked, airgap
changes (and force-kills, app/child_procs.py) are noted and recorded at
the next unlock.

First-time setup: before a device key exists there is nothing to sign
with, so setting one up is not gated; once one exists, it is.

boot/v1 at each unlock: the version, a SHA-256 over the code files HOM3
is running from (app/ and scripts/, .py .html .js .css), labeled
self-reported -- a changed copy of HOM3 can report anything, so it is a
check against honest mistakes, not against a liar -- and what was not
signed while the logbook was locked, by kind.

Standard library only. ASCII-only.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

WAIT_S = 15.0
NOTES_NAME = "at_unlock_notes.json"
SKIPPED_NAME = "skipped_while_locked.json"
MAX_NOTES = 50
SPOOL = 8 * 1024 * 1024
ROOT = Path(__file__).resolve().parent.parent
MANIFEST_SUFFIXES = (".py", ".html", ".js", ".css")


def _key_present() -> bool:
    """A device key exists (so setting one up is a key operation). When it
    cannot be told, it is taken as present: closed, not open."""
    try:
        from app import setup_keys_routes
        return bool(setup_keys_routes.device_key_present())
    except Exception:
        return True


def _enabling(body: Any) -> bool:
    return isinstance(body, dict) and bool(body.get("enabled"))


def _opening(body: Any) -> bool:
    """The LAN door is being opened, or messages are being opened back
    to readable for a rollback (closing the door, and sealing them again,
    never wait)."""
    return isinstance(body, dict) and bool(body.get("open"))


# (method, path pattern, what the action is, group, only when)
ROUTES = (
    ("POST", r"/api/setup/device_key/replace/(begin|confirm)", "a device key replacement", "key", None),
    ("POST", r"/api/setup/device_key/(begin|confirm)", "a device key setup", "key", "key_present"),
    ("POST", r"/api/identity/commit_silicon", "moving the device key to this hardware", "key", None),
    ("POST", r"/api/lite/stage_key", "making the OBS stage key", "key", None),
    ("POST", r"/api/secrets/add", "adding a vault secret", "key", None),
    ("POST", r"/api/secrets/[^/]+/rotate", "rotating a vault secret", "key", None),
    ("POST", r"/api/secrets/[^/]+/delete", "deleting a vault secret", "key", None),
    ("POST", r"/api/settings/office_pin/change", "the office PIN change", "pin", None),
    ("POST", r"/api/settings/room_pin", "a room PIN change", "pin", None),
    ("POST", r"/api/mesh/gate", "opening the mesh broadcast gate", "high", "enabling"),
    ("POST", r"/api/comms/lan_door", "opening the LAN door", "high", "opening"),
    ("POST", r"/api/comms/sealed/at_rest", "opening messages back to readable for a rollback", "high", "opening"),
    ("POST", r"/api/social/gate", "opening live posting", "high", "enabling"),
    ("POST", r"/api/vault/send/broadcast", "a bitcoin send", "high", None),
    ("POST", r"/api/proof/export", "a proof package export", "log", None),
    ("POST", r"/api/security/backup", "a recovery blob export", "log", None),
    ("POST", r"/api/security/restore", "a recovery blob restore", "log", None),
    ("POST", r"/api/backup/now", "a backup", "log", None),
    ("POST", r"/api/backup/mirror", "a backup mirror", "log", None),
    ("POST", r"/api/backup/mirror_path", "setting the backup mirror folder", "log", None),
    ("POST", r"/api/backup/restore", "a backup restore", "log", None),
    ("POST", r"/api/backup/delete", "deleting a backup", "log", None),
    ("POST", r"/api/witness/settings", "an outside witness settings change", "witness", None),
    ("POST", r"/api/command/agent_dispatch", "an agent's action", "agent", None),
    ("POST", r"/api/runs", "starting an agent run", "agent", None),
)
_COMPILED = tuple((m, re.compile(r"^" + p + r"/?$"), what, group, when) for m, p, what, group, when in ROUTES)

# Never gated (see the docstring); tests/test_fail_closed.py checks none
# of these is matched by ROUTES.
NEVER_WAIT = (
    ("POST", "/api/system/shutdown"), ("POST", "/api/system/kill"), ("POST", "/api/system/force_kill"),
    ("POST", "/api/session/lock"), ("POST", "/api/office/lock"), ("POST", "/api/lite/lock"),
    ("POST", "/api/room/office/lock"), ("POST", "/api/library/lock"), ("POST", "/api/security/airgap"),
    ("POST", "/api/social/gate/kill"), ("POST", "/api/runs/r1/kill"),
    ("POST", "/api/session/unlock"), ("POST", "/api/office/unlock"), ("POST", "/api/lite/unlock"),
    ("POST", "/api/room/office/unlock"), ("POST", "/api/library/unlock"),
)


def match(method: str, path: str) -> tuple | None:
    """The ROUTES row for this request, or None."""
    for m, rx, what, group, when in _COMPILED:
        if m == str(method).upper() and rx.match(str(path or "")):
            return (what, group, when)
    return None


# ---------------------------------------------------------------- the gate
class Gate:
    def __init__(self, ok: bool, status: int = 200, reason: str = "", intent_id: int | None = None,
                 action: str = ""):
        self.ok, self.status, self.reason = ok, status, reason
        self.intent_id, self.action = intent_id, action

    def refusal(self) -> dict:
        return {"ok": False, "refused": "fail-closed", "error": self.reason, "detail": self.reason,
                "reason": self.reason}


def plan_sha256(plan: Any) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, default=str).encode("ascii")).hexdigest()


_SECRET = re.compile(r"pin|pass|secret|word|mnemonic|seed|key|token|answer|share|blob|value|priv",
                     re.IGNORECASE)


def redact(obj: Any, left_out: list, path: str = "") -> Any:
    """obj with every field whose name looks secret replaced, so a hash of
    it cannot be used to guess a PIN or passphrase. Names go to left_out."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            name = (path + "." + str(k)) if path else str(k)
            if _SECRET.search(str(k)):
                out[k] = "(left out)"
                left_out.append(name)
            else:
                out[k] = redact(v, left_out, name)
        return out
    if isinstance(obj, list):
        return [redact(v, left_out, path) for v in obj]
    return obj


def begin(action: str, *, plan: Any, covers: str, route: str = "", after: dict | None = None,
          wait_s: float = WAIT_S) -> Gate:
    """Steps 1 to 4. A Gate: ok, or the status and reason to refuse with."""
    from app import head_witness, ops_chain
    if not ops_chain.is_unlocked():
        return Gate(False, 423, "The logbook is locked, so %s is refused: it needs a signed record "
                                "before it runs. Unlock with your PIN and try again." % action)
    keys = head_witness.required(after)
    ok, why = head_witness.ready(keys, wait_s)
    if not ok:
        return Gate(False, 503, _witness_refusal(action, why))
    eid = ops_chain.emit("action_intent/v1", {
        "action": action[:120], "route": route[:200], "plan_sha256": plan_sha256(plan),
        "plan_covers": covers[:300], "witnesses": [head_witness._label(k)[:200] for k in keys]})
    if eid is None:
        why = (ops_chain.status() or {}).get("reason") or "the logbook could not be written"
        return Gate(False, 423, "The intent could not be signed (%s), so %s is refused." % (why, action))
    ok, why = head_witness.wait_taken(eid, keys, wait_s)
    if not ok:
        _emit_result(eid, action, {"done": False, "refused": why[:300]})
        return Gate(False, 503, _witness_refusal(action, why), eid, action)
    return Gate(True, 200, "", eid, action)


def _witness_refusal(action: str, why: str) -> str:
    return ("The outside witness is not taking heads, so %s is refused: %s. Ordinary entries wait "
            "for it; this action needs it first. Bring it back, or turn it off in Security (that "
            "change is recorded)." % (action, why))


def _emit_result(intent_id: int | None, action: str, extra: dict) -> int | None:
    try:
        from app import ops_chain
        payload = {"intent": int(intent_id or 0), "action": action[:120]}
        payload.update(extra)
        return ops_chain.emit("action_result/v1", payload)
    except Exception:
        return None


def finish(gate: Gate, result: dict) -> int | None:
    """Step 5's record. Never raises."""
    if not gate or not gate.ok:
        return None
    clean = {}
    for k, v in (result or {}).items():
        if isinstance(v, bool) or isinstance(v, int):
            clean[str(k)[:40]] = v
        elif v is not None:
            clean[str(k)[:40]] = str(v)[:300]
    clean.setdefault("done", True)
    return _emit_result(gate.intent_id, gate.action, clean)


# ---------------------------------------------------------------- the middleware
def _same_origin(headers: dict, client: Any) -> bool:
    """main.py's _is_same_origin, for the gated routes: an explicit
    cross-origin Origin or Referer is refused before anything is signed."""
    host = (headers.get("host") or "").strip().lower()
    origin = (headers.get("origin") or "").strip().lower()
    referer = (headers.get("referer") or "").strip().lower()
    if not host:
        return False
    if origin:
        if origin not in ("http://" + host, "https://" + host):
            return False
        return True
    if referer:
        try:
            p = urlparse(referer)
        except Exception:
            return False
        if p.scheme not in ("http", "https") or p.netloc.lower() != host:
            return False
        return True
    ip = (client[0] if client else "") or ""
    return ip in ("127.0.0.1", "::1", "localhost")


async def _respond(send: Any, status: int, body: dict) -> None:
    data = json.dumps(body).encode("utf-8")
    await send({"type": "http.response.start", "status": int(status),
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(data)).encode("ascii")),
                            (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": data})


def _plan(scope: dict, headers: dict, body: bytes) -> tuple:
    """(plan, what it covers, the JSON body or None)."""
    ctype = (headers.get("content-type") or "").split(";")[0].strip().lower()
    plan = {"method": scope.get("method", ""), "path": scope.get("path", ""),
            "query": (scope.get("query_string") or b"").decode("latin-1")}
    left: list = []
    parsed = None
    if ctype == "application/json" or (not ctype and body[:1] in (b"{", b"[")):
        try:
            parsed = json.loads(body.decode("utf-8")) if body else {}
        except ValueError:
            parsed = None
    elif ctype == "application/x-www-form-urlencoded":
        try:
            parsed = dict(parse_qsl(body.decode("utf-8"), keep_blank_values=True))
        except ValueError:
            parsed = None
    if parsed is not None:
        plan["body"] = redact(parsed, left)
        covers = "the request: method, path, query and body"
        if left:
            covers += " (left out before hashing: %s)" % ", ".join(sorted(set(left)))[:200]
    else:
        plan["body"] = {"type": ctype, "bytes": len(body)}
        covers = "the request: method, path and query; the body only by type and size (not JSON)"
    return plan, covers, (parsed if isinstance(parsed, dict) else None)


class FailClosedMiddleware:
    """Pure ASGI. Requests that ROUTES names go through begin() first;
    everything else passes straight through."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        row = match(scope.get("method", ""), scope.get("path", ""))
        if row is None:
            return await self.app(scope, receive, send)
        what, group, when = row
        headers = {}
        for k, v in scope.get("headers") or []:
            headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        if not _same_origin(headers, scope.get("client")):
            return await _respond(send, 403, {"ok": False, "detail": "same-origin only",
                                              "error": "same-origin only"})
        spool = tempfile.SpooledTemporaryFile(max_size=SPOOL)
        try:
            more = True
            while more:
                msg = await receive()
                if msg.get("type") == "http.disconnect":
                    return
                spool.write(msg.get("body") or b"")
                more = bool(msg.get("more_body"))
            size = spool.tell()
            spool.seek(0)
            body = spool.read() if size <= SPOOL else b""
            spool.seek(0)
            plan, covers, parsed = _plan(scope, headers, body)
            if size > SPOOL:            # a big upload: by its type and size only
                plan["body"] = {"type": headers.get("content-type", "")[:80], "bytes": size}
                covers = "the request: method, path and query; the body only by type and size"
            if when == "key_present" and not await asyncio.to_thread(_key_present):
                return await self.app(scope, _replay(spool, receive), send)
            if when == "enabling" and not _enabling(parsed):
                return await self.app(scope, _replay(spool, receive), send)
            if when == "opening" and not _opening(parsed):
                return await self.app(scope, _replay(spool, receive), send)
            after = None
            if group == "witness":
                after = _settings_after(parsed)
            route = "%s %s" % (scope.get("method", ""), scope.get("path", ""))
            gate = await asyncio.to_thread(begin, what, plan=plan, covers=covers, route=route,
                                           after=after)
            if not gate.ok:
                return await _respond(send, gate.status, gate.refusal())
            seen = {"status": 0, "recorded": False}

            async def record(extra: dict) -> None:
                if not seen["recorded"]:
                    seen["recorded"] = True
                    await asyncio.to_thread(finish, gate, extra)

            async def send2(message: dict) -> None:
                if message.get("type") == "http.response.start":
                    seen["status"] = int(message.get("status") or 0)
                elif message.get("type") == "http.response.body" and not message.get("more_body"):
                    st = seen["status"]         # the result is written before the answer ends
                    await record({"status": st, "done": 200 <= st < 400})
                await send(message)

            try:
                await self.app(scope, _replay(spool, receive), send2)
            except BaseException as exc:
                await record({"status": 500, "done": False, "error": exc.__class__.__name__})
                raise
            await record({"status": seen["status"], "done": 200 <= seen["status"] < 400})
        finally:
            spool.close()


def _settings_after(parsed: Any) -> dict:
    from app import head_witness
    try:
        return head_witness.check_settings(parsed if isinstance(parsed, dict) else {})
    except ValueError:
        return head_witness.load_settings()    # invalid: nothing changes


def _replay(spool: Any, receive: Any) -> Any:
    """The body read above, handed to the route as it came; after it, the
    real receive (so a disconnect is still seen)."""
    size = spool.seek(0, 2)
    spool.seek(0)
    state = {"done": False}

    async def again() -> dict:
        if state["done"]:
            return await receive()
        chunk = spool.read(65536)
        more = spool.tell() < size
        if not more:
            state["done"] = True
        return {"type": "http.request", "body": chunk, "more_body": more}

    return again


# ---------------------------------------------------------------- never wait, recorded
def _data() -> Path:
    from app import config
    return Path(config.DATA_DIR)


def _read_json(p: Path, default: Any) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True), encoding="ascii")
    os.replace(tmp, p)


_notes_lock = threading.Lock()


def record_now_or_at_unlock(kind: str, payload: dict) -> threading.Thread:
    """For the never-wait actions: the caller has already acted. Write the
    entry now when the logbook is unlocked, else note it for the next
    unlock. Runs on its own thread, so the caller never waits."""
    stamp = int(time.time())

    def work() -> None:
        try:
            from app import ops_chain
            if ops_chain.is_unlocked() and ops_chain.emit(kind, dict(payload)) is not None:
                return
        except Exception:
            pass
        try:
            with _notes_lock:
                p = _data() / NOTES_NAME
                notes = _read_json(p, [])
                notes = (notes if isinstance(notes, list) else []) + [
                    {"kind": kind, "payload": payload, "at_unix": stamp}]
                _write_json(p, notes[-MAX_NOTES:])
        except Exception:
            pass

    t = threading.Thread(target=work, name="hom3-record", daemon=True)
    t.start()
    return t


def note_skipped(kind: str) -> None:
    """ops_chain.emit calls this when the logbook is locked and an entry is
    not written: counted by kind until boot/v1 at the next unlock lists
    them. Never raises."""
    try:
        with _notes_lock:
            p = _data() / SKIPPED_NAME
            d = _read_json(p, {})
            if not isinstance(d, dict) or not isinstance(d.get("by_kind"), dict):
                d = {"since_unix": int(time.time()), "by_kind": {}}
            k = str(kind)[:60]
            d["by_kind"][k] = int(d["by_kind"].get(k) or 0) + 1
            _write_json(p, d)
    except Exception:
        pass


_manifest_cache: dict = {}


def manifest() -> dict:
    """SHA-256 over the code files HOM3 runs from: one line per file,
    "<sha256>  <path>", sorted by path. Self-reported."""
    if _manifest_cache:
        return dict(_manifest_cache)
    lines = []
    for top in ("app", "scripts"):
        base = ROOT / top
        for d, dirs, files in os.walk(base):
            dirs[:] = sorted(x for x in dirs if x != "__pycache__")
            for f in files:
                if f.endswith(MANIFEST_SUFFIXES):
                    p = Path(d) / f
                    rel = p.relative_to(ROOT).as_posix()
                    try:
                        lines.append("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), rel))
                    except OSError:
                        continue
    lines.sort(key=lambda x: x.split("  ", 1)[1])
    _manifest_cache.update({"sha256": hashlib.sha256("".join(lines).encode("utf-8")).hexdigest(),
                            "files": len(lines)})
    return dict(_manifest_cache)


def after_unlock() -> dict:
    """ops_chain.unlock_with_pin calls this once the signer is back:
    boot/v1, then what was noted while locked. A note or count is removed
    only when its entry was written. Never raises."""
    out = {"boot": None, "notes": 0}
    try:
        from app import ops_chain
        try:
            from app.version import VERSION as _v
        except Exception:
            _v = "unknown"
        p = _data() / SKIPPED_NAME
        with _notes_lock:
            sk = _read_json(p, {})
        sk = sk if isinstance(sk, dict) and isinstance(sk.get("by_kind"), dict) else {"by_kind": {}}
        by_kind = {str(k)[:60]: int(v) for k, v in sk["by_kind"].items() if isinstance(v, int)}
        m = manifest()
        eid = ops_chain.emit("boot/v1", {
            "version": str(_v)[:40], "manifest_sha256": m["sha256"], "manifest_files": int(m["files"]),
            "manifest_covers": "app/ and scripts/: .py .html .js .css",
            "self_reported": True,
            "skipped_while_locked": {"count": sum(by_kind.values()), "by_kind": by_kind,
                                     "since_unix": int(sk.get("since_unix") or 0)}})
        out["boot"] = eid
        if eid is not None and by_kind:
            with _notes_lock:
                cur = _read_json(p, {})
                if isinstance(cur, dict) and cur.get("by_kind") == sk.get("by_kind"):
                    try:
                        p.unlink()
                    except OSError:
                        pass
        np = _data() / NOTES_NAME
        with _notes_lock:
            notes = _read_json(np, [])
        notes = notes if isinstance(notes, list) else []
        left = []
        for n in notes:
            try:
                payload = dict(n.get("payload") or {})
                payload.update({"recorded_at_unlock": True, "at_unix": int(n.get("at_unix") or 0)})
                e = ops_chain.emit(str(n.get("kind")), payload)
            except Exception:
                e = None
            if e is None:
                left.append(n)
            else:
                out["notes"] += 1
        if notes:
            with _notes_lock:
                if left:
                    _write_json(np, left)
                else:
                    try:
                        np.unlink()
                    except OSError:
                        pass
    except Exception:
        pass
    return out
