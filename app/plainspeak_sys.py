"""
plainspeak_sys: the system layer of the plainspeak terminal.

Pipeline:
  intent (NL) -> parse -> plan (native commands) -> preview -> confirm ->
  execute -> ATTEST command_exec/v1 (real exit code, written AFTER) ->
  offer inverse (as a NEW proposal -- human-confirmed, never automatic).

The lowering table is a portable intent vocabulary that lowers to the right
native shell (bash on POSIX, PowerShell on Windows). The operator never has
to know which shell is underneath. Every lowered command carries metadata:
{mutating, egress, inverse, scope}.

Invariants held here:
  - Verb-limited: only vocabulary intents exist. There is no raw-shell verb.
  - argv lists, shell=False -- shell metacharacters are never interpreted.
  - Conservative argument validation (no flags, no traversal, no injection).
  - user scope only: sudo/admin intents need a separate confirmation.
  - egress intents are recognized but refused while the guard is closed
    (egress off by default -- the guard is the door).
  - NO key/secret surface: intents referencing secret-adjacent names are
    refused; the refusal itself is attested when the office is unlocked.
  - Read-only single commands autorun (preview contract) and do NOT attest;
    mutations always confirm-gate and always attest with the real exit code.
  - Session cwd is jailed under the operator's home (user-space).

ASCII-only. Tamper-evident, not tamper-proof.
"""
from __future__ import annotations

import os
import re
import subprocess
from typing import Any

KIND = "command_exec/v1"

_IS_WIN = (os.name == "nt")

TIMEOUT_S = 15
OUT_CAP = 8192

SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SAFE_PATH_SEG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")
SAFE_PATTERN = re.compile(r"^[A-Za-z0-9*?][A-Za-z0-9._*?-]{0,63}$")

SECRET_WORDS = ("secret", "seed", "keyvault", "keystore", "private key",
                "privatekey", ".env", "logbook.db", "secrets.db", "vault")


class SysError(Exception):
    """Parse/validation/refusal error for the system layer."""


class SysRefusal(SysError):
    """A recognized intent that policy refuses (secrets, egress, scope)."""


# ---------------------------------------------------------------------------
# Session cwd (jailed to user-space)
# ---------------------------------------------------------------------------

def _home_root() -> str:
    try:
        h = os.path.expanduser("~")
        if h and os.path.isdir(h):
            return os.path.realpath(h)
    except Exception:
        pass
    return os.path.realpath(os.getcwd())


_CWD = _home_root()


def cwd() -> str:
    return _CWD


def _set_cwd(path: str) -> str:
    global _CWD
    root = _home_root()
    p = os.path.realpath(path)
    if p != root and not p.startswith(root + os.sep):
        raise SysError("that path leaves user-space -- the terminal stays under home")
    if not os.path.isdir(p):
        raise SysError("no such directory")
    _CWD = p
    return _CWD


def _jail_path(seg: str) -> str:
    """One relative path segment (or a/b under cwd), resolved inside home."""
    if not seg or seg.startswith("-"):
        raise SysError("bad path argument")
    parts = seg.replace("\\", "/").split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise SysError("path traversal is not a thing here")
        if not SAFE_PATH_SEG.match(part):
            raise SysError("path parts: letters, digits, . _ - space (max 64)")
    p = os.path.realpath(os.path.join(_CWD, *parts))
    root = _home_root()
    if p != root and not p.startswith(root + os.sep):
        raise SysError("that path leaves user-space")
    return p


def _secret_scan(text: str) -> None:
    low = (text or "").lower()
    for w in SECRET_WORDS:
        if w in low:
            raise SysRefusal("plainspeak never touches the secret surface "
                             "(refused: '" + w + "')")


# ---------------------------------------------------------------------------
# The lowering table: intent -> plan
# A plan is a list of steps:
#   {display, argv, mutating, egress, scope, inverse_intent|None, internal|None}
# internal steps run in-process (cwd moves, file peeks) -- no subprocess.
# ---------------------------------------------------------------------------

def _ps(cmd: str) -> list[str]:
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd]


def _q(s: str) -> str:
    """Quote one validated arg for PowerShell display/command strings."""
    return "'" + s.replace("'", "''") + "'"


def parse_intent(text: str) -> dict[str, Any]:
    """Translate one plain-speak line into a typed sys intent (pure)."""
    t = (text or "").strip()
    _secret_scan(t)
    low = t.lower()

    if low in ("where am i", "where am i?", "pwd"):
        return {"intent": "whereami", "args": {}}
    if low in ("go home",):
        return {"intent": "cd_home", "args": {}}
    if low in ("go up", "go back"):
        return {"intent": "cd_up", "args": {}}
    m = re.match(r"^go (?:into|to) (.+)$", t, re.I)
    if m:
        return {"intent": "cd", "args": {"path": m.group(1).strip()}}
    if low in ("list what's here", "list whats here", "list here", "what's here", "whats here"):
        return {"intent": "ls", "args": {}}
    m = re.match(r"^find files named (\S+)$", t, re.I)
    if m:
        return {"intent": "find", "args": {"pattern": m.group(1)}}
    if low in ("free space", "disk free"):
        return {"intent": "df", "args": {}}
    if low in ("disk usage", "how big is this"):
        return {"intent": "du", "args": {}}
    m = re.match(r"^show file (.+)$", t, re.I)
    if m:
        return {"intent": "peek", "args": {"path": m.group(1).strip()}}
    m = re.match(r"^what'?s using port (\d{1,5})$", t, re.I)
    if m:
        return {"intent": "port", "args": {"port": int(m.group(1))}}
    if low in ("processes", "what's running", "whats running"):
        return {"intent": "ps", "args": {}}
    if low in ("system info", "about this machine"):
        return {"intent": "sysinfo", "args": {}}
    m = re.match(r"^make directory (\S+)$", t, re.I)
    if m:
        return {"intent": "mkdir", "args": {"name": m.group(1)}}
    m = re.match(r"^remove empty directory (\S+)$", t, re.I)
    if m:
        return {"intent": "rmdir", "args": {"name": m.group(1)}}
    m = re.match(r"^copy file (\S+) to (\S+)$", t, re.I)
    if m:
        return {"intent": "copy", "args": {"src": m.group(1), "dst": m.group(2)}}
    m = re.match(r"^move (\S+) to (\S+)$", t, re.I)
    if m:
        return {"intent": "move", "args": {"src": m.group(1), "dst": m.group(2)}}
    m = re.match(r"^kill process (\S+)$", t, re.I)
    if m:
        return {"intent": "kill", "args": {"name": m.group(1)}}
    m = re.match(r"^install package (\S+)$", t, re.I)
    if m:
        return {"intent": "install", "args": {"name": m.group(1)}}
    m = re.match(r"^(?:sudo|as admin|run as admin)\s+(.+)$", t, re.I)
    if m:
        # Escalation contract: admin is a DISTINCT, separately-confirmed,
        # separately-logged scope over an inner user-space intent.
        inner = parse_intent(m.group(1))
        return {"intent": "escalate", "args": {"inner": inner}}
    raise SysError("not a system intent")


def plan(intent: str, args: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower one intent into a plan of steps (pure -- validates only)."""
    if intent == "whereami":
        return [_internal("where am i", "whereami", {})]
    if intent == "cd_home":
        return [_internal("go home", "cd_home", {})]
    if intent == "cd_up":
        return [_internal("go up one directory", "cd_up", {})]
    if intent == "cd":
        p = _jail_path(args["path"])
        if not os.path.isdir(p):
            raise SysError("no such directory: " + args["path"])
        return [_internal("go into " + args["path"], "cd", {"path": p})]
    if intent == "peek":
        p = _jail_path(args["path"])
        if not os.path.isfile(p):
            raise SysError("no such file: " + args["path"])
        return [_internal("show file " + args["path"], "peek", {"path": p})]
    if intent == "ls":
        return [_step("list what's here",
                      _ps("Get-ChildItem -Force") if _IS_WIN else ["ls", "-la"])]
    if intent == "find":
        pat = args["pattern"]
        if not SAFE_PATTERN.match(pat):
            raise SysError("pattern: letters, digits, . _ - * ? (max 64)")
        if _IS_WIN:
            return [_step("find files named " + pat,
                          _ps("Get-ChildItem -Recurse -Depth 4 -Filter " + _q(pat) +
                              " -ErrorAction SilentlyContinue"))]
        return [_step("find files named " + pat,
                      ["find", ".", "-maxdepth", "4", "-name", pat])]
    if intent == "df":
        return [_step("free space",
                      _ps("Get-PSDrive -PSProvider FileSystem") if _IS_WIN
                      else ["df", "-h"])]
    if intent == "du":
        return [_step("disk usage of this directory",
                      _ps("(Get-ChildItem -Recurse -ErrorAction SilentlyContinue | "
                          "Measure-Object Length -Sum).Sum") if _IS_WIN
                      else ["du", "-sh", "."])]
    if intent == "port":
        n = int(args["port"])
        if not (1 <= n <= 65535):
            raise SysError("port must be 1..65535")
        if _IS_WIN:
            return [_step("what's using port %d" % n,
                          _ps("Get-NetTCPConnection -LocalPort %d -ErrorAction "
                              "SilentlyContinue" % n))]
        return [_step("what's using port %d" % n, ["ss", "-ltnp"],
                      grep=":%d" % n)]
    if intent == "ps":
        return [_step("processes",
                      _ps("Get-Process | Select-Object -First 30") if _IS_WIN
                      else ["ps", "aux"], head=30)]
    if intent == "sysinfo":
        return [_step("system info",
                      _ps("Get-CimInstance Win32_OperatingSystem | "
                          "Select-Object Caption, Version, OSArchitecture")
                      if _IS_WIN else ["uname", "-a"])]
    if intent == "mkdir":
        n = args["name"]
        if not SAFE_NAME.match(n):
            raise SysError("name: letters, digits, . _ - (max 64)")
        _jail_path(n)
        return [_step("make directory " + n,
                      _ps("New-Item -ItemType Directory -Name " + _q(n)) if _IS_WIN
                      else ["mkdir", n],
                      mutating=True, inverse="remove empty directory " + n)]
    if intent == "rmdir":
        n = args["name"]
        if not SAFE_NAME.match(n):
            raise SysError("name: letters, digits, . _ - (max 64)")
        p = _jail_path(n)
        if not os.path.isdir(p):
            raise SysError("no such directory: " + n)
        if os.listdir(p):
            raise SysError("directory is not empty -- plainspeak only removes empty ones")
        return [_step("remove empty directory " + n,
                      _ps("Remove-Item " + _q(n)) if _IS_WIN else ["rmdir", n],
                      mutating=True, inverse="make directory " + n)]
    if intent == "copy":
        s, d = args["src"], args["dst"]
        if not SAFE_NAME.match(s) or not SAFE_NAME.match(d):
            raise SysError("names: letters, digits, . _ - (max 64)")
        sp, dp = _jail_path(s), _jail_path(d)
        if not os.path.isfile(sp):
            raise SysError("no such file: " + s)
        if os.path.exists(dp):
            raise SysError("refusing to overwrite: " + d + " (never-clobber)")
        return [_step("copy file %s to %s" % (s, d),
                      _ps("Copy-Item " + _q(s) + " " + _q(d)) if _IS_WIN
                      else ["cp", "-n", s, d],
                      mutating=True, inverse=None)]
    if intent == "move":
        s, d = args["src"], args["dst"]
        if not SAFE_NAME.match(s) or not SAFE_NAME.match(d):
            raise SysError("names: letters, digits, . _ - (max 64)")
        sp, dp = _jail_path(s), _jail_path(d)
        if not os.path.exists(sp):
            raise SysError("no such file or directory: " + s)
        if os.path.exists(dp):
            raise SysError("refusing to overwrite: " + d + " (never-clobber)")
        return [_step("move %s to %s" % (s, d),
                      _ps("Move-Item " + _q(s) + " " + _q(d)) if _IS_WIN
                      else ["mv", "-n", s, d],
                      mutating=True, inverse="move %s to %s" % (d, s))]
    if intent == "kill":
        n = args["name"]
        if not SAFE_NAME.match(n):
            raise SysError("process name: letters, digits, . _ - (max 64)")
        low = n.lower()
        if low in ("python", "python3", "uvicorn", "hom3", "powershell", "pwsh"):
            raise SysRefusal("refusing to kill '" + n + "' -- that is the house itself")
        return [_step("kill process " + n,
                      _ps("Stop-Process -Name " + _q(n) + " -ErrorAction Stop")
                      if _IS_WIN else ["pkill", "-x", n],
                      mutating=True, inverse=None)]
    if intent == "install":
        n = args["name"]
        if not SAFE_NAME.match(n):
            raise SysError("package name: letters, digits, . _ - (max 64)")
        # Egress contract: the guard is the door. Refuse UNLESS the operator
        # has already turned the existing PyPI/egress opt-in ON. When allowed,
        # the step is marked egress=True so the attest records it as egress.
        if not _egress_allowed():
            raise SysRefusal("egress is off -- turn on the package/PyPI opt-in "
                             "(Security tab) to install through the guard")
        if _IS_WIN:
            step = _step("install package " + n,
                         _ps("winget install --id " + _q(n) + " -e"),
                         mutating=True, inverse=None)
        else:
            step = _step("install package " + n,
                         ["pip", "install", "--user", n],
                         mutating=True, inverse=None)
        step["egress"] = True
        step["irreversible"] = True   # a package install has no clean inverse
        return [step]
    if intent == "escalate":
        inner = args["inner"]
        inner_steps = plan(inner["intent"], inner["args"])
        for st in inner_steps:
            if not st.get("mutating"):
                raise SysError("escalation is only for mutating actions -- "
                               "'" + inner["intent"] + "' needs no admin")
            st["scope"] = "admin"
            st["display"] = "[admin] " + st["display"]
            if _IS_WIN:
                # PowerShell elevation marker; the runner honors scope=admin
                st["argv"] = _ps("Start-Process -Verb RunAs -Wait -FilePath " +
                                 _q(st["argv"][-1] if st["argv"] else ""))
            else:
                st["argv"] = ["sudo", "-n"] + st["argv"]
        return inner_steps
    raise SysError("unknown intent: " + str(intent))


def _egress_allowed() -> bool:
    """The existing knowing-opt-in for outbound package fetches."""
    try:
        from app import home_root
        if home_root.has_web_egress_consent():
            return True
    except Exception:
        pass
    return bool(os.environ.get("HOM3_ALLOW_PYPI"))


def _step(display: str, argv: list[str], mutating: bool = False,
          inverse: str | None = None, grep: str | None = None,
          head: int | None = None) -> dict[str, Any]:
    return {"kind": "exec", "display": display, "argv": argv,
            "mutating": mutating, "egress": False, "scope": "user",
            "inverse_intent": inverse, "grep": grep, "head": head,
            # Inverse contract: a mutation with no synthesizable inverse is
            # surfaced as irreversible so the operator confirms that knowingly.
            "irreversible": bool(mutating and inverse is None)}


def _internal(display: str, op: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "internal", "display": display, "op": op, "args": args,
            "mutating": False, "egress": False, "scope": "user",
            "inverse_intent": None}


def native_preview(steps: list[dict[str, Any]]) -> str:
    """The preview contract: the whole plan rendered in native syntax."""
    shell = "powershell" if _IS_WIN else "bash"
    lines = []
    for s in steps:
        if s["kind"] == "internal":
            lines.append("(internal) " + s["display"])
        else:
            cmd = (" ".join(s["argv"][4:]) if (_IS_WIN and len(s["argv"]) > 4)
                   else " ".join(s["argv"]))
            tag = ""
            if s.get("scope") == "admin":
                tag += " [ADMIN]"
            if s["mutating"]:
                tag += " [MUTATES]"
            if s.get("egress"):
                tag += " [EGRESS]"
            if s.get("irreversible"):
                tag += " [IRREVERSIBLE]"
            lines.append("(%s) %s%s" % (shell, cmd, tag))
    return "\n".join(lines)


def is_read_only(steps: list[dict[str, Any]]) -> bool:
    return all(not s["mutating"] for s in steps)


# Hard DESTRUCTIVE class. These are never covered by plan-level confirm
# or session elevation; the operator must type the target name to proceed.
# Detection is on the lowered argv (what actually runs), not the words.
_DESTRUCTIVE_TOKENS = (
    "rm -r", "rm -rf", "rmdir /s", "remove-item -recurse",
    "mkfs", "format ", "format.com", "diskpart", "fdisk", "parted",
    "dd if=", "dd of=", ">nul 2>&1 del /f /s", "del /f /s /q",
    "truncate -s 0", "shred ", "> ", "chmod -r", "icacls",
    "takeown", "reg delete",
)


def destructive_target(steps: list[dict[str, Any]]) -> str:
    """If any step is destructive, return a short human target string the
    operator must retype to confirm; else "". The target is the last path/
    name segment the plan acts on, so the operator names what dies."""
    for s in steps:
        if s["kind"] != "exec":
            continue
        argv = s.get("argv") or []
        low = " ".join(argv).lower()
        if _IS_WIN and len(argv) > 4:
            low = " ".join(argv[4:]).lower()
        for tok in _DESTRUCTIVE_TOKENS:
            if tok in low:
                tgt = ""
                for a in reversed(argv):
                    aa = str(a).strip()
                    if aa and not aa.startswith("-") and "\\" not in aa[:1]:
                        seg = aa.replace("\\", "/").rstrip("/").split("/")[-1]
                        if seg and seg not in (".", ".."):
                            tgt = seg[:64]
                            break
                return tgt or "TARGET"
    return ""


# ---------------------------------------------------------------------------
# Execution + attest (Core-side; called only from the confirm path or the
# read-only autorun path)
# ---------------------------------------------------------------------------

def run_steps(steps: list[dict[str, Any]], intent_text: str,
              attest: bool, surface: str = "room") -> dict[str, Any]:
    """Execute a plan in order. Mutating plans MUST come here via confirm and
    with attest=True: each exec step attests command_exec/v1 AFTER running,
    with the real exit code. Read-only autorun passes attest=False."""
    outputs: list[str] = []
    exits: list[int] = []
    inverse: str | None = None
    last_eid = 0
    warn = False
    for s in steps:
        if s["kind"] == "internal":
            outputs.append(_run_internal(s))
            exits.append(0)
            continue
        exit_code, out = _run_exec(s)
        exits.append(exit_code)
        outputs.append(out)
        if attest:
            eid = _attest(intent_text, s, exit_code, out, surface=surface)
            if eid:
                last_eid = eid
            else:
                warn = True
        if s.get("inverse_intent"):
            inverse = s["inverse_intent"]
        if exit_code != 0 and s is not steps[-1]:
            outputs.append("(stopped: step exited %d)" % exit_code)
            break
    return {"output": "\n".join(o for o in outputs if o).strip(),
            "exit": exits[-1] if exits else 0,
            "inverse_intent": inverse, "last_eid": last_eid,
            "attest_warning": warn}


def _run_exec(s: dict[str, Any]) -> tuple[int, str]:
    try:
        # Started through app/child_procs.py, so HOM3 stops it when HOM3
        # stops or when it runs past the timeout
        from app import child_procs
        r = child_procs.run(s["argv"], what="PlainSpeak: " + str(s.get("display") or "")[:60],
                            cwd=_CWD, capture_output=True, text=True, timeout=TIMEOUT_S)
        out = (r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")
        code = int(r.returncode)
    except subprocess.TimeoutExpired:
        return 124, "(timed out after %ds)" % TIMEOUT_S
    except FileNotFoundError:
        return 127, "(command not available on this system)"
    except Exception as exc:
        return 1, "(failed to run: %s)" % exc
    if s.get("grep"):
        needle = s["grep"]
        out = "\n".join(ln for ln in out.splitlines() if needle in ln) \
              or "(nothing on that port)"
    if s.get("head"):
        out = "\n".join(out.splitlines()[: int(s["head"])])
    if len(out) > OUT_CAP:
        out = out[:OUT_CAP] + "\n(...truncated)"
    return code, out.strip()


def _run_internal(s: dict[str, Any]) -> str:
    op, a = s["op"], s["args"]
    if op == "whereami":
        return _CWD
    if op == "cd_home":
        return "now in " + _set_cwd(_home_root())
    if op == "cd_up":
        return "now in " + _set_cwd(os.path.dirname(_CWD) or _CWD)
    if op == "cd":
        return "now in " + _set_cwd(a["path"])
    if op == "peek":
        with open(a["path"], "r", encoding="utf-8", errors="replace") as f:
            data = f.read(OUT_CAP)
        return data + ("\n(...truncated)" if len(data) >= OUT_CAP else "")
    return ""


def _attest(intent_text: str, s: dict[str, Any], exit_code: int, out: str,
            surface: str = "room") -> int:
    """command_exec/v1, written AFTER execution with the real exit code.
    Returns the event id (0 if it did not persist)."""
    from app import ops_chain
    shell = "powershell" if _IS_WIN else "bash"
    cmd = (" ".join(s["argv"][4:]) if (_IS_WIN and len(s["argv"]) > 4)
           else " ".join(s["argv"]))
    eid = ops_chain.emit(KIND, {
        "intent": intent_text[:200], "shell": shell, "command": cmd[:400],
        "mutating": bool(s["mutating"]), "egress": bool(s["egress"]),
        "scope": s.get("scope", "user"), "exit": int(exit_code),
        "out_chars": len(out or ""), "cwd": _CWD,
        "surface": "script" if surface == "script" else "room",
    })
    return int(eid or 0)


def attest_refusal(intent_text: str, reason: str) -> None:
    """A refusal is itself provenance (secret surface, scope, egress)."""
    from app import ops_chain
    try:
        ops_chain.emit(KIND, {
            "intent": intent_text[:200], "shell": "-", "command": "(refused)",
            "mutating": False, "egress": False, "scope": "user",
            "exit": -1, "refused": True, "reason": reason[:200], "cwd": _CWD,
        })
    except Exception:
        pass
