"""Security tools. Operator decision: WARNINGS AND AUDITS, never
app-blocking — these tools surface truth and the operator decides. The one
exception, by explicit operator request: connection KILL controls (chat
leave, airgap toggle), which stop HOME's OWN egress only. Nothing here
touches other apps or the OS firewall — that's the external hardware
watcher's job; we complement the moat, we don't cosplay an EDR.

Five audits in this shipment:
  1 logbook    — verify_chain() over every signer chain: nothing altered,
                 nothing dropped, signatures sound.
  3 vault      — key/PIN posture: device card, PIN scopes set, lock state.
  5 integrity  — SHA-256 baseline of the app tree; diff on demand.
  8 secrets    — plaintext key/passphrase patterns in data/config (reports
                 PATHS only; never prints a secret).
  2 egress     — live outbound connections of THIS process tree (psutil),
                 against the declared-egress map (providers, chat, ollama).
  7 airgap     — soft kill-switch: HOME refuses all non-loopback egress
                 (router + chat). Honest scope: governs HOME's own calls;
                 the browser's <audio> radio streams are user-driven client
                 fetches and are disclosed, not silently blocked.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
_BASELINE = DATA / "security_baseline.json"
_AIRGAP = DATA / "airgap.json"

# ---------- 7. airgap ----------
def airgap_on() -> bool:
    try:
        return bool(json.loads(_AIRGAP.read_text()).get("on"))
    except FileNotFoundError:
        return False                # nobody has set it
    except (OSError, ValueError, AttributeError):
        return True                 # set, but unreadable: stay shut


def airgap_is_set() -> bool:
    """Has airgap been set on this install, on or off?"""
    return _AIRGAP.exists()


def set_airgap(on: bool) -> dict:
    DATA.mkdir(parents=True, exist_ok=True)
    _AIRGAP.write_text(json.dumps({"on": bool(on), "set_unix": int(time.time())}))
    return {"ok": True, "airgap": bool(on)}


# ---------- 1. logbook ----------
def logbook_report() -> dict:
    try:
        from app import logbook as _lb, db as _db
        with _db.connect() as conn:
            ok, bad_id, msg = _lb.verify_chain(conn)
            try:                    # Reported, not a failure
                back = _lb.time_steps_back(conn)
            except Exception:
                back = {"count": 0, "first": []}
        return {"tool": "logbook", "ok": bool(ok),
                "detail": {"message": msg, "first_bad_event_id": bad_id,
                           "time_steps_back": back["count"],
                           "time_steps_back_first": back["first"][:5]}}
    except Exception as e:
        return {"tool": "logbook", "ok": False, "detail": {"error": f"verify failed to run: {e}"}}


# ---------- 3. vault / key posture ----------
def vault_report() -> dict:
    out = {"tool": "vault", "ok": True, "detail": {}}
    d = out["detail"]
    card = ROOT / "firstmate" / "data" / "fm_device.json"
    try:
        if card.exists():
            c = json.loads(card.read_text())
            d["device_card"] = {k: c.get(k) for k in ("device_pubkey", "created_unix", "kdf")
                                if k in c}
        else:
            d["device_card"] = "absent (First Mate not provisioned on this install)"
    except (OSError, ValueError) as e:
        d["device_card"] = f"unreadable: {e}"
    try:
        from app import pin as _pin, db as _db
        with _db.connect() as conn:
            scopes = []
            for scope in ("room:office", "room:library", "room:vault", "avatar"):
                try:
                    if _pin.is_set(conn, scope):
                        scopes.append(scope)
                except Exception:
                    continue
        d["pin_scopes_set"] = scopes or ["none — set PINs in their rooms"]
        out["ok"] = bool(scopes)
    except Exception as e:
        d["pin_scopes_set"] = f"unreadable: {e}"
    try:
        from app import ops_chain
        d["session_unlocked"] = bool(ops_chain.is_unlocked())
    except Exception:
        pass
    return out


# ---------- 5. file integrity ----------
_WATCH = ("app", "scripts", "app/templates")

def _tree_hashes() -> dict:
    hashes = {}
    for rel in _WATCH:
        base = ROOT / rel
        if not base.exists():
            continue
        for f in sorted(base.rglob("*")):
            if not f.is_file() or "__pycache__" in f.parts or f.suffix == ".pyc":
                continue
            try:
                hashes[str(f.relative_to(ROOT))] = hashlib.sha256(f.read_bytes()).hexdigest()
            except OSError:
                continue
    return hashes


def baseline_write() -> dict:
    DATA.mkdir(parents=True, exist_ok=True)
    h = _tree_hashes()
    _BASELINE.write_text(json.dumps({"taken_unix": int(time.time()), "hashes": h}, indent=1))
    return {"ok": True, "files": len(h)}


def integrity_report() -> dict:
    if not _BASELINE.exists():
        return {"tool": "integrity", "ok": None,
                "detail": {"note": "no baseline yet — take one after each update you trust"}}
    try:
        base = json.loads(_BASELINE.read_text())
        old = base.get("hashes", {})
        new = _tree_hashes()
        changed = sorted(k for k in old if k in new and old[k] != new[k])
        added = sorted(k for k in new if k not in old)
        removed = sorted(k for k in old if k not in new)
        ok = not (changed or added or removed)
        return {"tool": "integrity", "ok": ok,
                "detail": {"baseline_unix": base.get("taken_unix"),
                            "changed": changed[:50], "added": added[:50],
                            "removed": removed[:50]}}
    except (OSError, ValueError) as e:
        return {"tool": "integrity", "ok": False, "detail": {"error": str(e)}}


# ---------- 8. secrets scan ----------
_SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "PEM private key"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}"), "API secret key pattern"),
    (re.compile(r"\bxox[bap]-[A-Za-z0-9-]{10,}"), "token pattern"),
    (re.compile(r"(?i)\b(passphrase|password|api[_-]?key)\s*[:=]\s*['\"][^'\"]{6,}"), "plaintext credential assignment"),
]

def secrets_report() -> dict:
    findings = []
    scan_roots = [DATA, ROOT / "config"] if (ROOT / "config").exists() else [DATA]
    for base in scan_roots:
        if not base.exists():
            continue
        for f in base.rglob("*"):
            if not f.is_file() or f.stat().st_size > 2_000_000:
                continue
            if f.suffix.lower() in (".wav", ".mp3", ".mp4", ".webm", ".png", ".jpg",
                                     ".onnx", ".bin", ".db", ".sqlite", ".gguf"):
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for pat, label in _SECRET_PATTERNS:
                if pat.search(text):
                    findings.append({"path": str(f.relative_to(ROOT)), "kind": label})
                    break  # one finding per file; never print contents
    return {"tool": "secrets", "ok": not findings, "detail": {"findings": findings[:50]}}


# ---------- 2. egress / live connections ----------
def declared_egress() -> list[dict]:
    out = [{"name": "Ollama (parlor/office)", "where": "127.0.0.1:11434",
            "local": True, "why": "model inference (its cloud models, tags ending in cloud, run on "
                                  "Ollama's servers: airgap refuses those)"}]
    # Public data HOM3 fetches by itself while airgap is off, or for a page
    # that is open. All of it goes through the egress guard.
    for name, where, why in (
            ("by itself: trading pools", "*.publicnode.com, *.drpc.org, rpc.ankr.com, mainnet.base.org, "
             "arb1.arbitrum.io, mainnet.optimism.io", "pool prices, every two minutes"),
            ("by itself: SEC filings", "efts.sec.gov, www.sec.gov", "new Form D filings, at start and once a day"),
            ("by itself: TechCrunch", "techcrunch.com", "its venture feed, at start and once a day"),
            ("by itself: Polymarket", "gamma-api.polymarket.com, data-api.polymarket.com, lb-api.polymarket.com",
             "Paulie's paper picks, at start and every six hours; open paper positions; the market pages"),
            ("by itself: prices for the pools", "api.coingecko.com", "the price of ether, with the trading pools"),
            ("by itself: end-of-day report", "api.llama.fi", "trading volumes, once a day after 4 pm Pacific"),
            ("open page: prices", "api.coingecko.com", "the Bitcoin price at the top of each page; coin prices"),
            ("open page: markets", "api.hyperliquid.xyz, indexer.dydx.trade, api.jup.ag, api.dexscreener.com, "
             "api.llama.fi", "Dashboard, Arbie, SolSurfer and Messages, while they are open"),
            ("when you ask: research", "query1/query2.finance.yahoo.com, api.stlouisfed.org, news feeds "
             "(CNBC, MarketWatch, Yahoo, NYT, NPR, Seeking Alpha)", "the Research page and your watchlist"),
            ("when you ask: vault", "blockstream.info and public chain nodes", "balances of the addresses you added"),
            ("when you ask: voices", "huggingface.co", "voice model files")):
        out.append({"name": name, "where": where, "local": False, "why": why})
    try:
        from app import model_router
        for name, p in model_router.load()["providers"].items():
            base = p.get("base_url", "")
            out.append({"name": f"provider:{name}", "where": base,
                        "local": model_router._is_loopback(base),
                        "why": f"model provider ({p.get('kind')})"})
    except Exception:
        pass
    try:
        from app import nft_library
        cfg = nft_library.settings()
        for name, ch in cfg["chains"].items():
            out.append({"name": f"nft:{name}", "where": ch.get("rpc", ""),
                        "local": False, "why": "NFT library RPC (view-only)"})
        out.append({"name": "nft:ipfs", "where": cfg.get("ipfs_gateway", ""),
                    "local": False, "why": "NFT metadata/image gateway"})
    except Exception:
        pass
    try:
        from app import creative_router
        for pr in creative_router.provider_status():
            if pr.get("configured"):
                out.append({"name": f"creative:{pr['name']}",
                            "where": pr.get("kind", ""), "local": False,
                            "why": "creative generation (operator-configured, key by env name)"})
    except Exception:
        pass
    # Review note: declared egress must include CLIENT-SIDE fetches too — these
    # leave from the browser, not the server, and are sealed by the airgap CSP.
    out.append({"name": "client:radio", "where": "user-chosen stream URLs",
                "local": False, "why": "browser <audio> radio (client-side; CSP-sealed under airgap)",
                "client_side": True})
    # Music tab, server side. Both go through net.guarded_urlopen, so
    # airgap refuses them before any socket opens.
    out.append({"name": "music:now-playing", "where": "the station you are playing",
                "local": False, "why": "song title the station sends (ICY), only while you listen"})
    out.append({"name": "music:directory", "where": "*.api.radio-browser.info",
                "local": False, "why": "station search, only when you search"})
    # Browsing the station directory by style, country or most played
    out.append({"name": "music:directory-browse", "where": "*.api.radio-browser.info",
                "local": False, "why": "stations by style, by country or most played, only when you pick one"})
    # The logbook's anchors (they were never on this list). The
    # scheduler sends a batch's Merkle root to the calendars and asks them
    # for the finished proof; a block source is contacted only when the
    # operator presses Check the block. All through app/net.py: airgap
    # refuses each before a socket opens.
    try:
        from app import anchors as _anchors
        _cals = ", ".join(c.split("//")[-1] for c in _anchors.CALENDARS)
    except Exception:
        _cals = "the OpenTimestamps calendars"
    out.append({"name": "logbook:anchors", "where": _cals,
                "local": False, "why": "an anchor batch's Merkle root (a hash), for a Bitcoin timestamp"})
    out.append({"name": "logbook:anchor-proofs",
                "where": "*.calendar.opentimestamps.org, *.calendar.eternitywall.com, "
                         "*.calendar.catallaxy.com",
                "local": False, "why": "a batch's finished proof, from the calendar that holds it"})
    try:
        from app import anchor_proofs as _anchor_proofs
        out.append({"name": "logbook:block-check",
                    "where": ", ".join(_anchor_proofs.settings()["block_sources"]),
                    "local": False,
                    "why": "a Bitcoin block header, only when you press Check the block "
                           "(Audit page, or a release in Studio)"})
    except Exception:
        pass
    out.append({"name": "client:nft-images", "where": "IPFS/HTTP image URLs in metadata",
                "local": False, "why": "browser <img> NFT art (client-side; CSP-sealed under airgap)",
                "client_side": True})
    try:
        from app import stream_chat
        st = stream_chat.status_and_recent()
        if st.get("channel"):
            out.append({"name": f"chat:{st.get('platform')}", "where": st["channel"],
                        "local": False, "why": "read-only stream chat",
                        "live": st.get("connected")})
    except Exception:
        pass
    return out


def live_connections() -> dict:
    try:
        import psutil
        me = psutil.Process(os.getpid())
        procs = [me] + me.children(recursive=True)
        conns = []
        for proc in procs:
            try:
                for c in proc.net_connections(kind="inet"):
                    if not c.raddr:
                        continue
                    conns.append({
                        "pid": proc.pid, "proc": proc.name(),
                        "laddr": f"{c.laddr.ip}:{c.laddr.port}",
                        "raddr": f"{c.raddr.ip}:{c.raddr.port}",
                        "status": c.status,
                        "loopback": c.raddr.ip.startswith("127.") or c.raddr.ip == "::1",
                    })
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                continue
        return {"ok": True, "connections": conns[:100]}
    except Exception as e:
        return {"ok": False, "error": str(e), "connections": []}


def full_report() -> dict:
    return {"airgap": airgap_on(),
            "tools": [logbook_report(), vault_report(), integrity_report(),
                       secrets_report()],
            "declared_egress": declared_egress(),
            "live": live_connections(),
            "generated_unix": int(time.time())}


# ---------- shipment 2: chain emission (witness + audit) ----------
def _signer():
    """The house signer, via ops_chain's unlocked session. Locked session ->
    honest None (callers report 'unlock first'), never a synthesized key."""
    try:
        from app import ops_chain
        return ops_chain._get_session_signer()
    except Exception:
        pass
    return None


def witness_media(name: str) -> dict:
    """Tool 10: tamper-evident capture signing — emit media_witness/v1 with
    the file's sha256 into the Ed25519 chain. The clip/capture can now PROVE
    it existed, unmodified, at this moment, signed by this device."""
    from app import media_files
    p = media_files._safe(name)
    if p is None:
        return {"ok": False, "error": "not found"}
    sgn = _signer()
    if sgn is None:
        return {"ok": False, "error": "session locked or no signer available — "
                                       "unlock the office, then witness"}
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    from app import ops_chain
    ev_id = ops_chain.emit_with_signer("media_witness/v1",
                                        {"name": p.name, "sha256": digest,
                                         "bytes": p.stat().st_size}, sgn)
    if ev_id is None:
        return {"ok": False, "error": "chain emission failed (see logs)"}
    media_files._sidecar(p, {"witness_event_id": ev_id})
    return {"ok": True, "name": p.name, "sha256": digest, "event_id": ev_id}


def audit_to_logbook(report: dict) -> dict:
    sgn = _signer()
    if sgn is None:
        return {"logged": False, "why": "session locked / no signer"}
    verdicts = {t["tool"]: t["ok"] for t in report.get("tools", [])}
    try:
        from app import ops_chain
        ev_id = ops_chain.emit_with_signer("security_audit/v1",
                                            {"verdicts": verdicts,
                                             "airgap": report.get("airgap")}, sgn)
        return {"logged": ev_id is not None, "event_id": ev_id}
    except Exception as e:
        return {"logged": False, "why": str(e)}


# ---------- SENTRY: mic / camera / screen access + phone-homes ----------
# Operator addition to the Security tab. REPORT-ONLY like everything here.
# Sources are OS-recorded facts, not heuristics:
#   - Windows ConsentStore registry: per-app microphone / webcam / location /
#     screen-capture usage, with LastUsedTimeStart/Stop FILETIMEs. A Stop of
#     0 means the device is in use RIGHT NOW.
#   - psutil system-wide sockets: every process talking to a non-loopback
#     address at scan time.
# The CROSS-REFERENCE is the point: an app that used the mic recently AND
# holds external connections is the classic monitor/stalkerware posture.
# Honest scope: this sees software using the official APIs. Kernel-level
# implants that bypass the ConsentStore are the EXTERNAL hardware watcher's
# layer — we say so rather than pretend.

_CONSENT_BASE = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"
_CONSENT_CATS = ("microphone", "webcam", "location", "screenCapture",
                  "graphicsCaptureProgrammatic", "graphicsCaptureWithoutBorder")


def _filetime_to_unix(ft: int) -> int | None:
    if not ft:
        return None
    return int(ft / 10_000_000 - 11_644_473_600)


def _consent_macos() -> dict:
    """macOS records app privacy grants in the TCC SQLite DBs. We read the
    user DB (no SIP issue) and report apps GRANTED mic/camera/screen access.
    Honest limit: TCC stores last-modified, not a live in-use flag, and the
    system DB needs Full Disk Access — so 'granted' here means 'permitted',
    cross-referenced against live egress below for the real signal."""
    import sqlite3 as _sq
    dbs = [Path.home() / "Library/Application Support/com.apple.TCC/TCC.db",
           Path("/Library/Application Support/com.apple.TCC/TCC.db")]
    svc_map = {"kTCCServiceMicrophone": "microphone",
               "kTCCServiceCamera": "webcam",
               "kTCCServiceScreenCapture": "screenCapture",
               "kTCCServiceListenEvent": "input-monitoring"}
    found, now = [], int(time.time())
    for db in dbs:
        if not db.exists():
            continue
        try:
            con = _sq.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            cur = con.execute("SELECT service, client, auth_value, last_modified FROM access")
            for service, client, auth, lastmod in cur.fetchall():
                if service not in svc_map or not auth:
                    continue
                found.append({"category": svc_map[service], "app": str(client)[-100:],
                               "hive": "TCC", "last_start_unix": lastmod,
                               "active_now": False,
                               "days_ago": round((now - lastmod) / 86400, 1) if lastmod else None})
            con.close()
        except Exception:
            continue
    if not any(db.exists() for db in dbs):
        return {"supported": False, "note": "TCC database not found"}
    return {"supported": True, "usage": found[:200],
            "note": "macOS TCC = permissions granted (not a live in-use flag); "
                    "the egress cross-reference is the live signal. System DB "
                    "needs Full Disk Access for the complete list."}


def _consent_linux() -> dict:
    """Linux has no universal per-app privacy registry. We do the honest
    thing: detect processes with the audio/video devices OPEN right now via
    /proc fd links (works without extra packages). That's live in-use,
    which is arguably the better signal anyway."""
    usage, now = [], int(time.time())
    proc = Path("/proc")
    if not proc.exists():
        return {"supported": False, "note": "no /proc on this system"}
    targets = ("/dev/snd/", "/dev/video", "/dev/dri/")
    for pid_dir in proc.glob("[0-9]*"):
        try:
            fd_dir = pid_dir / "fd"
            opened = set()
            for fd in fd_dir.iterdir():
                try:
                    tgt = os.readlink(fd)
                except OSError:
                    continue
                for t in targets:
                    if tgt.startswith(t):
                        opened.add("microphone" if "snd" in t else
                                   "webcam" if "video" in t else "screenCapture")
            if opened:
                name = (pid_dir / "comm").read_text().strip()
                for cat in opened:
                    usage.append({"category": cat, "app": name[-100:], "hive": "proc",
                                   "last_start_unix": now, "active_now": True,
                                   "days_ago": 0.0})
        except (OSError, PermissionError):
            continue
    return {"supported": True, "usage": usage[:200],
            "note": "Linux: live device-open detection via /proc fds (in-use "
                    "NOW). Processes owned by other users need elevation."}


def consent_usage() -> dict:
    """Per-app mic/cam/screen access from each OS's own records:
    Windows ConsentStore, macOS TCC database, Linux active-capture probe."""
    import sys
    if sys.platform == "darwin":
        return _consent_macos()
    if sys.platform.startswith("linux"):
        return _consent_linux()
    if os.name != "nt":
        return {"supported": False,
                "note": "no per-app access registry on this OS; use the egress "
                        "view + your hardware watcher"}
    import winreg
    found = []
    now = int(time.time())
    for hive, hive_name in ((winreg.HKEY_CURRENT_USER, "HKCU"),
                             (winreg.HKEY_LOCAL_MACHINE, "HKLM")):
        for cat in _CONSENT_CATS:
            for sub in ("", "\\NonPackaged"):
                path = f"{_CONSENT_BASE}\\{cat}{sub}"
                try:
                    key = winreg.OpenKey(hive, path)
                except OSError:
                    continue
                try:
                    i = 0
                    while True:
                        try:
                            app = winreg.EnumKey(key, i)
                        except OSError:
                            break
                        i += 1
                        try:
                            ak = winreg.OpenKey(hive, f"{path}\\{app}")
                            def _q(name):
                                try:
                                    v, _ = winreg.QueryValueEx(ak, name)
                                    return int(v)
                                except OSError:
                                    return 0
                            start = _filetime_to_unix(_q("LastUsedTimeStart"))
                            stop_raw = _q("LastUsedTimeStop")
                            stop = _filetime_to_unix(stop_raw)
                            if not start:
                                continue
                            name = app.replace("#", "\\")
                            found.append({
                                "category": cat,
                                "app": name[-100:],
                                "hive": hive_name,
                                "last_start_unix": start,
                                "active_now": stop_raw == 0,
                                "days_ago": round((now - start) / 86400, 1),
                            })
                        except OSError:
                            continue
                finally:
                    winreg.CloseKey(key)
    found.sort(key=lambda x: (not x["active_now"], -(x["last_start_unix"] or 0)))
    return {"supported": True, "usage": found[:200]}


def system_egress() -> dict:
    """Every process on the box holding a non-loopback connection, grouped.
    Needs no elevation for most processes; inaccessible ones reported as
    such rather than silently skipped."""
    try:
        import psutil
    except ImportError:
        return {"ok": False, "error": "psutil unavailable"}
    by_proc: dict = {}
    denied = 0
    try:
        for c in psutil.net_connections(kind="inet"):
            if not c.raddr:
                continue
            ip = c.raddr.ip
            if ip.startswith("127.") or ip == "::1":
                continue
            pid = c.pid or 0
            name = "<access denied>"
            if pid:
                try:
                    name = psutil.Process(pid).name()
                except (psutil.AccessDenied, psutil.NoSuchProcess):
                    denied += 1
            e = by_proc.setdefault((pid, name), {"pid": pid, "proc": name, "remotes": []})
            if len(e["remotes"]) < 12:
                e["remotes"].append(f"{ip}:{c.raddr.port}")
    except psutil.AccessDenied:
        return {"ok": False, "error": "system-wide socket view denied (run "
                                       "elevated for the full picture)"}
    procs = sorted(by_proc.values(), key=lambda x: -len(x["remotes"]))
    return {"ok": True, "processes": procs[:80], "access_denied_count": denied}


def sentry_report() -> dict:
    # Review confirm: SENTRY is LOCAL-ONLY. It reads OS registries/proc and
    # local sockets; it makes ZERO outbound calls and uses NO remote domain
    # list. A security tool's findings must never themselves egress.
    consent = consent_usage()
    egress = system_egress()
    flags = []
    if consent.get("supported") and egress.get("ok"):
        talkers = {p["proc"].lower(): p for p in egress["processes"] if p["proc"] != "<access denied>"}
        for u in consent.get("usage", []):
            base = u["app"].rsplit("\\", 1)[-1].lower()
            stem = base.replace(".exe", "")
            hit = talkers.get(base) or talkers.get(stem + ".exe")
            recent = u["active_now"] or (u["days_ago"] is not None and u["days_ago"] <= 7)
            if hit and recent and u["category"] in ("microphone", "webcam",
                                                      "screenCapture",
                                                      "graphicsCaptureProgrammatic",
                                                      "graphicsCaptureWithoutBorder"):
                flags.append({"app": u["app"], "category": u["category"],
                               "active_now": u["active_now"],
                               "days_ago": u["days_ago"],
                               "talking_to": hit["remotes"][:6]})
    return {"consent": consent, "egress": egress, "flags": flags,
            "scope_note": "sees software using official OS APIs; kernel-level "
                          "implants are the external hardware watcher's layer"}
