"""
v21-demo -- Demo mode enforcement.

When DEMO_MODE=1 is set in env at startup, this module's restrictions take
effect. The demo process is a hardened, read-only window onto the data the
main process produces.

Single source of truth for:
  - which routes are allowed in demo
  - which nav items are visible
  - whether to hide dollar amounts
  - whether background tasks should run
  - whether LLM calls should be stubbed
  - the page banner text

Threat model: demo is reachable from the public internet (via Cloudflare
Tunnel + Cloudflare Access password gate). Assume an attacker has gotten
through CF Access and is probing endpoints. Demo must NOT be able to:
  - write to the database (SQLite opened read-only)
  - call LLMs (stubbed)
  - trigger background tasks
  - access Settings, Sandbox, Sales, Media, Projects
  - reach the KILL/PWR endpoints
"""
from __future__ import annotations

import os


def is_demo() -> bool:
    """True if DEMO_MODE env var is set to truthy value."""
    val = os.environ.get("DEMO_MODE", "").strip().lower()
    return val in ("1", "true", "yes", "on")


# v21-demo-a: demo branding (shown only when DEMO_MODE is on)
DEMO_PRODUCT_NAME = "TradeOps"
DEMO_PRODUCT_PARENT = "Foundry"
DEMO_PAGE_TITLE = "TradeOps Demo by Foundry"
DEMO_BRAND_HEADER = "TRADEOPS // by FOUNDRY"
DEMO_TAGLINE = "Multi-agent market intelligence -- AI strategy, live research, paper portfolios."


# Pages visible in demo nav. Anything not in this list is hidden.
# Order matters - this defines nav order in demo.
DEMO_VISIBLE_TABS = {
    "dashboard", "research", "vc", "paul", "paulie", "arby", "messages",
}


# GET endpoints allowed in demo. Allowlist, not blocklist (deny-by-default).
# All POST/PUT/DELETE are blocked regardless.
DEMO_ALLOWED_GET_PATHS = {
    # Pages
    "/", "/dashboard", "/research", "/vc", "/paul", "/paulie", "/arby",
    "/messages", "/login",
    # Static
    "/static",  # prefix match
    "/favicon.ico",
    # Read-only API endpoints
    "/api/stats", "/api/heartbeat",
    # Research
    "/api/research/stock/quote", "/api/research/stock/chart",
    "/api/research/stock/fundamentals",
    "/api/research/crypto/quote", "/api/research/crypto/chart",
    "/api/research/crypto/top",
    "/api/research/fred/series", "/api/research/fred/catalog",
    "/api/research/news/items", "/api/research/news/feeds",
    "/api/research/polymarket_trending", "/api/research/whales",
    "/api/research/dex_volume", "/api/research/earnings",
    "/api/research/earnings_batch",
    # DEX (read-only)
    "/api/dex/chains", "/api/dex/pools", "/api/dex/pool",
    "/api/dex/gas", "/api/dex/spread",
    # VC (read-only)
    "/api/vc/stats", "/api/vc/sectors", "/api/vc/companies",
    "/api/vc/sector_velocity", "/api/vc/sector",
    # Arena read-only
    "/api/arena/accounts", "/api/arena",  # prefix match for /api/arena/{id}/...
    "/api/arena/strategies",  # prefix match
    # Opportunities
    "/api/opportunities/list", "/api/opportunities/track_record",
    # Messages
    "/api/messages/brief", "/api/messages/unread_count",
    "/api/watchlist/items", "/api/watchlist/alerts",
    # EOD
    "/api/eod/today", "/api/eod/by_date", "/api/eod/list",
    # Polymarket
    "/api/polymarket/snapshot",
}


# Prefix-matched paths (for endpoint families like /api/arena/<id>/picks)
DEMO_ALLOWED_GET_PREFIXES = (
    "/static/",
    "/api/arena/",  # all /api/arena/<id>/... read-only sub-paths
)


def is_allowed_get_path(path: str) -> bool:
    """Return True if this GET path is allowed in demo mode."""
    if path in DEMO_ALLOWED_GET_PATHS:
        return True
    return any(path.startswith(p) for p in DEMO_ALLOWED_GET_PREFIXES)


# Banner shown at top of every page in demo mode
DEMO_BANNER_TEXT = "ALPHA DEMO -- read-only view, all changes disabled"


# Dollar handling: which numbers to scrub
HIDE_ACCOUNT_VALUES = True   # hide Paul/Paulie cash, $ P&L; show only % ROI
HIDE_OPPORTUNITY_DOLLARS = True  # hide Arbie $ profit estimates, keep bps
KEEP_VC_DOLLARS = True       # VC funding rounds are public (SEC/TC), keep
KEEP_DEX_GAS_DOLLARS = True  # gas costs are public market data, keep


def scrub_account_dollars(account_data: dict) -> dict:
    """Replace dollar fields in an arena_accounts row/payload with None."""
    if not is_demo() or not HIDE_ACCOUNT_VALUES:
        return account_data
    if not isinstance(account_data, dict):
        return account_data
    scrubbed = dict(account_data)
    for k in ("current_value", "cash", "in_positions", "unrealized_pnl",
              "realized_pnl", "starting_bankroll", "daily_pnl",
              "monthly_pnl", "alltime_pnl"):
        if k in scrubbed:
            scrubbed[k] = None
    return scrubbed


def scrub_pick_dollars(pick: dict) -> dict:
    """Replace dollar fields in a pick with None, keep % movement."""
    if not is_demo() or not HIDE_ACCOUNT_VALUES:
        return pick
    if not isinstance(pick, dict):
        return pick
    scrubbed = dict(pick)
    for k in ("stake", "pnl", "mark_pnl", "current_value"):
        if k in scrubbed:
            scrubbed[k] = None
    return scrubbed


def scrub_opportunity_dollars(opp: dict) -> dict:
    """Replace dollar fields in opportunity entries."""
    if not is_demo() or not HIDE_OPPORTUNITY_DOLLARS:
        return opp
    if not isinstance(opp, dict):
        return opp
    scrubbed = dict(opp)
    for k in ("gas_cost_usd", "assumed_size_usd", "gross_profit_usd",
              "net_profit_usd", "total_net_profit_usd"):
        if k in scrubbed:
            scrubbed[k] = None
    return scrubbed


# What the client should be told about LLM calls
LLM_STUB_RESPONSE = {
    "ok": False,
    "error": "LLM calls disabled in demo mode",
    "demo": True,
}
