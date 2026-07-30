"""
Polymarket integration.

Two data feeds:
  1. Top active markets sorted by 24h volume
  2. Top-100 traders leaderboard (30d) + their recent positions

Alerts:
  - 1-hour price move >= 10% on any market (configurable via env)
  - "Collaboration" alert: 3+ top-100 traders converged on the same side of
    one market in the last 24 hours -> CRITICAL severity

All read-only. No auth required for the public Gamma API.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any

import httpx
import logging
from app.net import guarded_async_client, guarded_client

_log = logging.getLogger("hom3.polymarket")
_airgap_logged = False

from app.config import settings


# ---- API endpoints ----
GAMMA_BASE = "https://gamma-api.polymarket.com"
DATA_BASE = "https://data-api.polymarket.com"

# ---- Cache + display tunables ----
# v16 tuning: bumped from 60s -> 180s. Reduces routine API hits 3x.
# Strategy scoring still uses force=True to bypass when needed.
MARKETS_CACHE_TTL = 180.0
LEADERBOARD_CACHE_TTL = 3600.0    # 1 hour, per spec
TOP_TRADER_COUNT = 100
TOP_MARKETS_DISPLAYED = 25

# ---- Prediction-market alert tunables (asymmetric upside strategy) ----
# Higher threshold = less noise. These are NOT the arbitrage thresholds (see below).
PRICE_MOVE_WINDOW_HOURS = 1
PRICE_MOVE_ALERT_PCT = 20.0       # 20% in 1h = critical, 12%+ = warn
COLLAB_MIN_TRADERS = 3            # how many top traders must converge to fire collab alert
COLLAB_WINDOW_HOURS = 24

# ---- Arbitrage detection tunables (deterministic, low-risk strategy) ----
# Tighter window, lower threshold = catches real mispricings.
ARB_MOVE_WINDOW_HOURS = 8
ARB_MOVE_ALERT_PCT = 0.5          # 0.5% in 8h is meaningful for arb purposes


# =============================================================================
# Data shapes
# =============================================================================

@dataclass
class PolyMarket:
    market_id: str          # condition_id or slug
    slug: str
    question: str
    yes_price: float        # 0..1
    no_price: float         # 0..1
    volume_24h: float
    volume_total: float
    liquidity: float
    end_date: str           # ISO
    end_dt: datetime | None
    category: str
    url: str
    # 1h tracking
    yes_price_1h_ago: float | None = None
    move_pct_1h: float = 0.0
    # implied prob & arb check
    sum_pct: float = 0.0    # yes+no, should be ~100; >100 = lay-both arb
    arb_edge_pct: float = 0.0
    # severity
    severity: str = "normal"
    # v22: closed/resolved state fields (used by per-market lookup)
    is_closed: bool = False
    resolved_outcome: str = ""  # 'yes', 'no', or '' if not resolved


@dataclass
class TopTrader:
    address: str
    name: str | None
    pnl_30d: float
    volume_30d: float


@dataclass
class CollabAlert:
    market_slug: str
    market_question: str
    side: str               # "YES" or "NO"
    trader_count: int
    traders: list[str]      # addresses
    detected_at: float


@dataclass
class PolySnapshot:
    ts: float
    markets: list[PolyMarket] = field(default_factory=list)
    top_movers: list[PolyMarket] = field(default_factory=list)
    arb_opportunities: list[PolyMarket] = field(default_factory=list)
    collab_alerts: list[CollabAlert] = field(default_factory=list)
    leaderboard: list[TopTrader] = field(default_factory=list)
    api_status: str = "unknown"
    leaderboard_status: str = "unknown"


# =============================================================================
# HTTP helpers
# =============================================================================

async def _get_json(client: httpx.AsyncClient, url: str, params: dict | None = None) -> Any | None:
    try:
        r = await client.get(url, params=params or {}, timeout=15.0)
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:
        return None


# =============================================================================
# Markets feed
# =============================================================================

async def fetch_top_markets(client: httpx.AsyncClient, limit: int = 50) -> list[PolyMarket]:
    """Pull active markets sorted by 24h volume from Gamma."""
    # The Gamma API supports filtering: active=true, closed=false, sort by volume
    params = {
        "limit": limit,
        "active": "true",
        "closed": "false",
        "order": "volume24hr",
        "ascending": "false",
    }
    data = await _get_json(client, f"{GAMMA_BASE}/markets", params=params)
    if not data or not isinstance(data, list):
        return []

    out: list[PolyMarket] = []
    for m in data:
        try:
            # Gamma returns prices as strings sometimes
            outcome_prices = m.get("outcomePrices")
            if isinstance(outcome_prices, str):
                # JSON-encoded string list
                import json
                try:
                    outcome_prices = json.loads(outcome_prices)
                except Exception:
                    outcome_prices = []
            if not isinstance(outcome_prices, list) or len(outcome_prices) < 2:
                continue

            yes_price = float(outcome_prices[0]) if outcome_prices[0] else 0.0
            no_price = float(outcome_prices[1]) if outcome_prices[1] else 0.0
            sum_pct = (yes_price + no_price) * 100

            end_iso = m.get("endDate") or m.get("endDateIso") or ""
            end_dt = None
            if end_iso:
                try:
                    end_dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
                except Exception:
                    end_dt = None

            arb_edge = max(sum_pct - 100.0, 0.0)

            mkt = PolyMarket(
                market_id=str(m.get("conditionId") or m.get("id") or ""),
                slug=str(m.get("slug", "")),
                question=str(m.get("question", ""))[:200],
                yes_price=yes_price,
                no_price=no_price,
                volume_24h=float(m.get("volume24hr", 0) or 0),
                volume_total=float(m.get("volume", 0) or 0),
                liquidity=float(m.get("liquidity", 0) or 0),
                end_date=end_iso,
                end_dt=end_dt,
                category=str(m.get("category", "") or ""),
                url=f"https://polymarket.com/event/{m.get('slug', '')}",
                sum_pct=sum_pct,
                arb_edge_pct=arb_edge,
            )
            out.append(mkt)
        except (ValueError, TypeError, KeyError):
            continue

    return out


# =============================================================================
# v22: Per-market lookup -- for picks on markets that fall off the top-50
# snapshot (long-tail positions, markets near resolution, etc).
# Gamma API supports slug-filter queries; we use that plus a settled-market
# fallback (closed=true) so resolved markets remain queryable.
# =============================================================================

async def fetch_market_by_slug(client: httpx.AsyncClient, slug: str) -> PolyMarket | None:
    """Look up one market by slug. v22b: Three endpoint strategies tried
    in order because Gamma's slug-query support is inconsistent:

    Strategy 1: GET /markets?slug={slug} -- works for some markets
    Strategy 2: GET /markets/slug/{slug} -- per-slug endpoint
    Strategy 3: Paginated /markets + client-side slug match (slowest but
                definitely works for any slug Gamma still indexes)

    Returns None only if all three strategies fail. Sets is_closed and
    resolved_outcome fields on the returned PolyMarket where applicable.
    """
    if not slug:
        return None

    slug_lc = slug.lower()

    # Strategy 1: slug as query parameter
    for closed_flag in ("false", "true"):
        params = {"slug": slug, "closed": closed_flag, "limit": 5}
        data = await _get_json(client, f"{GAMMA_BASE}/markets", params=params)
        if data and isinstance(data, list):
            for m in data:
                if str(m.get("slug", "")).lower() == slug_lc:
                    parsed = _parse_market_from_json(m, closed_via_flag=(closed_flag == "true"))
                    if parsed:
                        return parsed

    # Strategy 2: per-slug endpoint
    try:
        r = await client.get(f"{GAMMA_BASE}/markets/slug/{slug}", timeout=15.0)
        if r.status_code == 200:
            m = r.json()
            if isinstance(m, dict) and m.get("slug"):
                parsed = _parse_market_from_json(m, closed_via_flag=bool(m.get("closed", False)))
                if parsed:
                    return parsed
    except Exception:
        pass

    # Strategy 3: paginated client-side search. Closed first because most
    # "missing from snapshot" picks are near-resolution or recently closed.
    for closed_flag in ("true", "false"):
        offset = 0
        page_size = 100
        for _page in range(10):  # max 1000 markets scanned (safety cap)
            params = {
                "closed": closed_flag,
                "limit": page_size,
                "offset": offset,
                "order": "endDate",
                "ascending": "false",
            }
            data = await _get_json(client, f"{GAMMA_BASE}/markets", params=params)
            if not data or not isinstance(data, list) or len(data) == 0:
                break
            for m in data:
                if str(m.get("slug", "")).lower() == slug_lc:
                    parsed = _parse_market_from_json(m, closed_via_flag=(closed_flag == "true"))
                    if parsed:
                        return parsed
            if len(data) < page_size:
                break  # last page
            offset += page_size

    return None


def _parse_market_from_json(m: dict, closed_via_flag: bool = False) -> PolyMarket | None:
    """v22b: Shared parser for Gamma market JSON. Returns None if unparseable.
    Extracted from fetch_market_by_slug so all three strategies use identical
    parsing + closed/outcome detection."""
    try:
        outcome_prices = m.get("outcomePrices")
        if isinstance(outcome_prices, str):
            import json
            try:
                outcome_prices = json.loads(outcome_prices)
            except Exception:
                outcome_prices = []
        if not isinstance(outcome_prices, list) or len(outcome_prices) < 2:
            return None
        yes_price = float(outcome_prices[0]) if outcome_prices[0] else 0.0
        no_price = float(outcome_prices[1]) if outcome_prices[1] else 0.0
        end_iso = m.get("endDate") or m.get("endDateIso") or ""
        end_dt = None
        if end_iso:
            try:
                end_dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
            except Exception:
                end_dt = None
        closed_via_field = bool(m.get("closed", False))
        is_closed = closed_via_flag or closed_via_field
        resolved_outcome = ""
        if is_closed:
            if yes_price >= 0.99 and no_price <= 0.01:
                resolved_outcome = "yes"
            elif no_price >= 0.99 and yes_price <= 0.01:
                resolved_outcome = "no"
            else:
                outcome_field = str(m.get("outcome", "") or "").lower()
                if outcome_field in ("yes", "no"):
                    resolved_outcome = outcome_field
        return PolyMarket(
            market_id=str(m.get("conditionId") or m.get("id") or ""),
            slug=str(m.get("slug", "")),
            question=str(m.get("question", ""))[:200],
            yes_price=yes_price,
            no_price=no_price,
            volume_24h=float(m.get("volume24hr", 0) or 0),
            volume_total=float(m.get("volume", 0) or 0),
            liquidity=float(m.get("liquidity", 0) or 0),
            end_date=end_iso,
            end_dt=end_dt,
            category=str(m.get("category", "") or ""),
            url=f"https://polymarket.com/event/{m.get('slug', '')}",
            sum_pct=(yes_price + no_price) * 100,
            arb_edge_pct=max((yes_price + no_price) * 100 - 100.0, 0.0),
            is_closed=is_closed,
            resolved_outcome=resolved_outcome,
        )
    except (ValueError, TypeError, KeyError):
        return None


async def get_market_by_slug(slug: str) -> PolyMarket | None:
    """Module-level helper. Bypasses snapshot cache; fetches a single market
    fresh from Gamma API. Tries active markets first, then closed markets."""
    async with guarded_async_client(timeout=15.0) as client:
        return await fetch_market_by_slug(client, slug)


# =============================================================================
# Leaderboard feed
# =============================================================================

async def fetch_leaderboard(client: httpx.AsyncClient, days: int = 30, limit: int = 100) -> list[TopTrader]:
    """Top traders by PnL over the window. Polymarket exposes this via the
    leaderboard API.

    home2f: the prior candidate endpoints (data-api/leaderboard?window=,
    gamma/leaderboards) were guesses that didn't match the live API -- which
    is why whale-follow never worked. Polymarket's current public
    leaderboard is lb-api.polymarket.com with rankType=PROFIT|VOLUME and a
    window (DAY/WEEK/MONTH/ALL). We request the MONTH profit board (the
    operator's "most profitable traders this month"). Falls back through the
    older shapes so a future change degrades rather than breaks.
    """
    window_map = {1: "DAY", 7: "WEEK", 30: "MONTH"}
    window = window_map.get(days, "MONTH")
    candidates = [
        # Current lb-api: profit leaderboard for the window
        f"https://lb-api.polymarket.com/leaderboard?rankType=PROFIT&window={window}&limit={limit}",
        f"https://lb-api.polymarket.com/leaderboard?rankType=PROFIT&period={window.lower()}&limit={limit}",
        # Legacy fallbacks (kept so a change degrades, not breaks)
        f"{DATA_BASE}/leaderboard?window={days}d&limit={limit}",
        f"{GAMMA_BASE}/leaderboards?period_days={days}&limit={limit}",
    ]
    for url in candidates:
        data = await _get_json(client, url)
        if not data:
            continue
        rows = None
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            for key in ("leaderboard", "users", "data", "results", "traders"):
                if key in data and isinstance(data[key], list):
                    rows = data[key]
                    break
        if not rows:
            continue
        traders = []
        for row in rows[:limit]:
            try:
                addr = str(row.get("proxyWallet") or row.get("address")
                           or row.get("wallet") or row.get("user") or "").lower()
                if not addr:
                    continue
                traders.append(TopTrader(
                    address=addr,
                    name=row.get("name") or row.get("username") or row.get("pseudonym"),
                    pnl_30d=float(row.get("profit") or row.get("pnl")
                                  or row.get("amount") or 0),
                    volume_30d=float(row.get("volume") or row.get("vol") or 0),
                ))
            except (TypeError, ValueError, KeyError):
                continue
        if traders:
            return traders
    return []


async def fetch_recent_trades_for_address(
    client: httpx.AsyncClient, address: str, hours: int = 24
) -> list[dict]:
    """Recent trades for one wallet. Used to find collaboration patterns."""
    candidates = [
        f"{DATA_BASE}/trades?user={address}&limit=50",
        f"{DATA_BASE}/activity?user={address}&limit=50",
    ]
    for url in candidates:
        data = await _get_json(client, url)
        if not data:
            continue
        rows = data if isinstance(data, list) else data.get("trades") or data.get("activity") or []
        if not isinstance(rows, list):
            continue
        cutoff = time.time() - hours * 3600
        out = []
        for row in rows:
            try:
                ts_raw = row.get("timestamp") or row.get("ts") or row.get("blockTimestamp")
                if not ts_raw:
                    continue
                ts = float(ts_raw) if str(ts_raw).isdigit() else \
                     datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).timestamp()
                if ts < cutoff:
                    continue
                out.append({
                    "market_slug": row.get("market") or row.get("slug") or row.get("marketSlug"),
                    "side": (row.get("outcome") or row.get("side") or "").upper(),
                    "size": float(row.get("size") or row.get("amount") or 0),
                    "ts": ts,
                })
            except (TypeError, ValueError, KeyError):
                continue
        if out:
            return out
    return []


# =============================================================================
# Collaboration detection -- core of the whale-tracker feature
# =============================================================================

async def detect_collaboration(
    client: httpx.AsyncClient,
    leaderboard: list[TopTrader],
    markets: list[PolyMarket],
) -> list[CollabAlert]:
    """For each top trader, fetch recent trades and find markets where 3+
    top traders all bet the same side within 24h."""
    if not leaderboard:
        return []

    # Limit to top 30 by volume to keep API hits reasonable
    sample = sorted(leaderboard, key=lambda t: t.volume_30d, reverse=True)[:30]
    market_lookup = {m.slug: m for m in markets}

    # Bucket: (slug, side) -> list of trader addresses
    bucket: dict[tuple[str, str], list[str]] = {}

    # Fetch trades concurrently with a small semaphore so we don't hammer
    sem = asyncio.Semaphore(5)

    async def collect(t: TopTrader):
        async with sem:
            trades = await fetch_recent_trades_for_address(client, t.address, hours=COLLAB_WINDOW_HOURS)
        for tr in trades:
            slug = tr.get("market_slug")
            side = tr.get("side")
            if not slug or side not in ("YES", "NO"):
                continue
            bucket.setdefault((slug, side), []).append(t.address)

    await asyncio.gather(*(collect(t) for t in sample), return_exceptions=True)

    # Filter to (market, side) where N+ unique traders converged
    alerts: list[CollabAlert] = []
    now = time.time()
    for (slug, side), addrs in bucket.items():
        unique = list(set(addrs))
        if len(unique) >= COLLAB_MIN_TRADERS:
            mkt = market_lookup.get(slug)
            alerts.append(CollabAlert(
                market_slug=slug,
                market_question=mkt.question if mkt else slug,
                side=side,
                trader_count=len(unique),
                traders=unique[:10],  # cap stored list
                detected_at=now,
            ))
    # Sort by trader count desc
    alerts.sort(key=lambda a: a.trader_count, reverse=True)
    return alerts


# =============================================================================
# Service
# =============================================================================

class PolymarketService:
    def __init__(self) -> None:
        self._snapshot: PolySnapshot | None = None
        self._lock = asyncio.Lock()
        # Price history per market for 1h move detection: slug -> [(ts, yes_price), ...]
        self._price_history: dict[str, list[tuple[float, float]]] = {}
        # Cached leaderboard (refreshed hourly)
        self._leaderboard: list[TopTrader] = []
        self._leaderboard_ts: float = 0.0
        self._leaderboard_status: str = "stale"

    async def get_market_by_slug(self, slug: str) -> PolyMarket | None:
        """v22: Per-market lookup, bypasses the snapshot cache. Used when a
        pick's market is no longer in the top-50 active snapshot (long-tail
        positions, near-resolution markets, closed markets). Delegates to the
        module-level fetcher with a fresh HTTP client."""
        async with guarded_async_client(timeout=15.0) as client:
            return await fetch_market_by_slug(client, slug)

    async def get_snapshot(self, force: bool = False) -> PolySnapshot:
        now = time.time()
        cached = self._snapshot
        if cached and not force and (now - cached.ts) < MARKETS_CACHE_TTL:
            return cached

        async with self._lock:
            if self._snapshot and not force \
               and (time.time() - self._snapshot.ts) < MARKETS_CACHE_TTL:
                return self._snapshot
            self._snapshot = await self._refresh()
            return self._snapshot

    async def _refresh(self) -> PolySnapshot:
        """Airgap/error-safe wrapper (hom3airgapfix1). A blocked or down data
        source degrades to a clean unavailable snapshot with ONE calm log
        line -- never an error-spam or an app-level exception."""
        global _airgap_logged
        from app import egress_guard
        try:
            return await self._refresh_inner()
        except egress_guard.EgressBlocked:
            if not _airgap_logged:
                _log.info("polymarket unavailable: airgap on")
                _airgap_logged = True
            snap = PolySnapshot(ts=time.time())
            snap.api_status = "airgap"
            if self._snapshot:
                snap.markets = self._snapshot.markets
                snap.top_movers = self._snapshot.top_movers
                snap.arb_opportunities = self._snapshot.arb_opportunities
            return snap
        except Exception as e:  # timeouts, rate limits, non-200s, parse errors
            _log.warning("polymarket fetch failed: %s", e.__class__.__name__)
            snap = PolySnapshot(ts=time.time())
            snap.api_status = "down"
            if self._snapshot:
                snap.markets = self._snapshot.markets
                snap.top_movers = self._snapshot.top_movers
                snap.arb_opportunities = self._snapshot.arb_opportunities
            return snap

    async def _refresh_inner(self) -> PolySnapshot:
        snap = PolySnapshot(ts=time.time())
        async with guarded_async_client(timeout=15.0) as client:
            # 1) markets (always)
            markets = await fetch_top_markets(client, limit=50)
            if not markets:
                snap.api_status = "down"
                # Return stale data if we have it, plus status flag
                if self._snapshot:
                    snap.markets = self._snapshot.markets
                    snap.top_movers = self._snapshot.top_movers
                    snap.arb_opportunities = self._snapshot.arb_opportunities
                return snap
            snap.api_status = "ok"

            # 2) compute 1h moves from price history
            self._update_price_history(markets)
            for m in markets:
                m.yes_price_1h_ago, m.move_pct_1h = self._compute_1h_move(m)
                # Severity
                if abs(m.move_pct_1h) >= PRICE_MOVE_ALERT_PCT:
                    m.severity = "critical"
                elif abs(m.move_pct_1h) >= PRICE_MOVE_ALERT_PCT * 0.6:
                    m.severity = "warn"
                else:
                    m.severity = "normal"

            snap.markets = sorted(markets, key=lambda x: x.volume_24h, reverse=True)[:TOP_MARKETS_DISPLAYED]
            snap.top_movers = sorted(markets, key=lambda x: abs(x.move_pct_1h), reverse=True)[:10]
            snap.arb_opportunities = sorted(
                [m for m in markets if m.arb_edge_pct >= 1.0],
                key=lambda x: x.arb_edge_pct, reverse=True,
            )[:10]

            # 3) leaderboard (hourly cache)
            now = time.time()
            if (now - self._leaderboard_ts) > LEADERBOARD_CACHE_TTL or not self._leaderboard:
                lb = await fetch_leaderboard(client, days=30, limit=TOP_TRADER_COUNT)
                if lb:
                    self._leaderboard = lb
                    self._leaderboard_ts = now
                    self._leaderboard_status = "ok"
                else:
                    self._leaderboard_status = "down"
            snap.leaderboard = self._leaderboard
            snap.leaderboard_status = self._leaderboard_status

            # 4) collaboration alerts (only if we have a leaderboard)
            if self._leaderboard:
                snap.collab_alerts = await detect_collaboration(
                    client, self._leaderboard, markets
                )

        return snap

    def _update_price_history(self, markets: list[PolyMarket]) -> None:
        now = time.time()
        cutoff = now - 7200  # keep 2h of history
        for m in markets:
            history = self._price_history.setdefault(m.slug, [])
            history.append((now, m.yes_price))
            # Trim
            self._price_history[m.slug] = [(t, p) for t, p in history if t > cutoff]

    def _compute_1h_move(self, m: PolyMarket) -> tuple[float | None, float]:
        history = self._price_history.get(m.slug, [])
        if not history:
            return (None, 0.0)
        target = time.time() - PRICE_MOVE_WINDOW_HOURS * 3600
        # Find oldest price >= 1h ago
        old_price = None
        for ts, price in history:
            if ts <= target:
                old_price = price
            else:
                break
        if old_price is None:
            # No 1h-old datapoint yet (we just started tracking)
            return (None, 0.0)
        if old_price <= 0:
            return (old_price, 0.0)
        move_pct = ((m.yes_price - old_price) / old_price) * 100
        return (old_price, move_pct)


# Singleton
polymarket = PolymarketService()
