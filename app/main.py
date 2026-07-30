"""
FastAPI entry point for the LLM Ops Console v3.

New in v3:
  - Tab navigation (Dashboard / Projects)
  - Project detail page with run history, notes, action items, memory preview
  - Project notes API (add/delete)
  - Action items API (add/toggle/delete)
  - BTC price ticker in topbar
  - TemplateResponse uses new Starlette signature (request as first arg)
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from app.net import guarded_async_client, guarded_client
from fastapi import BackgroundTasks, Body, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.responses import PlainTextResponse
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates

from app.config import settings
from app import db
from app import dex
from app import eod_report
from app import messages as msg_module
from app import opportunities as opp_module
from app import research_extras
from app import validator
from app import watchlist
from app import arcade_scores
from app import charchain
from app import plainspeak
from app import homebase
from app import ollama_client
from app import backup
from app import arena
from app import secrets_vault
from app import social_research
from app import research
from app import vc_database
from app.agents import bots, teams, projects, runs, get_project_memory
from app.scanner import scanner
from app.polymarket import polymarket
from app.security import SecurityMiddleware


# v7: validation script state (single slot; one run at a time is enough)
_VALIDATION_STATE: dict = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "exit_code": None,
    "stdout": "",
    "stderr": "",
}

# v8: unique boot id -- fires "first-open" flow in the client whenever the
# server restarts, but stays stable across browser tab navigation.
_BOOT_ID = str(uuid.uuid4())


templates = Jinja2Templates(directory="app/templates")

# home3r: real on-device-mic capture state, posted by the parlor heartbeat.
# The dashboard glow reads this so it reflects reality, not just toggle intent.
_LISTENING_HEARTBEAT = {"capturing": False, "ts": 0.0}


# ---------- BTC price cache --------------------------------------------------

_btc_cache: dict = {"price": None, "updated": 0.0}


async def _fetch_btc_price() -> float | None:
    """Fetch BTC price from CoinGecko free API. Cached 60s.

    home1g: very short timeout (1.5s) so a slow CoinGecko cannot block
    the dashboard's initial render. If the fetch fails, the dashboard
    renders with cached price (which may be None on cold start — that's
    fine, the topbar ticker will refresh in 30s via htmx anyway).
    """
    import time
    now = time.time()
    if _btc_cache["price"] and now - _btc_cache["updated"] < 60:
        return _btc_cache["price"]
    try:
        async with guarded_async_client(timeout=httpx.Timeout(1.5, connect=1.0)) as client:
            resp = await client.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": "bitcoin", "vs_currencies": "usd", "include_24hr_change": "true"},
            )
            resp.raise_for_status()
            data = resp.json()
            price = data["bitcoin"]["usd"]
            change = data["bitcoin"].get("usd_24h_change", 0)
            _btc_cache["price"] = price
            _btc_cache["change"] = round(change, 2)
            _btc_cache["updated"] = now
            return price
    except Exception:
        return _btc_cache.get("price")


# ---------- lifespan ---------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    # v14a: every startup step is logged to stdout so a hang or silent failure
    # is visible. Each step that can plausibly hang gets a wall-clock guard;
    # the whole startup must complete within 60s or we surface the issue.
    import sys
    from app import demo_mode
    def _step(msg: str):
        print(f"[startup] {msg}", flush=True)

    # hom3airgapfix1 Part 4: defense-in-depth backstop. Install the guarded
    # transport as httpx's app-wide default so even a forgotten call site or a
    # dependency's phone-home is caught when airgap is ON. The factory
    # (app/net.py) + the regression test are the PRIMARY mechanism; this is a
    # backstop only. Behind try/except: a future httpx internals change must
    # degrade to "factory still enforces it", never crash startup.
    try:
        import httpx as _httpx
        from app.net import _GuardedTransport, _GuardedAsyncTransport
        _orig_client_init = _httpx.Client.__init__
        _orig_async_init = _httpx.AsyncClient.__init__

        def _client_init(self, *a, **kw):
            if kw.get("transport") is None:
                kw["transport"] = _GuardedTransport()
            _orig_client_init(self, *a, **kw)

        def _async_init(self, *a, **kw):
            if kw.get("transport") is None:
                kw["transport"] = _GuardedAsyncTransport()
            _orig_async_init(self, *a, **kw)

        _httpx.Client.__init__ = _client_init
        _httpx.AsyncClient.__init__ = _async_init
        _step("airgap backstop: guarded transport installed as httpx default")
    except Exception as _e:
        _step(f"airgap backstop unavailable ({_e.__class__.__name__}); "
              "factory + regression test still enforce airgap")

    if demo_mode.is_demo():
        # v21-demo: hardened startup. Skip ALL write paths. No init, no
        # snapshot, no seeding, no background tasks. Just open the DB read-only
        # and serve a stripped allowlist of GET endpoints.
        _step("== DEMO MODE ==  read-only, no background tasks")
        _step("verifying database is accessible (read-only)...")
        try:
            with db.connect() as conn:
                conn.execute("SELECT 1").fetchone()
            _step("  DB accessible")
        except Exception as exc:
            _step(f"  ! DB read failed: {exc}")
            raise
        _step("demo startup complete -- yielding to app")
        try:
            yield
        finally:
            _step("demo shutdown complete")
        return

    _step("1/8 db.init_db()")
    db.init_db()

    _step("2/8 backup.take_auto_snapshot()")
    snapshot_path = backup.take_auto_snapshot()
    if snapshot_path:
        db.log_event("system", "info", f"Auto-snapshot saved: {Path(snapshot_path).name}")

    _step("3/8 runs.load_history()")
    runs.load_history()
    db.log_event("system", "info",
                 f"Orchestrator starting up. Loaded {len(runs.list_recent(limit=999))} historical runs.")

    _step("4/8 arena.ensure_accounts_seeded() (incl v14 migration)")
    try:
        arena.ensure_accounts_seeded()
    except Exception as exc:
        _step(f"  ! arena seed failed: {exc}")
        db.log_event("system", "error", f"Arena seeding failed: {exc}")

    # v20b: force-register all 5 Paulie strategies if missing.
    _step("4.5/8 capital_allocator: bootstrap strategies")
    try:
        from app import strategies as strat_module
        from app import capital_allocator
        for s_name in strat_module.list_strategy_names():
            s_cls = strat_module.STRATEGY_CLASSES[s_name]
            full_name = f"{s_cls.name}_{s_cls.version}"
            capital_allocator.register_strategy(full_name, s_cls.default_params)
    except Exception as exc:
        _step(f"  ! strategy bootstrap failed: {exc}")
        db.log_event("system", "warn", f"Strategy bootstrap failed: {exc}")

    _step("5/8 secrets_vault.ensure_master_key()")
    try:
        _, was_generated = secrets_vault.ensure_master_key(seed="pk88")
        if was_generated:
            db.log_event("system", "info",
                         "First-run: secrets vault master key generated using "
                         "'pk88' seed + 32 random bytes. Stored in .env. "
                         "Back up .env to preserve access.")
    except Exception as exc:
        _step(f"  ! secrets vault init failed: {exc}")
        db.log_event("system", "error", f"Secrets vault init failed: {exc}")

    _step("6/8 vc_database._ensure_tables()")
    try:
        vc_database._ensure_tables()
    except Exception as exc:
        _step(f"  ! VC tables init failed: {exc}")
        db.log_event("system", "error", f"VC database init failed: {exc}")

    # home1f: warm up the Library DB so first-request schema upgrade
    # (source_ref column ALTER, FTS5 backfill on 600+ existing artifacts)
    # happens at boot, not inside an HTTP request thread serving the
    # dashboard. Bounded to 30s — if it can't finish, log a warning and
    # proceed; search will fall back to LIKE-based behavior.
    _step("6.5/8 library FTS warm-up")
    try:
        import time as _time
        from app import library as _lib
        t0 = _time.time()
        with _lib.connect() as _c:
            pass  # connect() runs _ensure_source_ref_column + _ensure_fts
        elapsed = _time.time() - t0
        _step(f"  library warm-up complete ({elapsed:.2f}s)")
    except Exception as exc:
        _step(f"  ! library warm-up failed: {exc}")
        db.log_event("system", "warn", f"Library warm-up failed: {exc}")

    _step("7/8 spawning homebase + arena background tasks")
    hb_task = asyncio.create_task(homebase.run())
    arena_task = asyncio.create_task(arena.arena_loop.run())

    # home-v0.1 (Sprint 1): OpenTimestamps anchor scheduler. Wakes every
    # minute, fires a batch when threshold is met. Network-graceful: if
    # the calendars are unreachable, the batch sits and retries.
    _step("7.5/8 spawning OpenTimestamps anchor scheduler")
    from app import anchors as _anchors
    anchor_task = asyncio.create_task(_anchors.scheduler_loop(db.connect))

    # home3h: First Mate cyber-head auto-launch (DEFAULT OFF — opt-in only).
    # Never fatal; never warns — it's just a setting the operator chose.
    try:
        from app import firstmate_launch
        _fm = firstmate_launch.maybe_autolaunch_on_start()
        if _fm and _fm.get("launched"):
            _step("  First Mate cyber-head auto-launched (operator opt-in)")
    except Exception as exc:
        _step(f"  First Mate autolaunch skipped: {exc}")

    # v6e (hom3meshlive1): LoRa mesh presence + poll loops. Bound to the
    # shared transport, which is INERT until the operator connects a radio in
    # Comms -> Radio. Both loops no-op (gates refuse) while inert, so this is
    # safe to always spawn -- no radio, no traffic, no cost. The presence
    # loop's envelope builder is mesh.build_presence_envelope (key stays in
    # mesh). Never fatal to startup.
    try:
        from app import mesh_radio, mesh
        def _mesh_txn():
            return mesh_radio.get_transport()
        async def _presence_supervisor():
            # rebind each cycle so connect()/disconnect() take effect live
            import asyncio as _a
            while True:
                t = _mesh_txn()
                if t is not None:
                    try:
                        await mesh_radio.announce_now(t, mesh.build_presence_envelope)
                    except Exception:
                        pass
                await _a.sleep(mesh_radio._BASE_INTERVAL_S)
        async def _poll_supervisor():
            import asyncio as _a
            while True:
                t = _mesh_txn()
                if t is not None:
                    try:
                        await mesh_radio.poll_once(t)
                    except Exception:
                        pass
                await _a.sleep(20.0)
        mesh_presence_task = asyncio.create_task(_presence_supervisor())
        mesh_poll_task = asyncio.create_task(_poll_supervisor())
        _step("  LoRa mesh loops spawned (inert until a radio connects)")
    except Exception as exc:
        _step(f"  mesh loops skipped: {exc}")

    # v6i: outbox delivery worker. The retry policy the Comms panel has always
    # documented (30s/1m/5m/30m/2h/12h, give up at 24h) had no caller -- queued
    # messages never retried on their own. This runs it. Delivery goes through
    # net.guarded_async_client, so egress_guard gates every attempt: under
    # airgap the attempt fails cleanly and the message waits for the door.
    try:
        from app import outbox_worker
        outbox_task = asyncio.create_task(outbox_worker.drain_loop())
        _step("  outbox delivery worker spawned")
    except Exception as exc:
        _step(f"  outbox worker skipped: {exc}")

    _step("8/8 startup complete -- yielding to app")
    try:
        yield
    finally:
        # home1d: bounded shutdown — total time capped at ~5 seconds.
        # Previous shutdown waited indefinitely for in-flight httpx calls
        # (e.g., to OTS calendars) which could hold up the process.
        # Now: we signal shutdown, cancel tasks, then enforce a hard
        # timeout. If tasks don't exit cleanly in 5s, the lifespan ends
        # anyway and uvicorn proceeds with its own shutdown.
        _step("shutdown: signaling anchors + ops_chain (bounded to 5s total)")
        shutdown_deadline = asyncio.get_event_loop().time() + 5.0
        try:
            from app import anchors as _anchors, ops_chain as _ops_chain
            _anchors.signal_shutdown()
            _ops_chain.lock_session()
        except Exception:
            pass

        _step("shutdown: cancelling background tasks")
        hb_task.cancel()
        arena_task.cancel()
        anchor_task.cancel()

        # Await each with a remaining-time budget; never wait past deadline.
        async def _await_bounded(task, label):
            remaining = shutdown_deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                _step(f"shutdown: {label} did not finish in time, skipping wait")
                return
            try:
                await asyncio.wait_for(task, timeout=remaining)
            except asyncio.CancelledError:
                pass
            except asyncio.TimeoutError:
                _step(f"shutdown: {label} timed out, continuing")
            except Exception as e:
                _step(f"shutdown: {label} errored ({e}), continuing")

        await _await_bounded(hb_task, "heartbeat")
        await _await_bounded(arena_task, "arena")
        await _await_bounded(anchor_task, "anchor scheduler")

        try:
            db.log_event("system", "info", "Orchestrator shutting down.")
        except Exception:
            pass
        _step("shutdown complete")


# home-v0.1 (Sprint 1): the title commemorates the jump. This is now the
# Office room within Home, not just LLM Ops Console.
from app.version import VERSION as _VERSION
app = FastAPI(title=f"HOME — Office room ({_VERSION})", lifespan=lifespan)

# v3z consolidated wiring
try:  # v4 auto-apply hook -- future updates activate at launch
    from app.hom3_apply import run_once as _hom3_apply_run
    _hom3_apply_run()
except Exception:
    pass
from app.routes_appearance_v3u import router as appearance_v3u_router  # noqa: E402
app.include_router(appearance_v3u_router)
from app.helm_nav_routes import router as helm_nav_router  # noqa: E402
app.include_router(helm_nav_router)

# v4g comms + agents
from app.agents_routes import router as agents_router  # noqa: E402
app.include_router(agents_router)
from app.comms_routes import router as comms_router  # noqa: E402
app.include_router(comms_router)

# v4i portal-security + site-watch + studio + agents + comms
from app.portal_routes import router as portal_sec_router  # noqa: E402
app.include_router(portal_sec_router)
from app.studio_routes import router as studio_router  # noqa: E402
app.include_router(studio_router)

# v4i portal-security + site-watch + studio + agents + comms
from app.maa_routes import router as maa_router  # noqa: E402
app.include_router(maa_router)
from app.charthouse_routes import router as charthouse_router  # noqa: E402
app.include_router(charthouse_router)
from app.media_routes import router as media_router  # noqa: E402
app.include_router(media_router)

# v6a: overlay capability engine (hom3ovl line) -- /api/caps, no-store
from app.overlay_api import router as overlay_caps_router  # noqa: E402
app.include_router(overlay_caps_router)
try:  # hom3sync mesh (v3t) -- optional
    from hom3sync.hom3_boot import wire as _h3s_wire  # noqa: E402
    _h3s_wire(app)
except Exception:
    pass


# v21-demo: Hard allowlist middleware. Anything not on the allowlist is 403.
# Only attached when DEMO_MODE is on.
from app import demo_mode as _demo_mod
from starlette.middleware.base import BaseHTTPMiddleware as _BHM
from starlette.responses import JSONResponse as _JSON

class DemoAllowlistMiddleware(_BHM):
    """Deny-by-default. Only GET requests on the allowlist path set are
    permitted. Everything else gets 403. Runs as the outermost middleware in
    demo mode."""
    async def dispatch(self, request, call_next):
        method = request.method.upper()
        path = request.url.path
        if method != "GET":
            return _JSON({"ok": False, "error": "demo mode is read-only"},
                         status_code=403)
        if not _demo_mod.is_allowed_get_path(path):
            return _JSON({"ok": False, "error": "endpoint not available in demo"},
                         status_code=403)
        return await call_next(request)


if _demo_mod.is_demo():
    app.add_middleware(DemoAllowlistMiddleware)

app.add_middleware(SecurityMiddleware)
app.mount("/static", StaticFiles(directory="app/static"), name="static")


# ---------- helpers ----------------------------------------------------------

def _time_ago(iso_ts: str | None) -> str:
    if not iso_ts:
        return "never"
    try:
        t = datetime.fromisoformat(iso_ts)
        delta = datetime.now(timezone.utc) - t
        sec = int(delta.total_seconds())
    except Exception:
        return iso_ts
    if sec < 60:    return f"{sec}s ago"
    if sec < 3600:  return f"{sec // 60}m ago"
    if sec < 86400: return f"{sec // 3600}h ago"
    return f"{sec // 86400}d ago"


def _get_vault_value() -> float:
    """home2k: the green corner figure now reflects the SUM of watched
    vault address balances, valued in USD. Bitcoin balances (balance_sat)
    are summed and valued at the cached BTC price; if no addresses/balances
    are present it falls back to the manually-set app_settings value.

    Only addresses that have actually been refreshed contribute (a
    never-refreshed address sits at 0). This keeps the corner honest --
    it shows what the vault has *observed*, not a guess.
    """
    try:
        with db.connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
            # Sum Bitcoin balances across all watched addresses.
            btc_sat = 0
            try:
                row = conn.execute(
                    "SELECT COALESCE(SUM(balance_sat),0) FROM logbook.vault_balances "
                    "WHERE chain='bitcoin'"
                ).fetchone()
                btc_sat = int(row[0] if not hasattr(row, "keys") else row[0]) if row else 0
            except Exception:
                btc_sat = 0
            if btc_sat > 0:
                # value at cached BTC price
                try:
                    pr = conn.execute(
                        "SELECT price_usd FROM logbook.vault_prices WHERE pair='BTC-USD'"
                    ).fetchone()
                    btc_usd = float(pr[0] if not hasattr(pr, "keys") else pr["price_usd"]) if pr else 0.0
                except Exception:
                    btc_usd = 0.0
                if btc_usd > 0:
                    return round(btc_sat / 1e8 * btc_usd, 2)
            # Fallback: manually-set vault value
            row = conn.execute("SELECT value FROM app_settings WHERE key='vault_value'").fetchone()
            return float(row["value"]) if row else 0.0
    except Exception:
        return 0.0


def _platform_cmds() -> dict:
    """homev2r: every command the UI shows must match the OS it runs on.
    Born from Ty typing .\\scripts\\run.ps1 into zsh — the app told him to."""
    import sys as _sys
    if _sys.platform.startswith("win"):
        return {"restart_cmd": ".\\scripts\\run.ps1",
                "update_cmd": ".\\scripts\\update.ps1 <new-version.zip>",
                "ephemeris_cmd": "scripts\\fetch_ephemeris.ps1"}
    return {"restart_cmd": "./scripts/run.sh",
            "update_cmd": "./scripts/update.sh <new-version.zip>",
            "ephemeris_cmd": "scripts/fetch_ephemeris.sh"}


def _ui_tab_order() -> list:
    try:
        from app import ui_prefs
        return ui_prefs.get_tab_order()
    except Exception:
        return []


def _ui_theme() -> str:
    try:
        from app import ui_prefs
        return ui_prefs.get_theme()
    except Exception:
        return "cyber"


def _ctx() -> dict:
    # v21-demo: under DEMO_MODE the DB is read-only. Most ctx-feeding functions
    # are SELECTs (safe) but a few have CREATE TABLE IF NOT EXISTS calls
    # (totals_all_time, _get_vault_value). Wrap those in try/except with
    # correctly-shaped fallbacks so templates don't see undefined keys.
    demo = _demo_mod.is_demo()
    _ht = _hidden_tabs()

    try:
        local_hb = db.last_heartbeat(settings.local_model)
    except Exception:
        local_hb = None
    local_online = bool(local_hb and local_hb["ok"])
    try:
        total_1h, errs_1h = db.error_rate_window(minutes=60)
    except Exception:
        total_1h, errs_1h = 0, 0
    err_rate = (errs_1h / total_1h * 100) if total_1h else 0.0

    # totals_all_time has CREATE TABLE IF NOT EXISTS inside -- fails on read-only.
    # Fallback preserves the exact key shape templates expect.
    try:
        totals = db.totals_all_time()
    except Exception:
        totals = {
            "tokens": 0, "cost": 0.0, "calls": 0, "runs": 0,
            "revenue": 0.0, "revenue_manual": 0.0, "revenue_sales": 0.0,
        }

    try:
        cost_24h = db.cost_window(hours=24)
    except Exception:
        cost_24h = 0.0
    try:
        cost_30d = db.cost_window(hours=24 * 30)
    except Exception:
        cost_30d = 0.0
    try:
        running_runs = runs.list_running()
    except Exception:
        running_runs = []
    try:
        recent_runs = runs.list_recent(limit=10)
    except Exception:
        recent_runs = []
    try:
        recent_events = db.recent_events(limit=10)
    except Exception:
        recent_events = []
    try:
        recent_requests = db.recent_requests(limit=12)
    except Exception:
        recent_requests = []
    try:
        all_bots = bots.all()
    except Exception:
        all_bots = []
    try:
        all_teams = teams.all()
    except Exception:
        all_teams = []
    try:
        all_projects = projects.all()
    except Exception:
        all_projects = []
    # home-v0.1 (Sprint 1): Logbook context for the Shelf partial. Safe
    # fallbacks so a fresh install (no logbook DB) doesn't break the
    # initial dashboard render — HTMX refreshes it correctly on first tick.
    try:
        from app import logbook as _lb, anchors as _anch, ops_chain as _oc
        with db.connect() as _conn:
            logbook_events = _lb.list_events(_conn, limit=20)
            anchor_state = _anch.anchor_status(_conn)
        chain_status = _oc.status()
    except Exception:
        logbook_events = []
        anchor_state = {"pending_events": 0, "last_batch": None,
                        "calendars": [], "threshold_events": 10,
                        "threshold_age_seconds": 3600}
        chain_status = {"ready": False, "reason": "logbook not initialized yet"}

    return {
        **_platform_cmds(),
        "hidden_tabs": _ht,
        "ui_theme": _ui_theme(),
        "ui_tab_order": _ui_tab_order(),
        "settings": settings,
        "local_online": local_online,
        "local_last_seen": _time_ago(local_hb["ts"]) if local_hb else "never",
        "vitals": homebase.latest_vitals,
        "err_rate": err_rate,
        "total_1h": total_1h,
        "errs_1h": errs_1h,
        "cost_24h": cost_24h,
        "cost_30d": cost_30d,
        "totals": totals,
        "vault_value": _get_vault_value(),
        "daily_ceiling": settings.daily_cost_ceiling_usd,
        "monthly_ceiling": settings.monthly_cost_ceiling_usd,
        "running_runs": running_runs,
        "recent_runs": recent_runs,
        "recent_events": recent_events,
        "recent_requests": recent_requests,
        "all_bots": all_bots,
        "all_teams": all_teams,
        "all_projects": all_projects,
        "demo_mode": demo,
        "demo_banner": _demo_mod.DEMO_BANNER_TEXT if demo else "",
        # Logbook Shelf context
        "events": logbook_events,
        "anchor": anchor_state,
        "chain_ready": chain_status.get("ready", False),
        "chain_reason": chain_status.get("reason", ""),
        "signer_short": (chain_status.get("signer_pubkey") or "")[:12],
    }


# v21-demo-b: removed _ctx_demo. Real _ctx() works under read-only DB
# because all called functions are SELECTs and the one writer
# (_get_vault_value's CREATE TABLE) is wrapped in try/except.


# ---------- pages ------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    # homev2r: first boot lands ON the ceremony — no hunting for a banner.
    from app import pin as _pin_mod
    with db.connect() as _c:
        if not _pin_mod.is_set(_c, "room:office"):
            return RedirectResponse("/setup", status_code=302)
    gate = _room_gate_redirect("office", request)
    if gate is not None:
        return gate
    from app import peers as _peers, vault as _vault
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "dashboard"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    # Pass 3: pre-populate peers and vault tile context for initial render
    try:
        with db.connect() as conn:
            ctx["trusted_nodes"] = _peers.list_peers(conn)
            ctx["wallets"] = _vault.list_wallets(conn)
            ctx["vault_total_sat"] = sum(
                (w.get("total_balance_sat") or 0) for w in ctx["wallets"]
            )
    except Exception:
        # Tiles render fallback content if context vars missing
        pass
    return templates.TemplateResponse(request, "dashboard.html", ctx)


@app.get("/projects", response_class=HTMLResponse)
async def projects_list(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "projects"
    # Enrich projects with run counts and latest run info
    enriched = []
    for p in projects.all():
        p_runs = db.project_runs(p.id, limit=100)
        total = len(p_runs)
        done = sum(1 for r in p_runs if r["status"] == "done")
        killed = sum(1 for r in p_runs if r["status"] == "killed")
        actions = db.get_action_items(p.id)
        actions_done = sum(1 for a in actions if a["done"])
        enriched.append({
            "project": p,
            "total_runs": total,
            "done_runs": done,
            "killed_runs": killed,
            "action_total": len(actions),
            "action_done": actions_done,
            "latest_run": p_runs[0] if p_runs else None,
        })
    ctx["enriched_projects"] = enriched
    return templates.TemplateResponse(request, "projects_list.html", ctx)


@app.get("/project/{project_id}", response_class=HTMLResponse)
async def project_detail(request: Request, project_id: str):
    proj = projects.get(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="unknown project")
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "projects"
    ctx["project"] = proj
    ctx["project_runs"] = db.project_runs(project_id, limit=30)
    ctx["project_notes"] = db.get_project_notes(project_id)
    ctx["action_items"] = db.get_action_items(project_id)
    ctx["memory_preview"] = get_project_memory(project_id)
    ctx["project_totals"] = db.totals_project(project_id)
    ctx["project_revenue"] = db.revenue_entries(project_id=project_id, limit=10)
    return templates.TemplateResponse(request, "project_detail.html", ctx)


# ---------- partials (HTMX) --------------------------------------------------

@app.get("/partials/vitals", response_class=HTMLResponse)
async def partial_vitals(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    return templates.TemplateResponse(request, "_vitals.html", ctx)


@app.get("/partials/headline", response_class=HTMLResponse)
async def partial_headline(request: Request):
    ctx = {"request": request, "totals": db.totals_all_time()}
    return templates.TemplateResponse(request, "_headline.html", ctx)


@app.post("/api/revenue")
async def api_add_revenue(
    amount_usd: float = Form(...),
    note: str = Form(""),
    project_id: str = Form(""),
):
    """Add a revenue entry. project_id empty -> unattributed/total-only."""
    pid = project_id.strip() or None
    entry_id = db.add_revenue(pid, amount_usd, note)
    return {"ok": True, "id": entry_id}


@app.post("/api/revenue/{entry_id}/delete")
async def api_delete_revenue(entry_id: int):
    db.delete_revenue(entry_id)
    return {"ok": True}


# ---------- v7: SANDBOX LIVE FEED + VALIDATION -------------------------------

# Map our real bot IDs to sandbox job classes (visual role)
_BOT_TO_JOB = {
    "watcher":    "sentinel",
    "triager":    "orchestrator",
    "researcher": "dataminer",
    "architect":  "architect",
    "coder":      "codesmith",
    "critic":     "debughunter",
    "moderator":  "docscribe",
}


@app.get("/api/sandbox/state")
async def api_sandbox_state():
    """Live snapshot for sandbox: real bot roster + run-derived XP + speech bubbles."""
    all_bots = bots.all()
    running = runs.list_running()
    recent = runs.list_recent(limit=20)

    # XP derived from real run history: each completed run = 20 XP per participant bot
    bot_xp: dict[str, int] = {}
    for r in recent:
        team = teams.get(r.team_id)
        if not team:
            continue
        for bid in team.bot_ids:
            bot_xp[bid] = bot_xp.get(bid, 0) + (25 if r.status == "done" else 10)

    # Speech bubbles: latest activity per bot (last_speaker is bot NAME)
    name_to_id = {b.name: b.id for b in all_bots}
    bubbles: dict[str, str] = {}
    for r in running:
        if r.last_speaker:
            bid = name_to_id.get(r.last_speaker)
            if bid:
                bubbles[bid] = f"working: {r.name[:24]}"

    live_bots = []
    for i, bot in enumerate(all_bots):
        job = _BOT_TO_JOB.get(bot.id, "codesmith")
        xp_earned = bot_xp.get(bot.id, 0)
        level = 1 + (xp_earned // 50)
        live_bots.append({
            "id": bot.id,
            "name": bot.name,
            "job": job,
            "kind": bot.kind,
            "enabled": bot.enabled,
            "level": level,
            "xp": xp_earned % 50,
            "bubble": bubbles.get(bot.id, ""),
            "busy": bot.id in bubbles,
        })

    return JSONResponse({
        "bots": live_bots,
        "running_count": len(running),
        "total_runs": len(recent),
    })


@app.post("/api/validate/run")
async def api_run_validation():
    """v22b: Runs validator.validate_full_catalog() against the LIVE pool
    catalog. Replaces the legacy scripts/validate_slippage.py (which had its
    own stale hardcoded catalog and produced misleading MAPE results when
    pools drained their liquidity). The live validator skips low-liquidity
    pools so dead pools no longer pollute the summary."""
    import asyncio

    if _VALIDATION_STATE.get("running"):
        return JSONResponse({"ok": False, "error": "validation already running"})

    _VALIDATION_STATE["running"] = True
    _VALIDATION_STATE["started_at"] = db.now_iso()
    _VALIDATION_STATE["stdout"] = ""
    _VALIDATION_STATE["stderr"] = ""
    _VALIDATION_STATE["exit_code"] = None

    async def _run():
        from app import validator as _v
        try:
            result = await _v.validate_full_catalog()
            # Format result text for the existing status reader
            summary = result.get("summary", {})
            lines = ["========== POOL VALIDATION =========="]
            lines.append(f"Total pools: {summary.get('total_pools', 0)}")
            lines.append(f"Skipped (low liquidity): {summary.get('skipped_low_liquidity', 0)}")
            lines.append(f"Failed (>1% error): {summary.get('fail_count', 0)}")
            lines.append(f"Max error: {summary.get('max_error_pct', 0)}%")
            lines.append(f"Verdict: {summary.get('verdict', '?')}")
            lines.append("")
            lines.append("---- per-pool results ----")
            for r in result.get("results", []):
                if not r.get("ok"):
                    lines.append(f"[ERR ] {r.get('name', '?')}: {r.get('error', 'unknown')}")
                    continue
                name = r.get("name", "?")
                pair = r.get("expected_pair", "")
                dirs = r.get("directions", [])
                for d in dirs:
                    err = d.get("error_pct")
                    label = d.get("direction", "?")
                    if err is None:
                        lines.append(f"[skip] {name} {pair} {label}: actual unavailable")
                    elif err < 1.0:
                        lines.append(f"[ok  ] {name} {pair} {label}: err {err:.4f}%")
                    else:
                        lines.append(f"[FAIL] {name} {pair} {label}: err {err:.4f}%")
            _VALIDATION_STATE["stdout"] = "\n".join(lines)
            _VALIDATION_STATE["stderr"] = ""
            _VALIDATION_STATE["exit_code"] = 0 if summary.get("verdict") == "PASS" else 1
        except Exception as exc:
            _VALIDATION_STATE["stdout"] = ""
            _VALIDATION_STATE["stderr"] = f"validation error: {exc}"
            _VALIDATION_STATE["exit_code"] = 2
        finally:
            _VALIDATION_STATE["running"] = False
            _VALIDATION_STATE["finished_at"] = db.now_iso()

    asyncio.create_task(_run())
    return {"ok": True, "started": True}


@app.get("/api/validate/status")
async def api_validation_status():
    return JSONResponse(_VALIDATION_STATE)


@app.get("/partials/sessions", response_class=HTMLResponse)
async def partial_sessions(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    return templates.TemplateResponse(request, "_sessions.html", ctx)


@app.get("/partials/activity", response_class=HTMLResponse)
async def partial_activity(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    return templates.TemplateResponse(request, "_activity.html", ctx)


@app.get("/partials/bots", response_class=HTMLResponse)
async def partial_bots(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    return templates.TemplateResponse(request, "_bots.html", ctx)


@app.get("/partials/topbar_ticker", response_class=HTMLResponse)
async def partial_topbar_ticker(request: Request):
    btc = await _fetch_btc_price()
    change = _btc_cache.get("change", 0)
    color = "ok" if change >= 0 else "bad"
    arrow = "+" if change >= 0 else ""
    price_str = f"${btc:,.0f}" if btc else "---"
    return HTMLResponse(
        f'<span class="meta-item">BTC <b>{price_str}</b> '
        f'<span class="{color}">{arrow}{change}%</span></span>'
    )


# ---------- API: status ------------------------------------------------------

@app.get("/api/status")
async def api_status():
    ctx = _ctx()
    btc = await _fetch_btc_price()
    return JSONResponse({
        "local_model": settings.local_model,
        "cloud_model": settings.cloud_model,
        "local_online": ctx["local_online"],
        "local_last_seen": ctx["local_last_seen"],
        "cpu_percent": ctx["vitals"].cpu_percent,
        "ram_percent": ctx["vitals"].ram_percent,
        "cost_24h": ctx["cost_24h"],
        "cost_30d": ctx["cost_30d"],
        "error_rate_1h": ctx["err_rate"],
        "running_runs": len(ctx["running_runs"]),
        "btc_price": btc,
        "bots": [{"id": b.id, "name": b.name, "kind": b.kind, "enabled": b.enabled}
                 for b in ctx["all_bots"]],
    })


# ---------- API: chat --------------------------------------------------------

@app.get("/api/stars/sky")
async def api_stars_sky(request: Request):
    """home3l: bright-star + constellation alt-az for the current sky.
    Positions-only; bundled-frozen catalog; location stays local."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import stars
    return stars.compute_stars()


@app.get("/api/stars/status")
async def api_stars_status(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import stars
    return stars.catalog_status()


@app.post("/api/listening/heartbeat")
async def api_listening_heartbeat(request: Request, payload: dict = Body(...)):
    """home3r: the parlor posts the REAL on-device mic state here (~750ms)
    so the dashboard glow reflects reality, not just the toggle intent.
    {capturing: bool} — true only while the on-device mic session is
    genuinely open. Loopback only; the audio itself never crosses (only
    this bool). Records a timestamp so a stale heartbeat = not capturing."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    capturing = bool(payload.get("capturing"))
    import time as _t
    _LISTENING_HEARTBEAT["capturing"] = capturing
    _LISTENING_HEARTBEAT["ts"] = _t.time()
    return {"ok": True}


@app.get("/api/listening/state")
async def api_listening_state(request: Request):
    """home3q: live-listening state. A SECURITY indicator — the operator
    always sees when the mic is hot. Sovereign: actual capture is the
    parlor's on-device Whisper (no cloud egress); this is the on/off state +
    a live flag the dashboard glow reflects."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    try:
        with db.connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
            row = conn.execute("SELECT value FROM app_settings WHERE key='listening_enabled'").fetchone()
            enabled = bool(row and row[0] == "1")
    except Exception:
        enabled = False
    # home3r: real capture state from the parlor heartbeat. A heartbeat
    # older than ~3s is treated as not-capturing (the parlor stopped or
    # isn't running), so the glow never lies "hot" when the mic is closed.
    import time as _t
    fresh = (_t.time() - _LISTENING_HEARTBEAT["ts"]) < 3.0
    capturing = bool(_LISTENING_HEARTBEAT["capturing"] and fresh)
    return {"ok": True, "listening_enabled": enabled, "capturing": capturing,
            "note": ("on-device only (parlor Whisper); browser mic stays "
                     "disabled for sovereignty — no audio egresses")}


@app.post("/api/listening/toggle")
async def api_listening_toggle(request: Request, payload: dict = Body(...)):
    """home3q: toggle live-listening. The operator's explicit control over
    whether the mic is hot — a knowing act, shown by the dashboard glow."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    on = bool(payload.get("on"))
    with db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('listening_enabled', ?)",
                     ("1" if on else "0"))
        conn.commit()
    db.log_event("system", "info", f"Live-listening {'ENABLED' if on else 'disabled'} by operator")
    return {"ok": True, "listening_enabled": on}


@app.get("/api/avatar/state")
async def api_avatar_state(request: Request):
    """home3p: live avatar state reflecting HOME activity — so the cosmetic
    face is responsive to what HOME is doing, not just demo buttons.
    thinking = a run is active; idle otherwise. Cosmetic only; reads
    activity, drives nothing."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    state = "idle"
    try:
        from app import runs
        if runs.list_running():
            state = "thinking"
    except Exception:
        pass
    return {"ok": True, "state": state}


@app.get("/avatar", response_class=HTMLResponse)
async def avatar_page(request: Request):
    """home3l: the browser/WebGL cosmetic avatar (default-now, instant). The
    native Rust avatar stays the advanced option via the dashboard launcher.
    Cosmetic-only: signs nothing, gates nothing (Overwatch fence)."""
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "avatar"
    return templates.TemplateResponse(request, "avatar.html", ctx)


@app.get("/stars", response_class=HTMLResponse)
async def stars_page(request: Request):
    """home3l: the Stars viewer tab — what's above you right now."""
    gate = _room_gate_redirect("stars", request) if "_room_gate_redirect" in globals() else None
    if gate is not None:
        return gate
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "stars"
    return templates.TemplateResponse(request, "stars.html", ctx)


@app.get("/api/command/catalog")
async def api_command_catalog(request: Request):
    """home3k (C1): the verb taxonomy — which verbs are prepare/draft
    (agent-allowed) vs commit (operator-only)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import command_router
    return {"ok": True, "verbs": command_router.verb_catalog()}


@app.post("/api/command/dispatch")
async def api_command_dispatch(request: Request, payload: dict = Body(...)):
    """home3k (C1): dispatch a command through the CommandRouter.

    ORIGIN IS SET HERE, AT THE TRUSTED BOUNDARY — never read from the
    payload (sharpening #2: unforgeable origin). A same-origin human UI
    POST is operator-origin. The agent dispatch path (a separate
    authenticated agent channel) sets agent-origin; an agent cannot assert
    operator by putting it in the body. For v1 the only dispatch path is the
    operator UI, so origin is operator; the agent channel lands with C2/C3
    and will set agent-origin at ITS trusted boundary.

    The router routes to the gated entry point; the room's own per-action
    gate still fires at the commit. This endpoint does NOT itself perform
    the commit — it authorizes + records the routing; the caller then hits
    the gated room endpoint (which re-gates)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import command_router, command_exec
    # origin is established by the trusted path, NOT the payload.
    origin = command_router.ORIGIN_OPERATOR   # same-origin UI = operator
    cmd = command_router.Command(
        verb=(payload.get("verb") or "").strip(),
        target=(payload.get("target") or "").strip(),
        params=payload.get("params") or {},
    )
    try:
        decision = command_router.dispatch(cmd, origin)
    except command_router.CommandRefused as e:
        raise HTTPException(status_code=403, detail=str(e))
    # home3m (C2): a prepare/draft/queue verb is EXECUTED via its gated room
    # path. A commit verb returns the routing decision; the operator then
    # hits the room's gated endpoint (where the per-action gate fires).
    if not decision.get("commit"):
        result = command_exec.execute_prepare_verb(cmd.verb, cmd.params, origin)
        decision["execution"] = result
    return decision


@app.post("/api/command/agent_dispatch")
async def api_command_agent_dispatch(request: Request, payload: dict = Body(...)):
    """home3m (C3): the AGENT channel. Origin is set to AGENT here, at this
    trusted boundary — an agent cannot reach the operator-origin endpoint to
    escalate. Agent-origin may only dispatch prepare/draft/queue verbs;
    commit verbs are refused + logged. This is how an orchestrating agent
    triages: it prepares everything, signs nothing."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import command_router, command_exec
    origin = command_router.ORIGIN_AGENT   # the agent channel = agent-origin
    cmd = command_router.Command(
        verb=(payload.get("verb") or "").strip(),
        target=(payload.get("target") or "").strip(),
        params=payload.get("params") or {},
    )
    try:
        decision = command_router.dispatch(cmd, origin)
    except command_router.CommandRefused as e:
        # refused (e.g. an agent tried a commit verb) — already logged
        raise HTTPException(status_code=403, detail=str(e))
    result = command_exec.execute_prepare_verb(cmd.verb, cmd.params, origin)
    decision["execution"] = result
    return decision


@app.get("/api/command/drafts")
async def api_command_drafts(request: Request, kind: str = ""):
    """home3m: list prepared drafts (email/run-config) awaiting operator
    commit. The 'prepares everything' side, surfaced for the human to review
    + commit."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import command_exec
    return {"ok": True, "drafts": command_exec.list_drafts(kind or None)}


@app.post("/api/chat")
async def api_chat(
    message: str = Form(...),
    bot_id: str = Form("watcher"),
    show_reasoning: str = Form("false"),
):
    # Input sanity cap. Models will already truncate, but a big body ties up
    # the request for no reason.
    if len(message) > 50_000:
        raise HTTPException(status_code=413, detail="message too long (max 50K chars)")
    bot = bots.get(bot_id)
    if not bot:
        raise HTTPException(status_code=404, detail=f"unknown bot: {bot_id}")
    result = await ollama_client.chat(
        model=bot.model,
        messages=[
            {"role": "system", "content": bot.system_prompt},
            {"role": "user", "content": message},
        ],
        role="adhoc",
    )
    # home3j: DEFAULT to answer-only — strip reasoning/think blocks that
    # reasoning models emit. Opt-in show_reasoning=true returns the raw text.
    from app import reasoning_strip
    raw_text = result.text or ""
    want_reasoning = str(show_reasoning).lower() in ("true", "1", "yes")
    answer_text, had_reasoning = reasoning_strip.strip_reasoning(raw_text)
    return {
        "ok": result.ok,
        "bot": bot.name,
        "model": result.model,
        "text": raw_text if want_reasoning else answer_text,
        "had_reasoning": had_reasoning,
        "tokens": result.prompt_tokens + result.completion_tokens,
        "cost_usd": result.cost_usd,
        "latency_ms": result.latency_ms,
        "error": result.error,
    }


# ---------- API: runs --------------------------------------------------------

@app.post("/api/runs")
async def api_start_run(
    name: str = Form(...),
    project_id: str = Form(...),
    team_id: str = Form(...),
    goal: str = Form(...),
):
    try:
        run = await runs.start(
            name=name, project_id=project_id, team_id=team_id, goal=goal,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"id": run.id, "status": run.status}


@app.post("/api/runs/{run_id}/kill")
async def api_kill_run(run_id: str):
    killed = await runs.kill(run_id, reason="killed via dashboard")
    if not killed:
        raise HTTPException(status_code=404, detail="no running run with that id")
    return {"ok": True}


# v9: live operator interventions ---------------------------------------------

@app.post("/api/runs/{run_id}/inject")
async def api_inject_message(run_id: str, message: str = Form(...)):
    """Add an operator message to the run's transcript. Visible to every
    subsequent bot in the same and following turns."""
    if len(message) > 10_000:
        raise HTTPException(status_code=413, detail="message too long (max 10K chars)")
    ok = runs.inject(run_id, message.strip())
    if not ok:
        raise HTTPException(status_code=400, detail="run not active or not found")
    return {"ok": True}


@app.post("/api/runs/{run_id}/force_response")
async def api_force_response(
    run_id: str,
    bot_id: str = Form(...),
    text: str = Form(...),
):
    """Replace what a specific bot would say next with operator-supplied text.
    No model call is made for that one turn."""
    if len(text) > 20_000:
        raise HTTPException(status_code=413, detail="response too long (max 20K chars)")
    ok = runs.force_response(run_id, bot_id, text.strip())
    if not ok:
        raise HTTPException(status_code=400, detail="run not active or not found")
    return {"ok": True}


@app.post("/api/runs/{run_id}/force_done")
async def api_force_done(run_id: str):
    """Force the moderator to call this run DONE after the current round."""
    ok = runs.force_done(run_id)
    if not ok:
        raise HTTPException(status_code=400, detail="run not active or not found")
    return {"ok": True}


@app.get("/api/runs/{run_id}/roster")
async def api_run_roster(run_id: str):
    """List the bots active in this run, for the FORCE RESPONSE picker."""
    run = runs.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="unknown run")
    team = teams.get(run.team_id)
    if not team:
        return {"bots": []}
    roster = []
    for bid in team.bot_ids:
        bot = bots.get(bid)
        if bot and bot.enabled:
            roster.append({"id": bot.id, "name": bot.name, "kind": bot.kind})
    return {"bots": roster}


@app.get("/api/runs/{run_id}")
async def api_run_detail(run_id: str):
    run = runs.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="unknown run")
    return {
        "id": run.id,
        "name": run.name,
        "project_id": run.project_id,
        "team_id": run.team_id,
        "goal": run.goal,
        "status": run.status,
        "turn": run.turn,
        "tokens_used": run.tokens_used,
        "cost_usd": run.cost_usd,
        "elapsed_seconds": int(run.elapsed()),
        "last_speaker": run.last_speaker,
        "last_step": run.last_step,
        "final_answer": run.final_answer,
        "transcript": run.transcript,
    }


# ---------- API: projects ----------------------------------------------------

@app.post("/api/projects")
async def api_create_project(
    name: str = Form(...),
    description: str = Form(""),
):
    proj = projects.create(name=name, description=description)
    return {"id": proj.id, "name": proj.name}


# ---------- API: project notes -----------------------------------------------

@app.post("/api/projects/{project_id}/notes")
async def api_add_note(project_id: str, content: str = Form(...)):
    proj = projects.get(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="unknown project")
    db.add_project_note(project_id, content)
    return {"ok": True}


@app.post("/api/notes/{note_id}/delete")
async def api_delete_note(note_id: int):
    db.delete_project_note(note_id)
    return {"ok": True}


# ---------- API: action items ------------------------------------------------

@app.post("/api/projects/{project_id}/actions")
async def api_add_action(project_id: str, text: str = Form(...)):
    proj = projects.get(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="unknown project")
    item_id = db.add_action_item(project_id, text)
    return {"ok": True, "id": item_id}


@app.post("/api/actions/{item_id}/toggle")
async def api_toggle_action(item_id: int):
    db.toggle_action_item(item_id)
    return {"ok": True}


@app.post("/api/actions/{item_id}/delete")
async def api_delete_action(item_id: int):
    db.delete_action_item(item_id)
    return {"ok": True}


# ---------- API: bots --------------------------------------------------------

@app.post("/api/bots/{bot_id}/toggle")
async def api_toggle_bot(bot_id: str, enabled: bool = Form(...)):
    if not bots.toggle(bot_id, enabled):
        raise HTTPException(status_code=404, detail="unknown bot")
    return {"ok": True, "bot_id": bot_id, "enabled": enabled}


# ---------- ARBY SCANNER -----------------------------------------------------

@app.get("/arby", response_class=HTMLResponse)
async def arby_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "arby"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "arby.html", ctx)


@app.get("/sandbox", response_class=HTMLResponse)
async def sandbox_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "sandbox"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "sandbox.html", ctx)


@app.get("/lastlight", response_class=HTMLResponse)
async def lastlight_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "lastlight"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "lastlight.html", ctx)


@app.get("/terminal", response_class=HTMLResponse)
async def terminal_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "terminal"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "terminal.html", ctx)


@app.get("/portal", response_class=HTMLResponse)
async def portal_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "portal"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "portal.html", ctx)


@app.get("/solsurfer", response_class=HTMLResponse)
async def solsurfer_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "solsurfer"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "solsurfer.html", ctx)


@app.get("/api/solsurfer/state")
async def api_solsurfer_state():
    from app import solsurfer
    try:
        return JSONResponse({"ok": True, "state": solsurfer.state()})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.post("/api/solsurfer/cycle")
async def api_solsurfer_cycle():
    from app import solsurfer
    try:
        return JSONResponse({"ok": True, **solsurfer.cycle()})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.get("/legacy", response_class=HTMLResponse)
async def legacy_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "legacy"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "legacy.html", ctx)


@app.get("/api/legacy/state")
async def api_legacy_state():
    from app import legacy
    try:
        return JSONResponse({"ok": True, "state": legacy.state()})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.post("/api/legacy/forge")
async def api_legacy_forge(payload: dict = Body(...)):
    from app import legacy
    try:
        mem = legacy.forge_member(str(payload.get("name", "")), str(payload.get("role", "")))
        return JSONResponse({"ok": True, "member": mem})
    except legacy.LegacyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/legacy/heirloom")
async def api_legacy_heirloom(payload: dict = Body(...)):
    from app import legacy
    try:
        h = legacy.declare_heirloom(str(payload.get("what", "")), str(payload.get("to", "")), str(payload.get("line", "")))
        return JSONResponse({"ok": True, "heirloom": h})
    except legacy.LegacyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


# v6c kin fix: who is playing -- switch the active Legacy member.
# Preference-class read/write; character consequences stay confirm-gated.
@app.get("/api/kin/state")
async def api_kin_state():
    from app import kin_session
    try:
        return JSONResponse({"ok": True, "state": kin_session.state()})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.post("/api/kin/active")
async def api_kin_active(payload: dict = Body(...)):
    from app import kin_session
    try:
        st = kin_session.set_active(str(payload.get("member", "")))
        return JSONResponse({"ok": True, "state": st})
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/helm", response_class=HTMLResponse)
async def helm_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "helm"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "helm.html", ctx)


@app.get("/api/helm/state")
async def api_helm_state():
    from app import helm
    try:
        return JSONResponse({"ok": True, "state": helm.state()})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.post("/api/helm/open")
async def api_helm_open(payload: dict = Body(...)):
    from app import helm
    try:
        out = helm.open_voyage(str(payload.get("name", "")),
                               str(payload.get("scenario", "trade_run")))
        return JSONResponse({"ok": True, **out})
    except helm.HelmError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/helm/run")
async def api_helm_run(payload: dict = Body(...)):
    from app import helm
    try:
        out = helm.set_running(bool(payload.get("run", True)),
                               int(payload.get("speed", 60)))
        return JSONResponse({"ok": True, **out})
    except helm.HelmError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/helm/advance")
async def api_helm_advance(payload: dict = Body(...)):
    from app import helm
    try:
        out = helm.advance(int(payload.get("minutes", 60)))
        return JSONResponse({"ok": True, **out})
    except helm.HelmError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/helm/close")
async def api_helm_close():
    from app import helm
    try:
        return JSONResponse({"ok": True, **helm.close_voyage()})
    except helm.HelmError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/helm/log")
async def api_helm_log(payload: dict = Body(...)):
    from app import helm
    try:
        out = helm.log_entry(str(payload.get("body", "")),
                             str(payload.get("category", "note")))
        return JSONResponse({"ok": True, **out})
    except helm.HelmError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/helm/bundle")
async def api_helm_bundle():
    from app import helm
    try:
        return JSONResponse({"ok": True, "bundle": helm.export_bundle()})
    except helm.HelmError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/helm/verify")
async def api_helm_verify():
    from app import helm
    try:
        return JSONResponse({"ok": True, "report": helm.verify_bundle_inproc()})
    except helm.HelmError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


# Read-only verifier surface: three verifiers, one artifact. No auth on
# reads by design (the artifact is self-authenticating); nothing here
# mutates state or discloses keys.

@app.get("/verifier/v1/helm/voyages")
async def verifier_helm_voyages():
    from app import helm
    try:
        return JSONResponse({"ok": True, "voyages": helm.verifier_voyages()})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.get("/verifier/v1/helm/voyage/{vid}/manifest")
async def verifier_helm_manifest(vid: str):
    from app import helm
    try:
        return JSONResponse({"ok": True, "manifest": helm.verifier_manifest(vid)})
    except helm.HelmError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


@app.get("/verifier/v1/helm/voyage/{vid}/bundle")
async def verifier_helm_bundle(vid: str):
    from app import helm
    zp = helm.bundle_path(vid)
    if not zp.exists():
        return JSONResponse({"ok": False, "error": "no bundle"}, status_code=404)
    return FileResponse(str(zp), filename=zp.name,
                        media_type="application/zip")


@app.get("/ethos", response_class=HTMLResponse)
async def ethos_page(request: Request):
    from app import ethos
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "ethos"
    ctx["tenets"] = ethos.TENETS
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "ethos.html", ctx)


@app.get("/api/ethos/state")
async def api_ethos_state():
    from app import ethos
    try:
        return JSONResponse({"ok": True, "state": ethos.state()})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.get("/parlor", response_class=HTMLResponse)
async def parlor_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "parlor"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "parlor.html", ctx)


# ---- room3d: spatial shell layout (preference state; unsigned) --------------

@app.get("/api/room3d/layout")
async def api_room3d_layout(room: str = "parlor"):
    from app import room3d
    try:
        return JSONResponse({"ok": True, "layout": room3d.get_layout(room)})
    except room3d.Room3dError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/room3d/layout")
async def api_room3d_layout_save(payload: dict = Body(...)):
    from app import room3d
    room = str(payload.get("room", "parlor"))
    try:
        return JSONResponse({"ok": True,
                             "layout": room3d.save_layout(room, payload.get("panels") or {})})
    except room3d.Room3dError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/room3d/reset")
async def api_room3d_layout_reset(payload: dict = Body(...)):
    from app import room3d
    room = str(payload.get("room", "parlor"))
    try:
        return JSONResponse({"ok": True, "layout": room3d.reset_layout(room)})
    except room3d.Room3dError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/ui/tabs")
async def api_ui_tabs(payload: dict = Body(...)):
    from app import ui_prefs
    try:
        order = ui_prefs.set_tab_order(payload.get("order") or [])
        return JSONResponse({"ok": True, "order": order})
    except ui_prefs.UiPrefsError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/ui/theme")
async def api_ui_theme(payload: dict = Body(...)):
    from app import ui_prefs
    try:
        t = ui_prefs.set_theme(str(payload.get("theme", "")))
        return JSONResponse({"ok": True, "theme": t})
    except ui_prefs.UiPrefsError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


# ---- browse portal (spec: browse_portal_spec_a) ------------------------------
# reader = guarded+sanitized fetch (allowlist is the signed consent).
# web    = quarantined engine window; open/close attested portal_session/v1.

@app.get("/api/portal/state")
async def api_portal_state():
    from app import portal
    try:
        st = portal.state()
        st["unlocked"] = ops_chain.is_unlocked()
        return JSONResponse({"ok": True, "state": st})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.post("/api/portal/reader")
async def api_portal_reader(payload: dict = Body(...)):
    from app import portal, egress_guard
    url = str(payload.get("url", ""))[:2000]
    try:
        return JSONResponse(portal.reader(url))
    except egress_guard.EgressBlocked as exc:
        return JSONResponse({"ok": False, "error": "airgap is ON: " + str(exc)[:160]},
                            status_code=403)
    except portal.PortalError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": ("fetch failed: %s" % exc)[:200]},
                            status_code=502)


@app.post("/api/portal/allow")
async def api_portal_allow(payload: dict = Body(...)):
    from app import home_root
    host = str(payload.get("host", ""))[:200]
    if not ops_chain.is_unlocked():
        return JSONResponse({"ok": False, "locked": True,
                             "error": "office is locked -- allowlisting is a signed act"},
                            status_code=409)
    try:
        with db.connect() as conn:
            r = home_root.add_web_allowlist_host(conn, host)
        return JSONResponse({"ok": True, "r": r})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=400)


@app.post("/api/portal/web")
async def api_portal_web(payload: dict = Body(...)):
    from app import portal, egress_guard
    url = str(payload.get("url", ""))[:2000]
    try:
        return JSONResponse(portal.open_web(url))
    except egress_guard.EgressBlocked as exc:
        return JSONResponse({"ok": False, "error": "airgap is ON: " + str(exc)[:160]},
                            status_code=403)
    except portal.PortalError as exc:
        locked = "locked" in str(exc)
        return JSONResponse({"ok": False, "locked": locked, "error": str(exc)},
                            status_code=409 if locked else 400)


@app.post("/api/portal/close")
async def api_portal_close(payload: dict = Body(...)):
    from app import portal
    return JSONResponse({"ok": True,
                         "closing": portal.close_web(str(payload.get("token", "")))})


# ---- plainspeak terminal (SAF3 A2/A3 seam) ----------------------------------
# propose = pure translation (no side effects, no events). confirm = the ONLY
# execution path: unlocked-check -> execute -> signed attest. reject = drop.

@app.post("/api/plainspeak/propose")
async def api_plainspeak_propose(payload: dict = Body(...)):
    text = str(payload.get("text", ""))[: plainspeak.MAX_CONTENT + 128]
    try:
        return JSONResponse({"ok": True, "r": plainspeak.propose(text)})
    except plainspeak.PlainspeakError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/plainspeak/confirm")
async def api_plainspeak_confirm(payload: dict = Body(...)):
    pid = str(payload.get("pid", ""))
    admin_ack = bool(payload.get("admin_ack", False))
    destructive_ack = str(payload.get("destructive_ack", ""))
    try:
        return JSONResponse({"ok": True, "r": plainspeak.confirm(
            pid, admin_ack=admin_ack, destructive_ack=destructive_ack,
            surface="room")})
    except plainspeak.PlainspeakLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except plainspeak.PlainspeakError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


# v6d: scriptable REST surface. Same propose->confirm seam, no mutation
# bypass. surface=script is stamped into every attest. A destructive plan
# still requires destructive_ack equal to the named target.
@app.post("/api/plainspeak/script")
async def api_plainspeak_script(payload: dict = Body(...)):
    text = str(payload.get("text", ""))[: plainspeak.MAX_CONTENT + 128]
    do = bool(payload.get("execute", False))
    admin_ack = bool(payload.get("admin_ack", False))
    destructive_ack = str(payload.get("destructive_ack", ""))
    try:
        prop = plainspeak.propose(text)
        # read-only or pure result: already answered, nothing to confirm
        if prop.get("kind") == "result":
            return JSONResponse({"ok": True, "surface": "script", "r": prop})
        if not do:
            # dry run: return the typed plan + what confirming will require
            return JSONResponse({"ok": True, "surface": "script",
                                 "requires_confirm": True, "r": prop})
        r = plainspeak.confirm(prop["pid"], admin_ack=admin_ack,
                               destructive_ack=destructive_ack,
                               surface="script")
        return JSONResponse({"ok": True, "surface": "script", "r": r})
    except plainspeak.PlainspeakLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except plainspeak.PlainspeakError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/plainspeak/reject")
async def api_plainspeak_reject(payload: dict = Body(...)):
    pid = str(payload.get("pid", ""))
    return JSONResponse({"ok": True, "dropped": plainspeak.reject(pid)})


@app.get("/api/plainspeak/log")
async def api_plainspeak_log():
    try:
        return JSONResponse({"ok": True, "log": plainspeak.log(50),
                             "unlocked": ops_chain.is_unlocked()})
    except Exception:
        return JSONResponse({"ok": True, "log": [], "unlocked": False})


# ---- LastLight Drop 1: sovereign character (charchain) API ------------------
# SAF3 / A7: these routes expose only PUBLIC identity + folded public state.
# The only write path (genesis/progress) goes through the core signer under
# the confirm gate (unlocked session). The browser game never signs and never
# sees a private key. A4: pure-local, no network.

@app.get("/api/lastlight/state")
async def api_lastlight_state():
    try:
        return JSONResponse(charchain.status())
    except Exception as exc:  # never 500 the room over a read
        return JSONResponse({"exists": False, "error": str(exc)}, status_code=200)


@app.get("/api/lastlight/verify")
async def api_lastlight_verify():
    return JSONResponse(charchain.verify())


@app.post("/api/lastlight/character")
async def api_lastlight_character(payload: dict = Body(...)):
    name = str(payload.get("name", "")).strip()
    try:
        st = charchain.create_character(name)
        return JSONResponse({"ok": True, "state": charchain.status()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainExists as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/api/lastlight/pois")
async def api_lastlight_pois():
    from app import lastlight_content as content
    try:
        st = charchain.reconstruct()
        found = set(st.pois) if st.exists else set()
        return JSONResponse({"ok": True, "pois": [
            {"id": p["id"], "stage": p["stage"], "x": p["x"], "y": p["y"],
             "kind": p["kind"], "name": p["name"], "whisper": p["whisper"],
             "found": p["id"] in found} for p in content.POIS]})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.get("/api/lastlight/guideposts")
async def api_lastlight_guideposts():
    from app import lastlight_content as content
    try:
        st = charchain.reconstruct()
        cur = st.stage if st.exists else 1
        completed = set(st.completed_quests) if st.exists else set()
        found = set(st.pois) if st.exists else set()
        out = []
        for g in content.guideposts_for(cur):
            tgt = g["points_to"]
            done = tgt in completed or tgt in found
            out.append({"id": g["id"], "surface": g["surface"],
                        "stage": g["stage"], "name": g["name"], "role": g["role"],
                        "hail": g["hail"], "guides": g["guides"],
                        "points_to": tgt, "side_quest": g.get("side_quest"),
                        "x": g.get("x"), "y": g.get("y"),
                        "done": done})
        return JSONResponse({"ok": True, "guideposts": out, "stage": cur})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)


@app.post("/api/lastlight/discover")
async def api_lastlight_discover(payload: dict = Body(...)):
    poi = str(payload.get("poi", ""))[:64]
    try:
        st = charchain.discover_poi(poi)
        from app import lastlight_content as content
        p = content.poi_by_id(poi) or {}
        return JSONResponse({"ok": True, "poi": poi, "name": p.get("name", ""),
                             "whisper": p.get("whisper", ""),
                             "quest": p.get("quest", ""),
                             "pois": list(st.pois)})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainNoCharacter as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except charchain.CharchainEmitFailed as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/lastlight/progress")
async def api_lastlight_progress(payload: dict = Body(...)):
    ev = str(payload.get("ev", ""))
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        return JSONResponse({"ok": False, "error": "data must be an object"}, status_code=400)
    try:
        charchain.record_progress(ev, data)
        return JSONResponse({"ok": True, "state": charchain.status()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainNoCharacter as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/api/lastlight/quests")
async def api_lastlight_quests():
    return JSONResponse(charchain.quest_log())


@app.get("/api/lastlight/chronicle")
async def api_lastlight_chronicle():
    return JSONResponse(charchain.chronicle())


@app.post("/api/lastlight/quest/accept")
async def api_lastlight_quest_accept(payload: dict = Body(...)):
    qid = str(payload.get("quest", ""))
    try:
        charchain.accept_quest(qid)
        return JSONResponse({"ok": True, "state": charchain.status(),
                             "quests": charchain.quest_log()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/lastlight/quest/complete")
async def api_lastlight_quest_complete(payload: dict = Body(...)):
    qid = str(payload.get("quest", ""))
    try:
        charchain.complete_quest(qid)
        return JSONResponse({"ok": True, "state": charchain.status(),
                             "quests": charchain.quest_log()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/lastlight/cache")
async def api_lastlight_cache():
    try:
        charchain.grant_cache()
        return JSONResponse({"ok": True, "state": charchain.status()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/api/lastlight/achievements")
async def api_lastlight_achievements():
    return JSONResponse(charchain.achievements_log())


@app.post("/api/lastlight/achievement/claim")
async def api_lastlight_achievement_claim(payload: dict = Body(...)):
    aid = str(payload.get("ach", ""))
    try:
        charchain.claim_achievement(aid)
        return JSONResponse({"ok": True, "state": charchain.status(),
                             "achievements": charchain.achievements_log()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/api/lastlight/journey")
async def api_lastlight_journey():
    return JSONResponse({"ok": True, "journey": charchain.journey()})


@app.post("/api/lastlight/wave")
async def api_lastlight_wave():
    try:
        st, drop = charchain.clear_wave()
        return JSONResponse({"ok": True, "state": charchain.status(), "drop": drop})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/lastlight/equip")
async def api_lastlight_equip(payload: dict = Body(...)):
    item = str(payload.get("item", ""))
    slot = str(payload.get("slot", ""))
    uid = str(payload.get("uid", ""))
    try:
        charchain.equip_item(item, slot, uid)
        return JSONResponse({"ok": True, "state": charchain.status()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/lastlight/salvage")
async def api_lastlight_salvage(payload: dict = Body(...)):
    uid = str(payload.get("uid", ""))
    try:
        charchain.salvage_item(uid)
        return JSONResponse({"ok": True, "state": charchain.status()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/lastlight/reforge")
async def api_lastlight_reforge():
    try:
        st, item = charchain.reforge()
        return JSONResponse({"ok": True, "state": charchain.status(), "item": item})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/lastlight/unequip")
async def api_lastlight_unequip(payload: dict = Body(...)):
    slot = str(payload.get("slot", ""))
    try:
        charchain.unequip_item(slot)
        return JSONResponse({"ok": True, "state": charchain.status()})
    except charchain.CharchainLocked as exc:
        return JSONResponse({"ok": False, "locked": True, "error": str(exc)}, status_code=409)
    except charchain.CharchainError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/media", response_class=HTMLResponse)
async def media_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "media"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    return templates.TemplateResponse(request, "media.html", ctx)


@app.get("/api/email/status")
async def api_email_status(request: Request):
    """home1z: Tier-3 email ingest config status."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import email_ingest
    return email_ingest.connection_status()


@app.post("/api/email/connect")
async def api_email_connect(request: Request, payload: dict = Body(...)):
    """home1z: store IMAP credentials in the Vault (read-only ingest)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import email_ingest
    err = email_ingest.connect_imap(
        (payload.get("host") or "").strip(),
        (payload.get("user") or "").strip(),
        (payload.get("app_password") or "").strip(),
    )
    return {"ok": not err, "error": err}


@app.post("/api/email/ingest")
async def api_email_ingest(request: Request, payload: dict = Body(default={})):
    """home1z: pull matching emails READ-ONLY and ingest into the Library.

    Body (all optional): mailbox, since_date ("01-Jan-2026"), from_filter,
    subject_contains, uids[], max_messages, tags[].
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import email_ingest
    cfg = email_ingest.EmailIngestConfig(
        mailbox=payload.get("mailbox", "INBOX"),
        since_date=payload.get("since_date"),
        from_filter=payload.get("from_filter"),
        subject_contains=payload.get("subject_contains"),
        uids=payload.get("uids", []),
        max_messages=int(payload.get("max_messages", 50)),
        tags=payload.get("tags", ["email"]),
    )
    result = email_ingest.ingest_emails(cfg)
    return {
        "ok": result.ok,
        "ingested": result.ingested,
        "skipped_duplicate": result.skipped_duplicate,
        "matched": result.matched,
        "error": result.error,
        "artifact_ids": result.artifact_ids,
    }


@app.post("/api/social/provider/mode")
async def api_social_provider_mode(request: Request, payload: dict = Body(...)):
    """home3f: set the social provider mode — 'direct' (sovereign default,
    HOME posts straight to each platform) or 'aggregator' (swappable)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    if "mode" in payload:
        return social_publish.set_provider_mode((payload.get("mode") or "").strip())
    return {"ok": True, "mode": social_publish._provider_mode()}


@app.post("/api/social/direct/connect")
async def api_social_direct_connect(request: Request, payload: dict = Body(...)):
    """home3f: store a per-platform POST-ONLY OAuth token in the Vault (the
    sovereign direct path). Body: {platform, token}. Minimal post-only
    scope — a service credential, never a fund key. The OAuth flow + scope
    are completed on the operator's box; this stores the resulting token."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish as sp, secrets_vault
    platform = (payload.get("platform") or "").strip().lower()
    token = (payload.get("token") or "").strip()
    cfg = sp._DIRECT_PLATFORMS.get(platform)
    if not cfg:
        raise HTTPException(status_code=400, detail=f"unknown platform '{platform}'")
    if not token:
        raise HTTPException(status_code=400, detail="token required")
    try:
        name = cfg["token"]
        try:
            existing = secrets_vault.get_secret_by_name(name)
        except Exception:
            existing = None
        if existing is not None:
            with db.connect() as conn:
                row = conn.execute("SELECT id FROM secrets WHERE name=?", (name,)).fetchone()
            if row:
                secrets_vault.rotate_secret(row[0] if not hasattr(row, "keys") else row["id"], token)
                return {"ok": True, "platform": platform, "rotated": True}
        res = secrets_vault.add_secret(name=name, kind="social_oauth", value=token,
                                       note=f"{cfg['label']} post-only token (home3f)")
        return {"ok": res.get("ok", False), "platform": platform}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/social/direct/status")
async def api_social_direct_status(request: Request):
    """home3f: which platforms are connected directly (sovereign path)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish as sp
    dm = sp.DirectMultiProvider()
    return {"ok": True, "mode": sp._provider_mode(),
            "connected": dm.connected_platforms(),
            "available": list(sp._DIRECT_PLATFORMS.keys())}


@app.get("/api/firstmate/status")
async def api_firstmate_status(request: Request):
    """home3h: First Mate cyber-head module status + autolaunch setting."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import firstmate_launch
    st = firstmate_launch.status()
    # home3r: auto-tier — native on capable hardware, lite otherwise
    st["recommended_tier"] = firstmate_launch.recommended_tier()
    st["native_capability"] = firstmate_launch.native_capability()
    st["device"] = firstmate_launch.device_provision_info()
    return {"ok": True, **st}


@app.post("/api/firstmate/launch")
async def api_firstmate_launch(request: Request):
    """home3h: launch the cyber-head window (separate native process).
    Secure: only the bundled binary, never an arbitrary path."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import firstmate_launch
    res = firstmate_launch.launch_head()
    if not res.get("ok"):
        # Surface the WHOLE truth: preflight blocks return "message" (+ a
        # pre-filled "fix" command); hard failures return "error". The old
        # detail=res.get("error") silently dropped preflight messages,
        # which the dashboard then papered over with a misleading canned
        # "needs cargo + GPU" line. Never again: say exactly what's wrong
        # and exactly the one command that fixes it.
        detail = res.get("message") or res.get("error") or "could not launch"
        if res.get("fix"):
            detail = f"{detail}  FIX: {res['fix']}"
        raise HTTPException(status_code=400, detail=detail)
    return res


@app.get("/memorabilia", response_class=HTMLResponse)
async def memorabilia_page(request: Request):
    gate = _room_gate_redirect("office", request)
    if gate is not None:
        return gate
    ctx = _ctx(); ctx["request"] = request; ctx["active_tab"] = "memorabilia"
    return templates.TemplateResponse(request, "memorabilia.html", ctx)


@app.get("/api/memorabilia/list")
async def api_memorabilia_list(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import memorabilia
    items = memorabilia.list_items()
    for i in items:
        i["grader_lookup"] = memorabilia.grader_link(i)
    return {"items": items, "categories": list(memorabilia.CATEGORIES)}


@app.post("/api/memorabilia/add")
async def api_memorabilia_add(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import memorabilia
    res = memorabilia.add_item(payload)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.post("/api/memorabilia/remove")
async def api_memorabilia_remove(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import memorabilia
    return memorabilia.remove_item(str(payload.get("id", "")))


@app.post("/api/memorabilia/import_csv")
async def api_memorabilia_import(request: Request):
    """Spreadsheet collections walk in: header row with name, category,
    grader, cert, grade, est_value, notes, photos (;-separated)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import memorabilia
    text = (await request.body()).decode("utf-8", "replace")
    if not text.strip():
        raise HTTPException(status_code=400, detail="empty CSV")
    res = memorabilia.import_csv(text)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.get("/arcade", response_class=HTMLResponse)
async def arcade_page(request: Request):
    gate = _room_gate_redirect("office", request)
    if gate is not None:
        return gate
    ctx = _ctx(); ctx["request"] = request; ctx["active_tab"] = "arcade"
    return templates.TemplateResponse(request, "arcade.html", ctx)


@app.get("/api/arcade/leaderboard")
async def api_arcade_leaderboard(game: str = ""):
    """Top-3 high scores. With ?game= returns one game; otherwise all games.
    Local-only, read from ops.db (see app/arcade_scores.py)."""
    if game:
        return {"game": game, "top": arcade_scores.top(game, 3)}
    return {"games": {g: arcade_scores.top(g, 3) for g in sorted(arcade_scores.GAMES)}}


@app.post("/api/arcade/score")
async def api_arcade_score(game: str = Form(...), name: str = Form(""), score: str = Form(...)):
    """Record an arcade run. Returns {ok, top:[...3], rank:int|None}."""
    return arcade_scores.submit(game, name, score)


@app.get("/nft", response_class=HTMLResponse)
async def nft_page(request: Request):
    gate = _room_gate_redirect("office", request)
    if gate is not None:
        return gate
    ctx = _ctx(); ctx["request"] = request; ctx["active_tab"] = "nft"
    return templates.TemplateResponse(request, "nft.html", ctx)


@app.get("/api/nft/library")
async def api_nft_library(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import nft_library
    return {"items": nft_library.library(), "settings": nft_library.settings()}


@app.post("/api/nft/add")
async def api_nft_add(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import nft_library
    import re as _re
    contract = str(payload.get("contract", "")).strip()
    if not _re.fullmatch(r"0x[0-9a-fA-F]{40}", contract):
        raise HTTPException(status_code=400, detail="bad contract address")
    try:
        token_id = int(str(payload.get("token_id", "")).strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="bad token id")
    chain = str(payload.get("chain", "ethereum"))
    res = nft_library.add_item(chain, contract, token_id)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.post("/api/nft/remove")
async def api_nft_remove(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import nft_library
    return nft_library.remove_item(str(payload.get("chain", "")),
                                   str(payload.get("contract", "")),
                                   int(payload.get("token_id", 0)))


@app.get("/security", response_class=HTMLResponse)
async def security_page(request: Request):
    """homev1m: the Security tab — audits and warnings, never app-blocking
    (operator decision). Complements the external hardware watcher; does
    not pretend to be one."""
    gate = _room_gate_redirect("office", request)
    if gate is not None:
        return gate
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "security"
    return templates.TemplateResponse(request, "security.html", ctx)


@app.get("/api/platform/report")
async def api_platform_report(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import platform_report
    return platform_report.report()


@app.get("/api/security/sentry")
async def api_security_sentry(request: Request):
    """SENTRY: mic/cam/screen access per app (Windows ConsentStore, incl.
    active-right-now) + system-wide phone-homes + the cross-reference.
    Report-only; nothing is blocked or killed."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import sec_tools
    return sec_tools.sentry_report()


@app.post("/api/security/backup")
async def api_security_backup(request: Request, payload: dict = Body(...)):
    """Tool 6: encrypted recovery blob — download and put somewhere safe."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import sec_backup
    from starlette.responses import Response
    try:
        blob = sec_backup.create(str(payload.get("passphrase", "")))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    import time as _t
    fname = _t.strftime("home-recovery-%Y%m%d-%H%M%S.homeblob")
    return Response(blob, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.post("/api/security/restore")
async def api_security_restore(request: Request):
    """Stages a blob into data/restore_staged/ — never clobbers live state."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import sec_backup
    passphrase = request.headers.get("x-passphrase", "")
    blob = await request.body()
    if not blob:
        raise HTTPException(status_code=400, detail="no blob received")
    res = sec_backup.restore_stage(blob, passphrase)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.post("/api/security/witness")
async def api_security_witness(request: Request, payload: dict = Body(...)):
    """Tool 10: chain-sign a media file's sha256 (media_witness/v1)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import sec_tools
    res = sec_tools.witness_media(str(payload.get("name", "")))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.get("/api/security/report")
async def api_security_report(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import sec_tools
    report = sec_tools.full_report()
    report["logbook_entry"] = sec_tools.audit_to_logbook(report)
    return report


@app.post("/api/security/baseline")
async def api_security_baseline(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import sec_tools
    return sec_tools.baseline_write()


@app.post("/api/security/airgap")
async def api_security_airgap(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import sec_tools
    return sec_tools.set_airgap(bool(payload.get("on")))


@app.get("/api/ui/layout")
async def api_ui_layout_get(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    import json as _json
    page = request.query_params.get("page", "/")
    fp = Path(__file__).resolve().parent.parent / "data" / "ui_settings.json"
    try:
        layouts = _json.loads(fp.read_text()).get("layouts", {})
    except (OSError, ValueError):
        layouts = {}
    return {"page": page, "order": layouts.get(page, [])}


@app.post("/api/ui/layout")
async def api_ui_layout_set(request: Request, payload: dict = Body(...)):
    """Persist per-page tile order (modular UI). No PIN — cosmetic layout,
    not a security control; same-origin is the gate."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    import json as _json
    page = str(payload.get("page", "/"))[:80]
    order = payload.get("order")
    if not isinstance(order, list) or not all(isinstance(x, str) and len(x) < 60 for x in order):
        raise HTTPException(status_code=400, detail="order must be a list of element ids")
    fp = Path(__file__).resolve().parent.parent / "data" / "ui_settings.json"
    try:
        cur = _json.loads(fp.read_text())
    except (OSError, ValueError):
        cur = {}
    cur.setdefault("layouts", {})[page] = order[:60]
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(_json.dumps(cur, indent=1))
    return {"ok": True, "page": page, "order": order[:60]}


@app.get("/api/ui/tabs")
async def api_ui_tabs_get(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    return {"hidden": _hidden_tabs()}


@app.post("/api/ui/tabs")
async def api_ui_tabs_set(request: Request, payload: dict = Body(...)):
    """Hide/show tabs — HIDE, never delete (operator rule). Gated by the
    room:office PIN via the house X-Room-Pin pattern."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import pin as _pin
    room_pin = request.headers.get("x-room-pin", "")
    with db.connect() as conn:
        if _pin.is_set(conn, "room:office"):
            if not room_pin:
                raise HTTPException(status_code=401,
                                    detail="room:office PIN required to change settings")
            try:
                _pin.verify_pin(conn, "room:office", room_pin)
            except Exception:
                raise HTTPException(status_code=401, detail="wrong room:office PIN")
            # v6r: successful office PIN also unlocks the secrets vault
            try:
                from app import secrets_vault as _sv
                _sv.on_pin_unlock(room_pin)
            except Exception:
                pass
            if False:
                raise HTTPException(status_code=401,
                                    detail="room:office PIN required to change settings")
    hidden = payload.get("hidden")
    if not isinstance(hidden, list) or not all(isinstance(x, str) and len(x) < 24 for x in hidden):
        raise HTTPException(status_code=400, detail="hidden must be a list of tab names")
    import json as _json
    fp = Path(__file__).resolve().parent.parent / "data" / "ui_settings.json"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(_json.dumps({"hidden_tabs": sorted(set(hidden))}, indent=1))
    return {"ok": True, "hidden": sorted(set(hidden))}


# Public defaults PER THEME. On a fresh install (no ui_settings.json), the
# active theme selects its preset hidden set. The operator can reveal or
# hide any tab in Settings; their saved choice overrides the preset.
# dashboard/terminal/portal/create/sales/messages/comms/legacy/ethos/
# settings/helm are always-on structural tabs, not in the hideable set.
# (Transcribed from the operator's per-theme nav layouts; refinable in-app.)
_THEME_DEFAULT_HIDDEN = {
    "corporate": ["arby", "arcade", "memorabilia", "nft", "paul",
                  "paulie", "sandbox", "stars"],
    "nautical":  ["arby", "media", "memorabilia", "nft", "paul",
                  "paulie", "research", "sandbox", "stream", "vc"],
    "celestial": ["arby", "audit", "paul", "paulie", "research", "vc"],
    "gamer":     ["arby", "audit", "memorabilia", "paul", "paulie",
                  "research", "stream", "vault", "vc"],
    "cyber":     [],
}
_PUBLIC_DEFAULT_THEME = "corporate"


def _hidden_tabs() -> list:
    import json as _json
    fp = Path(__file__).resolve().parent.parent / "data" / "ui_settings.json"
    try:
        return list(_json.loads(fp.read_text()).get("hidden_tabs", []))
    except (OSError, ValueError):
        # no saved choice yet -> this theme's preset
        try:
            from app import ui_prefs
            theme = ui_prefs.get_theme()
        except Exception:
            theme = _PUBLIC_DEFAULT_THEME
        return list(_THEME_DEFAULT_HIDDEN.get(
            theme, _THEME_DEFAULT_HIDDEN[_PUBLIC_DEFAULT_THEME]))


@app.get("/marketing", response_class=HTMLResponse)
async def marketing_page(request: Request):
    gate = _room_gate_redirect("office", request)
    if gate is not None:
        return gate
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "marketing"
    return templates.TemplateResponse(request, "marketing.html", ctx)


@app.get("/stream", response_class=HTMLResponse)
async def stream_page(request: Request):
    """homev1j: the STREAM tab — stage URL builder for OBS, chat join,
    autochat toggle, clip pointer. The streamer features, advertised where
    the operator (and the kids) can actually find them."""
    gate = _room_gate_redirect("office", request)
    if gate is not None:
        return gate
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "stream"
    return templates.TemplateResponse(request, "stream.html", ctx)


@app.get("/stage")
async def stage_page(request: Request):
    """homev1h: the STREAM-SAFE route. This page renders ONLY the avatar in
    overlay posture — it cannot navigate to or render any other room, so a
    streamer's OBS browser source can never accidentally show the dashboard,
    vault, or finances on stream. Point OBS here, not at /avatar:
        http://127.0.0.1:<port>/stage            (transparent)
        http://127.0.0.1:<port>/stage?bg=00ff00  (chroma)
    Optional: &bar=0 hide voice bar, &credit=1 small tag, &chat=<twitch
    channel> live chat ticker, &autochat=1 co-host answers chat questions."""
    q = dict(request.query_params)
    q.setdefault("overlay", "1")
    from starlette.responses import RedirectResponse
    from urllib.parse import urlencode
    return RedirectResponse("/avatar?" + urlencode(q))


@app.get("/api/media/list")
async def api_media_list(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_files
    return {"files": media_files.list_media()}


@app.get("/api/media/stream/{name}")
async def api_media_stream(name: str, request: Request):
    """homev1g: range-aware local streaming so <audio>/<video> can seek.
    Plain files from data/media — your disk, your player, no platform."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_files
    import mimetypes
    from starlette.responses import Response, StreamingResponse
    p = media_files._safe(name)
    if p is None:
        raise HTTPException(status_code=404, detail="not found")
    size = p.stat().st_size
    ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    rng = request.headers.get("range")
    if rng:
        m = __import__("re").match(r"bytes=(\d+)-(\d*)", rng)
        if m:
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else size - 1
            end = min(end, size - 1)
            if start > end:
                raise HTTPException(status_code=416, detail="bad range")
            def chunk(s=start, e=end):
                with p.open("rb") as f:
                    f.seek(s)
                    left = e - s + 1
                    while left > 0:
                        data = f.read(min(65536, left))
                        if not data:
                            break
                        left -= len(data)
                        yield data
            return StreamingResponse(chunk(), status_code=206, media_type=ctype, headers={
                "Content-Range": f"bytes {start}-{end}/{size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(end - start + 1)})
    return Response(p.read_bytes(), media_type=ctype,
                    headers={"Accept-Ranges": "bytes"})


@app.post("/api/media/upload")
async def api_media_upload(request: Request):
    """homev1h: STREAMED ingest — chunks go straight to disk, never through
    RAM, with NO size cap (operator call: ingest is never restricted by
    size; your disk is the only limit). Sidecar hash written after."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_files
    from pathlib import Path as _P
    raw = request.headers.get("x-filename", "")
    name = _P(raw).name
    if _P(name).suffix.lower() not in media_files.ALLOWED:
        raise HTTPException(status_code=400, detail=f"unsupported extension on '{name}' "
                            f"(allowed: {', '.join(sorted(media_files.ALLOWED))})")
    # homev1k: SANITIZE instead of reject — real-world names ("Movie (2024)
    # [1080p].mp4", apostrophes, commas) were bouncing as 400s that read
    # like size blocks. Ingest is for what it's for: a 12-hour streamer
    # session with a messy filename walks in and gets a safe name.
    import re as _re
    stem = _re.sub(r"[^\w .()-]", "_", _P(name).stem)[:120].strip() or "media"
    name = stem + _P(name).suffix.lower()
    media_files.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest = media_files.MEDIA_DIR / name
    # Overwatch: the 128GB cap removed a natural backstop — replace it with a
    # real resource check. Refuse if the declared size would leave < 2GB of
    # headroom, and abort mid-stream if free space runs low (a slow-drip
    # upload can't sneak past a one-time check).
    import shutil as _sh
    HEADROOM = 2 * 1024 * 1024 * 1024
    free0 = _sh.disk_usage(media_files.MEDIA_DIR).free
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) + HEADROOM > free0:
        raise HTTPException(status_code=507,
            detail=f"not enough disk: need ~{int(int(cl)/1e9)+2}GB free, "
                   f"have {int(free0/1e9)}GB. Free space or pick another drive.")
    wrote = 0
    try:
        with dest.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
                wrote += len(chunk)
                if wrote % (256 * 1024 * 1024) < len(chunk):  # ~every 256MB
                    if _sh.disk_usage(media_files.MEDIA_DIR).free < HEADROOM:
                        f.close(); dest.unlink(missing_ok=True)
                        raise HTTPException(status_code=507,
                            detail="disk space ran low mid-upload — stopped to "
                                   "protect your system; partial file removed")
    except Exception as e:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"upload interrupted: {e}")
    if wrote == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="empty upload")
    extra = {}
    clip_src = request.headers.get("x-clip-source")
    clip_rng = request.headers.get("x-clip-range")
    if clip_src:
        # Clip lineage: which source, which seconds. With the sha256 in the
        # same sidecar this is a clip that can PROVE what it was cut from —
        # the clipper-economy primitive (free now; bounty rails are v2).
        extra["clip_of"] = str(clip_src)[:160]
        extra["clip_range_seconds"] = str(clip_rng or "")[:40]
    media_files._sidecar(dest, extra)
    return {"ok": True, "name": name, "bytes": wrote}


@app.post("/api/media/transcribe")
async def api_media_transcribe(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_files
    res = media_files.transcribe(str(payload.get("name", "")))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.get("/api/models/config")
async def api_models_config(request: Request):
    """homev1f: the system-wide model map — every provider (kind + base_url,
    keys NEVER returned), every role binding, plus discoverable local models.
    One source of truth for the avatar, Office tasks, and future roles."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import model_router
    cfg = model_router.load()
    safe_providers = {k: {kk: vv for kk, vv in v.items() if kk != "api_key"}
                      for k, v in cfg["providers"].items()}
    return {"providers": safe_providers, "roles": cfg["roles"],
            "allow_offdevice_parlor": cfg["allow_offdevice_parlor"],
            "local_models": model_router.list_local_ollama_models()}


@app.post("/api/models/role")
async def api_models_role(request: Request, payload: dict = Body(...)):
    """Bind a role to provider+model: {role, provider, model}. Swapping kimi
    in for a targeted task and back to local is two calls to this."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import model_router
    res = model_router.save_role(str(payload.get("role", "")),
                                 str(payload.get("provider", "")),
                                 str(payload.get("model", "")))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.post("/api/lite/turn")
async def api_lite_turn(request: Request):
    """homev1f: one full voice turn for the in-browser (Lite) avatar.
    Body: raw PCM WAV bytes from the browser recorder. Returns transcript,
    reply text, and base64 WAV of the spoken reply. Same-origin only; runs
    entirely on this machine (whisper + local Ollama + piper)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    # B-track: PIN-on-Lite. The avatar is the front door; the gate lives on it.
    if not lite_voice.token_valid(request.headers.get("x-lite-token", "")):
        raise HTTPException(status_code=401, detail="lite locked — enter your PIN on the avatar")
    import base64
    wav = await request.body()
    if not wav or len(wav) < 1024:
        raise HTTPException(status_code=400, detail="no audio received")
    if len(wav) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="audio too large")
    try:
        heard = lite_voice.transcribe_wav(wav)
        if not heard:
            return {"ok": True, "you": "", "fm": "", "audio_b64": None,
                    "note": "heard nothing"}
        reply = lite_voice.generate_reply(heard)
        audio_b64 = None
        try:
            audio_b64 = base64.b64encode(lite_voice.synthesize(reply)).decode()
        except Exception:
            pass  # text still returns; voice degrades gracefully
        note = None
        if request.query_params.get("save") == "1":
            from app import media_files
            note = media_files.save_voicenote(wav, heard, reply).get("name")
        return {"ok": True, "you": heard, "fm": reply, "audio_b64": audio_b64,
                "voicenote": note}
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/lite/say")
async def api_lite_say(request: Request, payload: dict = Body(...)):
    """Text in -> parlor reply + spoken WAV out. Powers chat answering and
    any future text surface; same on-device path as voice turns."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    if not lite_voice.token_valid(request.headers.get("x-lite-token", "")):
        raise HTTPException(status_code=401, detail="lite locked — enter your PIN on the avatar")
    import base64
    text = str(payload.get("text", "")).strip()[:2000]
    if not text:
        raise HTTPException(status_code=400, detail="text required")
    reply = lite_voice.generate_reply(text)
    audio_b64 = None
    try:
        audio_b64 = base64.b64encode(lite_voice.synthesize(reply)).decode()
    except Exception:
        pass
    return {"ok": True, "fm": reply, "audio_b64": audio_b64}


@app.get("/api/stream/chat")
async def api_stream_chat(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import stream_chat
    return stream_chat.status_and_recent()


@app.post("/api/stream/chat")
async def api_stream_chat_set(request: Request, payload: dict = Body(...)):
    """Join (or leave) a Twitch channel READ-ONLY via anonymous IRC — no
    account, no OAuth, no API key; nothing about you leaves the machine."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import stream_chat
    platform = str(payload.get("platform", "twitch")).strip().lower() or "twitch"
    ch = str(payload.get("channel", "")).strip()
    if platform == "twitch":
        ch = ch.lstrip("#").lower()
        if ch and not __import__("re").fullmatch(r"[a-z0-9_]{2,30}", ch):
            raise HTTPException(status_code=400, detail="bad channel name")
    res = stream_chat.set_source(platform if ch else None, ch or None)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.post("/api/lite/unlock")
async def api_lite_unlock(request: Request, payload: dict = Body(...)):
    """B-track PIN-on-Lite: verify the room:office PIN (house Argon2id path),
    mint a token for this avatar/stage. Tokens persist (hashed) so OBS
    survives restarts; revoke-all from Security."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    res = lite_voice.unlock_with_pin(str(payload.get("pin", "")))
    if not res.get("ok"):
        raise HTTPException(status_code=401, detail=res.get("error"))
    return res


@app.post("/api/lite/stage_key")
async def api_lite_stage_key(request: Request):
    """Mint the long-lived OBS stage key — explicit choice, requires an
    already-unlocked lite session (PIN was entered this launch)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    if not lite_voice.token_valid(request.headers.get("x-lite-token", "")):
        raise HTTPException(status_code=401, detail="unlock with your PIN first")
    return lite_voice.mint_stage_token()


@app.post("/api/lite/lock")
async def api_lite_lock(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    return lite_voice.revoke_all_tokens()


@app.get("/api/lite/model")
async def api_lite_model_get(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    return lite_voice.list_models()


@app.post("/api/lite/model")
async def api_lite_model_set(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    res = lite_voice.set_model(str(payload.get("model", "")))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.post("/api/firstmate/autolaunch")
async def api_firstmate_autolaunch(request: Request, payload: dict = Body(...)):
    """home3h: set auto-launch-on-start (DEFAULT OFF). Just a setting, no
    warning."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import firstmate_launch
    if "on" in payload:
        return firstmate_launch.set_autolaunch(bool(payload.get("on")))
    return {"ok": True, "autolaunch": firstmate_launch.get_autolaunch()}


@app.get("/api/identity/silicon_status")
async def api_silicon_status(request: Request):
    """home3g: RootOfTrust backend + migration status."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import root_of_trust, silicon_migration
    return {"ok": True, "backend": root_of_trust.backend_status(),
            "migration": silicon_migration.migration_status()}


@app.post("/api/identity/rehearse")
async def api_silicon_rehearse(request: Request):
    """home3g: run the rehearse-then-commit DRY RUN (rotation + recovery).
    Must pass before the silicon key can become the sole signing path. This
    changes nothing — it proves recovery works. Runs on the operator's box
    against the real backend."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import root_of_trust, silicon_migration, ops_chain
    signer = ops_chain._get_session_signer()
    if signer is None:
        raise HTTPException(status_code=400, detail="chain locked; unlock first")
    rot = root_of_trust.get_root_of_trust()
    res = silicon_migration.rehearse_rotation_and_recovery(rot, signer)
    return {"ok": res.ok, "steps": res.steps, "reason": res.reason}


@app.post("/api/identity/commit_silicon")
async def api_silicon_commit(request: Request):
    """home3g: commit the migration — silicon key becomes the sole signing
    path, software key revoked on-chain. REFUSES unless rehearsal passed
    (the interlock). Authorized by the current device key (no master re-run)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import root_of_trust, silicon_migration, ops_chain
    signer = ops_chain._get_session_signer()
    if signer is None:
        raise HTTPException(status_code=400, detail="chain locked; unlock first")
    rot = root_of_trust.get_root_of_trust()
    res = silicon_migration.commit_migration(rot, signer)
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=res.get("error"))
    return res


@app.get("/api/social/status")
async def api_social_status(request: Request):
    """home1p: real per-platform connection status + live-posting gate state."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    return social_publish.connection_status()


@app.post("/api/social/provider/connect")
async def api_social_connect(request: Request, payload: dict = Body(...)):
    """home1p: store a provider API key (Ayrshare) in the Vault.

    Body: {"provider": "ayrshare", "api_key": "..."}
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish, secrets_vault
    provider = (payload.get("provider") or "ayrshare").strip().lower()
    api_key = (payload.get("api_key") or "").strip()
    if provider == "ayrshare":
        return social_publish.connect_ayrshare(api_key)
    if provider == "selfhosted":
        # home3n: a self-hosted aggregator (Postiz/Mixpost) — store its URL.
        # Must be a local/LAN URL (operator's own host), same posture as the
        # local gen backend; not a third-party SaaS.
        if not api_key:
            return {"ok": False, "error": "self-host URL required"}
        try:
            res = secrets_vault.add_secret(name="social_selfhost_url", kind="social",
                                           value=api_key, note="self-hosted aggregator (home3n)")
            return {"ok": res.get("ok", False), "provider": "selfhosted"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    return {"ok": False, "error": f"unsupported provider: {provider}"}


@app.post("/api/social/queue")
async def api_social_queue(request: Request, payload: dict = Body(...)):
    """home1p: enqueue a draft for publishing. Does NOT post (gated).

    Body: {"draft_text": "...", "platforms": ["twitter","instagram"],
           "project_id": "...", "scheduled_for": <unix or null>}
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    draft_text = (payload.get("draft_text") or "").strip()
    platforms = payload.get("platforms") or []
    project_id = payload.get("project_id")
    scheduled_for = payload.get("scheduled_for")
    if not draft_text:
        raise HTTPException(status_code=400, detail="draft_text required")
    if not isinstance(platforms, list) or not platforms:
        raise HTTPException(status_code=400, detail="platforms list required")
    return social_publish.queue_post(
        draft_text, platforms, project_id=project_id, scheduled_for=scheduled_for,
    )


@app.post("/api/social/publish/{queue_id}")
async def api_social_publish(queue_id: str, request: Request):
    """home1p: attempt to publish a queued post. GATED — refuses to post
    unless a provider is connected AND live-posting is enabled."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    return await social_publish.publish_queued(queue_id)


@app.get("/api/social/queue")
async def api_social_queue_list(request: Request, status: str | None = None):
    """home1p: list queued/posted items for UI display."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    return {"queue": social_publish.list_queue(status_filter=status)}


@app.post("/api/mesh/self_witness")
async def api_mesh_self_witness(request: Request, payload: dict = Body(default={})):
    """home1s: emit a self-attested presence witness (the operator's own
    node recording 'I was here at T'). Lets the operator see the presence
    pipeline work today via the mock transport. Graded below peer-witnessed."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh
    location_ref = payload.get("location_ref")
    return mesh.self_witness(location_ref=location_ref)


@app.get("/api/celestial/sky")
async def api_celestial_sky(request: Request):
    """home2a (Build 1): current sky positions for the lock-screen clock.

    Returns COMPUTED POSITIONS ONLY -- never the raw location.json
    coordinates (Overwatch endpoint condition). Same-origin/localhost.
    Offline compute via Skyfield + bundled DE440s. Display only; witnesses
    nothing.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import celestial
    def _np_clean(o):
        # homev2c: skyfield/numpy scalars (numpy.bool_, float64) leak from
        # celestial payloads and 500 the JSON encoder. Deep-coerce to native
        # Python at the boundary — fixes every field, present and future.
        if isinstance(o, dict):
            return {k: _np_clean(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [_np_clean(v) for v in o]
        if hasattr(o, "item") and not isinstance(o, (str, bytes)):
            try:
                return o.item()
            except Exception:
                return o
        return o
    return _np_clean(celestial.compute_sky())


@app.get("/api/celestial/status")
async def api_celestial_status(request: Request):
    """home2a: ephemeris presence/checksum + whether location is set.
    Returns NO raw coordinates -- only label + is_placeholder + validity."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import celestial
    loc = celestial.load_location()
    eph = celestial.ephemeris_status()
    return {
        "ephemeris": eph,
        "location_set": not loc.is_placeholder,
        "location_label": loc.label,
        # deliberately NOT returning lat/lon
    }


@app.post("/api/celestial/location")
async def api_celestial_set_location(request: Request, payload: dict = Body(...)):
    """home2a: manually set the operator's location (the ONLY way it's set;
    never auto-detected). Stored locally in data/location.json."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import celestial
    try:
        lat = float(payload.get("lat_deg"))
        lon = float(payload.get("lon_deg"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="lat_deg and lon_deg required (numbers)")
    return celestial.set_location(lat, lon, label=(payload.get("label") or "").strip())


@app.get("/api/mesh/status")
async def api_mesh_status(request: Request):
    """home1s: mesh presence-broadcast gate + precise-location consent state."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh, mesh_radio
    _t = mesh_radio.get_transport()
    _connected = False
    if _t is not None:
        try:
            _connected = bool(_t.is_open() or _t.is_available())
        except Exception:
            _connected = False
    return {
        "broadcast_enabled": mesh.is_broadcast_enabled(),
        "precise_location_consent": mesh.has_precise_location_consent(),
        "freshness_window_seconds": mesh.FRESHNESS_WINDOW_SECONDS,
        "transport": "lora" if _connected else "mock",
        "note": "Presence broadcasts are unencrypted over RF; anyone with a "
                "radio in range can hear them. Gate defaults OFF.",
    }


@app.post("/api/mesh/gate")
async def api_mesh_gate(request: Request, payload: dict = Body(...)):
    """home1s: flip the mesh RF presence-broadcast gate. HIGH_STAKES.

    Body: {"enabled": true/false, "operator_confirmed": true}
    Enabling exposes location pattern-of-life over unencrypted RF.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh
    enabled = bool(payload.get("enabled"))
    confirmed = bool(payload.get("operator_confirmed"))
    return mesh.set_broadcast_gate(enabled, operator_confirmed=confirmed)


@app.post("/api/mesh/precise_location_consent")
async def api_mesh_precise_consent(request: Request, payload: dict = Body(...)):
    """home1s: grant per-session precise-location consent (C2).

    Body: {"operator_confirmed": true}
    Per-session only -- cleared on restart or when the broadcast gate
    is turned off. Each grant is recorded on-chain.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh
    confirmed = bool(payload.get("operator_confirmed"))
    return mesh.grant_precise_location_consent(operator_confirmed=confirmed)


# ---- v6e: LoRa mesh Radio panel (hom3meshlive1) -----------------------------
# Detect/connect/status/gate/message-carrying over the shared transport.
# Every operate action is gated in mesh_radio + the transport; these routes
# are same-origin only and never bypass a gate.

@app.get("/docs/connect-your-radio", response_class=HTMLResponse)
async def docs_connect_your_radio(request: Request):
    """S8: in-app render of the connect-your-radio guide."""
    import os as _os
    path = _os.path.join(_os.path.dirname(__file__), "..", "docs",
                         "CONNECT_YOUR_RADIO.md")
    try:
        with open(path, "r", encoding="utf-8") as f:
            md = f.read()
    except Exception:
        md = "# Connect Your Radio\n\nGuide not found on this node."
    # minimal, dependency-free markdown -> HTML (headings, lists, code, links)
    import html as _html
    import re as _re
    lines = md.splitlines()
    out = ["<div style='max-width:760px;margin:24px auto;padding:0 16px;"
           "font-family:system-ui,sans-serif;line-height:1.6;color:#cfe6d8;'>"]
    in_list = False
    for ln in lines:
        e = _html.escape(ln)
        e = _re.sub(r'`([^`]+)`', r'<code>\1</code>', e)
        e = _re.sub(r'\*\*([^*]+)\*\*', r'<b>\1</b>', e)
        if ln.startswith("### "):
            if in_list: out.append("</ul>"); in_list=False
            out.append("<h3>"+e[4:]+"</h3>")
        elif ln.startswith("## "):
            if in_list: out.append("</ul>"); in_list=False
            out.append("<h2>"+e[3:]+"</h2>")
        elif ln.startswith("# "):
            if in_list: out.append("</ul>"); in_list=False
            out.append("<h1>"+e[2:]+"</h1>")
        elif ln.strip().startswith("- ") or _re.match(r'^\d+\. ', ln.strip()):
            if not in_list: out.append("<ul>"); in_list=True
            item = _re.sub(r'^\s*(?:-|\d+\.)\s+', '', e)
            out.append("<li>"+item+"</li>")
        elif ln.strip()=="":
            if in_list: out.append("</ul>"); in_list=False
            out.append("<br>")
        else:
            if in_list: out.append("</ul>"); in_list=False
            out.append("<p>"+e+"</p>")
    if in_list: out.append("</ul>")
    out.append("</div>")
    return HTMLResponse("".join(out))


@app.get("/api/mesh/radio/ports")
async def api_mesh_radio_ports(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh_radio
    return {"ports": mesh_radio.list_ports()}


@app.get("/api/mesh/radio/status")
async def api_mesh_radio_status(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh_radio
    return mesh_radio.status()


@app.post("/api/mesh/radio/connect")
async def api_mesh_radio_connect(request: Request, payload: dict = Body(default={})):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh_radio
    device = (payload.get("device") or "").strip() or None
    return mesh_radio.connect(device=device)


@app.post("/api/mesh/radio/disconnect")
async def api_mesh_radio_disconnect(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh_radio
    return mesh_radio.disconnect()


@app.post("/api/mesh/radio/announce_now")
async def api_mesh_radio_announce_now(request: Request):
    """S4 'Announce now'. Fires one presence broadcast through every gate.
    The signing key stays in mesh.build_presence_envelope; this passes it as
    the envelope builder and never sees key material."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh, mesh_radio
    t = mesh_radio.get_transport()
    if t is None:
        return {"ok": False, "refused": "not_connected",
                "detail": "connect the radio first"}
    return await mesh_radio.announce_now(t, mesh.build_presence_envelope)


@app.post("/api/mesh/radio/message_carrying")
async def api_mesh_radio_message_carrying(request: Request, payload: dict = Body(...)):
    """S7 Phase B flip. Experimental; default OFF. Turning ON requires
    operator_confirmed AND green prerequisites (gate on, radio available,
    config verified). Turning OFF always succeeds."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh_radio
    t = mesh_radio.get_transport()
    on = bool(payload.get("enabled"))
    confirmed = bool(payload.get("operator_confirmed"))
    if t is None and on:
        return {"ok": False, "error": "connect the radio first"}
    return mesh_radio.set_message_carrying(t, on, operator_confirmed=confirmed)


# ---- v6h: Iridium SBD satellite (real driver, not a stub) --------------
@app.get("/api/sat/ports")
async def api_sat_ports(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import iridium_sbd
    return {"ports": iridium_sbd.list_ports()}


@app.get("/api/sat/status")
async def api_sat_status(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import iridium_sbd
    return iridium_sbd.status()


@app.post("/api/sat/connect")
async def api_sat_connect(request: Request, payload: dict = Body(default={})):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import iridium_sbd
    device = (payload.get("device") or "").strip() or None
    return iridium_sbd.connect(device=device)


@app.post("/api/sat/disconnect")
async def api_sat_disconnect(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import iridium_sbd
    return iridium_sbd.disconnect()


@app.get("/api/sat/signal")
async def api_sat_signal(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import iridium_sbd
    return iridium_sbd.check_signal()


@app.post("/api/sat/beacon")
async def api_sat_beacon(request: Request, payload: dict = Body(...)):
    """Send a compact SBD beacon for one queued outbox message. Operator
    action only -- satellite time costs credits, so nothing beacons on a
    timer. Carries a header (id + truncated pubkeys + ts), never the body."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import outbox_worker
    mid = str(payload.get("message_id", "")).strip()
    if not mid:
        return {"ok": False, "error": "message_id required"}
    return outbox_worker.send_beacon(mid)


@app.post("/api/outbox/drain_now")
async def api_outbox_drain_now(request: Request):
    """Force one delivery pass instead of waiting for the next poll."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import outbox_worker
    return await outbox_worker.drain_once()


@app.get("/api/creative/providers")
async def api_creative_providers(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import creative_router
    return {"providers": creative_router.provider_status()}


@app.post("/api/creative/image")
async def api_creative_image(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import creative_router
    try:
        return creative_router.generate_image(
            str(payload.get("provider", "openai_images")),
            str(payload.get("prompt", ""))[:3000])
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e)[:300])


@app.post("/api/creative/video")
async def api_creative_video(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import creative_router
    try:
        return creative_router.start_video(str(payload.get("prompt", ""))[:1500],
                                           payload.get("image_url") or None)
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e)[:300])


@app.get("/api/creative/video/{task_id}")
async def api_creative_video_status(task_id: str, request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import creative_router
    try:
        return creative_router.video_status(task_id[:64])
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e)[:300])


@app.get("/api/campaigns")
async def api_campaigns_list(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import campaigns
    return {"clients": campaigns.list_clients()}


@app.post("/api/campaigns/client")
async def api_campaigns_client(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import campaigns
    name = str(payload.get("name", "")).strip()
    if not name:
        raise HTTPException(status_code=400, detail="name required")
    return campaigns.add_client(name, str(payload.get("notes", "")))


@app.post("/api/campaigns/campaign")
async def api_campaigns_campaign(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import campaigns
    try:
        return campaigns.add_campaign(str(payload.get("client_id", "")),
                                      str(payload.get("title", "")),
                                      str(payload.get("goal", "")))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)[:200])


@app.post("/api/campaigns/draft")
async def api_campaigns_draft(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import campaigns
    try:
        return campaigns.draft(str(payload.get("client_id", "")),
                               str(payload.get("campaign_id", "")),
                               str(payload.get("what", "ideas")))
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e)[:300])


@app.post("/api/social/auto_draft")
async def api_social_auto_draft(request: Request, payload: dict = Body(...)):
    """home1z: auto-draft a post for a topic and queue it (gated)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    return social_publish.auto_draft(
        topic=(payload.get("topic") or "").strip(),
        platforms=payload.get("platforms", []),
        project_id=payload.get("project_id"),
        scheduled_for=payload.get("scheduled_for"),
    )


@app.post("/api/social/run_due")
async def api_social_run_due(request: Request):
    """home1z: publish all due scheduled posts (each still gated)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    return await social_publish.run_due_scheduled()


@app.post("/api/social/gate/kill")
async def api_social_gate_kill(request: Request):
    """home1t (Overwatch item 7): emergency kill-switch. Immediately
    closes the live-posting gate. No confirmation handshake -- closing
    is always safe. Reachable from the dashboard primary surface."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    return social_publish.emergency_close_gate()


@app.post("/api/social/verify/{queue_id}")
async def api_social_verify(queue_id: str, request: Request):
    """home1t (Overwatch item 4): independent post-publication verification."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    return await social_publish.verify_publication(queue_id)


@app.post("/api/social/gate")
async def api_social_gate(request: Request, payload: dict = Body(...)):
    """home1p: flip the live-posting gate. HIGH_STAKES.

    Body: {"enabled": true/false, "operator_confirmed": true}
    Requires operator_confirmed=true. Per operator policy, enabling
    live posting also requires an Overwatch security pass (process gate,
    not enforced in code — the UI surfaces the requirement).
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import social_publish
    enabled = bool(payload.get("enabled"))
    confirmed = bool(payload.get("operator_confirmed"))
    return social_publish.set_live_posting(enabled, operator_confirmed=confirmed)


@app.get("/api/media/gen/status")
async def api_media_gen_status(request: Request):
    """home2p: which generation backends are available (no generation)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_gen
    return await media_gen.generation_status()


@app.post("/api/media/gen/connect")
async def api_media_gen_connect(request: Request, payload: dict = Body(...)):
    """home2p: store the cloud gen provider + key (Vault). TOS review
    (no training-rights/retention) is the operator+Overwatch gate BEFORE this."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_gen
    return media_gen.connect_cloud(
        (payload.get("provider") or "").strip(),
        (payload.get("api_key") or "").strip(),
        tos_reviewed=bool(payload.get("tos_reviewed")),
        content_rights_posture=(payload.get("content_rights_posture") or "").strip())


@app.post("/api/media/gen/session_consent")
async def api_media_gen_session_consent(request: Request):
    """home2p: operator accepts cloud egress FOR THIS SESSION (expires).
    Not a permanent default -- the only friction-reduction allowed."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_gen
    return media_gen.grant_session_cloud_consent()


@app.post("/api/media/gen/generate")
async def api_media_gen_generate(request: Request, payload: dict = Body(...)):
    """home2p: generate (or edit/upscale/extend) media via the two-gate model.

    Resolves the backend: local if available (no egress), else cloud ONLY
    with explicit per-use confirmation (operator_confirmed) or active
    session consent. Cloud EDITS go through the same gate as cloud
    generation. Returns the routing decision; on cloud_blocked the UI must
    surface the named egress and re-issue with operator_confirmed=true.

    Body: {prompt, media_kind, operation, source_artifact_id,
           operator_confirmed, params}
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_gen
    req = media_gen.GenRequest(
        prompt=(payload.get("prompt") or "").strip(),
        media_kind=payload.get("media_kind", "image"),
        operation=payload.get("operation", "generate"),
        source_artifact_id=payload.get("source_artifact_id"),
        operator_confirmed=bool(payload.get("operator_confirmed")),
        params=payload.get("params") or {},
    )
    if not req.prompt and req.operation == "generate":
        raise HTTPException(status_code=400, detail="prompt required")

    decision = await media_gen.resolve_backend(req)
    # The gate decision is returned to the caller. Actual backend calls
    # (local ComfyUI round-trip / cloud API) execute on the operator's box
    # where a backend + network exist; this endpoint enforces the gate and
    # records the result when the caller submits generated bytes via
    # /api/media/gen/record. We never call cloud here without a "cloud"
    # decision, and never auto-escalate a cloud_blocked into a call.
    return {"ok": decision["backend"] in ("local", "cloud"),
            "decision": decision}


@app.post("/api/media/gen/record")
async def api_media_gen_record(request: Request, payload: dict = Body(...)):
    """home2p: record a completed generation into the Library + chain
    (salted prompt commitment). Pipeline-of-record stays sovereign even if
    cloud generated it. Body: {prompt, params, output_b64, output_filename,
    media_kind, gen_source, cloud_provider}"""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import media_gen
    import base64
    try:
        output_bytes = base64.b64decode(payload["output_b64"])
    except Exception:
        raise HTTPException(status_code=400, detail="output_b64 required (base64)")
    return media_gen.record_generation(
        prompt=payload.get("prompt", ""),
        params=payload.get("params") or {},
        output_bytes=output_bytes,
        output_filename=payload.get("output_filename", "generated"),
        media_kind=payload.get("media_kind", "image"),
        gen_source=payload.get("gen_source", "local"),
        cloud_provider=payload.get("cloud_provider"),
    )


@app.post("/api/media/compose")
async def api_media_compose(
    topic: str = Form(...),
    platform: str = Form("twitter"),
    tone: str = Form("professional"),
    variants: int = Form(3),
    context: str = Form(""),
    cta: str = Form(""),
):
    """Generate social media drafts via the Researcher bot."""
    variants = max(1, min(int(variants), 5))

    platform_guide = {
        "twitter":   "X/Twitter post, under 280 characters. Punchy, hook-first.",
        "linkedin":  "LinkedIn post. Professional but personal. 1-3 short paragraphs. Line breaks for scanability.",
        "instagram": "Instagram caption. 1-2 sentences, then optional longer story. Include 3-5 relevant hashtags at end.",
        "threads":   "Threads post. Conversational, under 500 characters. Casual and direct.",
        "facebook":  "Facebook post. Community-focused, conversational, 2-4 sentences.",
        "tiktok":    "TikTok video script with a strong hook in first 3 seconds, then 15-30 second body. Include on-screen text cues.",
    }.get(platform, "social media post, concise and engaging")

    prompt = (
        f"Write {variants} distinct variant(s) of a {platform_guide}\n\n"
        f"TOPIC: {topic}\n"
        f"TONE: {tone}\n"
    )
    if context:
        prompt += f"\nCONTEXT / KEY POINTS:\n{context}\n"
    if cta:
        prompt += f"\nCALL TO ACTION: {cta}\n"

    prompt += (
        f"\nFORMAT: Return exactly {variants} variant(s), each separated by the literal line "
        f"'---VARIANT---' (three hyphens, the word VARIANT, three hyphens). "
        f"Do NOT number them or add preamble. Just the posts themselves, separated by '---VARIANT---'."
    )

    researcher = bots.get("researcher")
    if not researcher:
        return JSONResponse({"ok": False, "error": "researcher bot not available"}, status_code=500)

    # Log the compose request so it appears in the event log
    db.log_event(
        kind="MEDIA",
        severity="info",
        message=f"Draft requested: {variants}x {platform} post on '{topic[:60]}'",
    )

    try:
        result = await ollama_client.chat(
            model=researcher.model,
            messages=[
                {"role": "system", "content": researcher.system_prompt},
                {"role": "user", "content": prompt},
            ],
            role="adhoc",
        )
        if not result.ok:
            db.log_event("MEDIA", "error", f"Draft FAILED: {result.error}")
            return JSONResponse({"ok": False, "error": result.error or "model call failed"}, status_code=500)
        raw = (result.text or "").strip()
        parts = [p.strip() for p in raw.split("---VARIANT---") if p.strip()]
        if not parts:
            parts = [raw]
        drafts = [
            {"text": p, "length": len(p)}
            for p in parts[:variants]
        ]
        db.log_event(
            kind="MEDIA",
            severity="info",
            message=f"Drafted {len(drafts)}x {platform} · {result.prompt_tokens + result.completion_tokens}t · ${result.cost_usd:.4f}",
        )
        return {"ok": True, "drafts": drafts, "platform": platform}
    except Exception as exc:
        # Always print the full traceback to stderr so it shows in the
        # PowerShell window. db.log_event also stores it in events.
        import traceback
        tb = traceback.format_exc()
        print(f"[MEDIA COMPOSE ERROR]\n{tb}", file=sys.stderr, flush=True)
        db.log_event("MEDIA", "error", f"Compose exception: {type(exc).__name__}: {exc}")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


@app.get("/api/vault")
async def api_get_vault():
    """Vault value persisted in settings table."""
    with db.connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)"
        )
        row = conn.execute("SELECT value FROM app_settings WHERE key='vault_value'").fetchone()
        val = float(row["value"]) if row else 0.0
    return {"value": val}


@app.post("/api/vault")
async def api_set_vault(value: float = Form(...)):
    with db.connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('vault_value', ?)",
            (str(value),),
        )
    return {"ok": True, "value": value}


@app.get("/api/boot_id")
async def api_boot_id():
    """Stable for the life of one server process. Used by the launch overlay
    to detect 'first time opening this running instance'."""
    return {"boot_id": _BOOT_ID}


@app.get("/api/system_info")
async def api_system_info():
    """Live runtime info: configured models, installed models, bot count.
    Used by the launch overlay and any UI that wants ground-truth state
    instead of hardcoded names."""
    installed = await ollama_client.list_models()
    return {
        "local_model": settings.local_model,
        "cloud_model": settings.cloud_model,
        "ollama_base_url": settings.ollama_base_url,
        "installed_models": installed,
        "installed_count": len(installed),
        "bot_count": len(bots.all()),
        "boot_id": _BOOT_ID,
    }


# v10: backup & restore -------------------------------------------------------

@app.get("/api/backup/status")
async def api_backup_status():
    return backup.status()


@app.get("/api/backup/list")
async def api_backup_list():
    return backup.list_backups()


@app.post("/api/backup/now")
async def api_backup_now(label: str = Form("")):
    result = backup.take_manual_snapshot(label)
    if result.get("ok"):
        db.log_event("system", "info", f"Manual backup: {result['filename']}")
    return result


@app.post("/api/backup/restore")
async def api_backup_restore(filename: str = Form(...), tier: str = Form(...)):
    result = backup.restore_from(filename, tier)
    if result.get("ok"):
        db.log_event("system", "warn", f"DB restored from {tier}/{filename}")
    return result


@app.post("/api/backup/delete")
async def api_backup_delete(filename: str = Form(...), tier: str = Form(...)):
    result = backup.delete_backup(filename, tier)
    return result


# v15: External mirror + fingerprint inspection -----------------------------

@app.post("/api/backup/mirror")
async def api_backup_mirror(path: str = Form("")):
    """Copy all manual snapshots to an external path (e.g. external HDD).
    If path is empty, uses BACKUP_MIRROR_PATH from .env."""
    target = path.strip() or secrets_vault._get_env_var("BACKUP_MIRROR_PATH") or ""
    if not target:
        return {
            "ok": False,
            "error": "no path provided and BACKUP_MIRROR_PATH not set in .env",
        }
    return backup.mirror_to_external(target)


@app.post("/api/backup/mirror_path")
async def api_backup_mirror_path_set(path: str = Form(...)):
    """Save default external mirror path to .env."""
    secrets_vault._set_env_var("BACKUP_MIRROR_PATH", path.strip())
    return {"ok": True, "path": path.strip()}


@app.get("/api/arena/picks/{pick_id}/fingerprint")
async def api_pick_fingerprint(pick_id: str):
    """Return the strategy fingerprint for a Paulie pick, if recorded."""
    import json
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM arena_pick_fingerprints WHERE pick_id = ?",
            (pick_id,)
        ).fetchone()
    if not row:
        return {"ok": False, "error": "no fingerprint for this pick"}
    return {
        "ok": True,
        "pick_id": row["pick_id"],
        "strategy_name": row["strategy_name"],
        "strategy_params": json.loads(row["strategy_params"] or "{}"),
        "market_state":   json.loads(row["market_state"] or "{}"),
        "score_breakdown":json.loads(row["score_breakdown"] or "{}"),
        "expected_resolution": row["expected_resolution"],
        "created_ts":     row["created_ts"],
    }


@app.get("/api/arena/strategy_summary")
async def api_strategy_summary():
    """Aggregate Paulie strategy performance: hit rate + ROI per strategy.
    v16: pulls from arena_strategy_state (fast cached metrics)."""
    from app import capital_allocator
    capital_allocator.recalculate_all_performance()
    rows = capital_allocator.list_strategies()
    return {"strategies": rows}


@app.post("/api/arena/strategies/{strategy_name}/toggle")
async def api_strategy_toggle(strategy_name: str, enabled: bool = Form(...)):
    """Manually pause or revive a strategy (e.g. revive an auto-paused one)."""
    from app import capital_allocator
    ok = capital_allocator.set_enabled(strategy_name, enabled)
    return {"ok": ok}


@app.post("/api/arena/strategies/{strategy_name}/params")
async def api_strategy_params(strategy_name: str, params_json: str = Form(...)):
    """Update a strategy's parameters. Send full params JSON; replaces existing."""
    import json as _json
    from app import capital_allocator
    try:
        params = _json.loads(params_json)
    except Exception as exc:
        return {"ok": False, "error": f"invalid JSON: {exc}"}
    ok = capital_allocator.update_params(strategy_name, params)
    return {"ok": ok}


@app.get("/api/arena/strategies/{strategy_name}/picks")
async def api_strategy_picks(strategy_name: str, limit: int = 50):
    """Recent picks made by this strategy with outcomes."""
    with db.connect() as conn:
        rows = conn.execute("""
            SELECT p.*, f.score_breakdown
            FROM arena_pick_fingerprints f
            JOIN arena_picks p ON p.id = f.pick_id
            WHERE f.strategy_name = ?
            ORDER BY p.fill_ts DESC
            LIMIT ?
        """, (strategy_name, limit)).fetchall()
    return {"picks": [dict(r) for r in rows]}


@app.get("/api/arena/strategies/diagnostics")
async def api_strategies_diagnostics():
    """v19: For each strategy, what WOULD it pick right now?
    Returns top candidate per strategy without actually picking.
    Lets you see why silent strategies aren't picking."""
    from app import strategies as strat_module
    from app import polymarket as poly_module
    try:
        snap = await poly_module.polymarket.get_snapshot()
    except Exception as exc:
        return {"ok": False, "error": f"snapshot fetch failed: {exc}"}

    out = {}
    for s_name in strat_module.list_strategy_names():
        s_cls = strat_module.STRATEGY_CLASSES[s_name]
        full_name = f"{s_cls.name}_{s_cls.version}"
        try:
            strategy = strat_module.get_strategy(s_name)
            if not strategy:
                continue
            candidates = await strategy.score_markets(snap)
            top3 = [
                {"score": round(c.score, 1),
                 "side": c.side,
                 "reasoning": c.reasoning,
                 "market_question": c.market.question[:120],
                 "market_slug": c.market.slug,
                 "yes_price": c.market.yes_price,
                 "no_price": c.market.no_price,
                 "volume_24h": c.market.volume_24h,
                 "liquidity": c.market.liquidity,
                 "score_breakdown": c.fingerprint.get("score_breakdown", {})}
                for c in candidates[:3]
            ]
            out[full_name] = {
                "candidates_found": len(candidates),
                "top_3": top3,
                "default_params": s_cls.default_params,
                "description": s_cls.description,
            }
        except Exception as exc:
            out[full_name] = {"error": str(exc)}
    return {"ok": True, "diagnostics": out, "snapshot_market_count": len(snap.markets)}


@app.post("/api/arena/strategies/{strategy_name}/preview")
async def api_strategy_preview(strategy_name: str, params_json: str = Form(...)):
    """v19: Preview how many candidates a strategy WOULD find with new params.
    Doesn't save anything - just runs scoring with the proposed params."""
    import json as _j
    from app import strategies as strat_module
    from app import polymarket as poly_module
    # Strip _v1 suffix if present
    base_name = strategy_name.rsplit("_v", 1)[0] if "_v" in strategy_name else strategy_name
    try:
        params = _j.loads(params_json)
    except Exception as exc:
        return {"ok": False, "error": f"invalid JSON: {exc}"}
    strategy = strat_module.get_strategy(base_name, params=params)
    if not strategy:
        return {"ok": False, "error": f"unknown strategy: {base_name}"}
    try:
        snap = await poly_module.polymarket.get_snapshot()
        candidates = await strategy.score_markets(snap)
        return {
            "ok": True,
            "candidates_found": len(candidates),
            "top_5": [
                {"score": round(c.score, 1),
                 "reasoning": c.reasoning,
                 "market_question": c.market.question[:120]}
                for c in candidates[:5]
            ],
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# v11: Polymarket -------------------------------------------------------------

@app.get("/api/polymarket/snapshot")
async def api_polymarket_snapshot():
    snap = await polymarket.get_snapshot()
    return {
        "ts": snap.ts,
        "api_status": snap.api_status,
        "leaderboard_status": snap.leaderboard_status,
        "markets": [_poly_market_dict(m) for m in snap.markets],
        "top_movers": [_poly_market_dict(m) for m in snap.top_movers],
        "arb_opportunities": [_poly_market_dict(m) for m in snap.arb_opportunities],
        "collab_alerts": [
            {
                "market_slug": a.market_slug,
                "market_question": a.market_question,
                "side": a.side,
                "trader_count": a.trader_count,
                "traders": a.traders,
            }
            for a in snap.collab_alerts
        ],
        "leaderboard_count": len(snap.leaderboard),
    }


def _poly_market_dict(m) -> dict:
    return {
        "market_id": m.market_id,
        "slug": m.slug,
        "question": m.question,
        "yes_price": round(m.yes_price, 4),
        "no_price": round(m.no_price, 4),
        "volume_24h": m.volume_24h,
        "volume_total": m.volume_total,
        "liquidity": m.liquidity,
        "end_date": m.end_date,
        "category": m.category,
        "url": m.url,
        "yes_price_1h_ago": round(m.yes_price_1h_ago, 4) if m.yes_price_1h_ago is not None else None,
        "move_pct_1h": round(m.move_pct_1h, 2),
        "sum_pct": round(m.sum_pct, 2),
        "arb_edge_pct": round(m.arb_edge_pct, 2),
        "severity": m.severity,
    }


@app.get("/partials/polymarket_tile", response_class=HTMLResponse)
async def partial_polymarket_tile(request: Request):
    """Compact dashboard view: top movers + collab alerts."""
    snap = await polymarket.get_snapshot()
    ctx = {
        "request": request,
        "snap": snap,
    }
    return templates.TemplateResponse(request, "_polymarket_tile.html", ctx)


@app.get("/partials/polymarket_full", response_class=HTMLResponse)
async def partial_polymarket_full(request: Request):
    """Full Arby-tab view of polymarket data."""
    snap = await polymarket.get_snapshot()
    ctx = {
        "request": request,
        "snap": snap,
    }
    return templates.TemplateResponse(request, "_polymarket_full.html", ctx)


# ---------- v12 ARENA --------------------------------------------------------

@app.get("/api/arena/{account_id}")
async def api_arena_account(account_id: str):
    if account_id not in (arena.PAUL_ACCOUNT_ID, arena.PAULIE_ACCOUNT_ID):
        raise HTTPException(status_code=404, detail="unknown account")
    data = await arena.mark_to_market(account_id)
    if _demo_mod.is_demo():
        data = _demo_mod.scrub_account_dollars(data)
        # also scrub picks
        for key in ("open_picks", "resolved_picks", "cancelled_picks"):
            if key in data and isinstance(data[key], list):
                data[key] = [_demo_mod.scrub_pick_dollars(p) for p in data[key]]
    return data


@app.get("/api/arena/dashboard")
async def api_arena_dashboard():
    """Combined view for the home dashboard ROI tile."""
    paul = await arena.mark_to_market(arena.PAUL_ACCOUNT_ID)
    arbie = await arena.mark_to_market(arena.PAULIE_ACCOUNT_ID)
    if _demo_mod.is_demo():
        paul = _demo_mod.scrub_account_dollars(paul)
        arbie = _demo_mod.scrub_account_dollars(arbie)
    return {"paul": paul, "arbie": arbie}


@app.post("/api/arena/{account_id}/record_fill")
async def api_arena_record_fill(
    account_id: str,
    market_slug: str = Form(...),
    side: str = Form(...),
    stake: float = Form(...),
    thesis: str = Form(""),
    override_price: float = Form(0),
):
    if account_id not in (arena.PAUL_ACCOUNT_ID, arena.PAULIE_ACCOUNT_ID):
        raise HTTPException(status_code=404, detail="unknown account")
    op = override_price if override_price > 0 else None
    result = await arena.record_fill(
        account_id=account_id,
        market_slug=market_slug.strip(),
        side=side.strip().upper(),
        stake=stake,
        thesis=thesis.strip() or None,
        override_price=op,
    )
    return result


@app.post("/api/arena/{account_id}/cancel/{pick_id}")
async def api_arena_cancel(account_id: str, pick_id: str):
    if account_id not in (arena.PAUL_ACCOUNT_ID, arena.PAULIE_ACCOUNT_ID):
        raise HTTPException(status_code=404, detail="unknown account")
    ok = arena.cancel_pick(pick_id)
    return {"ok": ok}


@app.post("/api/arena/paulie/auto_pick")
async def api_arena_paulie_auto_pick():
    """Manual trigger for Paulie's pick logic (also runs every 6h automatically)."""
    return await arena.paulie_auto_pick(force=False)


# v13 backwards-compat alias for any old client/JS still calling /arbie/auto_pick
@app.post("/api/arena/arbie/auto_pick")
async def api_arena_arbie_auto_pick_legacy():
    return await arena.paulie_auto_pick(force=False)


@app.get("/partials/arena_dashboard_tile", response_class=HTMLResponse)
async def partial_arena_dashboard_tile(request: Request):
    """home0f: gracefully handle empty arena state (fresh install with
    no v22b data migrated).

    home1q: run the two mark_to_market calls concurrently instead of
    sequentially. Combined with the single-price cache in arena.py, this
    addresses the 2-4s arena_dashboard_tile latency the home1m
    request-timing middleware surfaced.
    """
    import asyncio as _asyncio
    paul_r, paulie_r = await _asyncio.gather(
        arena.mark_to_market(arena.PAUL_ACCOUNT_ID),
        arena.mark_to_market(arena.PAULIE_ACCOUNT_ID),
        return_exceptions=True,
    )
    paul = paul_r if not isinstance(paul_r, Exception) else None
    paulie = paulie_r if not isinstance(paulie_r, Exception) else None
    return templates.TemplateResponse(request, "_arena_dashboard_tile.html", {
        "request": request,
        "paul": paul,
        "paulie": paulie,
    })


@app.get("/paul", response_class=HTMLResponse)
async def paul_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["account_id"] = arena.PAUL_ACCOUNT_ID
    ctx["account_name"] = "Paul"
    ctx["is_auto"] = False
    ctx["active_tab"] = "paul"
    return templates.TemplateResponse(request, "arena_account.html", ctx)


@app.get("/paulie", response_class=HTMLResponse)
async def paulie_page(request: Request):
    """Risk-play account: Polymarket / prediction-market autonomous bot."""
    ctx = _ctx()
    ctx["request"] = request
    ctx["account_id"] = arena.PAULIE_ACCOUNT_ID
    ctx["account_name"] = "Trade (bot)"
    ctx["is_auto"] = True
    ctx["active_tab"] = "paulie"
    return templates.TemplateResponse(request, "arena_account.html", ctx)


# Legacy /arbie redirects to /paulie so old bookmarks still work
@app.get("/arbie", response_class=HTMLResponse)
async def arbie_page_legacy(request: Request):
    """v14: 'Arbie' name moved to the DeFi arb engine (currently the /arby tab).
    Legacy /arbie URL redirects to /paulie since that's where the prediction-market
    bot now lives."""
    return RedirectResponse(url="/paulie", status_code=302)


# ---------- v14 RESEARCH TAB -------------------------------------------------

@app.get("/research", response_class=HTMLResponse)
async def research_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "research"
    return templates.TemplateResponse(request, "research.html", ctx)


@app.get("/vc", response_class=HTMLResponse)
async def vc_page(request: Request):
    """v20a: dedicated VC tab. Sector velocity + deep-dive on top, full
    database table at bottom. Avoids the long-table-pushes-tools-down
    problem we had on Research."""
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "vc"
    return templates.TemplateResponse(request, "vc.html", ctx)


# ---------- Research APIs: stocks, crypto, FRED, news ------------------------

@app.get("/api/research/stock/quote")
async def api_stock_quote(symbol: str):
    return await research.yahoo_quote(symbol)


@app.get("/api/research/stock/chart")
async def api_stock_chart(symbol: str, range: str = "1mo"):
    return await research.yahoo_chart(symbol, range_=range)


@app.get("/api/research/stock/fundamentals")
async def api_stock_fundamentals(symbol: str):
    return await research.yahoo_fundamentals(symbol)


@app.get("/api/research/crypto/quote")
async def api_crypto_quote(coin_id: str):
    return await research.crypto_quote(coin_id)


@app.get("/api/research/crypto/chart")
async def api_crypto_chart(coin_id: str, days: int = 30):
    return await research.crypto_chart(coin_id, days=days)


@app.get("/api/research/crypto/top")
async def api_crypto_top(limit: int = 25):
    return await research.crypto_top(limit=limit)


@app.get("/api/research/fred/catalog")
async def api_fred_catalog():
    return research.fred_catalog()


@app.get("/api/research/fred/series")
async def api_fred_series(series_id: str, observations: int = 30):
    return await research.fred_series(series_id, observations=observations)


@app.get("/api/research/news/feeds")
async def api_news_feeds():
    return research.news_feed_list()


@app.get("/api/research/news/items")
async def api_news_items(feed_id: str = "cnbc_top", limit: int = 20):
    return await research.news_feed(feed_id=feed_id, limit=limit)


# ---------- v17 DEX foundation API -----------------------------------------

@app.get("/api/dex/chains")
async def api_dex_chains():
    """List supported chains."""
    out = {}
    for k, v in dex.CHAINS.items():
        out[k] = {
            "name": v["name"],
            "chain_id": v["chain_id"],
            "explorer": v["explorer"],
            "native_symbol": v["native_symbol"],
        }
    return {"chains": out}


@app.get("/api/dex/pools")
async def api_dex_pools(chain: str = ""):
    """Read live state for catalog pools. chain='' = all chains."""
    pools = await dex.read_catalog_pools(chain=chain or None)
    return {"pools": pools, "chain": chain or "all"}


@app.get("/api/dex/pool")
async def api_dex_pool(chain: str, address: str,
                        decimals0: int = 18, decimals1: int = 18,
                        token0_symbol: str = "", token1_symbol: str = ""):
    """Read state for a custom pool. User supplies decimals + symbols."""
    state = await dex.read_pool_state(
        chain, address,
        decimals0=decimals0, decimals1=decimals1,
        token0_symbol=token0_symbol, token1_symbol=token1_symbol,
    )
    return {
        "chain": chain,
        "address": address,
        "token0_symbol": state.token0_symbol,
        "token1_symbol": state.token1_symbol,
        "decimals0": state.decimals0,
        "decimals1": state.decimals1,
        "sqrt_price_x96": str(state.sqrt_price_x96),
        "tick": state.tick,
        "liquidity": str(state.liquidity),
        "price_human": state.price_human,
        "error": state.error,
    }


@app.get("/api/dex/gas")
async def api_dex_gas():
    """Current gas prices across all chains, with USD costs for typical
    swap (120k gas) and 2-hop arb (250k gas)."""
    eth_prices = await dex.cg_price_usd(["ethereum"])
    eth_usd = eth_prices.get("ethereum", 0.0)
    gas = await dex.get_all_gas(eth_usd)
    out = {}
    for chain, info in gas.items():
        out[chain] = {
            "gwei": round(info.gwei, 3),
            "swap_cost_usd": round(info.swap_cost_usd, 4),
            "arb_cost_usd": round(info.arb_cost_usd, 4),
            "error": info.error,
        }
    return {"eth_price_usd": eth_usd, "gas": out,
            "typical_swap_gas": dex.TYPICAL_SWAP_GAS,
            "typical_arb_gas": dex.TYPICAL_ARB_GAS}


@app.get("/api/dex/spread")
async def api_dex_spread(pair: str = "WETH/USDC"):
    """Cross-chain spread analyzer for a token pair across all chains."""
    return await dex.cross_chain_spread(pair)


# ---------- v18 RESEARCH EXTRAS --------------------------------------------

@app.get("/api/research/polymarket_trending")
async def api_polymarket_trending(top_n: int = 15):
    """Top Polymarket markets by trending signal + Paulie scoring."""
    return await research_extras.get_trending_markets(top_n=top_n)


@app.get("/api/research/whales")
async def api_whales(top_n: int = 15):
    """Top Polymarket traders + collab signals (multiple whales converging)."""
    return await research_extras.get_whale_activity(top_n=top_n)


@app.get("/api/research/top_wallets")
async def api_top_wallets(top_n: int = 50, hours: int = 24):
    """home2f: top-N most-profitable wallets this month + recent-entry
    alerts. Drives the Paulie top-50 chart + whale-follow strategy."""
    return await research_extras.get_top_profit_wallets(top_n=top_n, hours=hours)


@app.get("/api/research/dex_volume")
async def api_dex_volume(top_n: int = 25):
    """Top DEXes by 24h volume from DefiLlama."""
    return await research_extras.get_dex_volume(top_n=top_n)


@app.get("/api/vc/sector_velocity")
async def api_vc_sector_velocity():
    """Hot/cooling sectors based on 7d vs 30d funding pace."""
    return research_extras.get_sector_velocity()


@app.get("/api/vc/sector/{sector}")
async def api_vc_sector_detail(sector: str):
    """Full deep-dive for one sector: companies + rounds + weekly velocity."""
    return research_extras.sector_deep_dive(sector)


# ---------- VC database API --------------------------------------------------

@app.get("/api/vc/stats")
async def api_vc_stats():
    return vc_database.stats()


@app.get("/api/vc/sectors")
async def api_vc_sectors():
    return {"sectors": vc_database.list_sectors()}


@app.get("/api/vc/companies")
async def api_vc_companies(sector: str = "", q: str = "", limit: int = 100):
    rows = vc_database.search_companies(
        sector=sector or None,
        name_query=q or None,
        limit=limit,
    )
    return {"companies": rows}


@app.get("/api/vc/companies/{company_id}/rounds")
async def api_vc_company_rounds(company_id: str):
    return {"rounds": vc_database.get_company_rounds(company_id)}


@app.post("/api/vc/ingest_now")
async def api_vc_ingest_now():
    """Manual trigger for the Form D scraper. Used for first-run population."""
    return await vc_database.ingest_form_d_daily()


# ---------- v22 VC ENRICHMENT --------------------------------------------

@app.post("/api/vc/backfill_form_d")
async def api_vc_backfill_form_d(limit: int = Form(1000)):
    """v22: One-shot enrichment. Walks existing Form D filings and parses
    each primary_doc.xml from SEC. Populates reg_d_details + backfills
    amount/investor fields on vc_rounds. Throttled to SEC's 10 req/s limit.
    Limit defaults to 1000; pass smaller for incremental runs."""
    return await vc_database.backfill_form_d_details(limit=int(limit))


@app.get("/api/vc/round_detail/{round_id}")
async def api_vc_round_detail(round_id: str):
    """Full parsed Form D detail for a given round_id."""
    detail = vc_database.get_reg_d_detail(round_id)
    if not detail:
        return {"ok": False, "error": "not parsed yet -- run backfill"}
    return {"ok": True, "detail": detail}


@app.get("/api/vc/biggest_raises")
async def api_vc_biggest_raises(days: int = 90, limit: int = 25):
    """Leaderboard of largest Form D offerings in recent window."""
    return {"raises": vc_database.list_biggest_raises(days=days, limit=limit)}


@app.get("/api/vc/funds")
async def api_vc_funds(limit: int = 200):
    """List of tracked fund metadata (ADV-derived + manual entries)."""
    return {"funds": vc_database.list_adv_funds(limit=limit)}


@app.post("/api/vc/funds/upsert")
async def api_vc_funds_upsert(
    fund_name: str = Form(...),
    fund_cik: str = Form(""),
    adviser_name: str = Form(""),
    primary_strategy: str = Form(""),
    aum_usd: float = Form(None),
    aum_as_of: str = Form(""),
    fund_vintage: str = Form(""),
    min_lp_commitment: float = Form(None),
    num_employees: int = Form(None),
    source: str = Form("manual"),
    source_url: str = Form(""),
    notes: str = Form(""),
):
    """Add or update fund metadata. Manual entry path for now; ADV ingest
    later. Returns the row id."""
    row_id = vc_database.upsert_adv_fund(
        fund_name=fund_name,
        fund_cik=fund_cik or None,
        adviser_name=adviser_name or None,
        primary_strategy=primary_strategy or None,
        aum_usd=aum_usd,
        aum_as_of=aum_as_of or None,
        fund_vintage=fund_vintage or None,
        min_lp_commitment=min_lp_commitment,
        num_employees=num_employees,
        source=source,
        source_url=source_url or None,
        notes=notes or None,
    )
    return {"ok": True, "id": row_id}


@app.get("/api/vc/funds/{fund_id}/dry_powder")
async def api_vc_fund_dry_powder(fund_id: str):
    """Rough dry-powder estimate for one fund."""
    return vc_database.fund_dry_powder_estimate(fund_id)


@app.get("/api/vc/funds/{fund_id}/positions")
async def api_vc_fund_positions(fund_id: str, limit: int = 100):
    """Most recent 13F positions for a fund."""
    fund_row = vc_database.list_adv_funds(limit=999)
    fund = next((f for f in fund_row if f["id"] == fund_id), None)
    if not fund:
        return {"ok": False, "error": "fund not found"}
    cik = fund.get("fund_cik")
    if not cik:
        return {"ok": True, "fund_name": fund["fund_name"],
                "positions": [], "note": "no CIK on file; 13F ingest skipped"}
    return {
        "ok": True,
        "fund_name": fund["fund_name"],
        "positions": vc_database.list_13f_positions_for_fund(cik, limit=limit),
    }


@app.post("/api/vc/funds/{fund_id}/ingest_13f")
async def api_vc_fund_ingest_13f(fund_id: str):
    """Trigger 13F ingest for one fund (using its stored CIK)."""
    fund_row = vc_database.list_adv_funds(limit=999)
    fund = next((f for f in fund_row if f["id"] == fund_id), None)
    if not fund:
        return {"ok": False, "error": "fund not found"}
    cik = fund.get("fund_cik")
    if not cik:
        return {"ok": False, "error": "fund has no CIK; cannot ingest 13F"}
    return await vc_database.ingest_13f_for_fund(cik)


# ---------- v19 MESSAGES TAB + WATCHLIST + OPPORTUNITIES ---------------------

@app.get("/messages", response_class=HTMLResponse)
async def messages_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "messages"
    return templates.TemplateResponse(request, "messages.html", ctx)


@app.get("/api/messages/brief")
async def api_messages_brief():
    return await msg_module.build_brief()


@app.get("/api/messages/unread_count")
async def api_messages_unread_count():
    return {"unread": watchlist.unread_count()}


# Watchlist CRUD
@app.get("/api/watchlist/items")
async def api_watchlist_items(kind: str = ""):
    return {"items": watchlist.list_items(kind=kind or None),
            "kinds": watchlist.WATCHLIST_KINDS,
            "ops": watchlist.OPS}


@app.post("/api/watchlist/add")
async def api_watchlist_add(
    kind: str = Form(...),
    label: str = Form(...),
    target: str = Form(...),
    threshold_op: str = Form(...),
    threshold_value: float = Form(...),
    params_json: str = Form("{}"),
):
    import json as _j
    try:
        params = _j.loads(params_json) if params_json else {}
    except Exception:
        params = {}
    return watchlist.add_item(kind, label, target, threshold_op,
                               threshold_value, params)


@app.post("/api/watchlist/{item_id}/delete")
async def api_watchlist_delete(item_id: str):
    return watchlist.delete_item(item_id)


@app.post("/api/watchlist/{item_id}/toggle")
async def api_watchlist_toggle(item_id: str, enabled: bool = Form(...)):
    return watchlist.toggle_item(item_id, enabled)


@app.get("/api/watchlist/alerts")
async def api_watchlist_alerts(unread_only: bool = False, limit: int = 50):
    return {"alerts": watchlist.list_alerts(unread_only=unread_only, limit=limit)}


@app.post("/api/watchlist/alerts/mark_read")
async def api_watchlist_alerts_mark_read(alert_id: str = Form("")):
    return watchlist.mark_read(alert_id or None)


@app.post("/api/watchlist/evaluate")
async def api_watchlist_evaluate():
    return await watchlist.evaluate_all()


# Opportunities (DEX arb track-record)
@app.get("/api/opportunities/list")
async def api_opportunities_list(limit: int = 50, profitable_only: bool = False):
    opps = opp_module.list_recent(limit=limit, profitable_only=profitable_only)
    if _demo_mod.is_demo():
        opps = [_demo_mod.scrub_opportunity_dollars(o) for o in opps]
    return {"opportunities": opps}


@app.get("/api/opportunities/track_record")
async def api_opportunities_track_record(window_days: int = 7):
    data = opp_module.track_record(window_days=window_days)
    if _demo_mod.is_demo():
        data = _demo_mod.scrub_opportunity_dollars(data)
        if "by_pair" in data and isinstance(data["by_pair"], list):
            data["by_pair"] = [_demo_mod.scrub_opportunity_dollars(p)
                                for p in data["by_pair"]]
    return data


@app.post("/api/opportunities/scan")
async def api_opportunities_scan():
    return await opp_module.scan_all_pairs()


# ---------- v20 EOD REPORT + DIGEST ----------------------------------------

@app.get("/api/eod/today")
async def api_eod_today():
    """Get today's EOD report (generates fresh if not yet stored)."""
    return eod_report.get_report(None)


@app.get("/api/eod/by_date")
async def api_eod_by_date(date_iso: str):
    return eod_report.get_report(date_iso)


@app.get("/api/eod/list")
async def api_eod_list(limit: int = 30):
    return {"reports": eod_report.list_reports(limit=limit)}


@app.post("/api/eod/generate")
async def api_eod_generate(force: bool = Form(False), include_digest: bool = Form(True)):
    """Manual trigger. Useful for testing or re-running with digest."""
    return await eod_report.generate_eod_report(force=force, include_digest=include_digest)


# ---------- v20b VALIDATOR + CATALOG VERIFY -------------------------------

@app.get("/api/dex/validate_pool")
async def api_dex_validate_pool(chain: str, pool_address: str,
                                 decimals0: int = 18, decimals1: int = 18):
    """Validate UniV3 swap math for one pool against on-chain QuoterV2.
    Returns predicted vs actual amounts for both swap directions."""
    return await validator.validate_pool(chain, pool_address, decimals0, decimals1)


@app.post("/api/dex/validate_catalog")
async def api_dex_validate_catalog():
    """Run the validator across every pool in POOL_CATALOG."""
    return await validator.validate_full_catalog()


@app.post("/api/dex/verify_catalog")
async def api_dex_verify_catalog():
    """Check token0/token1 labels in catalog against on-chain truth.
    Catches the ARB/WETH-style swapped-labels bug."""
    return await dex.verify_full_catalog()


# ---------- v20b QUICK-WATCH (one-click watchlist add from research) -------

@app.post("/api/watchlist/quick_add")
async def api_watchlist_quick_add(
    kind: str = Form(...),
    label: str = Form(...),
    target: str = Form(...),
    threshold_op: str = Form(...),
    threshold_value: float = Form(...),
    params_json: str = Form("{}"),
):
    """Identical to /api/watchlist/add, just a separate endpoint so we can
    track quick-add usage and tweak defaults later if useful."""
    import json as _j
    try:
        params = _j.loads(params_json) if params_json else {}
    except Exception:
        params = {}
    return watchlist.add_item(kind, label, target, threshold_op,
                               threshold_value, params)


# ---------- v20c SYSTEM POWER CONTROLS -------------------------------------
# UI buttons hit these to gracefully shut down or hard-kill the app.
# Same-origin check via Referer prevents stray curl from killing the console.

def _is_same_origin(request: Request) -> bool:
    """Allow only requests originating from the dashboard itself.

    home0h: tightened per Overwatch Sprint 2 findings on home0g.
    - Referer check now parses URL properly (netloc match), not substring.
      Previous substring check would accept a maliciously-crafted Referer
      header like http://attacker.com/?fake=127.0.0.1:8888 if any other
      check happened to miss.
    - Origin check now exact-matches against (f"http://{host}",
      f"https://{host}") rather than endswith(). Previous endswith would
      theoretically accept hostnames like malicious127.0.0.1:8888.

    home0g rationale preserved: accept ANY of:
      1. Referer with matching scheme+netloc
      2. Origin exactly http://<host> or https://<host>
      3. Loopback connection (127.0.0.1 / ::1 / localhost) without
         explicit cross-origin header. Same-origin enforcement on a
         single-user desktop app is defense-in-depth against malicious
         browser tabs, not against network attackers.

    Rejects when explicit cross-origin Origin or Referer is set.
    """
    from urllib.parse import urlparse

    host = (request.headers.get("host") or "").strip().lower()
    origin = (request.headers.get("origin") or "").strip().lower()
    referer = (request.headers.get("referer") or "").strip().lower()

    if not host:
        return False

    # Exact-match origin against (http|https)://host
    expected_origins = (f"http://{host}", f"https://{host}")

    # Origin header analysis
    if origin:
        if origin in expected_origins:
            origin_match = True
        else:
            # Cross-origin Origin header → reject immediately
            return False
    else:
        origin_match = False

    # Referer header analysis — parse, compare netloc
    if referer:
        try:
            parsed = urlparse(referer)
            referer_netloc = parsed.netloc.lower()
            if parsed.scheme not in ("http", "https"):
                return False
            if referer_netloc != host:
                # Cross-origin Referer → reject immediately
                return False
            referer_match = True
        except Exception:
            # Malformed Referer → reject (don't fall through to loopback)
            return False
    else:
        referer_match = False

    if origin_match or referer_match:
        return True

    # Neither header set: check loopback
    client_host = (request.client.host if request.client else "") or ""
    loopback_addrs = ("127.0.0.1", "::1", "localhost")
    if client_host in loopback_addrs:
        return True

    return False


@app.post("/api/system/shutdown")
async def api_system_shutdown(request: Request):
    """Graceful shutdown: emits killswitch/v1, flushes response, exits.

    home0g rewrite: previous version sent SIGINT to trigger uvicorn
    graceful shutdown. SIGINT made uvicorn wait for in-flight requests
    to finish — but the shutdown request itself is in-flight, so it
    deadlocked. Operator clicked Power Down and the app hung.

    New behavior: emit chain event synchronously, schedule os._exit(0)
    after a 600ms response flush delay. uvicorn doesn't get a chance
    to do graceful drain, but we already flushed the chain event and
    the operator explicitly asked to shut down.

    Bounded: exit guaranteed within 1 second of the API call.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    db.log_event("system", "info", "Shutdown requested from UI (bounded)")
    try:
        from app import ops_chain
        ops_chain.emit("killswitch/v1", {
            "mode": "graceful",
            "source": "ui",
            "client_ip": request.client.host if request.client else None,
        })
    except Exception:
        pass
    import asyncio as _a, os as _os
    async def _do_shutdown():
        # Generous flush window so the JSON response gets to the browser
        await _a.sleep(0.6)
        _os._exit(0)
    _a.create_task(_do_shutdown())
    return {"ok": True, "action": "shutdown_initiated", "exit_in_ms": 600}


@app.post("/api/system/kill")
async def api_system_kill(request: Request):
    """Hard kill: os._exit(1) immediately after response flush.

    home0g: behavior unchanged from kernel standpoint; UI side now
    handles fire-and-don't-wait so the browser doesn't hang on the
    response that comes back ~200ms before the process dies.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    db.log_event("system", "warn", "HARD KILL requested from UI")
    try:
        from app import ops_chain
        ops_chain.emit("killswitch/v1", {
            "mode": "hard",
            "source": "ui",
            "client_ip": request.client.host if request.client else None,
        })
    except Exception:
        pass
    import asyncio as _a, os as _os
    async def _do_kill():
        await _a.sleep(0.2)
        _os._exit(1)
    _a.create_task(_do_kill())
    return {"ok": True, "action": "hard_kill_initiated", "exit_in_ms": 200}


@app.post("/api/system/force_kill")
async def api_system_force_kill(request: Request):
    """home1f: NUCLEAR — terminate immediately, no chain emit, no logging,
    no waiting for in-flight requests.

    Sovereignty primitive. The operator must always be able to terminate
    the running process from the UI, regardless of:
      - Whether the Logbook is locked
      - Whether other endpoints are hung
      - Whether the chain DB is corrupt
      - Whether any background task is blocked
      - Whether the room:office PIN is misconfigured

    Protections retained:
      - Same-origin check (no cross-site CSRF)
      - Office cookie gate (operator authenticated to dashboard)

    Anything beyond those two is operator-hostile. Force kill must be
    fast and unconditional.

    Spawns a fire-and-forget thread that calls os._exit(137) after a
    short flush window. Uses a thread (not asyncio task) so the kill
    fires even if the event loop is blocked.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    import threading as _t, os as _os, time as _time

    def _kill_thread():
        _time.sleep(0.15)
        _os._exit(137)  # 128 + SIGKILL convention

    _t.Thread(target=_kill_thread, daemon=True).start()
    return {"ok": True, "action": "force_kill_initiated", "exit_in_ms": 150}


# ---------- v20 EARNINGS CALENDAR -----------------------------------------

@app.get("/api/research/earnings")
async def api_earnings(symbol: str):
    return await research.yahoo_earnings(symbol)


@app.get("/api/research/earnings_batch")
async def api_earnings_batch(symbols: str):
    """Comma-separated symbols. e.g. ?symbols=AAPL,MSFT,NVDA"""
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    return await research.earnings_calendar_batch(syms[:20])


# ---------- v20 PAULIE PROFIT-TAKING --------------------------------------

@app.post("/api/arena/picks/{pick_id}/sell")
async def api_pick_sell(pick_id: str, override_price: float = Form(None)):
    """Manual sell at current Polymarket mark, or override price."""
    return await arena.sell_pick(pick_id, override_price=override_price)


@app.post("/api/arena/auto_take_profits")
async def api_auto_take_profits():
    """Manual trigger for auto profit-taking sweep. Also runs in background."""
    return await arena.auto_take_profits()


@app.post("/api/arena/picks/{pick_id}/force_resolve")
async def api_pick_force_resolve(pick_id: str, outcome: str = Form(...)):
    """v22: Manual override -- mark pick resolved with explicit YES/NO/CANCEL.
    Use when auto-detection misses a resolution and snapshot has fallen off."""
    return await arena.force_resolve_pick(pick_id, outcome)


@app.post("/api/arena/detect_settled")
async def api_detect_settled():
    """v22: Manual trigger for the settled-market detector. Also runs every 10 min."""
    return await arena.detect_and_resolve_settled_markets()


# ---------- v20 TECHCRUNCH VC INGEST ---------------------------------------

@app.post("/api/vc/techcrunch_ingest_now")
async def api_vc_techcrunch_ingest_now():
    return await vc_database.ingest_techcrunch_daily()


# ---------- v13 SECRETS VAULT ------------------------------------------------

@app.get("/room/{room}/unlock", response_class=HTMLResponse)
async def room_unlock_page(room: str, request: Request, next: str = "/"):
    """home3d: the per-room PIN gate page. Shown when a gated room is opened
    without a valid room session. Operator enters the room PIN -> session
    cookie -> redirect to the room."""
    from app import room_session
    if room not in room_session.GATEABLE_ROOMS:
        return RedirectResponse(url="/", status_code=302)
    label = {"library": "Library", "vault": "Vault", "comms": "Comms",
             "media": "Media", "paul": "Trade"}.get(room, room.title())
    safe_next = next if next.startswith("/") else "/"
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>HOM3 // {label} locked</title>
<style>body{{background:#0a0e14;color:#d8d8d8;font-family:'JetBrains Mono',monospace;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}}
.box{{background:#14191e;border:1px solid #2a3a4a;border-radius:8px;padding:32px;max-width:360px}}
h2{{margin:0 0 4px}}.sub{{color:#8a98a8;font-size:12px;margin-bottom:18px}}
input{{width:100%;padding:10px;background:#0e1318;border:1px solid #2a3a4a;color:#d8d8d8;
border-radius:4px;font-family:inherit;box-sizing:border-box;margin-bottom:10px}}
button{{width:100%;padding:10px;background:#1f5a8a;color:#fff;border:none;border-radius:4px;
cursor:pointer;font-family:inherit}}#err{{color:#e08;font-size:11px;min-height:14px}}</style></head>
<body><div class="box"><h2>🔒 {label} locked</h2>
<div class="sub">This room has a PIN. Enter it to continue.</div>
<input id="pin" type="password" placeholder="room PIN" autofocus
 onkeydown="if(event.key==='Enter')go()">
<button onclick="go()">UNLOCK {label.upper()}</button>
<div id="err"></div></div>
<script>
async function go(){{
  const pin=document.getElementById('pin').value;
  const r=await fetch('/api/room/{room}/unlock',{{method:'POST',
    headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{pin}}),
    credentials:'same-origin'}});
  if(r.ok){{try{{new Audio('/api/soundtrack').play();}}catch(e){{}}document.body.style.transition='opacity 1.1s';document.body.style.opacity='0.25';setTimeout(function(){{location.href='{safe_next}';}},1150);}}
  else{{const d=await r.json().catch(()=>({{}}));
    document.getElementById('err').textContent=d.detail||'incorrect PIN';}}
}}
</script></body></html>""")


@app.post("/api/distribution/record")
async def api_distribution_record(request: Request, payload: dict = Body(...)):
    """homev2l: witness a release distribution into the chain. Paste the
    ledger entry hom3_dist.py prints (recipient, sha256, build_id) — the
    chain then proves who received which artifact, when. Attribution is
    the protection model; this is its record."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import ops_chain
    body = {k: str(payload.get(k, ""))[:200] for k in
            ("recipient", "sha256", "build_id", "license_id", "zip", "kind")}
    if not body["sha256"] or not body["recipient"]:
        raise HTTPException(status_code=400, detail="recipient and sha256 required")
    eid = ops_chain.emit("distribution/v1", body)
    if eid is None:
        raise HTTPException(status_code=409,
                            detail="signer locked — unlock with your PIN, then record")
    return {"ok": True, "event_id": eid}


@app.get("/api/eula")
async def api_eula(request: Request):
    """Serve the verbatim EULA text for the first-run acceptance gate."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    lic = Path(__file__).resolve().parent.parent / "LICENSE.txt"
    try:
        return PlainTextResponse(lic.read_text(encoding="utf-8"))
    except OSError:
        raise HTTPException(status_code=404, detail="license text not found")


@app.post("/api/setup/accept_eula")
async def api_setup_accept_eula(request: Request):
    """Record EULA acceptance at first run (installing = acceptance). Writes a
    timestamped marker into data/ so acceptance is provable, and witnesses it
    into the chain if the signer is awake."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    import time as _t
    marker = Path(__file__).resolve().parent.parent / "data" / "eula_accepted.json"
    rec = {"accepted": True, "ts": int(_t.time()), "license": "v1"}
    marker.write_text(json.dumps(rec), encoding="utf-8")
    try:
        from app import ops_chain
        ops_chain.emit("eula_accept/v1", rec)
    except Exception:
        pass
    return {"ok": True}


@app.get("/keepsake", response_class=HTMLResponse)
async def keepsake_page(request: Request):
    """Printable pen-and-paper card. No secrets rendered — fill-in lines only,
    so the page itself is safe to serve ungated."""
    return templates.TemplateResponse(request, "keepsake.html", {"request": request})


@app.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    """homev2o: FIRST-RUN onboarding — exists ONLY while no office PIN is
    set. The moment a PIN exists this page seals itself and Settings
    (PIN-gated) takes over. Solves the chicken-and-egg: intuitive set-PIN
    + set-keys + voice, natively in the browser, before any gate arms."""
    from app import pin as _pin
    with db.connect() as conn:
        if _pin.is_set(conn, "room:office"):
            return RedirectResponse("/", status_code=302)
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "setup"
    return templates.TemplateResponse(request, "setup.html", ctx)


@app.post("/api/setup/pin")
async def api_setup_pin(request: Request, payload: dict = Body(...)):
    """Set the office PIN — first run only (refuses if one exists)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import pin as _pin
    new = str(payload.get("pin", "")).strip()
    if len(new) < 4:
        raise HTTPException(status_code=400, detail="PIN must be at least 4 characters")
    with db.connect() as conn:
        if _pin.is_set(conn, "room:office"):
            raise HTTPException(status_code=409,
                                detail="office PIN already set — change it in Settings")
        _pin.set_pin(conn, "room:office", new)
    return {"ok": True}


@app.post("/api/setup/keys")
async def api_setup_keys(request: Request, payload: dict = Body(...)):
    """First-run only: write provider keys to .env (local file, preserved
    by updates, never leaves the machine) + live env so no restart needed.
    After the PIN exists, key changes go through gated Settings."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import pin as _pin
    with db.connect() as conn:
        if _pin.is_set(conn, "room:office"):
            raise HTTPException(status_code=409, detail="setup is sealed — use Settings")
    allowed = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "RUNWAY_API_KEY")
    envfile = Path(__file__).resolve().parent.parent / ".env"
    try:
        lines = envfile.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    wrote = []
    import os as _os
    for k in allowed:
        v = str(payload.get(k, "")).strip()
        if not v:
            continue
        lines = [l for l in lines if not l.startswith(k + "=")]
        lines.append(f"{k}={v}")
        _os.environ[k] = v
        wrote.append(k)
    if wrote:
        envfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": True, "set": wrote}


VOICE_CATALOG = {
    "en_US-amy-medium":    "en/en_US/amy/medium/en_US-amy-medium",
    "en_US-lessac-medium": "en/en_US/lessac/medium/en_US-lessac-medium",
    "en_US-ryan-high":     "en/en_US/ryan/high/en_US-ryan-high",
    "en_GB-alan-medium":   "en/en_GB/alan/medium/en_GB-alan-medium",
}


@app.get("/api/voice/options")
async def api_voice_options(request: Request):
    """Installed voices + the curated downloadable catalog."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    vdir = lite_voice._models_root() / "piper" / "voices"
    installed = sorted(f.stem for f in vdir.glob("*.onnx")) if vdir.is_dir() else []
    return {"selected": lite_voice._selected_voice(), "installed": installed,
            "catalog": sorted(VOICE_CATALOG)}


@app.post("/api/voice/select")
async def api_voice_select(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    name = str(payload.get("voice", ""))[:64]
    vdir = lite_voice._models_root() / "piper" / "voices"
    if not (vdir / (name + ".onnx")).is_file():
        raise HTTPException(status_code=400, detail="voice not installed")
    f = Path(__file__).resolve().parent.parent / "data" / "voice.json"
    f.write_text(json.dumps({"voice": name}))
    return {"ok": True, "selected": name}


@app.post("/api/voice/fetch")
async def api_voice_fetch(request: Request, payload: dict = Body(...)):
    """Download a catalog voice (explicit click, egress-guarded)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    name = str(payload.get("voice", ""))[:64]
    if name not in VOICE_CATALOG:
        raise HTTPException(status_code=400, detail="unknown voice")
    from app import lite_voice, egress_guard
    import httpx
    vdir = lite_voice._models_root() / "piper" / "voices"
    vdir.mkdir(parents=True, exist_ok=True)
    base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/" + VOICE_CATALOG[name]
    for ext in (".onnx", ".onnx.json"):
        dest = vdir / (name + ext)
        if dest.exists():
            continue
        url = base + ext
        egress_guard.check(url, why="voice download (explicit settings choice)")
        with httpx.stream("GET", url, follow_redirects=True, timeout=600) as r:
            if r.status_code >= 400:
                raise HTTPException(status_code=502, detail=f"{name}{ext}: HTTP {r.status_code}")
            with dest.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
    return {"ok": True, "voice": name}


@app.get("/api/soundtrack")
async def api_soundtrack(request: Request):
    """Start soundtrack, played at unlock. data/soundtrack.json mode:
    'hom3' (default, the three-note motif) | 'anthem' (their mp3) | 'off'."""
    f = Path(__file__).resolve().parent.parent / "data" / "soundtrack.json"
    try:
        mode = json.loads(f.read_text()).get("mode", "hom3")
    except Exception:
        mode = "hom3"
    own = Path(__file__).resolve().parent.parent / "data" / "anthem.mp3"
    if mode == "off":
        return Response(status_code=204)
    if mode == "anthem" and own.is_file():
        return FileResponse(str(own), media_type="audio/mpeg")
    return FileResponse("app/static/welcome.wav", media_type="audio/wav")


@app.post("/api/soundtrack/mode")
async def api_soundtrack_mode(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    mode = str(payload.get("mode", "hom3"))
    if mode not in ("hom3", "anthem", "off"):
        raise HTTPException(status_code=400, detail="mode: hom3|anthem|off")
    f = Path(__file__).resolve().parent.parent / "data" / "soundtrack.json"
    f.write_text(json.dumps({"mode": mode}))
    return {"ok": True, "mode": mode}


@app.get("/api/setup/anthem")
async def api_setup_anthem(request: Request):
    """The threshold song. data/anthem.mp3 if the household supplied one
    (their music, their rights), else the original HOM3 fanfare."""
    own = Path(__file__).resolve().parent.parent / "data" / "anthem.mp3"
    if own.is_file():
        return FileResponse(str(own), media_type="audio/mpeg")
    return FileResponse("app/static/welcome.wav", media_type="audio/wav")


@app.get("/api/setup/voice_status")
async def api_setup_voice_status(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice
    root = lite_voice._models_root()
    return {"whisper_model": (root / "whisper" / "ggml-base.en.bin").exists(),
            "piper_voice": (root / "piper" / "voices" / "en_US-amy-medium.onnx").exists()}


@app.post("/api/setup/voice_fetch")
async def api_setup_voice_fetch(request: Request):
    """Download the whisper + piper models (~200MB) — explicit user click,
    disclosed egress, airgap-guarded. Fixes 'whisper didn't have a model'
    even when the installer step was skipped."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import lite_voice, egress_guard
    import httpx
    root = lite_voice._models_root()
    targets = [
        ("https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin",
         root / "whisper" / "ggml-base.en.bin"),
        ("https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx",
         root / "piper" / "voices" / "en_US-amy-medium.onnx"),
        ("https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json",
         root / "piper" / "voices" / "en_US-amy-medium.onnx.json"),
    ]
    got = []
    for url, dest in targets:
        if dest.exists():
            got.append(dest.name)
            continue
        egress_guard.check(url, why="voice model download (explicit setup choice)")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with httpx.stream("GET", url, follow_redirects=True, timeout=600) as r:
            if r.status_code >= 400:
                raise HTTPException(status_code=502, detail=f"{dest.name}: HTTP {r.status_code}")
            with dest.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        got.append(dest.name)
    return {"ok": True, "fetched": got}


@app.get("/api/license/status")
async def api_license_status(request: Request):
    """homev2i: offline license display (EULA §12.1) — Jarvis verifier
    (hom3keys1), my wiring. Read-only; never alters function."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import license_verify
    data_dir = Path(__file__).resolve().parent.parent / "data"
    return license_verify.license_status(data_dir)


@app.get("/api/room/{room}/status")
async def api_room_status(room: str, request: Request):
    """homev2c: does this room have a PIN set? Drives the launch-overlay
    lock (the page that always shows asks for the PIN when one exists)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    import re as _re
    if not _re.fullmatch(r"[a-z]{2,20}", room or ""):
        raise HTTPException(status_code=400, detail="bad room")
    from app import pin as _pin
    with db.connect() as conn:
        return {"room": room, "pin_set": bool(_pin.is_set(conn, f"room:{room}"))}


@app.post("/api/room/{room}/unlock")
async def api_room_unlock(room: str, request: Request, payload: dict = Body(...)):
    """home3d: verify the room PIN, issue the room session cookie."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import room_session, pin as _pin
    if room not in room_session.GATEABLE_ROOMS:
        raise HTTPException(status_code=404, detail="unknown room")
    scope = f"room:{room}"
    pin_val = (payload.get("pin") or "").strip()
    # home3d: Settings is gated at the MASTER level (like the chain) -- it
    # verifies against the home master PIN, not a separate settings PIN.
    if room == "settings":
        try:
            with db.connect() as conn:
                if not _pin.is_set(conn, "home"):
                    return {"ok": True, "open": True}  # no master set yet
                _pin.verify_pin(conn, "home", pin_val)  # the master/chain PIN
        except _pin.PinError as e:
            raise HTTPException(status_code=401, detail=str(e))
        resp = JSONResponse({"ok": True})
        resp.set_cookie(room_session.cookie_name("settings"),
                        room_session.issue_cookie("settings"),
                        httponly=True, samesite="strict", max_age=8 * 3600)
        return resp
    try:
        with db.connect() as conn:
            if not _pin.is_set(conn, scope):
                # no PIN -> nothing to unlock; treat as open
                return {"ok": True, "open": True}
            _pin.verify_pin(conn, scope, pin_val)  # raises on incorrect
    except _pin.PinError as e:
        raise HTTPException(status_code=401, detail=str(e))
    signer_woke = False
    if room == "office":
        # homev2f: ONE ceremony. The office door and the chain's session
        # signer were two separate locks — people passed the door while the
        # pen stayed locked, and every witness emission silently skipped
        # (ingest with no chain events for days). If the home master PIN
        # matches the office PIN (the common single-PIN setup), unlocking
        # the office now also wakes the signer. Best-effort: a different
        # master PIN just means the Logbook shelf ceremony remains the path.
        try:
            from app import ops_chain as _oc
            if not _oc.is_unlocked():
                r = _oc.unlock_with_pin(pin_val)
                signer_woke = bool(r.get("ok", r.get("ready", False))) if isinstance(r, dict) else False
        except Exception:
            signer_woke = False
    resp = JSONResponse({"ok": True, "signer": ("unlocked" if signer_woke else None)})
    resp.set_cookie(room_session.cookie_name(room),
                    room_session.issue_cookie(room),
                    httponly=True, samesite="strict", max_age=8 * 3600)
    return resp


@app.post("/api/room/{room}/lock")
async def api_room_lock(room: str, request: Request):
    """home3d: lock a room (clear its session cookie)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import room_session
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(room_session.cookie_name(room))
    return resp


def _room_gate_redirect(room: str, request: Request):
    """home3d: if `room` is gated (has a PIN) and lacks a valid room
    session, return a RedirectResponse to its unlock page; else None."""
    from app import room_session
    if not room_session.room_entry_allowed(room, request):
        from urllib.parse import quote
        nxt = request.url.path
        return RedirectResponse(
            url=f"/room/{room}/unlock?next={quote(nxt, safe='')}", status_code=302)
    return None


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    # homev1o: Settings is gated — locked session sees a refusal page, not
    # the controls. Mutations are additionally PIN-gated per-endpoint.
    from app import ops_chain as _oc
    if not _oc.is_unlocked():
        return HTMLResponse("<html><body style='background:#0a0f0d;color:#9fc7b0;"
                            "font:14px monospace;padding:40px;'>Settings is locked. "
                            "Unlock the office session first, then return."
                            "</body></html>", status_code=401)
    # home3d: Settings requires the master PIN, like the chain. It's gated
    # as room:settings (a master-level gate). If a settings PIN is set and
    # not unlocked this session, redirect to the unlock gate.
    gate = _room_gate_redirect("settings", request)
    if gate is not None:
        return gate
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "settings"
    return templates.TemplateResponse(request, "settings.html", ctx)


@app.get("/api/secrets/list")
async def api_secrets_list():
    items = secrets_vault.list_secrets()
    return {"secrets": [
        {
            "id": s.id,
            "name": s.name,
            "kind": s.kind,
            "note": s.note,
            "created_ts": s.created_ts,
            "last_used_ts": s.last_used_ts,
            "rotation_count": s.rotation_count,
        }
        for s in items
    ]}


@app.post("/api/secrets/add")
async def api_secrets_add(
    name: str = Form(...),
    kind: str = Form(...),
    value: str = Form(...),
    note: str = Form(""),
):
    return secrets_vault.add_secret(
        name=name.strip(), kind=kind.strip(),
        value=value, note=note.strip(),
    )


@app.post("/api/secrets/{secret_id}/rotate")
async def api_secrets_rotate(secret_id: str, value: str = Form(...)):
    return secrets_vault.rotate_secret(secret_id, value)


@app.post("/api/secrets/{secret_id}/delete")
async def api_secrets_delete(secret_id: str):
    return secrets_vault.delete_secret(secret_id)


# v13b: per-bot model selection ---------------------------------------------

@app.get("/api/bots/list")
async def api_bots_list():
    return {
        "bots": [
            {
                "id": b.id,
                "name": b.name,
                "role": b.role,
                "model": b.model,
                "kind": b.kind,
                "enabled": b.enabled,
            }
            for b in bots.all()
        ],
        "available": {
            "local_model": settings.local_model,
            "cloud_model": settings.cloud_model,
        },
    }


@app.post("/api/bots/{bot_id}/set_model")
async def api_bot_set_model(bot_id: str, kind: str = Form(...), model: str = Form("")):
    """Switch a bot to local or cloud. If model is empty, uses the configured
    LOCAL_MODEL or CLOUD_MODEL from .env."""
    custom = model.strip() or None
    ok = bots.set_model(bot_id, kind.strip(), custom)
    if not ok:
        return {"ok": False, "error": "bot not found or invalid kind"}
    return {"ok": True}


@app.post("/api/bots/{bot_id}/toggle")
async def api_bot_toggle(bot_id: str, enabled: bool = Form(...)):
    ok = bots.toggle(bot_id, enabled)
    if not ok:
        return {"ok": False, "error": "bot not found"}
    return {"ok": True}


# ---------- v13 SOCIAL RESEARCH ----------------------------------------------

@app.get("/api/projects/{project_id}/socials")
async def api_project_socials(project_id: str):
    channels = social_research.list_channels(project_id)
    return {"channels": [c.as_dict() for c in channels]}


@app.post("/api/projects/{project_id}/socials/add")
async def api_project_socials_add(
    project_id: str,
    platform: str = Form(...),
    handle_or_url: str = Form(...),
):
    return social_research.add_channel(project_id, platform.strip().lower(), handle_or_url.strip())


@app.post("/api/socials/{channel_id}/research")
async def api_research_channel(channel_id: str, model_choice: str = Form("cloud")):
    return await social_research.research_channel(channel_id, model_choice=model_choice)


@app.post("/api/socials/{channel_id}/delete")
async def api_socials_delete(channel_id: str):
    return social_research.delete_channel(channel_id)


@app.post("/api/socials/{channel_id}/profile_edit")
async def api_socials_profile_edit(
    channel_id: str,
    field: str = Form(...),
    value: str = Form(""),
):
    """Inline edit of a single brand-profile field. v14.
    field: 'voice' | 'themes' | 'engagement_signals' | 'audience_snapshot' | 'notes'
    For 'themes', value should be comma-separated; we split & trim.
    """
    return social_research.edit_profile_field(channel_id, field, value)


# ---------- SALES PIPELINE ---------------------------------------------------

@app.get("/sales", response_class=HTMLResponse)
async def sales_page(request: Request):
    ctx = _ctx()
    ctx["request"] = request
    ctx["active_tab"] = "sales"
    btc = await _fetch_btc_price()
    ctx["btc_price"] = btc
    ctx["btc_change"] = _btc_cache.get("change", 0)
    ctx["deals"] = db.list_deals()
    ctx["summary"] = db.pipeline_summary()
    ctx["stages"] = db.SALES_STAGES
    return templates.TemplateResponse(request, "sales.html", ctx)


@app.post("/api/deals")
async def api_add_deal(
    name: str = Form(...),
    company: str = Form(""),
    contact: str = Form(""),
    value_usd: float = Form(0.0),
    stage: str = Form("lead"),
    probability: int = Form(10),
    next_step: str = Form(""),
    notes: str = Form(""),
    close_date: str = Form(""),
):
    deal_id = db.add_deal(
        name=name, company=company, contact=contact,
        value_usd=value_usd, stage=stage, probability=probability,
        next_step=next_step, notes=notes, close_date=close_date,
    )
    return {"ok": True, "id": deal_id}


@app.get("/api/deals/{deal_id}")
async def api_get_deal(deal_id: int):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM sales_deals WHERE id=?", (deal_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="deal not found")
    return dict(row)


@app.post("/api/deals/{deal_id}")
async def api_update_deal(
    deal_id: int,
    name: str = Form(""),
    company: str = Form(""),
    contact: str = Form(""),
    value_usd: float = Form(None),
    stage: str = Form(""),
    probability: int = Form(None),
    next_step: str = Form(""),
    notes: str = Form(""),
    close_date: str = Form(""),
):
    db.update_deal(
        deal_id,
        name=name or None,
        company=company,
        contact=contact,
        value_usd=value_usd,
        stage=stage or None,
        probability=probability,
        next_step=next_step,
        notes=notes,
        close_date=close_date,
    )
    return {"ok": True}


@app.post("/api/deals/{deal_id}/stage")
async def api_move_stage(deal_id: int, stage: str = Form(...)):
    db.move_deal_stage(deal_id, stage)
    return {"ok": True}


@app.post("/api/deals/{deal_id}/delete")
async def api_delete_deal(deal_id: int):
    db.delete_deal(deal_id)
    return {"ok": True}


@app.get("/api/scanner/snapshot")
async def api_scanner_snapshot():
    """Full scanner snapshot as JSON. Cached 25s server-side."""
    snap = await scanner.get_snapshot()
    return JSONResponse(snap.to_dict())


@app.get("/partials/scanner_tile", response_class=HTMLResponse)
async def partial_scanner_tile(request: Request):
    """Compact dashboard tile -- top 2 opportunities, plus severity indicator."""
    snap = await scanner.get_snapshot()
    ctx = {
        "request": request,
        "snap": snap,
        "top_funding": snap.funding_opps[:2] if snap.funding_opps else [],
        "top_depegs":  snap.depeg_opps[:1]   if snap.depeg_opps   else [],
        "top_lsts":    [l for l in snap.lst_opps if l.discount_pct > 0][:1],
        "VENUES": __import__("app.scanner", fromlist=["VENUES"]).VENUES,
    }
    return templates.TemplateResponse(request, "_scanner_tile.html", ctx)


@app.get("/partials/arby_full", response_class=HTMLResponse)
async def partial_arby_full(request: Request):
    """Full Arby view with all opportunities and source status."""
    snap = await scanner.get_snapshot()
    ctx = {
        "request": request,
        "snap": snap,
        "VENUES": __import__("app.scanner", fromlist=["VENUES"]).VENUES,
    }
    return templates.TemplateResponse(request, "_arby_full.html", ctx)


# ============================================================================
# home-v0.1 (Sprint 1) — Logbook Shelf + sovereignty endpoints
# ============================================================================

@app.get("/api/logbook/status")
async def api_logbook_status():
    """Top-level status: is the chain emit-capable? How many events? How
    many pending anchor? Last batch info."""
    from app import ops_chain, anchors, logbook as _lb
    chain_status = ops_chain.status()
    with db.connect() as conn:
        total_events = conn.execute(
            "SELECT COUNT(*) FROM logbook.logbook_events"
        ).fetchone()[0]
        signers = list(conn.execute(
            "SELECT pubkey_hex, name, derivation_path, registered_ts, revoked_ts "
            "FROM logbook.logbook_signers"
        ))
        anchor = anchors.anchor_status(conn)
    return {
        "chain_ready": chain_status.get("ready", False),
        "signer": {k: chain_status.get(k) for k in
                   ("signer_pubkey", "signer_name", "signer_path")
                   if k in chain_status},
        "reason_not_ready": chain_status.get("reason"),
        "total_events": total_events,
        "signers": [
            {"pubkey_hex": r[0] if not hasattr(r, "keys") else r["pubkey_hex"],
             "name": r[1] if not hasattr(r, "keys") else r["name"],
             "derivation_path": r[2] if not hasattr(r, "keys") else r["derivation_path"],
             "registered_ts": r[3] if not hasattr(r, "keys") else r["registered_ts"],
             "revoked_ts": r[4] if not hasattr(r, "keys") else r["revoked_ts"]}
            for r in signers
        ],
        "anchor": anchor,
    }


@app.get("/api/logbook/events")
async def api_logbook_events(
    kind: str | None = None,
    signer: str | None = None,
    severity: str | None = None,
    limit: int = 100,
):
    """List Logbook events for the Shelf UI. Filterable, newest-first."""
    from app import logbook as _lb
    with db.connect() as conn:
        events = _lb.list_events(
            conn, kind=kind, signer=signer, severity=severity,
            limit=max(1, min(int(limit), 500)),
        )
    return {"events": events, "count": len(events)}


@app.post("/api/proof/export")
async def api_proof_export(request: Request, payload: dict = Body(...)):
    """home1o: generate a Proof Package — self-verifying audit-trail bundle.

    Request body:
      {
        "artifact_ids": ["..."],          # optional
        "event_ids": [N, N, ...],         # optional
        "kinds": ["library_artifact/v1"], # optional
        "since_unix_seconds": N,          # optional
        "until_unix_seconds": N,          # optional
        "include_artifact_content": true  # default true
      }
    At least one selection field required.

    Response:
      {
        "ok": true,
        "package_id": "...",
        "package_path": "...",
        "event_count": N,
        "anchored_event_count": N,
        "artifact_count": N,
        "package_size_bytes": N,
        "download_url": "/api/proof/download/<package_id>"
      }

    Same-origin only. The package is written to
    data/proof_packages/proof_package_<id>.zip. Download via the
    /api/proof/download/<id> endpoint.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")

    from app.proof_export import (
        ProofExportQuery, export_proof_package,
    )
    from app.config import DATA_DIR

    query = ProofExportQuery(
        artifact_ids=payload.get("artifact_ids", []),
        event_ids=payload.get("event_ids", []),
        kinds=payload.get("kinds", []),
        since_unix_seconds=payload.get("since_unix_seconds"),
        until_unix_seconds=payload.get("until_unix_seconds"),
        include_artifact_content=payload.get("include_artifact_content", True),
    )

    # At least one selection criterion required
    has_selection = (
        query.artifact_ids or query.event_ids or query.kinds
        or query.since_unix_seconds is not None
        or query.until_unix_seconds is not None
    )
    if not has_selection:
        raise HTTPException(
            status_code=400,
            detail="at least one selection field required: artifact_ids, "
                   "event_ids, kinds, since_unix_seconds, or until_unix_seconds",
        )

    output_dir = DATA_DIR / "proof_packages"
    result = export_proof_package(query, output_dir)

    if not result.success:
        return {"ok": False, "error": result.error}

    return {
        "ok": True,
        "package_id": result.package_id,
        "package_path": result.package_path,
        "event_count": result.event_count,
        "anchored_event_count": result.anchored_event_count,
        "artifact_count": result.artifact_count,
        "exif_disclosures": result.exif_disclosures,
        "package_size_bytes": result.package_size_bytes,
        "download_url": f"/api/proof/download/{result.package_id}",
    }


@app.get("/api/proof/download/{package_id}")
async def api_proof_download(package_id: str, request: Request):
    """home1o: download a previously-generated proof package.

    The package_id is the UUID returned from /api/proof/export. Files
    are stored under data/proof_packages/proof_package_<id>.zip.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")

    # Safety: package_id must be hex UUID-shaped (no path traversal)
    import re as _re
    if not _re.fullmatch(r"[a-f0-9]{32}", package_id):
        raise HTTPException(status_code=400, detail="invalid package_id format")

    from app.config import DATA_DIR
    pkg_dir = DATA_DIR / "proof_packages"
    # Look for matching file (we truncate to 12 chars in filename)
    candidates = list(pkg_dir.glob(f"proof_package_{package_id[:12]}.zip"))
    if not candidates:
        raise HTTPException(status_code=404, detail="package not found")

    from fastapi.responses import FileResponse
    return FileResponse(
        candidates[0],
        media_type="application/zip",
        filename=f"proof_package_{package_id[:12]}.zip",
        headers={"Cache-Control": "private, no-store"},
    )


@app.post("/api/logbook/verify")
async def api_logbook_verify(request: Request, signer: str | None = None):
    """Walk the chain and verify every signature + prev_hash link.
    Returns ok + first-bad-event-id on tamper detection."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import logbook as _lb
    with db.connect() as conn:
        ok, bad_id, reason = _lb.verify_chain(conn, signer_pubkey_hex=signer)
    return {
        "ok": ok,
        "first_bad_event_id": bad_id,
        "reason": reason if reason else "chain verified",
    }


@app.post("/api/logbook/ingest")
async def api_logbook_ingest(request: Request, payload: dict = Body(...)):
    """home1h: cross-process Logbook ingest per CONSTELLATION.md v1.

    Receives signed v1-envelope events from constellation agents (First
    Mate's parlor, future delegates). Each event in the batch is
    verified independently: signature, chain link, kind authorization.

    Auth model: signature-based, NOT session-cookie. Each event carries
    its own signer_pubkey + signature; the server verifies the signature
    against the event's canonical bytes. Same-origin / 127.0.0.1 network
    binding provides the network-layer check; signature verification
    provides the application-layer check.

    Request shape (per CONSTELLATION.md v1):
      {
        "events": [
          {
            "client_event_id": "<UUID>",
            "kind": "<event_kind>",
            "payload": <object>,
            "prev_hash": "<hex64>" | null,
            "signer_pubkey": "<hex64>",
            "timestamp_unix_seconds": <int>,
            "signature": "<hex128>"
          },
          ...
        ]
      }
    Maximum 100 events per batch. Client splits larger batches across
    multiple POSTs (idempotency via client_event_id makes retry safe).

    Response:
      {
        "accepted": [{"client_event_id": "...", "server_event_id": N,
                      "ingested_at": "<ISO>"}],
        "rejected": [{"client_event_id": "...", "reason": "...",
                      "code": "<error_code>"}]
      }
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")

    events = payload.get("events")
    if not isinstance(events, list):
        raise HTTPException(status_code=400, detail="events must be a list")
    if len(events) == 0:
        raise HTTPException(status_code=400, detail="events list is empty")
    if len(events) > 100:
        raise HTTPException(
            status_code=413,
            detail="batch exceeds 100 events; split into multiple POSTs"
        )

    from app import logbook as _lb
    from app import canonical as _canonical
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature

    accepted = []
    rejected = []

    with db.connect() as conn:
        for ev in events:
            cei = ev.get("client_event_id")
            if not isinstance(cei, str) or not cei:
                rejected.append({
                    "client_event_id": cei,
                    "reason": "client_event_id required",
                    "code": "INVALID_PAYLOAD",
                })
                continue

            kind = ev.get("kind")
            if kind not in _lb.KIND_REGISTRY:
                rejected.append({
                    "client_event_id": cei,
                    "reason": f"unknown event kind: {kind}",
                    "code": "UNKNOWN_KIND",
                })
                continue
            if _lb.KIND_REGISTRY[kind].get("reserved") == "true":
                rejected.append({
                    "client_event_id": cei,
                    "reason": f"event kind {kind} is reserved-but-not-implemented in v0.1",
                    "code": "RESERVED_KIND",
                })
                continue

            signer_hex = ev.get("signer_pubkey")
            if not isinstance(signer_hex, str) or len(signer_hex) != 64:
                rejected.append({
                    "client_event_id": cei,
                    "reason": "signer_pubkey must be hex 32 bytes (64 chars)",
                    "code": "INVALID_PAYLOAD",
                })
                continue

            sig_hex = ev.get("signature")
            if not isinstance(sig_hex, str) or len(sig_hex) != 128:
                rejected.append({
                    "client_event_id": cei,
                    "reason": "signature must be hex 64 bytes (128 chars)",
                    "code": "INVALID_PAYLOAD",
                })
                continue

            ts_unix = ev.get("timestamp_unix_seconds")
            if not isinstance(ts_unix, int):
                rejected.append({
                    "client_event_id": cei,
                    "reason": "timestamp_unix_seconds must be integer",
                    "code": "INVALID_PAYLOAD",
                })
                continue

            prev_hash = ev.get("prev_hash")
            event_payload = ev.get("payload")
            if not isinstance(event_payload, dict):
                rejected.append({
                    "client_event_id": cei,
                    "reason": "payload must be an object",
                    "code": "INVALID_PAYLOAD",
                })
                continue

            # Idempotency check: existing client_event_id from same signer
            existing = conn.execute(
                "SELECT id, ts FROM logbook.logbook_events "
                "WHERE client_event_id = ? AND signer = ?",
                (cei, signer_hex),
            ).fetchone()
            if existing is not None:
                server_id = existing[0] if not hasattr(existing, "keys") else existing["id"]
                ingested_at = existing[1] if not hasattr(existing, "keys") else existing["ts"]
                accepted.append({
                    "client_event_id": cei,
                    "server_event_id": server_id,
                    "ingested_at": ingested_at,
                    "duplicate": True,
                })
                continue

            # Verify signature using canonical envelope with signature=""
            envelope_for_sig = _lb._build_envelope_v1(
                client_event_id=cei, kind=kind, payload=event_payload,
                prev_hash=prev_hash, signer_pubkey=signer_hex,
                timestamp_unix_seconds=ts_unix, signature="",
            )
            try:
                signing_bytes = _canonical.canonicalize(envelope_for_sig)
            except _canonical.CanonicalSerializationError as e:
                rejected.append({
                    "client_event_id": cei,
                    "reason": f"canonical serialization failed: {e}",
                    "code": "INVALID_PAYLOAD",
                })
                continue

            try:
                pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signer_hex))
                pub.verify(bytes.fromhex(sig_hex), signing_bytes)
            except InvalidSignature:
                rejected.append({
                    "client_event_id": cei,
                    "reason": "signature did not verify",
                    "code": "INVALID_SIGNATURE",
                })
                continue
            except Exception as e:
                rejected.append({
                    "client_event_id": cei,
                    "reason": f"signature verification error: {e}",
                    "code": "INVALID_SIGNATURE",
                })
                continue

            # Chain link check: prev_hash must match last event in this
            # signer's chain (or genesis sentinel if first event).
            prev_event = _lb._last_event_for_signer(conn, signer_hex)
            if prev_event is None:
                expected_prev = _lb.GENESIS_PREV_HASH
            else:
                expected_prev = _lb._v1_prev_hash_for_event(
                    _lb._reconstruct_envelope_from_row(prev_event)
                )

            # Treat null prev_hash same as genesis sentinel for first events
            actual_prev = prev_hash if prev_hash is not None else _lb.GENESIS_PREV_HASH
            if actual_prev != expected_prev:
                rejected.append({
                    "client_event_id": cei,
                    "reason": (
                        f"prev_hash mismatch: expected {expected_prev[:16]}..., "
                        f"got {(actual_prev or 'None')[:16]}..."
                    ),
                    "code": "CHAIN_FORK",
                })
                continue

            # Insert into logbook
            info = _lb.KIND_REGISTRY[kind]
            severity = info["severity"]
            classification = info.get("classification", _lb.CLASSIFICATION_SYSTEM)
            ts_iso = datetime.fromtimestamp(ts_unix, timezone.utc).isoformat(
                timespec="seconds"
            )
            from app.canonical import canonicalize as _jcs
            payload_json_canonical = _jcs(event_payload).decode("utf-8")

            cur = conn.execute(
                """INSERT INTO logbook.logbook_events
                   (ts, kind, payload_json, signer, prev_hash, signature, severity,
                    client_event_id, timestamp_unix_seconds, classification)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (ts_iso, kind, payload_json_canonical, signer_hex,
                 actual_prev, sig_hex, severity,
                 cei, ts_unix, classification),
            )
            accepted.append({
                "client_event_id": cei,
                "server_event_id": cur.lastrowid,
                "ingested_at": ts_iso,
            })

        conn.commit()

    return {"accepted": accepted, "rejected": rejected}


@app.post("/api/logbook/anchor/fire")
async def api_logbook_anchor_fire(request: Request, background_tasks: BackgroundTasks):
    """Manually trigger an anchor batch.

    home1d fix: returns IMMEDIATELY after the local DB row is committed.
    OTS calendar submission happens in a background task so a slow calendar
    cannot freeze the UI. Previous behavior (waiting up to 30s for all
    calendars in the request thread) caused full-app unresponsiveness.

    Returns:
        On success with events: {"ok": True, "batch_id": N, "merkle_root": "...",
                                 "event_count": N, "submission": "queued"}
        On no-events-to-anchor (NOT failure): {"ok": True, "skipped": "no pending events",
                                               "event_count": 0}
        On genuine error: {"ok": False, "error": "..."}
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import anchors

    # Synchronous prepare: build the merkle root, write the anchor row.
    # This is local-only DB work — fast, no network.
    with db.connect() as conn:
        # homev2k: the operator pressed the button — "anchor now" means now.
        prep = anchors.prepare_batch_sync(conn, force=True)

    # Three cases:
    #   1. ok=True, skipped present → no events to anchor, return as-is
    #   2. ok=False → genuine error, return as-is
    #   3. ok=True with batch_id → queue background OTS submission
    if not prep.get("ok"):
        return prep
    if prep.get("skipped"):
        return prep

    # Case 3: queue the network IO to happen AFTER the response is sent.
    # home1q: submit_existing_anchor now manages its own connections in
    # phases; we no longer hold a connection across its network await.
    async def _submit_in_background():
        try:
            await anchors.submit_existing_anchor(prep["batch_id"])
        except Exception as e:
            db.log_event("anchors", "error", f"background submit failed: {e}")

    background_tasks.add_task(_submit_in_background)

    return {
        "ok": True,
        "batch_id": prep["batch_id"],
        "merkle_root": prep["merkle_root"],
        "event_count": prep["event_count"],
        "submission": "queued",
        "reason": prep["reason"],
    }


@app.get("/partials/logbook_shelf", response_class=HTMLResponse)
async def partial_logbook_shelf(request: Request):
    # homev2f: if the signer is locked, every witness emission is silently
    # skipped — that must be LOUD, not a log line. Banner at the top of the
    # shelf with the live skip count and the one-step fix.
    _skip_banner = ""
    try:
        from app import ops_chain as _oc2
        if not _oc2.is_unlocked():
            _n = _oc2.skipped_while_locked()
            _skip_banner = (
                '<div style="background:#2a1f0a;border:1px solid #d4c879;'
                'border-radius:6px;padding:6px 10px;margin:0 0 8px;'
                'font:11px monospace;color:#d4c879;">⚠ chain signer LOCKED — '
                + (str(_n) + ' event(s) skipped this session. ' if _n else '')
                + 'Nothing is being witnessed. Unlock with your PIN '
                '(office door or this shelf) to resume signing.</div>')
    except Exception:
        _skip_banner = ""

    """Logbook Shelf — the chronological view of signed events. Lives
    under Vitals on the Dashboard. HTMX-refreshable."""
    from app import logbook as _lb, anchors, ops_chain
    from app import keystore as keystore_mod, keys as keys_mod
    with db.connect() as conn:
        events = _lb.list_events(conn, limit=20)
        anchor = anchors.anchor_status(conn)
    chain_status = ops_chain.status()
    # Is the device sub-key file actually on disk?  Tells us whether the
    # ceremony has run.  If yes but chain_ready is False, the session is
    # locked and the operator just needs to enter the home PIN.
    try:
        ks = keystore_mod.get_keystore()
        ks_name = keys_mod.ks_name_for_device(
            device_index=0, purpose=keys_mod.PURPOSE_SIGNING,
        )
        key_provisioned = ks.exists(ks_name)
    except Exception:
        key_provisioned = False
    from app.version import VERSION as _v, build_id as _bid
    ctx = {
        "request": request,
        "events": events,
        "anchor": anchor,
        "chain_ready": chain_status.get("ready", False),
        "chain_reason": chain_status.get("reason", ""),
        "signer_short": (chain_status.get("signer_pubkey") or "")[:12],
        "key_provisioned": key_provisioned,
        "version": _v,
        "build_id": _bid(),
    }
    return templates.TemplateResponse(request, "_logbook_shelf.html", ctx)


@app.get("/partials/peers_tile", response_class=HTMLResponse)
async def partial_peers_tile(request: Request):
    """Trusted Nodes tile. HTMX-refreshable."""
    from app import peers
    with db.connect() as conn:
        trusted = peers.list_peers(conn)
    return templates.TemplateResponse(
        request, "_peers_tile.html",
        {"request": request, "trusted_nodes": trusted},
    )


@app.get("/partials/vault_tile", response_class=HTMLResponse)
async def partial_vault_tile(request: Request):
    """Vault tile — watched wallets with cached balances."""
    from app import vault
    with db.connect() as conn:
        wallets = vault.list_wallets(conn)
    # home1q: fetch_btc_price manages its own connection now; don't hold
    # one across its network await.
    try:
        price_result = await vault.fetch_btc_price()
    except Exception:
        price_result = {"ok": False}
    total_sat = sum((w.get("total_balance_sat") or 0) for w in wallets)
    btc_usd = price_result.get("price_usd") if price_result.get("ok") else None
    return templates.TemplateResponse(
        request, "_vault_tile.html",
        {"request": request, "wallets": wallets,
         "total_sat": total_sat,
         "btc_usd": btc_usd,
         "price_stale": bool(price_result.get("stale"))},
    )


# ============================================================================
# home-v0.1 Pass 3 — PIN-gated session unlock + peers + vault
# ============================================================================
from fastapi import Body, Depends


def require_unlocked(scope: str = "home"):
    """FastAPI dependency factory.

    For scope='home' (default): requires the session signer to be unlocked.
    For scope='room:office': additionally requires a recent room:office PIN
    check via the X-Room-Pin header (or `room_pin` form/body field).
    """
    async def _dep(request: Request) -> None:
        from app import ops_chain
        if not ops_chain.is_unlocked():
            raise HTTPException(
                status_code=401,
                detail="session locked — POST /api/session/unlock with home PIN",
            )
        if scope == "room:office":
            # Second gate: room PIN must be supplied on every dangerous call.
            from app import pin as _pin
            room_pin = request.headers.get("x-room-pin", "")
            if not room_pin:
                # Try JSON body / form
                try:
                    body = await request.json()
                    room_pin = (body or {}).get("room_pin", "")
                except Exception:
                    pass
            if not room_pin:
                raise HTTPException(
                    status_code=401,
                    detail="room:office PIN required (X-Room-Pin header or room_pin field)",
                )
            with db.connect() as conn:
                if not _pin.is_set(conn, "room:office"):
                    raise HTTPException(
                        status_code=409,
                        detail="room:office PIN not yet configured — run scripts/setup_pin.py",
                    )
                try:
                    _pin.verify_pin(conn, "room:office", room_pin)
                except _pin.PinError as exc:
                    raise HTTPException(status_code=401, detail=str(exc))
                finally:
                    room_pin = "X" * len(room_pin)
    return _dep


@app.post("/api/session/unlock")
async def api_session_unlock(request: Request, payload: dict = Body(...)):
    """Unlock the device sub-key with the operator's home PIN.

    Called once at app startup before any chain-emitting endpoint will
    actually sign. Until unlocked, emits fall back to log_event chatter.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import ops_chain
    from app.keystore import KeyStoreLockedError, KeyStoreBadPinError

    home_pin = payload.get("pin", "")
    if not home_pin:
        raise HTTPException(status_code=400, detail="pin required")

    try:
        result = ops_chain.unlock_with_pin(home_pin)
    except (KeyStoreLockedError, KeyStoreBadPinError) as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"device key not provisioned — run scripts/setup_keys.py ({exc})",
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    finally:
        home_pin = "X" * len(home_pin)

    return result


@app.post("/api/session/lock")
async def api_session_lock(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import ops_chain
    ops_chain.lock_session()
    return {"ok": True, "locked": True}


@app.get("/api/session/status")
async def api_session_status():
    from app import ops_chain
    return ops_chain.status()


# ============================================================================
# home0g — Office browser session (UI entry gate)
# ============================================================================

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    """Login page rendered when no office session cookie is present.

    Bypasses the office_browser_gate middleware (in its BYPASS_PREFIXES).
    Renders a minimal HTML form that POSTs to /api/office/unlock.
    """
    from app import office_session as _osess
    from app import pin as _pin

    # If PIN isn't configured yet, bounce to dashboard (gate is open anyway)
    try:
        with db.connect() as conn:
            pin_set = _pin.is_set(conn, "room:office")
    except Exception:
        pin_set = False
    if not pin_set:
        return RedirectResponse(url="/", status_code=302)

    # If already authenticated, also bounce
    if _osess.is_authenticated(request):
        return RedirectResponse(url="/", status_code=302)

    from app.version import VERSION as _v
    return templates.TemplateResponse(request, "login.html", {
        "request": request,
        "version": _v,
    })


@app.post("/api/office/unlock")
async def api_office_unlock(request: Request, payload: dict = Body(...)):
    """POST {"pin": "..."} with the room:office PIN.
    Sets a signed HttpOnly cookie on success, redirects-ready response.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import office_session as _osess
    from app import pin as _pin

    pin_val = (payload.get("pin") or "").strip()
    if not pin_val:
        raise HTTPException(status_code=400, detail="pin required")

    try:
        with db.connect() as conn:
            if not _pin.is_set(conn, "room:office"):
                raise HTTPException(
                    status_code=409,
                    detail="room:office PIN not configured. Run "
                           "scripts/setup_pin.py --scope room:office first.",
                )
            _pin.verify_pin(conn, "room:office", pin_val)
    except _pin.PinError as exc:
        # Best-effort: zero the PIN copy
        pin_val = "X" * len(pin_val)
        raise HTTPException(status_code=401, detail=str(exc))
    finally:
        pin_val = "X" * len(pin_val)

    # homev2t: ONE prompt, both locks. The office PIN just verified; if the
    # SAME value also unlocks the chain signer, wake it now so the operator
    # isn't prompted a second time for signing. Strictly best-effort:
    # different PINs, or any failure, leave the signer locked exactly as
    # before (no behavior change, no error surfaced). Security unchanged:
    # this can only OPEN with a correct PIN, never weakens a wrong one.
    try:
        from app import ops_chain as _oc
        if not _oc.is_unlocked():
            _oc.unlock_with_pin(payload.get("pin", "") or "")
    except Exception:
        pass  # signer stays locked; operator unlocks it the existing way

    cookie_value = _osess.issue_cookie()
    response = JSONResponse({
        "ok": True,
        "redirect": "/",
    })
    response.set_cookie(
        key=_osess.COOKIE_NAME,
        value=cookie_value,
        httponly=True,
        samesite="strict",
        max_age=_osess._lifetime_hours() * 3600,
        path="/",
    )
    return response


@app.post("/api/office/lock")
async def api_office_lock(request: Request):
    """Clear the office session cookie."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import office_session as _osess
    response = JSONResponse({"ok": True, "redirect": "/login"})
    response.delete_cookie(key=_osess.COOKIE_NAME, path="/")
    return response


@app.get("/api/office/status")
async def api_office_status(request: Request):
    """Report whether the current request bears a valid office session.
    Bypasses the gate so the login page can poll for status."""
    from app import office_session as _osess
    return {
        "authenticated": _osess.is_authenticated(request),
        "cookie_name": _osess.COOKIE_NAME,
    }


# ----- Version + health (home0b) -----

@app.get("/api/version")
async def api_version():
    """Canonical version + build identification for any running install.
    Hit this from Overwatch or monitoring to confirm what's deployed."""
    from app.version import VERSION, BUILD_TS, build_id
    from app import ops_chain
    st = ops_chain.status()
    return {
        "version": VERSION,
        "build_ts": BUILD_TS,
        "build_id": build_id(),
        "chain_signer": (st.get("signer_pubkey") or "")[:16] if st.get("ready") else None,
    }


@app.get("/api/preflight")
async def api_preflight():
    """Pre-ceremony preflight state. Consumed by the dashboard's
    READY FOR CEREMONY banner so the operator knows the install is
    healthy without reading terminal output.

    Returns a flat dict so it's diff-friendly across builds:

      {
        "env_ready":         <bool>,    # deps importable, DB initialized
        "key_provisioned":   <bool>,    # device-key.enc exists
        "session_unlocked":  <bool>,    # ops_chain has a session signer
        "stage":             "<str>",   # one of:
                                        #   "deps-missing"
                                        #   "ready-for-ceremony"
                                        #   "ready-for-unlock"
                                        #   "operational"
        "next_step":         "<str>",   # operator-facing instruction
      }
    """
    from app.version import VERSION

    # Check deps
    deps_ok = True
    deps_missing = []
    for pkg in ("cryptography", "bip_utils", "argon2", "shamir_mnemonic"):
        try:
            __import__(pkg)
        except ImportError:
            deps_ok = False
            deps_missing.append(pkg)

    # Check DB initialized (logbook.pin_records is the canonical marker)
    db_ok = False
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM logbook.pin_records LIMIT 1").fetchall()
            db_ok = True
    except Exception:
        db_ok = False

    env_ready = deps_ok and db_ok

    # Check key provisioned
    key_provisioned = False
    if env_ready:
        try:
            from app import keys as keys_mod, keystore as keystore_mod
            ks = keystore_mod.get_keystore()
            ks_name = keys_mod.ks_name_for_device(
                device_index=0, purpose=keys_mod.PURPOSE_SIGNING
            )
            key_provisioned = ks.exists(ks_name)
        except Exception:
            key_provisioned = False

    # Check session
    from app import ops_chain
    session_unlocked = ops_chain.is_unlocked()

    # home0h: also surface office PIN state so the dashboard can warn the
    # operator when the room:office gate is open (no PIN configured).
    office_pin_set = False
    home_pin_set = False
    if db_ok:
        try:
            from app import pin as _pin
            with db.connect() as conn:
                office_pin_set = _pin.is_set(conn, "room:office")
                home_pin_set = _pin.is_set(conn, "home")
        except Exception:
            pass

    # Compute stage + next_step
    if not deps_ok:
        stage = "deps-missing"
        next_step = f"Run .\\scripts\\bootstrap.ps1 (missing: {', '.join(deps_missing)})"
    elif not db_ok:
        stage = "db-not-initialized"
        next_step = "Run .\\scripts\\bootstrap.ps1 to initialize the database"
    elif not key_provisioned:
        stage = "ready-for-ceremony"
        next_step = (
            "Run docs/CEREMONY_REHEARSAL.md procedure, then "
            "python scripts\\setup_keys.py in production"
        )
    elif not office_pin_set:
        stage = "office-pin-not-configured"
        next_step = (
            "Office UI gate is OPEN (no room:office PIN). "
            "Run: python scripts\\setup_pin.py --scope room:office"
        )
    elif not session_unlocked:
        stage = "ready-for-unlock"
        next_step = "Click 'unlock' in Logbook Shelf, enter home PIN"
    else:
        stage = "operational"
        next_step = "All systems live. Chain emit-capable."

    return {
        "version": VERSION,
        "env_ready": env_ready,
        "deps_missing": deps_missing,
        "key_provisioned": key_provisioned,
        "session_unlocked": session_unlocked,
        "office_pin_set": office_pin_set,
        "home_pin_set": home_pin_set,
        "stage": stage,
        "next_step": next_step,
    }


@app.get("/api/health")
async def api_health():
    """Full machine-readable health snapshot.  See app/health.py for shape."""
    from app import health as _health
    with db.connect() as conn:
        return _health.gather(conn)


@app.get("/api/system/status")
async def api_system_status():
    """Combined system status — version, session, chain summary.
    Lighter than /api/health; suitable for frequent polling."""
    from app.version import VERSION, BUILD_TS
    from app import ops_chain, logbook as _lb
    st = ops_chain.status()
    with db.connect() as conn:
        try:
            event_count = conn.execute(
                "SELECT COUNT(*) FROM logbook.logbook_events"
            ).fetchone()[0]
        except Exception:
            event_count = None
    return {
        "version": VERSION,
        "build_ts": BUILD_TS,
        "session": {
            "ready": st.get("ready", False),
            "signer_short": (st.get("signer_pubkey") or "")[:12] if st.get("ready") else None,
        },
        "chain": {"event_count": event_count},
    }


# ----- Peers / Trusted Nodes -----

@app.get("/api/peers")
async def api_peers_list():
    from app import peers
    with db.connect() as conn:
        return {"trusted_nodes": peers.list_peers(conn)}


@app.post("/api/peers")
async def api_peers_add(
    request: Request,
    payload: dict = Body(...),
    _: None = Depends(require_unlocked("home")),
):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import peers
    try:
        with db.connect() as conn:
            peers.add_peer(
                conn,
                name=payload["name"],
                pubkey_hex=payload["pubkey_hex"],
                trust_level=payload.get("trust_level", "known"),
                notes=payload.get("notes"),
            )
            conn.commit()
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True}


@app.post("/api/peers/revoke")
async def api_peers_revoke(
    request: Request,
    payload: dict = Body(...),
    _: None = Depends(require_unlocked("home")),
):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import peers
    with db.connect() as conn:
        result = peers.revoke_peer(conn, payload["pubkey_hex"])
        conn.commit()
    return result


# ----- Vault -----

@app.get("/api/vault/wallets")
async def api_vault_list():
    from app import vault
    with db.connect() as conn:
        return {"wallets": vault.list_wallets(conn)}


@app.post("/api/vault/send/plan")
async def api_vault_send_plan(request: Request, payload: dict = Body(...)):
    """home2v (N3): build the unsigned send PLAN — coin selection, fee,
    change. Shows the operator what HOME constructed. They MUST verify the
    final details on their hardware device's screen (HOME is untrusted-
    display). Returns the plan + the unsigned PSBT to sign externally."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import bitcoin_send as bs
    try:
        # UTXOs come from the watch-only Neutrino scan (verified set) — the
        # caller passes the resolved UTXO set for the watched wallet.
        utxos = [bs.UTXO(u["txid"], int(u["vout"]), int(u["value_sats"]),
                         bytes.fromhex(u.get("script_pubkey", "")),
                         u.get("derivation_path"))
                 for u in payload.get("utxos", [])]
        plan = bs.build_send_plan(
            utxos=utxos,
            recipient=(payload.get("recipient") or "").strip(),
            amount_sats=int(payload.get("amount_sats", 0)),
            fee_rate_sat_vb=float(payload.get("fee_rate_sat_vb", 1.0)),
            account_xpub=(payload.get("account_xpub") or "").strip() or None,
            change_index=int(payload.get("change_index", 0)),
            fee_override=bool(payload.get("fee_override")),
        )
        psbt = None
        psbt_error = None
        try:
            psbt = bs.build_psbt(plan)
        except Exception as e:
            psbt_error = f"PSBT build needs the embit library on this box: {e}"
        return {
            "ok": True,
            "recipient": plan.recipient, "amount_sats": plan.amount_sats,
            "fee_sats": plan.fee_sats, "change_sats": plan.change_sats,
            "change_address": plan.change_address,
            "change_derivation_path": plan.change_derivation_path,
            "input_count": len(plan.selected_utxos),
            "est_vbytes": plan.est_vbytes,
            "psbt_base64": psbt, "psbt_error": psbt_error,
            "verify_on_device": ("Verify recipient, amount, fee, and change "
                                 "on your hardware signer's screen — NOT here. "
                                 "This screen could be compromised; the device is "
                                 "the trust anchor."),
        }
    except bs.FeeTooHigh as e:
        raise HTTPException(status_code=422, detail=str(e))
    except bs.SendError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/vault/send/broadcast")
async def api_vault_send_broadcast(request: Request, payload: dict = Body(...)):
    """home2v (N3): verify the signed tx matches the plan, then broadcast.
    Sanity-check defends against a tampered return."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import bitcoin_send as bs
    signed_hex = (payload.get("signed_tx_hex") or "").strip()
    if not signed_hex:
        raise HTTPException(status_code=400, detail="signed_tx_hex required")
    # reconstruct the plan from the submitted (already-shown) details for the
    # sanity check — the recipient/amount/inputs the operator approved.
    try:
        plan = bs.SendPlan(
            recipient=(payload.get("recipient") or "").strip(),
            amount_sats=int(payload.get("amount_sats", 0)),
            fee_sats=int(payload.get("fee_sats", 0)),
            selected_utxos=[bs.UTXO(u["txid"], int(u["vout"]), int(u["value_sats"]),
                                    b"") for u in payload.get("utxos", [])],
        )
        check = bs.verify_signed_tx_matches_plan(signed_hex, plan)
        if not check["ok"]:
            raise HTTPException(status_code=422,
                                detail=f"signed tx does not match approved plan: {check['reason']}")
        # broadcast happens via the Neutrino peers on the operator's box;
        # here we record intent + return the txid the caller computed.
        txid = payload.get("txid")
        bs.record_send_intent(plan, txid=txid)
        return {"ok": True, "verified": True, "txid": txid,
                "note": "matches approved plan; broadcast via Neutrino peers"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"broadcast prep failed: {e}")


@app.get("/home/open")
async def home_open(request: Request, addr: str):
    """home2z (R4): the landing route for a clicked home:// link. Parses +
    resolves the address and redirects to the appropriate room/content.
    This is where the OS scheme handler sends `home://...` URLs.

    Authority-root, not execution-root: this just routes a logical address
    to its UI surface; it runs nothing and owns no files.
    """
    from app import home_address, home_root
    try:
        a = home_address.parse(addr)
    except home_address.AddressError as e:
        return HTMLResponse(_skip_banner + 
            f"<h3>Invalid home:// address</h3><p>{e}</p>"
            f"<p><a href='/'>Back to HOME</a></p>", status_code=400)

    # you/library/... artifacts -> the library reader; you/<room> -> the room.
    segs = a.segments
    if a.authority == "you" and segs:
        if segs[0] == "library" and len(segs) >= 2:
            # last segment is the artifact id (or a registered binding)
            return RedirectResponse(url=f"/library/{segs[-1]}", status_code=302)
        # a top-level room: /office, /comms, /media, /vault, /settings...
        room = segs[0]
        known_rooms = {"office": "/", "comms": "/comms", "media": "/media",
                       "vault": "/vault", "library": "/library",
                       "settings": "/settings", "trade": "/paul", "paul": "/paul"}
        if room in known_rooms:
            return RedirectResponse(url=known_rooms[room], status_code=302)

    # registered binding (local/web/cas) -> resolve + report
    try:
        with db.connect() as conn:
            home_root.init_db(conn)
            res = home_root.resolve(conn, a.canonical)
        return HTMLResponse(
            f"<h3>home:// resolved</h3>"
            f"<p><b>{a.canonical}</b></p>"
            f"<p>transport: {res.transport} &middot; integrity: {res.integrity}"
            f" &middot; {res.size_bytes if hasattr(res,'size_bytes') else (len(res.data) if res.data else 0)} bytes</p>"
            f"<p><a href='/'>Back to HOME</a></p>")
    except home_root.NotInNamespace:
        return HTMLResponse(
            f"<h3>Not in HOME namespace</h3><p>{a.canonical} is not registered. "
            f"HOME only resolves explicitly-registered addresses (never auto-discovers).</p>"
            f"<p><a href='/'>Back to HOME</a></p>", status_code=404)
    except Exception as e:
        return HTMLResponse(
            f"<h3>Resolve error</h3><p>{e}</p><p><a href='/'>Back to HOME</a></p>",
            status_code=400)


@app.get("/api/settings/lock_timing")
async def api_get_lock_timing(request: Request):
    """home3c: read the screen-lock idle timeout (seconds; 0 = off)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    try:
        with db.connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
            row = conn.execute("SELECT value FROM app_settings WHERE key='lock_timing_seconds'").fetchone()
            val = int(row[0]) if row and row[0] else 300
    except Exception:
        val = 300
    return {"ok": True, "lock_timing_seconds": val}


@app.post("/api/settings/lock_timing")
async def api_set_lock_timing(request: Request, payload: dict = Body(...)):
    """home3c: set the screen-lock idle timeout (seconds; 0 = off)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    try:
        secs = int(payload.get("seconds"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="seconds (int) required")
    if secs not in (0, 60, 300, 900, 1800, 3600, 14400):
        raise HTTPException(status_code=400, detail="invalid timing option")
    with db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('lock_timing_seconds', ?)",
                     (str(secs),))
        conn.commit()
    return {"ok": True, "lock_timing_seconds": secs}


@app.get("/api/settings/room_pins")
async def api_room_pins_status(request: Request):
    """home3c: which rooms have a PIN set."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import pin
    rooms = ("room:library", "room:vault", "room:comms", "room:media", "room:paul")
    out = {}
    with db.connect() as conn:
        for r in rooms:
            try:
                out[r] = pin.is_set(conn, r)
            except Exception:
                out[r] = False
    return {"ok": True, "room_pins": out}


@app.post("/api/settings/room_pin")
async def api_set_room_pin(request: Request, payload: dict = Body(...)):
    """home3c: set/change/clear a per-room PIN. Blank PIN clears it.
    Room scopes only (room:library, etc.) — not the home/office PIN."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import pin
    scope = (payload.get("scope") or "").strip()
    if not scope.startswith("room:"):
        raise HTTPException(status_code=400, detail="scope must be a room: scope")
    new_pin = (payload.get("pin") or "").strip()
    try:
        with db.connect() as conn:
            if not new_pin:
                pin.clear_pin(conn, scope)
                conn.commit()
                return {"ok": True, "scope": scope, "cleared": True}
            pin.set_or_change_room_pin(conn, scope, new_pin)
            conn.commit()
        return {"ok": True, "scope": scope, "set": True}
    except pin.PinError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/mesh/wifi_validate_peer")
async def api_mesh_wifi_validate_peer(request: Request, payload: dict = Body(...)):
    """home3b: validate a WiFi-mesh peer address is LAN-only (structural
    boundary check, no connection attempt)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import mesh
    addr = (payload.get("peer") or "").strip()
    host = addr.rsplit(":", 1)[0] if ":" in addr else addr
    if not host:
        return {"ok": False, "reason": "empty"}
    if mesh.is_lan_target(host):
        return {"ok": True, "host": host, "lan": True}
    return {"ok": False, "reason": "not a LAN address (RFC1918/link-local only) — "
            "WiFi mesh is local-only; use the gateway for cross-network"}


@app.post("/api/mesh/lan_receive")
async def api_mesh_lan_receive(request: Request, payload: dict = Body(...)):
    """home3b: the WiFi-mesh LAN listener. Listener-hardening (Overwatch
    condition 4): the LAN is a shared medium, so validate + bound BEFORE
    any processing; the trust-ring + signature check is the accept-gate in
    the normal ingest pipeline. Loopback/LAN only."""
    if not _is_same_origin(request):
        # LAN peers aren't same-origin; this endpoint accepts cross-Home
        # POSTs but ONLY after hardening + the trust-ring/signature check.
        pass
    from app import mesh
    import base64
    try:
        envelope = base64.b64decode(payload.get("envelope_b64", ""))
    except Exception:
        raise HTTPException(status_code=400, detail="bad envelope encoding")
    ok, reason = mesh.lan_listener_hardening_check(envelope)
    if not ok:
        raise HTTPException(status_code=400, detail=f"rejected: {reason}")
    # The envelope is opaque ciphertext; the trust-ring + signature check +
    # decrypt happen in the mesh ingest pipeline (the accept-gate). Here we
    # only confirm it passed hardening + was queued.
    return {"ok": True, "queued": True,
            "note": "passed listener hardening; trust-ring + signature "
                    "verified at ingest before any content is read"}


@app.post("/api/home/web/consent")
async def api_home_web_consent(request: Request):
    """home2y (R3): grant home://web egress consent FOR THIS SESSION
    (expires). Knowing opt-in, not a permanent default."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import home_root
    return home_root.grant_web_egress_consent()


@app.post("/api/home/web/allowlist")
async def api_home_web_allowlist_add(request: Request, payload: dict = Body(...)):
    """home2y: register a host home://web may fetch from (configured egress)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import home_root
    try:
        with db.connect() as conn:
            home_root.init_db(conn)
            return home_root.add_web_allowlist_host(conn, payload.get("host", ""))
    except home_root.ResolveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/home/web/allowlist")
async def api_home_web_allowlist_list(request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import home_root
    with db.connect() as conn:
        home_root.init_db(conn)
        return {"ok": True, "allowlist": home_root.list_web_allowlist(conn)}


@app.post("/api/home/mount")
async def api_home_mount(request: Request, payload: dict = Body(...)):
    """home2x (R2): register an explicit selective mount (signed). HOME
    claims authority over this root only — never the whole disk."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import home_root
    try:
        with db.connect() as conn:
            home_root.init_db(conn)
            r = home_root.mount(conn, payload["mount_id"], payload["root_path"],
                                label=payload.get("label", ""))
        return r
    except (KeyError, home_root.ResolveError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/home/mounts")
async def api_home_mounts(request: Request):
    """home2x: list explicit mounts."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import home_root
    with db.connect() as conn:
        home_root.init_db(conn)
        return {"ok": True, "mounts": home_root.list_mounts(conn)}


@app.post("/api/home/unmount")
async def api_home_unmount(request: Request, payload: dict = Body(...)):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import home_root
    with db.connect() as conn:
        home_root.init_db(conn)
        return home_root.unmount(conn, payload.get("mount_id", ""))


@app.get("/api/home/resolve")
async def api_home_resolve(request: Request, address: str, egress: bool = False):
    """home2w (R1): resolve a home:// address. Unregistered -> 404
    NotInNamespace (never auto-discovers). Returns metadata + integrity;
    content via the artifact endpoints for large blobs."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import home_root, home_address
    try:
        with db.connect() as conn:
            home_root.init_db(conn)
            res = home_root.resolve(conn, address, egress_opt_in=egress)
        return {"ok": True, "home_address": res.home_address, "transport": res.transport,
                "content_hash": res.content_hash, "integrity": res.integrity,
                "binding_event_id": res.binding_event_id,
                "size_bytes": len(res.data) if res.data else 0}
    except home_root.NotInNamespace as e:
        raise HTTPException(status_code=404, detail=f"not in HOME namespace: {e}")
    except home_address.AddressError as e:
        raise HTTPException(status_code=400, detail=f"invalid address: {e}")
    except home_root.ResolveError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/home/register")
async def api_home_register(request: Request, payload: dict = Body(...)):
    """home2w (R1): register a home:// binding (signed authority claim).
    Raw target stored registry-local; chain carries a salted commitment."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import home_root, home_address
    try:
        with db.connect() as conn:
            home_root.init_db(conn)
            r = home_root.register(
                conn,
                address=payload["address"],
                transport=payload.get("transport", "cas"),
                transport_target=payload["transport_target"],
                content_hash=payload.get("content_hash"),
                mount_id=payload.get("mount_id"))
        return r
    except home_address.AddressError as e:
        raise HTTPException(status_code=400, detail=f"invalid address: {e}")
    except (KeyError, home_root.ResolveError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/vault/neutrino_status")
async def api_vault_neutrino_status(request: Request):
    """home2q: watch-only Neutrino client state (verification spine, sync
    tip, mode). No generation; reports headers-synced + checkpoint."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import neutrino_client
    return neutrino_client.client_status()


@app.get("/api/vault/evm_balances")
async def api_vault_evm_balances(address: str, request: Request):
    """home2h: one 0x address across all configured EVM chains."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import vault
    return await vault.evm_balances_all_chains(address)


@app.get("/vault", response_class=HTMLResponse)
async def vault_page(request: Request):
    """home2h: dedicated Vault tab -- big multi-chain holdings display."""
    gate = _room_gate_redirect("vault", request)
    if gate is not None:
        return gate
    from app import vault
    with db.connect() as conn:
        wallets = vault.list_wallets(conn)
    ctx = _ctx()
    ctx.update({"request": request, "active_tab": "vault", "wallets": wallets})
    resp = templates.TemplateResponse(request, "vault.html", ctx)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@app.post("/api/vault/wallets")
async def api_vault_create_wallet(
    request: Request,
    payload: dict = Body(...),
):
    # home2h: watch-only wallet creation does NOT require the home PIN.
    # Adding a public-address watch reveals nothing and touches no secret;
    # gating it behind unlock caused "wallet 'undefined'" when locked.
    # Same-origin remains the protection for this localhost endpoint.
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import vault
    try:
        # home2g: id is optional -- auto-generate from chain + label so the
        # watch-only add flow doesn't require the caller to invent an id.
        wid_in = payload.get("id")
        if not wid_in:
            import re as _re, uuid as _uuid
            base = _re.sub(r"[^a-z0-9]+", "-",
                           (payload.get("chain", "wallet") + "-" +
                            (payload.get("label") or "watch")).lower()).strip("-")
            wid_in = f"{base}-{_uuid.uuid4().hex[:6]}"
        with db.connect() as conn:
            vault.create_wallet(
                conn,
                wallet_id=wid_in,
                label=payload["label"],
                chain=payload.get("chain", "bitcoin"),
                wallet_type=payload.get("wallet_type", "watch-only-addresses"),
                notes=payload.get("notes"),
            )
            conn.commit()
        return {"ok": True, "id": wid_in, "wallet_id": wid_in}
    except (KeyError, ValueError, NotImplementedError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/vault/wallets/{wallet_id}/addresses")
async def api_vault_list_addresses(wallet_id: str, request: Request):
    """home2h: list watched addresses for a wallet (for the Vault tab)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import vault
    with db.connect() as conn:
        addrs = vault.list_addresses(conn, wallet_id)
    return {"ok": True, "addresses": addrs}


@app.post("/api/vault/wallets/{wallet_id}/addresses")
async def api_vault_add_address(
    wallet_id: str,
    request: Request,
    payload: dict = Body(...),
):
    # home2h: watch-only address add does NOT require the home PIN
    # (see create-wallet note). Same-origin is the protection.
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import vault
    from app.address_validator import PrivateKeyRejected
    try:
        with db.connect() as conn:
            vault.add_address(
                conn,
                wallet_id=wallet_id,
                address=payload["address"],
                chain=payload.get("chain", "bitcoin"),
            )
            conn.commit()
        return {"ok": True}
    except PrivateKeyRejected as exc:
        # The safety property firing -- 422 + explicit flag so the UI can
        # surface it loudly and distinctly from a mere format error.
        raise HTTPException(status_code=422, detail=str(exc))
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/vault/validate_address")
async def api_vault_validate_address(request: Request, payload: dict = Body(...)):
    """home2g: classify an input WITHOUT storing it. Lets the UI reject a
    private key / seed phrase before submit. Reject-first safety gate."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import address_validator
    raw = (payload.get("address") or "").strip()
    if not raw:
        return {"ok": False, "reason": "empty"}
    try:
        c = address_validator.classify_address(raw)
        return {"ok": True, "chain": c["chain"], "kind": c["kind"]}
    except address_validator.PrivateKeyRejected as exc:
        return {"ok": False, "private_key_rejected": True, "reason": str(exc)}
    except address_validator.InvalidAddress as exc:
        return {"ok": False, "reason": str(exc)}


@app.post("/api/vault/wallets/{wallet_id}/refresh")
async def api_vault_refresh_wallet(wallet_id: str, request: Request):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import vault
    # home1q: refresh_wallet manages its own connections; no hold across await
    result = await vault.refresh_wallet(wallet_id)
    return result


@app.post("/api/vault/addresses/{address}/refresh")
async def api_vault_refresh_address(address: str, request: Request, chain: str | None = None):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import vault
    # home2l: resolve the address's stored chain instead of defaulting to
    # bitcoin (which sent Solana/EVM addresses to Esplora -> failure).
    if not chain:
        try:
            with db.connect() as conn:
                bkey = vault._balance_key(address)
                row = conn.execute(
                    "SELECT chain FROM logbook.vault_balances WHERE address=?",
                    (bkey,)).fetchone()
                if row is None:
                    # also try matching by addr_hmac/address in vault_addresses
                    row = conn.execute(
                        "SELECT chain FROM logbook.vault_addresses "
                        "WHERE address=? OR addr_hmac=?",
                        (bkey, bkey)).fetchone()
                if row is not None:
                    chain = row[0] if not hasattr(row, "keys") else row["chain"]
        except Exception:
            chain = None
    # home1q: refresh_address manages its own connections; no hold across await
    result = await vault.refresh_address(address, chain=chain or "bitcoin")
    return result


@app.get("/api/vault/price/btc")
async def api_vault_btc_price():
    from app import vault
    # home1q: fetch_btc_price manages its own connection
    return await vault.fetch_btc_price()


# ============================================================================
# home0d — COM tab + Comms substrate + Paul (Polymarket)
# ============================================================================

@app.get("/comms", response_class=HTMLResponse)
async def comms_tab(request: Request):
    """COM tab — comms architecture wireframes + functional Trusted Peers
    and Broadband Gateway under one substrate."""
    gate = _room_gate_redirect("comms", request)
    if gate is not None:
        return gate
    from app import comms as comms_mod, peers as peers_mod
    from app import inbox as inbox_mod, outbox as outbox_mod
    with db.connect() as conn:
        peer_list = peers_mod.list_peers(conn)
        inbox_msgs = inbox_mod.list_messages(conn, limit=20)
        outbox_items = outbox_mod.list_outbox(conn, limit=20)
        outbox_counts = outbox_mod.queued_count(conn)
        rejects = comms_mod.recent_rejects(conn, limit=10)
    ctx = _ctx()
    ctx.update({
        "request": request,
        "active_tab": "comms",
        "peers": peer_list,
        "inbox": inbox_msgs,
        "outbox": outbox_items,
        "outbox_counts": outbox_counts,
        "rejects": rejects,
        "rate_limit_per_hour": comms_mod.RATE_LIMIT_PER_HOUR,
        "max_message_bytes": comms_mod.MAX_MESSAGE_BYTES,
    })
    return templates.TemplateResponse(request, "comms.html", ctx)


@app.get("/partials/comms_tile", response_class=HTMLResponse)
async def partial_comms_tile(request: Request):
    """COMMS tile on the Dashboard — peer/inbox/outbox/gateway summary."""
    from app import peers as peers_mod, inbox as inbox_mod
    from app import outbox as outbox_mod
    with db.connect() as conn:
        peer_count = len([p for p in peers_mod.list_peers(conn)
                          if p["trust_level"] != "revoked"])
        unread = inbox_mod.unread_count(conn)
        outbox_counts = outbox_mod.queued_count(conn)
        last_msgs = inbox_mod.list_messages(conn, limit=1)
        last_msg_ts = last_msgs[0]["received_ts"] if last_msgs else None
    return templates.TemplateResponse(request, "_comms_tile.html", {
        "request": request,
        "peer_count": peer_count,
        "unread_inbox": unread,
        "outbox_counts": outbox_counts,
        "last_message_ts": last_msg_ts,
    })


@app.get("/api/comms/status")
async def api_comms_status():
    """Machine-readable comms state."""
    from app import peers as peers_mod, inbox as inbox_mod
    from app import outbox as outbox_mod
    with db.connect() as conn:
        return {
            "peers": len(peers_mod.list_peers(conn)),
            "inbox_unread": inbox_mod.unread_count(conn),
            "outbox": outbox_mod.queued_count(conn),
        }


@app.get("/api/comms/inbox")
async def api_comms_inbox(unread_only: bool = False, limit: int = 50):
    from app import inbox as inbox_mod
    with db.connect() as conn:
        return {"messages": inbox_mod.list_messages(
            conn, unread_only=unread_only, limit=limit
        )}


@app.post("/api/comms/inbox/{message_id}/read")
async def api_comms_mark_read(
    message_id: str, request: Request,
    _: None = Depends(require_unlocked("home")),
):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import inbox as inbox_mod
    with db.connect() as conn:
        ok = inbox_mod.mark_read(conn, message_id)
        conn.commit()
    return {"ok": ok}


@app.get("/api/comms/outbox")
async def api_comms_outbox(status_filter: str | None = None, limit: int = 100):
    from app import outbox as outbox_mod
    with db.connect() as conn:
        return {"outbox": outbox_mod.list_outbox(
            conn, status_filter=status_filter, limit=limit,
        )}


@app.post("/api/comms/send")
async def api_comms_send(
    request: Request,
    payload: dict = Body(...),
    _: None = Depends(require_unlocked("home")),
):
    """Operator-initiated send.

    payload: {
      "recipient_pubkey": "<hex>" | null,    # if provided, resolves URL from trust ring
      "recipient_url":    "<url>"   | null,  # if provided, used directly
      "body":             "<str>",
    }
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import comms as comms_mod, peers as peers_mod
    from app import outbox as outbox_mod, ops_chain

    body = (payload.get("body") or "").strip()
    if not body:
        raise HTTPException(status_code=400, detail="body required")
    if len(body.encode("utf-8")) > comms_mod.MAX_MESSAGE_BYTES:
        raise HTTPException(status_code=413, detail="body exceeds 1MB cap")

    recipient_pubkey = payload.get("recipient_pubkey")
    recipient_url = payload.get("recipient_url")

    if not recipient_pubkey and not recipient_url:
        raise HTTPException(
            status_code=400,
            detail="must provide recipient_pubkey (Trusted Peer) or "
                   "recipient_url (ad-hoc gateway)",
        )

    # Resolve URL from peer if pubkey given
    dest_url = recipient_url
    if recipient_pubkey:
        with db.connect() as conn:
            peer = peers_mod.get_peer(conn, recipient_pubkey)
        if peer is None:
            raise HTTPException(
                status_code=404,
                detail=f"unknown peer pubkey {recipient_pubkey}",
            )
        if peer.get("trust_level") == "revoked":
            raise HTTPException(
                status_code=403, detail="peer is revoked",
            )
        # The peer's registered URL lives in last_transport for now
        # (full transport-registry is Sprint 4 — gateway URLs live in
        # peers.notes as a JSON-ish hint until then).
        notes = peer.get("notes") or ""
        if not dest_url:
            # Look for a URL hint in notes
            for line in notes.split("\n"):
                if line.strip().startswith("gateway_url:"):
                    dest_url = line.split(":", 1)[1].strip()
                    break
        if not dest_url:
            raise HTTPException(
                status_code=400,
                detail="peer has no gateway URL registered. Add "
                       "'gateway_url: https://...' to peer notes or "
                       "supply recipient_url explicitly.",
            )

    # We need the session signer to sign the envelope
    signer = ops_chain._get_session_signer()
    if signer is None:
        raise HTTPException(status_code=401, detail="session locked")

    envelope = comms_mod.build_envelope(
        sender_priv=signer.private_key,
        sender_pubkey_hex=signer.pubkey_hex,
        sender_name=signer.name,
        recipient_pubkey_hex=recipient_pubkey,
        body=body,
        kind="message/v1",
    )

    with db.connect() as conn:
        outbox_mod.enqueue(
            conn, envelope=envelope, destination_url=dest_url,
            destination_pubkey=recipient_pubkey,
        )
        conn.commit()

    return {
        "ok": True,
        "message_id": envelope["message_id"],
        "destination_url": dest_url,
    }


@app.post("/api/comms/sneakernet/export")
async def api_comms_sneakernet_export(request: Request, payload: dict = Body(...)):
    """home2s: build a signed envelope + return a sneakernet bundle to save
    to USB (zero egress -- carried by hand)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import comms, ops_chain
    try:
        signer = ops_chain._get_session_signer()
        if signer is None:
            raise HTTPException(status_code=400, detail="chain locked; unlock to sign")
        env = comms.build_envelope(
            sender_priv=signer.private_key,
            sender_pubkey_hex=signer.pubkey_hex,
            sender_name=signer.name,
            recipient_pubkey_hex=(payload.get("recipient_pubkey") or "").strip() or None,
            body=(payload.get("body") or ""),
        )
        bundle = comms.sneakernet_export(env)
        return {"ok": True, "bundle": bundle, "message_id": env["message_id"],
                "filename": f"sneakernet-{env['message_id'][:12]}.json"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"export failed: {e}")


@app.post("/api/comms/sneakernet/import")
async def api_comms_sneakernet_import(request: Request, payload: dict = Body(...)):
    """home2s: import + verify a sneakernet bundle carried in from USB."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import comms
    try:
        env = comms.sneakernet_import(payload.get("bundle") or "")
    except comms.EnvelopeError as e:
        raise HTTPException(status_code=422, detail=f"verify failed: {e}")
    return {"ok": True, "message_id": env["message_id"],
            "sender_name": env.get("sender_name"), "body": env.get("body"),
            "verified": True}


@app.post("/api/comms/outbox/{message_id}/retry")
async def api_comms_outbox_retry(
    message_id: str, request: Request,
    _: None = Depends(require_unlocked("home")),
):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import outbox as outbox_mod
    with db.connect() as conn:
        ok = outbox_mod.manual_retry(conn, message_id)
        conn.commit()
    return {"ok": ok}


@app.post("/api/comms/outbox/{message_id}/cancel")
async def api_comms_outbox_cancel(
    message_id: str, request: Request,
    _: None = Depends(require_unlocked("home")),
):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import outbox as outbox_mod
    with db.connect() as conn:
        ok = outbox_mod.cancel(conn, message_id)
        conn.commit()
    return {"ok": ok}


@app.post("/api/comms/send_email")
async def api_comms_send_email(request: Request, payload: dict = Body(...)):
    """home1g: scaffolded email-send endpoint.

    Provider switch via payload["provider"]:
      - "identitytrusts" — preferred; routes through IdentityTrusts when configured
      - "standard"       — fallback; uses operator's configured email provider

    Currently returns 501 until the provider integrations are wired. The UI
    surfaces this clearly so operator knows backend wiring is scaffolded.
    Real implementation lands in a later push with provider config UI.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")

    provider = (payload.get("provider") or "").strip().lower()
    to = (payload.get("to") or "").strip()
    subject = (payload.get("subject") or "").strip()
    body = (payload.get("body") or "").strip()

    if not to:
        raise HTTPException(status_code=400, detail="recipient (to) required")
    if not body:
        raise HTTPException(status_code=400, detail="body required")
    if provider not in ("identitytrusts", "standard"):
        raise HTTPException(
            status_code=400,
            detail="provider must be 'identitytrusts' or 'standard'",
        )

    # Log the intent so the operator can see we received the request, even
    # though we can't yet deliver.
    db.log_event(
        "comms", "info",
        f"Email send requested via {provider} to {to[:32]}: scaffolded, "
        f"not yet configured. body_len={len(body)}"
    )

    # home2u: real SMTP send via the linked provider (no longer a stub).
    from app import email_ingest
    # optional library attachments: list of artifact_ids pulled from the Library
    attachments = []
    for aid in (payload.get("attachment_artifact_ids") or []):
        try:
            from app import library as _lib
            res = _lib.read_content_bytes(aid)
            if res:
                content_bytes, fname = res
                attachments.append({"filename": fname, "bytes": content_bytes})
        except Exception:
            pass
    result = email_ingest.send_email(provider, to, subject, body, attachments=attachments)
    if not result.get("ok"):
        # if no account linked, that's a clear actionable 400 (not a 501 stub)
        return JSONResponse(status_code=400, content={
            "ok": False, "error": result.get("error"), "provider": provider,
            "next_step": "link this provider in Settings → Email Accounts"})
    db.log_event("comms", "info", f"Email sent via {provider} to {to[:32]}")
    return {"ok": True, "provider": provider}


@app.get("/api/email/account_status")
async def api_email_account_status(request: Request, provider: str = "standard"):
    """home2u: is an email account linked for this provider?"""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import email_ingest
    return email_ingest.email_account_status(provider)


@app.post("/api/email/link")
async def api_email_link(request: Request, payload: dict = Body(...)):
    """home2u: link an email account (IMAP receive + SMTP send) for a
    provider. Credentials go in the Vault. ProtonMail -> point at the
    local Bridge."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import email_ingest
    return email_ingest.link_email_account(
        (payload.get("provider") or "standard").strip().lower(),
        imap_host=(payload.get("imap_host") or "").strip(),
        smtp_host=(payload.get("smtp_host") or "").strip(),
        user=(payload.get("user") or "").strip(),
        password=(payload.get("password") or "").strip(),
        imap_port=int(payload.get("imap_port", 993)),
        smtp_port=int(payload.get("smtp_port", 587)),
    )


@app.get("/api/library/attachables")
async def api_library_attachables(request: Request, kind: str = "", limit: int = 50):
    """home2u: list Library artifacts usable as attachments / source assets
    (images, docs). For the compose attachment picker + media-gen source
    picker. Returns id/title/kind/filename — not the bytes."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib
    arts = _lib.list_artifacts(kind=(kind or None), limit=limit)
    out = []
    for a in arts:
        out.append({
            "id": a.id,
            "title": a.title,
            "kind": a.kind,
            "filename": getattr(a, "content_filename", None),
        })
    return {"ok": True, "artifacts": out}


@app.post("/api/comms/gateway/receive")
async def api_comms_gateway_receive(request: Request, payload: dict = Body(...)):
    """Public receive endpoint for the comms gateway.

    Hardened per home0d scope refinement #1:
      Unknown signer pubkey         -> 403 + gateway_reject/v1
      Valid sig but signer revoked  -> 403 + gateway_reject/v1
      Rate limit exceeded            -> 429 + gateway_reject/v1
      Body size > 1MB                -> 413
      Malformed envelope             -> 400 + gateway_reject/v1
    """
    from app import comms as comms_mod, peers as peers_mod, inbox as inbox_mod

    sender_ip = request.client.host if request.client else ""

    # Body size check (very rough — proper enforcement happens via uvicorn
    # max body settings; this is defense in depth)
    body_size = len(json.dumps(payload).encode("utf-8"))
    if body_size > comms_mod.MAX_MESSAGE_BYTES:
        with db.connect() as conn:
            comms_mod.record_reject(
                conn, sender_pubkey=payload.get("sender_pubkey"),
                reason="too_large", sender_ip=sender_ip,
                body_preview=str(body_size),
            )
            conn.commit()
        raise HTTPException(status_code=413, detail="message exceeds 1MB cap")

    # Verify envelope structure + signature
    try:
        comms_mod.verify_envelope(payload)
    except comms_mod.EnvelopeMalformed as exc:
        with db.connect() as conn:
            comms_mod.record_reject(
                conn, sender_pubkey=payload.get("sender_pubkey"),
                reason="malformed", sender_ip=sender_ip,
                body_preview=str(exc),
            )
            conn.commit()
        raise HTTPException(status_code=400, detail=f"malformed: {exc}")
    except comms_mod.EnvelopeBadSignature as exc:
        with db.connect() as conn:
            comms_mod.record_reject(
                conn, sender_pubkey=payload.get("sender_pubkey"),
                reason="bad_sig", sender_ip=sender_ip,
            )
            conn.commit()
        raise HTTPException(status_code=403, detail="bad signature")

    sender_pk = payload["sender_pubkey"].lower()

    # Trust check
    with db.connect() as conn:
        peer = peers_mod.get_peer(conn, sender_pk)
        if peer is None:
            comms_mod.record_reject(
                conn, sender_pubkey=sender_pk,
                reason="unknown_signer", sender_ip=sender_ip,
                body_preview=payload.get("body", "")[:200],
            )
            conn.commit()
            raise HTTPException(
                status_code=403,
                detail="sender pubkey not in trust ring",
            )
        if peer.get("trust_level") == "revoked":
            comms_mod.record_reject(
                conn, sender_pubkey=sender_pk,
                reason="revoked", sender_ip=sender_ip,
                body_preview=payload.get("body", "")[:200],
            )
            conn.commit()
            raise HTTPException(status_code=403, detail="sender is revoked")

        # Rate limit
        allowed, count = comms_mod.check_rate_limit(conn, sender_pk)
        if not allowed:
            comms_mod.record_reject(
                conn, sender_pubkey=sender_pk,
                reason="rate_limit", sender_ip=sender_ip,
                body_preview=f"count={count}",
            )
            conn.commit()
            raise HTTPException(
                status_code=429,
                detail=f"rate limit exceeded ({count} msgs in last hour)",
            )

        # All checks pass — store in inbox
        inbox_id = inbox_mod.store(conn, payload)
        peers_mod.update_last_seen(conn, sender_pk, "gateway")
        conn.commit()

    return {
        "ok": True,
        "message_id": payload["message_id"],
        "inbox_id": inbox_id,
    }


# ----- Paul (operator's live Polymarket trading) -----

@app.get("/paul/live", response_class=HTMLResponse)
async def paul_live_tab(request: Request):
    """PAUL/live tab — operator's live Polymarket trading view.
    Distinct from /paul which is the arena human-account scoreboard.
    Both compose: arena tracks Paul vs Paulie score; /paul/live is where
    operator actually places real trades."""
    from app import paul as paul_mod
    with db.connect() as conn:
        orders = paul_mod.list_orders(conn, limit=50)
        positions = paul_mod.list_positions(conn)
        summary = paul_mod.summary(conn)
    ctx = _ctx()
    ctx.update({
        "request": request,
        "active_tab": "paul",  # highlight PAUL in nav
        "orders": orders,
        "positions": positions,
        "summary": summary,
    })
    return templates.TemplateResponse(request, "paul_live.html", ctx)


@app.get("/api/paul/summary")
async def api_paul_summary():
    from app import paul as paul_mod
    with db.connect() as conn:
        return paul_mod.summary(conn)


@app.get("/api/paul/orders")
async def api_paul_list_orders(status_filter: str | None = None):
    from app import paul as paul_mod
    with db.connect() as conn:
        return {"orders": paul_mod.list_orders(conn, status_filter=status_filter)}


@app.get("/api/paul/positions")
async def api_paul_positions():
    from app import paul as paul_mod
    with db.connect() as conn:
        return {"positions": paul_mod.list_positions(conn)}


@app.post("/api/paul/orders")
async def api_paul_create_order(
    request: Request,
    payload: dict = Body(...),
    _: None = Depends(require_unlocked("room:office")),
):
    """Create a Paul order.  PIN-gated via room:office because trading
    spends real money."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import paul as paul_mod
    try:
        with db.connect() as conn:
            result = paul_mod.create_order(
                conn,
                market_slug=payload["market_slug"],
                outcome=payload["outcome"],
                side=payload["side"],
                size_usdc=float(payload["size_usdc"]),
                limit_price=float(payload["limit_price"]),
                notes=payload.get("notes", ""),
            )
            conn.commit()
        return result
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/paul/orders/{order_id}/place")
async def api_paul_place_order(
    order_id: int, request: Request,
    _: None = Depends(require_unlocked("room:office")),
):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import paul as paul_mod
    # home1q: place_order manages its own connection
    result = await paul_mod.place_order(order_id)
    return result


@app.post("/api/paul/orders/{order_id}/manual_filled")
async def api_paul_manual_filled(
    order_id: int, request: Request,
    payload: dict = Body(default={}),
    _: None = Depends(require_unlocked("room:office")),
):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import paul as paul_mod
    with db.connect() as conn:
        result = paul_mod.manual_filled(
            conn, order_id,
            polymarket_order_id=payload.get("polymarket_order_id", ""),
            actual_fill_price=payload.get("actual_fill_price"),
        )
        conn.commit()
    return result


@app.post("/api/paul/orders/{order_id}/cancel")
async def api_paul_cancel_order(
    order_id: int, request: Request,
    _: None = Depends(require_unlocked("room:office")),
):
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import paul as paul_mod
    with db.connect() as conn:
        result = paul_mod.cancel_order(conn, order_id)
        conn.commit()
    return result


@app.get("/api/paul/markets")
async def api_paul_markets(limit: int = 30):
    """Reuse the existing polymarket fetcher to populate the markets list
    for Paul.  Read-only — uses the existing snapshot service."""
    from app import polymarket as poly
    svc = poly.PolymarketService()
    try:
        snap = await svc.get_snapshot()
        markets = [
            {
                "slug": m.slug, "question": m.question,
                "yes_price": m.yes_price, "no_price": m.no_price,
                "volume_24h": m.volume_24h,
            }
            for m in snap.markets[:limit]
        ]
        return {"markets": markets, "fetched_at": snap.fetched_at}
    except Exception as exc:
        return {"markets": [], "error": str(exc)[:200]}


# ============================================================================
# Pass 3 — room:office PIN gating retrofitted onto dangerous endpoints
# ============================================================================
# The existing kill/shutdown/secrets routes were defined earlier in this file
# without dependency injection.  Rather than duplicate them, we wire a
# minimal middleware that gates these specific paths.

# home1f: shutdown/kill are NO LONGER in the PIN-gated list.
#
# Sovereignty fix: requiring the X-Room-Pin header on every shutdown call
# meant a locked Logbook session could not be terminated from the UI. That
# is a sovereignty failure — operator must always be able to kill the
# running process from the UI, regardless of session state.
#
# These endpoints retain TWO layers of protection:
#   1. The office browser gate (_office_browser_gate middleware) requires
#      a valid room:office session cookie — the operator has authenticated
#      to reach the dashboard at all.
#   2. The endpoints themselves enforce _is_same_origin() — no cross-site
#      request can hit them.
#
# Adding a third "type the PIN again every time" layer was operator-hostile
# and broke the kill path. Removed.
_OFFICE_PIN_GATED_PATHS = frozenset({
    # Killswitch endpoint kept gated — it's the one truly destructive op
    # (rotates keys, wipes state). Operator typing the PIN there is a
    # deliberate "are you sure" gesture, not a routine block.
    "/api/system/killswitch",
})


# ============================================================================
# home1e — room:library PIN gate (Sprint 2 close-out)
# Optional second-tier gate for the Library room. Active only when
# room:library PIN is configured. Uses a separate cookie from office gate
# so operator can lock/unlock just the Library without affecting Office.
# ============================================================================

@app.post("/api/library/unlock")
async def api_library_unlock(request: Request):
    """POST {"pin": "..."} with the room:library PIN. Issues library cookie.
    Returns 403 if not same-origin, 401 if PIN wrong, 404 if not configured."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library_session as _lsess
    from app import pin as _pin

    body = await request.json()
    pin_val = (body or {}).get("pin", "")
    if not pin_val:
        raise HTTPException(status_code=400, detail="pin required")

    with db.connect() as conn:
        try:
            if not _pin.is_set(conn, "room:library"):
                raise HTTPException(
                    status_code=404,
                    detail="room:library PIN not configured. Run "
                           "scripts/setup_pin.py --scope room:library first.",
                )
            _pin.verify_pin(conn, "room:library", pin_val)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=401, detail="invalid pin")

    cookie_value = _lsess.issue_cookie()
    response = JSONResponse({"ok": True})
    response.set_cookie(
        key=_lsess.COOKIE_NAME,
        value=cookie_value,
        httponly=True,
        samesite="strict",
        max_age=4 * 3600,
    )
    return response


@app.post("/api/library/lock")
async def api_library_lock(request: Request):
    """Clear the library session cookie (force re-unlock on next visit)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library_session as _lsess
    response = JSONResponse({"ok": True})
    response.delete_cookie(_lsess.COOKIE_NAME)
    return response


@app.get("/api/library/auth_status")
async def api_library_auth_status(request: Request):
    """Return whether the library PIN is configured and whether the current
    cookie is valid. No PIN/cookie data leaks — booleans only."""
    from app import library_session as _lsess
    from app import pin as _pin
    with db.connect() as conn:
        pin_configured = _pin.is_set(conn, "room:library")
    return {
        "library_pin_set": pin_configured,
        "authenticated": _lsess.is_authenticated(request),
    }


@app.middleware("http")
async def _request_timing(request: Request, call_next):
    """home1m: per-request timing diagnostic.

    Logs a warn-level event if any request takes longer than the
    threshold. Cheap on the happy path (one time.monotonic() before,
    one after, one comparison). On the unhappy path the operator sees
    in their event log exactly which URL was slow and how slow.

    This is the foundational signal for diagnosing hangs: when the app
    feels frozen, the operator can see which routes are timing out and
    where the contention is.

    Threshold is 2000ms — anything below that is normal-ish under
    operator workload. Anything above suggests lock contention, slow
    DB query, or a hung downstream.
    """
    import time as _t
    t0 = _t.monotonic()
    try:
        response = await call_next(request)
        return response
    finally:
        elapsed_ms = (_t.monotonic() - t0) * 1000
        if elapsed_ms > 2000:
            try:
                # Path only, no query string (avoids logging PII via params)
                db.log_event(
                    "request", "warn",
                    f"slow request: {request.method} {request.url.path} "
                    f"took {elapsed_ms:.0f}ms",
                )
            except Exception:
                pass


@app.middleware("http")
async def _library_room_gate(request: Request, call_next):
    """home1e: optional Library PIN gate.

    When room:library PIN is NOT configured → middleware is a no-op.
    When it IS configured → /library and /api/library/* paths require
    a valid room:library session cookie.

    Bypassed paths:
      /api/library/unlock      (the unlock endpoint itself)
      /api/library/lock        (lock endpoint)
      /api/library/auth_status (status check, no leak)

    Same redirect/JSON semantics as the office gate. The library login UI
    lives at /library/login (separate from /login which is the office gate).
    """
    path = request.url.path

    # Only intercept Library paths
    if not (path == "/library" or path.startswith("/library/") or
            path.startswith("/api/library/")):
        return await call_next(request)

    BYPASS = (
        "/api/library/unlock",
        "/api/library/lock",
        "/api/library/auth_status",
        "/library/login",
    )
    if any(path == p or path.startswith(p) for p in BYPASS):
        return await call_next(request)

    # Check whether room:library PIN is configured
    from app import pin as _pin
    try:
        with db.connect() as conn:
            library_pin_set = _pin.is_set(conn, "room:library")
    except Exception:
        # If we can't check, fail open — don't lock operator out on DB issue
        return await call_next(request)

    if not library_pin_set:
        # Gate is OFF — pass through
        return await call_next(request)

    # PIN is set — require valid library cookie
    from app import library_session as _lsess
    if _lsess.is_authenticated(request):
        return await call_next(request)

    # Not authenticated for library scope
    is_html = "text/html" in (request.headers.get("accept") or "")
    is_api = path.startswith("/api/")
    if is_api:
        return JSONResponse(
            {"detail": "library session required", "redirect": "/library/login"},
            status_code=401,
        )
    if is_html or request.method == "GET":
        return RedirectResponse(url="/library/login", status_code=302)
    return JSONResponse(
        {"detail": "library session required"}, status_code=401,
    )


@app.get("/library/login", response_class=HTMLResponse)
async def library_login_page(request: Request):
    """Library room login page. Asks for room:library PIN.
    Mirrors the office /login page but with library-themed copy."""
    ctx = _ctx()
    ctx.update({"request": request, "active_tab": "library"})
    return templates.TemplateResponse(request, "library_login.html", ctx)




@app.get("/library", response_class=HTMLResponse)
async def library_tab(request: Request):
    """Library room main view — browse shelves of zip-packaged artifacts.

    home1l: instrumented with timing logs. Each phase logs an elapsed-ms
    figure to the system event log so that if the page hangs the next
    time, we can see where the hang occurred (DB connect, list query,
    stats query, template render). Logging is INFO-level; cheap.
    """
    import time as _time
    from app import library as _lib
    kind_filter = request.query_params.get("kind", "").strip() or None
    tag_filter = request.query_params.get("tag", "").strip() or None

    t0 = _time.monotonic()
    try:
        artifacts = _lib.list_artifacts(kind=kind_filter, tag=tag_filter, limit=200)
    except Exception as e:
        db.log_event("library", "error",
                     f"list_artifacts failed: {type(e).__name__}: {e}")
        raise
    t_list = (_time.monotonic() - t0) * 1000

    try:
        stats = _lib.stats()
    except Exception as e:
        db.log_event("library", "error",
                     f"stats failed: {type(e).__name__}: {e}")
        raise
    t_stats = (_time.monotonic() - t0) * 1000 - t_list

    # Surface timing only when slow (>500ms total). Avoids log spam on
    # the happy path; visible signal on the unhappy path.
    if t_list + t_stats > 500:
        db.log_event(
            "library", "warn",
            f"slow /library: list_artifacts={t_list:.0f}ms stats={t_stats:.0f}ms "
            f"(artifacts={len(artifacts)})",
        )

    ctx = _ctx()
    ctx.update({
        "request": request,
        "active_tab": "library",
        "artifacts": artifacts,
        "stats": stats,
        "kind_filter": kind_filter,
        "tag_filter": tag_filter,
        "all_kinds": _lib.ALL_KINDS,
    })
    # home1e: no-cache headers so updated library templates are always fresh
    response = templates.TemplateResponse(request, "library.html", ctx)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@app.get("/audit", response_class=HTMLResponse)
async def audit_log_tab(request: Request):
    """home1g + home1h: audit log viewer with two-chain support.

    Query params:
      chain    = "v1" (default, live chain) or "v0" (archive, read-only)
      kind     = filter by event kind
      severity = filter by severity
      limit    = max rows returned (10-1000)

    The v1 chain reads from logbook.db; the v0 archive reads from
    logbook_v0_archive.db via app.logbook_v0 module (read-only).
    """
    chain = request.query_params.get("chain", "v1").strip().lower()
    if chain not in ("v0", "v1"):
        chain = "v1"

    kind_filter = request.query_params.get("kind", "").strip() or None
    severity_filter = request.query_params.get("severity", "").strip() or None
    try:
        limit = int(request.query_params.get("limit", "200"))
    except ValueError:
        limit = 200
    limit = max(10, min(1000, limit))

    from app import path_c_migration
    from app.config import DATA_DIR
    data_dir = DATA_DIR
    archive_exists = (data_dir / "logbook_v0_archive.db").exists()
    migration_log = path_c_migration.latest_migration(data_dir)

    rows: list[dict] = []
    distinct_kinds: list[str] = []
    total_events = 0
    anchored_count = 0
    archive_error = ""

    if chain == "v1":
        try:
            with db.connect() as conn:
                q = (
                    "SELECT id, ts, kind, signer, severity, anchor_batch_id, "
                    "payload_json, classification FROM logbook.logbook_events"
                )
                wheres = []
                params: list = []
                if kind_filter:
                    wheres.append("kind = ?")
                    params.append(kind_filter)
                if severity_filter:
                    wheres.append("severity = ?")
                    params.append(severity_filter)
                if wheres:
                    q += " WHERE " + " AND ".join(wheres)
                q += " ORDER BY id DESC LIMIT ?"
                params.append(limit)

                for r in conn.execute(q, params).fetchall():
                    rows.append({
                        "id": r["id"],
                        "ts": r["ts"],
                        "kind": r["kind"],
                        "signer_short": (r["signer"] or "")[:12],
                        "severity": r["severity"],
                        "classification": r["classification"] if "classification" in r.keys() else "SYSTEM",
                        "anchor_batch_id": r["anchor_batch_id"],
                        "anchored": r["anchor_batch_id"] is not None,
                        "payload_preview": (r["payload_json"] or "")[:300],
                        "payload_full": r["payload_json"] or "",
                    })

                distinct_kinds = [
                    r[0] for r in conn.execute(
                        "SELECT DISTINCT kind FROM logbook.logbook_events ORDER BY kind"
                    ).fetchall()
                ]
                total_events = conn.execute(
                    "SELECT COUNT(*) FROM logbook.logbook_events"
                ).fetchone()[0]
                anchored_count = conn.execute(
                    "SELECT COUNT(*) FROM logbook.logbook_events "
                    "WHERE anchor_batch_id IS NOT NULL"
                ).fetchone()[0]
        except Exception:
            rows = []
            distinct_kinds = []
    else:
        # v0 archive
        from app import logbook_v0
        try:
            v0_conn = logbook_v0.open_archive(data_dir)
            try:
                v0_rows = logbook_v0.list_archive_events(
                    v0_conn, limit=limit,
                    kind_filter=kind_filter,
                    severity_filter=severity_filter,
                )
                rows = [{
                    "id": r["id"],
                    "ts": r["ts"],
                    "kind": r["kind"],
                    "signer_short": r["signer_short"],
                    "severity": r["severity"],
                    "classification": "v0",  # v0 chain didn't have classification
                    "anchor_batch_id": r["anchor_batch_id"],
                    "anchored": r["anchored"],
                    "payload_preview": r["payload_preview"],
                    "payload_full": r["payload_full"],
                } for r in v0_rows]
                stats = logbook_v0.archive_stats(v0_conn)
                total_events = stats["total_events"]
                anchored_count = stats["anchored"]
                distinct_kinds = stats["distinct_kinds"]
            finally:
                v0_conn.close()
        except FileNotFoundError:
            archive_error = "v0 archive not found"
        except Exception as e:
            archive_error = f"could not read v0 archive: {e}"

    ctx = _ctx()
    ctx.update({
        "request": request,
        "active_tab": "audit",
        "chain": chain,
        "archive_exists": archive_exists,
        "archive_error": archive_error,
        "migration_log": migration_log,
        "rows": rows,
        "distinct_kinds": distinct_kinds,
        "kind_filter": kind_filter,
        "severity_filter": severity_filter,
        "limit": limit,
        "total_events": total_events,
        "anchored_count": anchored_count,
    })
    response = templates.TemplateResponse(request, "audit.html", ctx)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@app.get("/library/{artifact_id}", response_class=HTMLResponse)
async def library_artifact_view(request: Request, artifact_id: str):
    """View a single artifact in the reader pane.

    home1e: explicit no-cache headers so the operator never sees a stale
    template from a previous build. Library viewer logic has shifted across
    builds and cached HTML in the browser caused the home1d preview-only
    behavior the operator reported.
    """
    from app import library as _lib
    art = _lib.get_artifact(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="artifact not found")
    manifest = _lib.read_manifest(artifact_id) or {}
    from app.version import VERSION as _VERSION
    ctx = _ctx()
    ctx.update({
        "request": request,
        "active_tab": "library",
        "artifact": art,
        "manifest": manifest,
        "app_version": _VERSION,
    })
    response = templates.TemplateResponse(request, "library_reader.html", ctx)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/library/{artifact_id}/content")
async def library_artifact_content(artifact_id: str, request: Request):
    """Serve artifact content.

    home1v: media artifacts (image/video/audio) are content-addressed
    blobs served via a RANGE-AWARE streaming reader (206 Partial Content,
    Accept-Ranges: bytes, bounded chunks, never whole-file-in-memory).
    Documents are served from the zip as before (small, whole-read OK).

    The range path inherits the same library-PIN-gate + same-origin
    middleware as the non-range path (a Range header cannot bypass the
    gate). Path is built from the validated content hash only.
    """
    from app import library as _lib
    from app import blobstore
    from fastapi.responses import Response, StreamingResponse

    # Resolve content type from filename extension (shared map)
    def _ctype_for(fn: str) -> str:
        ext = fn.lower().rsplit(".", 1)[-1] if "." in fn else ""
        return {
            "md": "text/markdown; charset=utf-8", "markdown": "text/markdown; charset=utf-8",
            "txt": "text/plain; charset=utf-8", "html": "text/html; charset=utf-8",
            "htm": "text/html; charset=utf-8", "pdf": "application/pdf",
            "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
            "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml",
            "mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime",
            "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "ogg": "audio/ogg",
            "glb": "model/gltf-binary", "gltf": "model/gltf+json", "json": "application/json",
            "csv": "text/csv; charset=utf-8", "tsv": "text/tab-separated-values; charset=utf-8",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xls": "application/vnd.ms-excel",
            "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "ppt": "application/vnd.ms-powerpoint", "key": "application/vnd.apple.keynote",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "doc": "application/msword",
        }.get(ext, "application/octet-stream")

    # --- Media: range-streaming path ---
    info = _lib.get_media_blob_info(artifact_id)
    if info is not None:
        if info["integrity"] == "absent" or info["size"] == 0:
            raise HTTPException(status_code=404, detail="media blob not present")
        from pathlib import Path as _Path
        if info.get("encrypted"):
            reader = blobstore.EncryptedBlobReader(path=_Path(info["blob_path"]))
        else:
            reader = blobstore.BlobReader(path=_Path(info["blob_path"]))
        total = info["size"]
        filename = info["content_filename"]
        ctype = _ctype_for(filename)

        range_header = request.headers.get("range")
        if range_header:
            # Parse "bytes=START-END" (END optional)
            import re as _re
            m = _re.match(r"bytes=(\d+)-(\d*)", range_header.strip())
            if not m:
                raise HTTPException(status_code=416, detail="invalid range")
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else total - 1
            if start >= total or end >= total or start > end:
                return Response(
                    status_code=416,
                    headers={"Content-Range": f"bytes */{total}"},
                )
            length = end - start + 1
            return StreamingResponse(
                reader.stream_range(start, end),
                status_code=206,
                media_type=ctype,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{total}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(length),
                    "Content-Disposition": f'inline; filename="{filename}"',
                    "Cache-Control": "private, no-store",
                },
            )
        # No range: stream the whole blob in chunks (still not whole-in-mem)
        return StreamingResponse(
            reader.stream_all(),
            media_type=ctype,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(total),
                "Content-Disposition": f'inline; filename="{filename}"',
                "Cache-Control": "private, no-store",
            },
        )

    # --- Document: whole-read from zip (unchanged) ---
    result = _lib.read_content_bytes(artifact_id)
    if result is None:
        raise HTTPException(status_code=404, detail="content not found")
    file_bytes, filename = result
    ctype = _ctype_for(filename)
    return Response(
        content=file_bytes,
        media_type=ctype,
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@app.post("/api/library/ingest")
async def api_library_ingest(request: Request):
    """Ingest a file into the Library.

    Accepts multipart/form-data with:
      file: the file to ingest (required)
      title: optional title override
      kind: optional kind override
      tags: optional comma-separated tags

    home1g: explicit 3 GB size cap. Anything beyond that pushes browser
    memory limits during multipart upload — the file gets read entirely
    into RAM. For larger files, chunked upload would be needed (Sprint 3).
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib

    MAX_INGEST_BYTES = 128 * 1024 * 1024 * 1024  # homev1l: 128 GB — operator range: 40-min movie, 3-hour film, 12-hour streamer session. Compression exists so people USE it; the cap only stops runaway writes, never legitimate work.

    # Check Content-Length header early — reject huge uploads before reading
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_INGEST_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"file too large (max {MAX_INGEST_BYTES // (1024*1024*1024)} GB)",
                )
        except ValueError:
            pass

    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "filename"):
        raise HTTPException(status_code=400, detail="file required")

    filename = upload.filename or "untitled"
    file_bytes = await upload.read()
    if len(file_bytes) == 0:
        raise HTTPException(status_code=400, detail="empty file")
    if len(file_bytes) > MAX_INGEST_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"file too large (max {MAX_INGEST_BYTES // (1024*1024*1024)} GB)",
        )

    title = (form.get("title") or "").strip() or None
    kind = (form.get("kind") or "").strip() or None
    tags_raw = (form.get("tags") or "").strip()
    tags = [t.strip() for t in tags_raw.split(",") if t.strip()] if tags_raw else []

    art = _lib.ingest_file(
        file_bytes=file_bytes,
        filename=filename,
        title=title,
        kind=kind,
        tags=tags,
        origin="ingest",
    )

    # Emit chain event if session unlocked
    chain_event_id = None
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            chain_event_id = ops_chain.emit("library_artifact/v1", {
                "artifact_id": art.id,
                "title": art.title,
                "kind": art.kind,
                "tags": art.tags,
                "size_bytes": art.size_bytes,
                "origin": art.origin,
            })
            # Update index with the chain event id
            with _lib.connect() as conn:
                conn.execute(
                    "UPDATE library_artifacts SET chain_event_id = ? WHERE id = ?",
                    (chain_event_id, art.id),
                )
                conn.commit()
    except Exception as e:
        db.log_event("library", "warn", f"chain emit failed for {art.id}: {e}")

    return {
        "ok": True,
        "artifact_id": art.id,
        "title": art.title,
        "kind": art.kind,
        "size_bytes": art.size_bytes,
        "chain_event_id": chain_event_id,
    }


@app.post("/api/library/export_bundle")
async def api_library_export_bundle(request: Request, payload: dict = Body(...)):
    """home1d: download a bundle zip containing the selected artifacts.

    POST body: {"artifact_ids": ["abc", "def", ...]}

    Returns the bundle as application/zip with a filename suggestion.
    Emits library_export/v1 to the chain for audit trail.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib

    ids = payload.get("artifact_ids")
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="artifact_ids must be a non-empty list")

    result = _lib.export_bundle([str(i) for i in ids])
    if result is None:
        raise HTTPException(status_code=404, detail="no valid artifacts found")
    bundle_bytes, filename = result

    # Chain emit
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            ops_chain.emit("library_export/v1", {
                "artifact_count": len(ids),
                "bundle_filename": filename,
                "bundle_size_bytes": len(bundle_bytes),
                "artifact_ids_sample": ids[:10],
            })
    except Exception:
        pass

    from fastapi.responses import Response as _Response
    return _Response(
        content=bundle_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/library/import_bundle")
async def api_library_import_bundle(request: Request):
    """home1e: import a bundle zip (round-trip pair to export_bundle).

    Accepts multipart upload with field name 'bundle'. Returns JSON with
    counts of imported, skipped (already present), and failed entries.
    Emits one library_import/v1 chain event summarizing the operation.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib

    form = await request.form()
    upload = form.get("bundle")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(status_code=400, detail="bundle file required (form field 'bundle')")

    try:
        bundle_bytes = await upload.read()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"could not read upload: {e}")

    if not bundle_bytes:
        raise HTTPException(status_code=400, detail="bundle is empty")

    # Size guard — bundles over 500MB are suspicious in this context
    if len(bundle_bytes) > 500 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="bundle too large (max 500MB)")

    result = _lib.import_bundle(bundle_bytes)

    # Chain emit summary
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            ops_chain.emit("library_import/v1", {
                "imported_count": len(result["imported"]),
                "skipped_count": len(result["skipped"]),
                "failed_count": len(result["failed"]),
                "bundle_size_bytes": len(bundle_bytes),
                "imported_ids_sample": result["imported"][:10],
            })
    except Exception:
        pass

    return result



@app.post("/api/library/bulk_delete")
async def api_library_bulk_delete(request: Request, payload: dict = Body(...)):
    """home1d: delete multiple artifacts in one call.

    POST body: {"artifact_ids": ["abc123", "def456", ...]}

    Returns: {"ok": True, "deleted": N, "failed": [...ids...]}
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib

    ids = payload.get("artifact_ids")
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="artifact_ids must be a non-empty list")

    deleted_count = 0
    failed: list[str] = []
    deleted_titles: list[str] = []
    for art_id in ids:
        try:
            art = _lib.get_artifact(art_id)
            if not art:
                failed.append(art_id)
                continue
            ok = _lib.delete_artifact(art_id)
            if ok:
                deleted_count += 1
                deleted_titles.append(art.title)
            else:
                failed.append(art_id)
        except Exception:
            failed.append(art_id)

    # Single chain event for the bulk action (audit trail)
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            ops_chain.emit("library_artifact/v1", {
                "action": "bulk_delete",
                "deleted_count": deleted_count,
                "titles_sample": deleted_titles[:10],
                "failed_count": len(failed),
            })
    except Exception:
        pass

    return {"ok": True, "deleted": deleted_count, "failed": failed}



async def api_library_delete(request: Request, artifact_id: str):
    """Delete an artifact. Requires same-origin.

    Future: room:library PIN gate (when room:library PIN is shipped).
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib

    art = _lib.get_artifact(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="not found")

    deleted = _lib.delete_artifact(artifact_id)
    if deleted:
        try:
            from app import ops_chain
            if ops_chain.is_unlocked():
                ops_chain.emit("library_artifact/v1", {
                    "action": "delete",
                    "artifact_id": artifact_id,
                    "title": art.title,
                })
        except Exception:
            pass
    return {"ok": deleted}


@app.get("/api/library/stats")
async def api_library_stats():
    from app import library as _lib
    return _lib.stats()


@app.get("/api/library/search")
async def api_library_search(q: str = "", limit: int = 50):
    """Full-text-ish search across the Library.

    home1b: AND-semantics across title, summary, and tags.
    """
    from app import library as _lib
    if not q.strip():
        return {"query": q, "results": [], "count": 0}
    results = _lib.search_artifacts(q, limit=limit)
    return {
        "query": q,
        "count": len(results),
        "results": [
            {
                "id": r.id,
                "title": r.title,
                "kind": r.kind,
                "tags": r.tags,
                "summary": r.summary[:200],
                "size_bytes": r.size_bytes,
                "ingested_at": r.ingested_at,
            }
            for r in results
        ],
    }


@app.get("/api/library/tags")
async def api_library_tags():
    """All distinct tags with usage counts."""
    from app import library as _lib
    return {"tags": [{"name": t, "count": c} for t, c in _lib.all_tags()]}


@app.patch("/api/library/{artifact_id}/content")
async def api_library_update_content(
    request: Request,
    artifact_id: str,
    payload: dict = Body(...),
):
    """home1d/home2o: edit a text artifact -- now VERSIONED + witnessed.

    The prior version is preserved (recoverable via the versions endpoint),
    the edit is recorded in the manifest's version_history, and a
    library_edit/v1 event is emitted. No more silent overwrites.

    POST body: {"content": "<new text>", "note": "<optional edit note>"}
    Returns: {"ok": True, "version": N, "prev_sha256": ..., "new_sha256": ...}
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib

    new_content = payload.get("content")
    if not isinstance(new_content, str):
        raise HTTPException(status_code=400, detail="content must be a string")

    content_bytes = new_content.encode("utf-8")
    result = _lib.edit_artifact(artifact_id, content_bytes,
                                note=payload.get("note", ""))
    if result is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "edit failed"))
    return {"ok": True, "new_size_bytes": len(content_bytes), **result}


@app.get("/api/library/{artifact_id}/versions")
async def api_library_versions(artifact_id: str, request: Request):
    """home2o: an artifact's edit history (versioned + witnessed)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib
    return {"ok": True, "versions": _lib.list_versions(artifact_id)}


@app.get("/library/{artifact_id}/versions/{version}/content")
async def library_version_content(artifact_id: str, version: int, request: Request):
    """home2o: read a PRIOR version's content (originals never lost)."""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib
    result = _lib.read_version(artifact_id, version)
    if result is None:
        raise HTTPException(status_code=404, detail="version not found")
    content_bytes, filename = result
    from fastapi.responses import Response as _Resp
    return _Resp(content=content_bytes, media_type="application/octet-stream",
                 headers={"Content-Disposition": f'inline; filename="{filename}"'})


@app.patch("/api/library/{artifact_id}/_content_unused")
async def _api_library_update_content_legacy(
    request: Request,
    artifact_id: str,
    payload: dict = Body(...),
):
    """superseded by the versioned PATCH above (home2o)."""
    raise HTTPException(status_code=410, detail="use the versioned edit path")


@app.post("/api/library/{artifact_id}/replace_content")
async def api_library_replace_content(
    request: Request,
    artifact_id: str,
):
    """home1g: replace artifact content with an uploaded binary file.

    Working-document FULL expansion: for binary content (docx, xlsx, pptx,
    images, etc.) operator downloads the file, edits externally, then
    uploads the modified file via this endpoint. The artifact's zip is
    atomically rewritten with the new content; manifest filename and kind
    are preserved by default but content_filename can be changed if the
    operator's edit changes the extension (e.g. .doc -> .docx).

    Accepts multipart/form-data:
      file: the modified content file (required)
      preserve_filename: if "true" (default), keep manifest.content_filename
                         even if upload has a different name. If "false",
                         update content_filename to the upload's name.

    Returns: {"ok": True, "new_size_bytes": N, "content_filename": "..."}

    Atomic via update_content_binary which uses temp-then-rename on the zip.
    """
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib

    MAX_BYTES = 128 * 1024 * 1024 * 1024  # match ingest cap (homev1l: 128GB)
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_BYTES:
                raise HTTPException(status_code=413, detail="file too large")
        except ValueError:
            pass

    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "filename"):
        raise HTTPException(status_code=400, detail="file field required")

    file_bytes = await upload.read()
    if len(file_bytes) == 0:
        raise HTTPException(status_code=400, detail="empty file")
    if len(file_bytes) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="file too large")

    preserve = (form.get("preserve_filename") or "true").lower() != "false"
    new_filename = None if preserve else (upload.filename or None)

    result = _lib.update_content_binary(artifact_id, file_bytes, new_filename=new_filename)
    if result is None:
        raise HTTPException(status_code=404, detail="artifact not found")

    # Chain emit
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            ops_chain.emit("library_artifact/v1", {
                "action": "replace_content",
                "artifact_id": artifact_id,
                "new_size_bytes": result["new_size_bytes"],
                "content_filename": result["content_filename"],
            })
    except Exception:
        pass

    return {"ok": True, **result}



async def api_library_update_tags(
    request: Request,
    artifact_id: str,
    payload: dict = Body(...),
):
    """Update an artifact's tags. POST body: {"tags": ["alpha", "beta"]}"""
    if not _is_same_origin(request):
        raise HTTPException(status_code=403, detail="same-origin only")
    from app import library as _lib

    tags = payload.get("tags")
    if not isinstance(tags, list):
        raise HTTPException(status_code=400, detail="tags must be a list")

    ok = _lib.update_tags(artifact_id, [str(t) for t in tags])
    if not ok:
        raise HTTPException(status_code=404, detail="not found")

    # Chain-emit the tag change as an audit trail
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            ops_chain.emit("library_artifact/v1", {
                "action": "retag",
                "artifact_id": artifact_id,
                "tags": tags,
            })
    except Exception:
        pass
    return {"ok": True, "tags": tags}


@app.get("/partials/library_tile", response_class=HTMLResponse)
async def partial_library_tile(request: Request):
    from app import library as _lib
    stats = _lib.stats()
    return templates.TemplateResponse(request, "_library_tile.html", {
        "request": request,
        "stats": stats,
    })


@app.middleware("http")
async def _office_browser_gate(request: Request, call_next):
    """home0g: gate browser access to LLM Ops UI behind the room:office PIN.

    Layer 1 of the two-tier auth model.  Anyone with browser access to
    127.0.0.1 cannot see Paulie data, projects, secrets etc. without the
    room:office PIN.

    Bypass list (path prefixes):
      /login                         the login page itself
      /api/office/unlock             POST PIN here
      /api/office/lock               clear session
      /api/office/status             check auth state (no leaking)
      /static/                       CSS/JS for login + dashboard
      /api/comms/gateway/receive     public peer-to-peer endpoint
      /api/boot_id                   liveness probe
      /api/version                   build identification (safe)
      /api/preflight                 install state (used by login page)
      /favicon.ico                   browser convenience

    All other routes require a valid signed cookie.  Missing/expired/
    tampered cookies on GET HTML routes -> 302 redirect to /login.
    Missing/expired/tampered on API routes -> 401 JSON.

    home0g escape hatch: if no room:office PIN has been set yet (fresh
    install pre-ceremony), the gate is OPEN.  This avoids locking the
    operator out of their own install before they've had a chance to
    configure the PIN.  Once the PIN is set, the gate engages.
    """
    from app import office_session as _osess

    path = request.url.path

    BYPASS_PREFIXES = (
        "/login",
        "/api/office/unlock",
        "/api/office/lock",
        "/api/office/status",
        "/static/",
        "/api/comms/gateway/receive",
        "/api/boot_id",
        "/api/version",
        "/api/preflight",
        "/favicon.ico",
    )

    if any(path == p or path.startswith(p) for p in BYPASS_PREFIXES):
        return await call_next(request)

    # Check whether room:office PIN has been set yet.
    # No PIN set -> gate open (fresh install) BUT we surface this state
    # via a response header so the dashboard can show an operator banner.
    # home0h: the home0g install left some operators in fail-open mode
    # without realizing it. The banner makes the state legible.
    from app import pin as _pin
    try:
        with db.connect() as conn:
            office_pin_set = _pin.is_set(conn, "room:office")
    except Exception:
        # If we can't check, fail open (don't lock operator out on DB issues)
        office_pin_set = False

    if not office_pin_set:
        response = await call_next(request)
        try:
            response.headers["X-Home-Office-Gate"] = "open-no-pin-configured"
        except Exception:
            pass
        return response

    # PIN is set — require a valid cookie
    if _osess.is_authenticated(request):
        return await call_next(request)

    # Not authenticated.  Decide redirect vs JSON based on what's being asked for.
    is_html = "text/html" in (request.headers.get("accept") or "")
    is_api = path.startswith("/api/")

    if is_api:
        return JSONResponse(
            {"detail": "office session required", "redirect": "/login"},
            status_code=401,
        )
    if is_html or request.method == "GET":
        return RedirectResponse(url="/login", status_code=302)
    return JSONResponse(
        {"detail": "office session required"}, status_code=401,
    )


@app.middleware("http")
async def _office_pin_gate(request: Request, call_next):
    """Block destructive endpoints unless session unlocked AND room:office PIN supplied.

    Non-destructive routes pass through unchanged.  This is in addition to the
    same-origin checks already present on those routes.
    """
    if request.url.path in _OFFICE_PIN_GATED_PATHS and request.method != "GET":
        from app import ops_chain
        from app import pin as _pin

        if not ops_chain.is_unlocked():
            return JSONResponse(
                {"detail": "session locked"}, status_code=401
            )
        room_pin = request.headers.get("x-room-pin", "")
        if not room_pin:
            return JSONResponse(
                {"detail": "room:office PIN required (X-Room-Pin header)"},
                status_code=401,
            )
        with db.connect() as conn:
            if not _pin.is_set(conn, "room:office"):
                return JSONResponse(
                    {"detail": "room:office PIN not configured"},
                    status_code=409,
                )
            try:
                _pin.verify_pin(conn, "room:office", room_pin)
            except _pin.PinError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=401)
    return await call_next(request)
