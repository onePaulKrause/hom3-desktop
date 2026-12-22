"""The programs HOM3 starts, kept track of so HOM3 can stop them.

Every program HOM3 starts goes through here: a PlainSpeak command, whisper
(transcription), piper (the voice), the portal's browser window. HOM3
keeps each one's handle. Power down, kill and force-kill stop them before
HOM3 exits; a program that runs past its timeout is stopped then.

OS neutral by design: only the standard library's portable process calls
(subprocess.Popen: poll, terminate, kill, wait). No job objects, sessions,
process groups or per-OS branches here; the app layer stops what it
started. What those programs start in turn, and anything left running if
HOM3 itself is ended from outside (a crash, Task Manager, kill -9), is the
operating system's to end, in its own domain (HOM3OS's supervisor, or the
host's process management). A well-behaved program ends its own helpers
when it is stopped; a browser does.

A command's output is captured in temporary files, not pipes, so a
program it started that keeps running cannot hold HOM3 waiting on a pipe.

The kill switch's logbook entries (killswitch/v1) name what was stopped.
Force-kill writes nothing to the logbook -- it has to work while the
logbook is locked and while anything else hangs -- so it leaves a note
(data/last_force_kill.json) and the next unlock records it.

Standard library only. ASCII-only.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

NOTE_NAME = "last_force_kill.json"
MAX_LISTED = 50                     # programs named in one logbook entry
MAX_NOTES = 20                      # force-kills kept for the next unlock
TEXT = ("tracked; power down, kill and force-kill stop each one "
        "(what they start in turn is the OS's to end)")

_lock = threading.Lock()
_children: dict[int, dict[str, Any]] = {}
_state: dict[str, Any] = {"last_stop": None}


def start() -> dict[str, Any]:
    """Nothing to set up: HOM3 only keeps track of what it starts. main.py
    prints the text at startup. Safe to call again."""
    return status()


def _alive(e: dict[str, Any]) -> bool:
    try:
        return e["proc"].poll() is None
    except Exception:
        return False


def _prune_locked() -> None:
    for pid in [p for p, e in _children.items() if not _alive(e)]:
        _children.pop(pid, None)


def _listed(e: dict[str, Any]) -> dict[str, Any]:
    return {"pid": int(e["pid"]), "what": e["what"], "started_unix": int(e["started"])}


def popen(argv: list, *, what: str, **kw: Any) -> subprocess.Popen:
    """subprocess.Popen, kept track of until it ends."""
    proc = subprocess.Popen(argv, **kw)
    e = {"proc": proc, "pid": proc.pid, "what": str(what)[:80], "started": int(time.time())}
    with _lock:
        _prune_locked()
        _children[proc.pid] = e
    return proc


def _end(e: dict[str, Any], hard: bool) -> None:
    try:
        if e["proc"].poll() is None:
            e["proc"].kill() if hard else e["proc"].terminate()
    except Exception:
        pass


def _stop_entries(items: list, *, hard: bool, grace: float) -> None:
    for e in items:
        _end(e, hard)
    if not hard:
        end = time.monotonic() + max(0.0, grace)
        while time.monotonic() < end and any(_alive(e) for e in items):
            time.sleep(0.05)
        for e in items:
            if _alive(e):
                _end(e, True)
    for e in items:
        try:
            e["proc"].wait(timeout=1.0)
        except Exception:
            pass
    with _lock:
        for e in items:
            if not _alive(e):
                _children.pop(e["pid"], None)


def stop(pid: int, *, hard: bool = False, grace: float = 1.0) -> bool:
    """Stop one program. True when it was running."""
    with _lock:
        e = _children.get(int(pid))
    if e is None or not _alive(e):
        return False
    _stop_entries([e], hard=hard, grace=grace)
    return True


def stop_all(reason: str = "", *, hard: bool = False, grace: float = 1.0) -> list:
    """Stop every program HOM3 started (shutdown and kill call this before
    HOM3 exits): asked to end, given `grace` seconds, then ended (hard: at
    once). Returns what was running, at most MAX_LISTED, for the logbook
    entry. Never raises."""
    try:
        with _lock:
            _prune_locked()
            items = list(_children.values())
        listed = [_listed(e) for e in items]
        if items:
            _stop_entries(items, hard=hard, grace=grace)
        _state["last_stop"] = {"reason": str(reason)[:40], "at_unix": int(time.time()),
                               "stopped": len(listed), "hard": bool(hard)}
        return listed[:MAX_LISTED]
    except Exception:
        return []


def running() -> list:
    with _lock:
        _prune_locked()
        return [_listed(e) for e in _children.values()][:MAX_LISTED]


def status() -> dict[str, Any]:
    return {"mode": "tracked", "ok": True, "text": TEXT, "last_stop": _state["last_stop"],
            "running": running()}


def _decoded(f: Any, text: bool) -> Any:
    """What a program wrote to its temporary file, as subprocess.run would
    hand it back (text: the locale's encoding, universal newlines)."""
    if f is None:
        return None
    try:
        f.seek(0)
        data = f.read()
    finally:
        f.close()
    return io.TextIOWrapper(io.BytesIO(data)).read() if text else data


def run(argv: list, *, what: str, input: Any = None, capture_output: bool = False,
        text: bool = False, timeout: float | None = None, cwd: Any = None,
        env: Any = None) -> subprocess.CompletedProcess:
    """subprocess.run, kept track of. Output goes to temporary files, so a
    timeout stops the program and returns at once: subprocess.run would
    stop it too, then could wait forever on a pipe something it started
    still holds. subprocess.TimeoutExpired is raised as before."""
    out_f = tempfile.TemporaryFile() if capture_output else None
    err_f = tempfile.TemporaryFile() if capture_output else None
    if input is not None and text and isinstance(input, str):
        input = _encode(input)
    try:
        proc = popen(argv, what=what, cwd=cwd, env=env, stdout=out_f, stderr=err_f,
                     stdin=subprocess.PIPE if input is not None else None)
    except BaseException:
        for f in (out_f, err_f):
            if f is not None:
                f.close()
        raise
    try:
        proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        stop(proc.pid, hard=True)
        raise subprocess.TimeoutExpired(argv, timeout, output=_decoded(out_f, text),
                                        stderr=_decoded(err_f, text))
    except BaseException:
        stop(proc.pid, hard=True)
        _decoded(out_f, False)
        _decoded(err_f, False)
        raise
    finally:
        with _lock:
            _prune_locked()
    return subprocess.CompletedProcess(argv, proc.returncode, _decoded(out_f, text), _decoded(err_f, text))


def _encode(s: str) -> bytes:
    """A text input, encoded the way subprocess.run would (the locale's
    encoding, as io.TextIOWrapper picks it)."""
    buf = io.BytesIO()
    w = io.TextIOWrapper(buf, write_through=True)
    w.write(s)
    w.flush()
    data = buf.getvalue()
    w.detach()
    return data


# ------------------------------------------------------------ force-kill
def _note_path() -> Path:
    from app.config import DATA_DIR
    return Path(DATA_DIR) / NOTE_NAME


def _read_notes(p: Path) -> list:
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    raw = raw if isinstance(raw, list) else [raw]
    return [n for n in raw if isinstance(n, dict)][-MAX_NOTES:]


def _write_notes(p: Path, notes: list) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(notes[-MAX_NOTES:], indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _add_note(note: dict) -> None:
    try:
        p = _note_path()
        try:
            notes = _read_notes(p)
        except Exception:
            notes = []
        _write_notes(p, notes + [note])
    except Exception:
        pass


def force_stop(source: str = "ui") -> None:
    """Force-kill: end every program HOM3 started, without waiting, and
    leave a note for the next unlock. Takes no lock (a stuck thread may
    hold it) and gives the note 50 ms; the caller's exit does not wait on
    either."""
    try:
        items = list(_children.values())
    except Exception:
        items = []
    listed = []
    for e in items:
        try:
            if _alive(e):
                listed.append(_listed(e))
            _end(e, True)
        except Exception:
            pass
    note = {"source": str(source)[:40], "killed_at_unix": int(time.time()), "stopped": listed[:MAX_LISTED]}
    t = threading.Thread(target=_add_note, args=(note,), daemon=True)
    t.start()
    t.join(0.05)


def _clean_stopped(items: Any) -> list:
    out = []
    for s in (items if isinstance(items, list) else [])[:MAX_LISTED]:
        if isinstance(s, dict):
            try:
                out.append({"pid": int(s.get("pid") or 0), "what": str(s.get("what") or "")[:80],
                            "started_unix": int(s.get("started_unix") or 0)})
            except (TypeError, ValueError):
                continue
    return out


def after_unlock() -> int:
    """Record the force-kills that happened while nothing could be signed.
    ops_chain.unlock_with_pin calls this once the signer is back. A note is
    removed only when its entry was written. Returns entries written."""
    try:
        p = _note_path()
        notes = _read_notes(p)
    except Exception:
        return 0
    if not notes:
        return 0
    from app import ops_chain
    left, written = [], 0
    for n in notes:
        try:
            killed = int(n.get("killed_at_unix") or 0)
        except (TypeError, ValueError):
            killed = 0
        eid = None
        try:
            eid = ops_chain.emit("killswitch/v1", {
                "mode": "force", "source": str(n.get("source") or "")[:40],
                "recorded_at_unlock": True, "killed_at_unix": killed,
                "stopped": _clean_stopped(n.get("stopped"))})
        except Exception:
            eid = None
        if eid is None:
            left.append(n)
        else:
            written += 1
    try:
        if left:
            _write_notes(p, left)
        else:
            p.unlink()
    except Exception:
        pass
    return written
