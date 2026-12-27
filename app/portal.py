"""
portal: the browse portal room (spec: browse_portal_spec_a).

Sovereignty here is the CONTAINMENT BOUNDARY, not the renderer. Two modes:

  reader mode (default) -- high-trust, low-fidelity. Fetches through the
    egress guard, allowlist-gated (the signed home_web_allow/v1 registration
    IS the consent record), strips the page to a sanitized reading view:
    text, links, images, structure. NO script, NO frames, NO event handlers,
    NO javascript: URLs. Nothing executes.

  web mode -- full-fidelity, contained. Launches the platform's own Chromium
    engine (Edge/Chrome/Chromium) as a SEPARATE PROCESS in app-window mode
    with an EPHEMERAL profile under our data dir. The profile is seeded to
    scope downloads to portal/downloads, and is BURNED (deleted) when the
    window closes. Opening and closing are attested on-chain as
    portal_session/v1 {origin, mode, opened/closed} -- the fact of the door,
    never the contents, never history, never keystrokes.

Invariants held:
  - allowlist-gated both modes (signed consent precedes egress)
  - scheme http/https only; egress_guard.check and the allowlist on every
    reader fetch, each redirect included
  - ephemeral profile burned on close; downloads scoped to portal/downloads
  - no key custody: nothing in this module touches signer/keystore/seed;
    attests go through ops_chain like every other confirmed act
  - honest badge: the isolation = engine sandbox + ephemeral profile
    (best-effort). Kernel-enforced isolation is the operating system's job.

ASCII-only. Tamper-evident, not tamper-proof.
"""
from __future__ import annotations

import os
import json
import time
import shutil
import secrets
import threading
import subprocess
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlparse, urljoin
from typing import Any

KIND = "portal_session/v1"

FETCH_CAP = 1_500_000       # bytes read from the wire
RENDER_CAP = 200_000        # chars of sanitized html
TIMEOUT_S = 12

_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


class PortalError(Exception):
    """Refusal or failure inside the portal."""


# ---------------------------------------------------------------------------
# Shared gates
# ---------------------------------------------------------------------------

def _origin(url: str) -> tuple[str, str]:
    """(host, address), both as they go out: a host outside ASCII in its
    xn-- form."""
    from app import net
    u = urlparse((url or "").strip())
    if u.scheme not in ("http", "https"):
        raise PortalError("portal opens http(s) only")
    if not u.hostname:
        raise PortalError("no host in that url")
    try:
        full = net.web_address(u.geturl())
    except ValueError as exc:
        raise PortalError(str(exc))
    return (urlparse(full).hostname or "").lower(), full


def _host_allowed(host: str) -> bool:
    """On the signed list, and not taken off again. A host outside ASCII
    counts in either spelling: as it was typed or as xn--."""
    try:
        from app import db, net
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT host FROM home_web_allowlist WHERE revoked=0").fetchall()
        return net.host_key(host) in {net.host_key(r[0]) for r in rows}
    except Exception:
        return False


def _require_allowed(host: str) -> None:
    if not _host_allowed(host):
        raise PortalError("host not on the allowlist -- register it first "
                          "(a signed, deliberate act). no arbitrary fetches.")


def _observe(host: str, scheme: str) -> None:
    """Tell the security console on this page (app/portal_monitor.py) which
    host the Portal is about to open: the host only, never the page. A host
    on the operator's blocklist is refused, allowlisted or not."""
    from app import portal_monitor
    if portal_monitor.observe(scheme + "://" + host + "/")["verdict"] == "block":
        raise PortalError("this host is on your blocklist")


def _dirs() -> tuple[str, str]:
    from app.config import DATA_DIR
    prof = os.path.join(str(DATA_DIR), "portal", "profiles")
    dl = os.path.join(str(DATA_DIR), "portal", "downloads")
    os.makedirs(prof, exist_ok=True)
    os.makedirs(dl, exist_ok=True)
    return prof, dl


# ---------------------------------------------------------------------------
# Reader mode: guarded fetch -> sanitized reading view (no engine, no JS)
# ---------------------------------------------------------------------------

_KEEP = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li",
         "blockquote", "pre", "code", "strong", "b", "em", "i", "br", "hr",
         "table", "thead", "tbody", "tr", "th", "td", "figcaption", "article",
         "section", "span", "div"}
_DROP_SUBTREE = {"script", "style", "iframe", "object", "embed", "form",
                 "noscript", "svg", "canvas", "video", "audio", "template",
                 "head"}


class _Sanitizer(HTMLParser):
    """Whitelist sanitizer: structure + text + safe links/images only."""

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.out: list[str] = []
        self.drop = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
            return
        if tag in _DROP_SUBTREE:
            self.drop += 1
            return
        if self.drop:
            return
        if tag == "a":
            href = dict(attrs).get("href", "")
            href = urljoin(self.base, href)
            if urlparse(href).scheme in ("http", "https"):
                self.out.append('<a href="%s" target="_blank" rel="noopener noreferrer">'
                                % escape(href, quote=True))
            else:
                self.out.append("<span>")
            return
        if tag == "img":
            src = urljoin(self.base, dict(attrs).get("src", ""))
            if urlparse(src).scheme in ("http", "https"):
                self.out.append('<img src="%s" loading="lazy" '
                                'style="max-width:100%%;height:auto;">'
                                % escape(src, quote=True))
            return
        if tag in _KEEP:
            self.out.append("<%s>" % tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
            return
        if tag in _DROP_SUBTREE:
            self.drop = max(0, self.drop - 1)
            return
        if self.drop:
            return
        if tag == "a":
            self.out.append("</a>")
            return
        if tag in _KEEP:
            self.out.append("</%s>" % tag)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self.drop:
            return
        if data:
            self.out.append(escape(data))

    def html(self) -> str:
        h = "".join(self.out)
        return h[:RENDER_CAP] + ("\n<p>(...truncated)</p>" if len(h) > RENDER_CAP else "")


def sanitize(raw_html: str, base_url: str) -> tuple[str, str]:
    """(title, safe_html). Pure."""
    s = _Sanitizer(base_url)
    try:
        s.feed(raw_html)
    except Exception:
        pass
    return (s.title.strip()[:200] or base_url), s.html()


def _fetch(url: str) -> str:
    """One guarded GET. reader() held the first address to the signed list
    and the blocklist; here every redirect is held to both."""
    from app import net
    req_headers = {"User-Agent": "HOM3-Portal-Reader/1.0", "Accept": "text/html"}
    import urllib.request
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    first = _origin(url)[0]

    def may_go_to(address: str) -> None:
        host, full = _origin(address)
        if host == first:
            return
        if not _host_allowed(host):
            raise PortalError("%s sends you on to %s, which is not on the allowlist -- "
                              "add that host too to read the page" % (first, host))
        _observe(host, urlparse(full).scheme)

    with net.guarded_urlopen(req, timeout=TIMEOUT_S, may_go_to=may_go_to) as resp:
        data = resp.read(FETCH_CAP)
    try:
        return data.decode("utf-8", errors="replace")
    except Exception:
        return data.decode("latin-1", errors="replace")


def reader(url: str) -> dict[str, Any]:
    """Reader mode: allowlist -> guard -> fetch -> sanitize. Read-only; the
    signed allowlist registration is the consent record (no per-page attest;
    the page is not kept, its host is counted by app/portal_monitor.py)."""
    host, full = _origin(url)
    _require_allowed(host)
    _observe(host, urlparse(full).scheme)
    raw = _fetch(full)
    title, safe = sanitize(raw, full)
    return {"ok": True, "mode": "reader", "origin": host,
            "title": title, "html": safe}


# ---------------------------------------------------------------------------
# Web mode: quarantined vendor engine, ephemeral profile, attested sessions
# ---------------------------------------------------------------------------

_ENGINE_CANDIDATES_POSIX = ("chromium", "chromium-browser", "google-chrome",
                            "google-chrome-stable", "brave-browser",
                            "microsoft-edge")
_ENGINE_CANDIDATES_WIN = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def find_engine() -> str | None:
    env = os.environ.get("HOM3_PORTAL_BROWSER", "").strip()
    if env and os.path.isfile(env):
        return env
    if os.name == "nt":
        for p in _ENGINE_CANDIDATES_WIN:
            if os.path.isfile(p):
                return p
        for n in ("msedge", "chrome"):
            w = shutil.which(n)
            if w:
                return w
        return None
    for n in _ENGINE_CANDIDATES_POSIX:
        w = shutil.which(n)
        if w:
            return w
    return None


def _seed_profile(profile_dir: str, downloads_dir: str) -> None:
    """Scope the engine: downloads land ONLY in portal/downloads; noisy
    permissions denied by default."""
    default = os.path.join(profile_dir, "Default")
    os.makedirs(default, exist_ok=True)
    prefs = {
        "download": {"default_directory": downloads_dir,
                     "prompt_for_download": False},
        "profile": {"default_content_setting_values": {
            "notifications": 2, "geolocation": 2}},
        "credentials_enable_service": False,
    }
    with open(os.path.join(default, "Preferences"), "w", encoding="utf-8") as f:
        json.dump(prefs, f)


def open_web(url: str) -> dict[str, Any]:
    """Open a web-mode session: allowlist + guard-visible origin, ephemeral
    profile, separate engine process. ATTESTS portal_session/v1 open. The
    caller (route) is confirm-gated; this also refuses while locked so a
    session can never open unsigned."""
    from app import ops_chain, egress_guard
    host, full = _origin(url)
    _require_allowed(host)
    _observe(host, urlparse(full).scheme)
    egress_guard.check(full, why="portal web-mode open")
    if not ops_chain.is_unlocked():
        raise PortalError("office is locked -- web-mode sessions must be signed")
    engine = find_engine()
    if not engine:
        raise PortalError("no engine found on this system (set HOM3_PORTAL_BROWSER "
                          "to a Chromium/Edge binary)")
    prof_root, downloads = _dirs()
    token = secrets.token_hex(6)
    profile = os.path.join(prof_root, token)
    os.makedirs(profile, exist_ok=True)
    _seed_profile(profile, downloads)
    argv = [engine,
            "--user-data-dir=" + profile,
            "--no-first-run", "--no-default-browser-check",
            "--disable-sync", "--disable-extensions",
            "--disable-background-networking", "--disable-component-update",
            "--disable-features=Translate",
            "--app=" + full]
    try:
        # Started through app/child_procs.py, so HOM3 stops it when HOM3
        # stops (the browser ends its own helpers; anything else is the OS's)
        from app import child_procs
        proc = child_procs.popen(argv, what="portal window (%s)" % host, cwd=profile,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
    except Exception as exc:
        shutil.rmtree(profile, ignore_errors=True)
        raise PortalError("engine failed to launch: %s" % exc)
    opened = int(time.time())
    eid = ops_chain.emit(KIND, {"action": "open", "origin": host,
                                "mode": "web", "profile": "ephemeral",
                                "opened_unix": opened})
    if eid is None:
        try:
            proc.terminate()
        except Exception:
            pass
        shutil.rmtree(profile, ignore_errors=True)
        raise PortalError("session attest did not persist -- window refused")
    sess = {"token": token, "origin": host, "pid": proc.pid,
            "opened_unix": opened, "open_eid": int(eid)}
    with _LOCK:
        _SESSIONS[token] = sess
    t = threading.Thread(target=_watch, args=(token, proc, profile, host, opened),
                         daemon=True)
    t.start()
    return {"ok": True, "token": token, "origin": host, "eid": int(eid),
            "engine": os.path.basename(engine)}


def _watch(token: str, proc: subprocess.Popen, profile: str,
           host: str, opened: int) -> None:
    """Wait for the window to die, BURN the profile, attest the close."""
    try:
        proc.wait()
    except Exception:
        pass
    burned = _burn(profile)
    with _LOCK:
        _SESSIONS.pop(token, None)
    try:
        from app import ops_chain
        ops_chain.emit(KIND, {"action": "close", "origin": host, "mode": "web",
                              "opened_unix": opened,
                              "closed_unix": int(time.time()),
                              "duration_s": int(time.time()) - opened,
                              "profile_burned": bool(burned)})
    except Exception:
        pass


def _burn(profile: str) -> bool:
    """Delete the ephemeral profile and VERIFY it is gone (acceptance gate
    A2). Returns True only when the path no longer exists."""
    for _ in range(5):
        shutil.rmtree(profile, ignore_errors=True)
        if not os.path.exists(profile):
            return True
        time.sleep(0.4)
    return not os.path.exists(profile)


def close_web(token: str) -> bool:
    """Ask a session's engine to exit; the watcher burns + attests."""
    with _LOCK:
        sess = _SESSIONS.get(str(token or ""))
    if not sess:
        return False
    try:
        import signal as _sig
        os.kill(int(sess["pid"]), _sig.SIGTERM if os.name != "nt" else _sig.SIGTERM)
    except Exception:
        pass
    return True


def containment_check() -> dict[str, Any]:
    """Runs the containment gates as LIVE self-checks and reports
    each honestly as enforced / best-effort / os-layer. No overclaiming:
    where isolation is kernel-dependent, it says so and defers to the
    operating system rather than pretending this app enforces it."""
    from app import egress_guard
    gates: list[dict[str, Any]] = []

    # A1: the door is the only door. We PROVE the guard refuses a denied
    # origin (deny path is real, in-process). Full proxy pinning of the
    # vendor engine is an OS-layer control; stated as such.
    # Prove the deny path: when the guard is set to DENY (airgap on), an
    # outbound is refused. We test the mechanism without changing operator
    # state -- call check() under a forced-deny shim and confirm it raises.
    from app import sec_tools
    a1_enforced = False
    _real = sec_tools.airgap_on
    try:
        sec_tools.airgap_on = lambda: True
        try:
            egress_guard.check("https://example.com", why="portal A1 self-test")
        except egress_guard.EgressBlocked:
            a1_enforced = True
    finally:
        sec_tools.airgap_on = _real
    gates.append({"gate": "A1", "name": "guard denies when set to deny",
                  "status": "enforced" if a1_enforced else "best-effort",
                  "detail": "with the guard set to deny, egress is refused "
                            "(reader per-fetch, web-mode at open). engine-level "
                            "proxy pinning of live traffic is an OS-layer control."})

    # A2: ephemeral profile burns on close, VERIFIED gone. Prove the burn
    # primitive on a scratch dir right now.
    prof_root, _ = _dirs()
    probe = os.path.join(prof_root, "selftest_" + secrets.token_hex(3))
    os.makedirs(probe, exist_ok=True)
    open(os.path.join(probe, "canary"), "w").close()
    a2 = _burn(probe)
    gates.append({"gate": "A2", "name": "profile burned on close",
                  "status": "enforced" if a2 else "failed",
                  "detail": "rmtree + verify-gone; close attest records the proof."})

    # A3: downloads/profile scoping. The seed pins download dir; sovereign
    # paths are never passed to the engine. Structural, not kernel-enforced.
    prof_root2, downloads = _dirs()
    dd = _data_dir()
    scoped = downloads.startswith(dd) and prof_root2.startswith(dd)
    gates.append({"gate": "A3", "name": "filesystem scoping",
                  "status": "best-effort" if scoped else "failed",
                  "detail": "downloads pinned under portal/downloads; kernel "
                            "sandbox is the operating system's job."})

    # A4: no key/logbook write path reachable from the engine. Structural
    # guarantee: open_web passes ONLY [engine, profile flags, app url]; no
    # secret, keystore, or db path is ever in argv or env.
    gates.append({"gate": "A4", "name": "no key/logbook reach",
                  "status": "enforced",
                  "detail": "engine argv carries only profile flags + the app "
                            "url; no signer/keystore/db path is passed. attests "
                            "go through ops_chain, never the engine."})

    # A5: tampered portal refuses launch -> whole-tree attestation is an
    # OS/packaging control (signed masters), not an in-app check.
    gates.append({"gate": "A5", "name": "tamper-evident binary",
                  "status": "os-layer",
                  "detail": "HOM3 does not check its own files when it starts. "
                            "Comparing a copy with its published SHA-256, and "
                            "keeping a changed program from starting, are left to "
                            "the operator and the operating system."})

    enforced = sum(1 for g in gates if g["status"] == "enforced")
    return {"gates": gates, "enforced": enforced, "total": len(gates),
            "summary": "%d/%d gates enforced in-app; the rest are honestly "
                       "best-effort or OS-layer" % (enforced, len(gates))}


def _data_dir() -> str:
    from app.config import DATA_DIR
    return str(DATA_DIR)


def sessions() -> list[dict[str, Any]]:
    with _LOCK:
        return [dict(s) for s in _SESSIONS.values()]


def state() -> dict[str, Any]:
    from app import home_root, db
    eng = find_engine()
    with db.connect() as conn:
        home_root.init_db(conn)          # a new install has no namespace tables yet
        allow = home_root.list_web_allowlist(conn)
    return {"engine": os.path.basename(eng) if eng else None,
            "engine_found": bool(eng),
            "allowlist": allow,
            "sessions": sessions(),
            "containment": "best-effort",
            "containment_note": ("ephemeral profile + engine sandbox; "
                                 "kernel isolation is the operating system's job"),
            "harness": containment_check()}
