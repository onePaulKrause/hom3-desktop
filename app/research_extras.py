"""
v18 -- Research extras.

Adds 4 derived/composite features that build on top of existing data sources:

  - polymarket_trending: top markets by 1h price move + volume, scored
  - whale_tracker: top Polymarket traders + recent picks/moves they made
  - dex_volume: DefiLlama feed of major DEX volume + TVL (free, no key)
  - vc_sector_velocity: 7d vs 30d funding pace per sector, surfaces hot ones

All cached aggressively to be polite to free APIs.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx
from app.net import guarded_async_client, guarded_client

from app import db
from app import polymarket as poly_module


# =============================================================================
# Caches
# =============================================================================

_trending_cache: tuple[list, float] = ([], 0.0)
_whale_cache: tuple[list, float] = ([], 0.0)
_dex_cache: tuple[dict, float] = ({}, 0.0)
_sector_velocity_cache: tuple[dict, float] = ({}, 0.0)

CACHE_TRENDING = 120.0      # 2 min
CACHE_WHALE    = 300.0      # 5 min
CACHE_DEX      = 600.0      # 10 min
CACHE_VELOCITY = 1800.0     # 30 min


# =============================================================================
# A2: Polymarket trending -- top markets by 1h move/volume with Paulie scoring
# =============================================================================

def _paulie_score(market) -> tuple[float, dict]:
    """Quick Paulie volume-breakout score for a market. Mirrors strategies.py
    VolumeBreakoutStrategy logic but inline for the trending panel."""
    score = 0.0
    breakdown = {}
    if market.liquidity < 1:
        return 0.0, {}
    vol_ratio = market.volume_24h / max(market.liquidity, 1)
    if vol_ratio >= 10:
        score += 50
        breakdown["volume_breakout"] = 50
    elif vol_ratio >= 3:
        score += 20
        breakdown["volume_elevated"] = 20
    if abs(market.move_pct_1h) >= 5:
        score += 15
        breakdown["one_hour_move"] = 15
    cheaper = min(market.yes_price, market.no_price)
    if 0.08 <= cheaper <= 0.18:
        score += 10
        breakdown["sweet_spot"] = 10
    return score, breakdown


async def get_trending_markets(window: str = "1h", top_n: int = 15) -> dict:
    """Top Polymarket markets ranked by composite signal:
       move + volume vs liquidity + Paulie score.

    window: '1h' | '24h' (currently only 1h move data exists)
    """
    global _trending_cache
    cache_data, cache_ts = _trending_cache
    now = time.time()
    if cache_data and (now - cache_ts) < CACHE_TRENDING:
        return {"ok": True, "trending": cache_data[:top_n], "cached": True}

    try:
        snap = await poly_module.polymarket.get_snapshot()
    except Exception as exc:
        return {"ok": False, "error": f"polymarket fetch failed: {exc}"}

    rows = []
    for m in snap.markets:
        score, breakdown = _paulie_score(m)
        # Composite trending signal: weight volume and move
        vol_ratio = m.volume_24h / max(m.liquidity, 1)
        trending_score = (
            abs(m.move_pct_1h) * 2          # 1h move
            + min(vol_ratio, 50) * 1.5      # volume vs liquidity (capped)
            + score * 0.5                   # Paulie score contribution
        )
        rows.append({
            "slug": m.slug,
            "question": m.question,
            "yes_price": round(m.yes_price, 4),
            "no_price": round(m.no_price, 4),
            "volume_24h": round(m.volume_24h, 0),
            "liquidity": round(m.liquidity, 0),
            "vol_liq_ratio": round(vol_ratio, 2),
            "move_pct_1h": round(m.move_pct_1h, 2),
            "category": m.category or "",
            "url": m.url,
            "trending_score": round(trending_score, 2),
            "paulie_score": score,
            "paulie_breakdown": breakdown,
            "end_date": m.end_date,
        })
    rows.sort(key=lambda r: r["trending_score"], reverse=True)
    top = rows[:max(top_n, 30)]

    _trending_cache = (top, now)
    return {"ok": True, "trending": top[:top_n], "cached": False,
            "total_markets_evaluated": len(rows)}


# =============================================================================
# A5: Whale tracker -- top traders + their recent picks/positions
# =============================================================================

async def get_top_profit_wallets(top_n: int = 50, hours: int = 24) -> dict:
    """home2f: top-N most-profitable wallets THIS MONTH + each wallet's
    recent entries (the 'recent entry alert'). Drives the Paulie top-50
    chart and the whale-follow strategy.

    Returns {ok, wallets:[{rank, address, name, pnl_30d, volume_30d,
    explorer_url, recent_entries:[{market_slug, side, size, ts}]}],
    recent_alerts:[...]}. Recent entries are pulled for the top slice only
    (rate-friendly).
    """
    global _whale_cache
    cache_data, cache_ts = _whale_cache
    now = time.time()
    cache_key = f"topwallets:{top_n}:{hours}"
    if cache_data and cache_data.get("_k") == cache_key and (now - cache_ts) < CACHE_WHALE:
        return {"ok": True, **{k: v for k, v in cache_data.items() if k != "_k"},
                "cached": True}

    try:
        async with guarded_async_client(
            timeout=25.0, headers={"User-Agent": "LLMOpsResearch/1.0"}
        ) as client:
            traders = await poly_module.fetch_leaderboard(client, days=30, limit=top_n)
            wallets = []
            recent_alerts = []
            # Pull recent entries for the top slice (cap to keep it fast)
            entry_slice = traders[: min(len(traders), 20)]
            for i, t in enumerate(traders[:top_n]):
                w = {
                    "rank": i + 1,
                    "address": t.address,
                    "name": t.name or t.address[:8],
                    "pnl_30d": round(t.pnl_30d, 0),
                    "volume_30d": round(t.volume_30d, 0),
                    "explorer_url": f"https://polymarket.com/profile/{t.address}",
                    "recent_entries": [],
                }
                if t in entry_slice:
                    try:
                        entries = await poly_module.fetch_recent_trades_for_address(
                            client, t.address, hours=hours)
                        w["recent_entries"] = entries[:5]
                        for e in entries[:3]:
                            recent_alerts.append({
                                "rank": i + 1,
                                "trader": w["name"],
                                "address": t.address,
                                "market_slug": e.get("market_slug"),
                                "side": e.get("side"),
                                "size": e.get("size"),
                                "ts": e.get("ts"),
                            })
                    except Exception:
                        pass
                wallets.append(w)
    except Exception as exc:
        return {"ok": False, "error": f"leaderboard fetch failed: {exc}"}

    if not wallets:
        return {"ok": False, "error": "leaderboard empty (Polymarket lb-api returned no rows)"}

    recent_alerts.sort(key=lambda a: a.get("ts") or 0, reverse=True)
    payload = {"_k": cache_key, "wallets": wallets,
               "recent_alerts": recent_alerts[:20], "count": len(wallets)}
    _whale_cache = (payload, now)
    return {"ok": True, **{k: v for k, v in payload.items() if k != "_k"},
            "cached": False}


async def get_whale_activity(top_n: int = 15) -> dict:
    """Surface the top Polymarket traders + any collab signals (multiple top
    traders converging on a market). Uses existing polymarket leaderboard data."""
    global _whale_cache
    cache_data, cache_ts = _whale_cache
    now = time.time()
    if cache_data and (now - cache_ts) < CACHE_WHALE:
        return {"ok": True, **cache_data, "cached": True}

    try:
        snap = await poly_module.polymarket.get_snapshot()
    except Exception as exc:
        return {"ok": False, "error": f"polymarket fetch failed: {exc}"}

    top_traders = getattr(snap, "top_traders", []) or []
    collab = getattr(snap, "collab_signals", []) or getattr(snap, "collab_alerts", []) or []

    traders_view = []
    for t in top_traders[:top_n]:
        traders_view.append({
            "address": t.address,
            "name": t.name or t.address[:8],
            "pnl_30d": round(t.pnl_30d, 0),
            "volume_30d": round(t.volume_30d, 0),
            "explorer_url": f"https://polymarket.com/profile/{t.address}",
        })

    collab_view = []
    for c in collab[:10]:
        if isinstance(c, dict):
            collab_view.append({
                "market_slug": c.get("market_slug") or c.get("slug"),
                "question": c.get("market_question") or c.get("question", ""),
                "side": c.get("side", ""),
                "trader_count": c.get("trader_count") or len(c.get("traders", [])),
                "traders": c.get("traders", [])[:5],
            })
        else:
            collab_view.append({
                "market_slug": getattr(c, "market_slug", ""),
                "question": getattr(c, "market_question", ""),
                "side": getattr(c, "side", ""),
                "trader_count": getattr(c, "trader_count", 0),
                "traders": getattr(c, "traders", [])[:5],
            })

    payload = {
        "top_traders": traders_view,
        "collab_signals": collab_view,
        "trader_count": len(top_traders),
    }
    _whale_cache = (payload, now)
    return {"ok": True, **payload, "cached": False}


# =============================================================================
# D1: DEX volume tracker -- DefiLlama free API (no key)
# =============================================================================

DEFILLAMA_DEX_OVERVIEW = "https://api.llama.fi/overview/dexs"
DEFILLAMA_DEXS_DETAILS = "https://api.llama.fi/overview/dexs"
DEFILLAMA_TVL          = "https://api.llama.fi/protocols"


async def get_dex_volume(top_n: int = 25) -> dict:
    """Top DEXes by 24h volume + TVL via DefiLlama. Free API, no key."""
    global _dex_cache
    cache_data, cache_ts = _dex_cache
    now = time.time()
    if cache_data and (now - cache_ts) < CACHE_DEX:
        return {"ok": True, **cache_data, "cached": True}

    try:
        async with guarded_async_client(timeout=20.0,
                                     headers={"User-Agent": "LLMOpsResearch/1.0"}) as client:
            r = await client.get(DEFILLAMA_DEX_OVERVIEW)
        if r.status_code != 200:
            return {"ok": False, "error": f"DefiLlama returned {r.status_code}"}
        data = r.json()
    except Exception as exc:
        return {"ok": False, "error": f"DefiLlama fetch failed: {exc}"}

    protocols = data.get("protocols", [])
    rows = []
    for p in protocols:
        rows.append({
            "name": p.get("name", ""),
            "category": p.get("category", ""),
            "chains": (p.get("chains") or [])[:5],
            "vol_24h": float(p.get("total24h", 0) or 0),
            "vol_7d": float(p.get("total7d", 0) or 0),
            "vol_change_24h_pct": float(p.get("change_1d", 0) or 0),
            "vol_change_7d_pct":  float(p.get("change_7d", 0) or 0),
            "vol_change_30d_pct": float(p.get("change_1m", 0) or 0),
            "logo": p.get("logo", ""),
        })
    rows.sort(key=lambda r: r["vol_24h"], reverse=True)
    top = rows[:top_n]

    summary = {
        "total_24h_volume_usd": float(data.get("total24h", 0) or 0),
        "total_dex_count": len(rows),
    }
    payload = {"top_dexes": top, "summary": summary}
    _dex_cache = (payload, now)
    return {"ok": True, **payload, "cached": False}


# =============================================================================
# C2: VC sector velocity -- hot sectors right now
# =============================================================================

def get_sector_velocity() -> dict:
    """For each sector, compute funding pace (rounds in last 7d, 30d) and
    velocity ratio. Surfaces hot vs cooling sectors.

    No cache -- this is just a SQLite query, fast."""
    with db.connect() as conn:
        # Last 7 days
        rows_7d = conn.execute("""
            SELECT c.sector, COUNT(*) AS rounds_7d
            FROM vc_rounds r
            JOIN vc_companies c ON c.id = r.company_id
            WHERE r.filing_date >= date('now', '-7 days')
            GROUP BY c.sector
        """).fetchall()
        rows_30d = conn.execute("""
            SELECT c.sector, COUNT(*) AS rounds_30d
            FROM vc_rounds r
            JOIN vc_companies c ON c.id = r.company_id
            WHERE r.filing_date >= date('now', '-30 days')
            GROUP BY c.sector
        """).fetchall()
        # New companies per sector in last 7d
        new_co = conn.execute("""
            SELECT sector, COUNT(*) AS n
            FROM vc_companies
            WHERE first_seen_ts >= datetime('now', '-7 days')
            GROUP BY sector
        """).fetchall()
        # Total companies per sector
        total_co = conn.execute("""
            SELECT sector, COUNT(*) AS n
            FROM vc_companies GROUP BY sector
        """).fetchall()

    map_7d  = {r["sector"]: r["rounds_7d"]  for r in rows_7d}
    map_30d = {r["sector"]: r["rounds_30d"] for r in rows_30d}
    map_new = {r["sector"]: r["n"]          for r in new_co}
    map_tot = {r["sector"]: r["n"]          for r in total_co}

    sectors = []
    for sector in map_tot.keys():
        n7  = map_7d.get(sector, 0)
        n30 = map_30d.get(sector, 0)
        # Velocity: 7d pace projected to 30d, vs actual 30d
        # >1 = accelerating; <1 = cooling
        projected_30d_from_7d = n7 * (30.0 / 7.0)
        velocity_ratio = (projected_30d_from_7d / max(n30, 1)) if n30 > 0 else 0
        sectors.append({
            "sector": sector,
            "rounds_7d": n7,
            "rounds_30d": n30,
            "new_companies_7d": map_new.get(sector, 0),
            "total_companies": map_tot[sector],
            "velocity_ratio": round(velocity_ratio, 2),
            "is_heating": velocity_ratio > 1.2,
            "is_cooling": velocity_ratio < 0.8 and n30 > 0,
        })
    sectors.sort(key=lambda s: s["rounds_7d"], reverse=True)
    return {"ok": True, "sectors": sectors,
            "as_of": db.now_iso()}


# =============================================================================
# B2: Sector deep-dive -- full breakdown for one sector
# =============================================================================

def sector_deep_dive(sector: str) -> dict:
    """Detailed view of one sector: companies, recent rounds, top investors,
    funding velocity over time."""
    if not sector:
        return {"ok": False, "error": "sector required"}
    with db.connect() as conn:
        companies = conn.execute("""
            SELECT * FROM vc_companies
            WHERE sector = ?
            ORDER BY first_seen_ts DESC
            LIMIT 200
        """, (sector,)).fetchall()
        recent_rounds = conn.execute("""
            SELECT r.*, c.name AS company_name, c.cik
            FROM vc_rounds r
            JOIN vc_companies c ON c.id = r.company_id
            WHERE c.sector = ?
            ORDER BY r.filing_date DESC
            LIMIT 50
        """, (sector,)).fetchall()
        # Funding velocity per week, last 12 weeks
        weekly = conn.execute("""
            SELECT strftime('%Y-W%W', r.filing_date) AS week,
                   COUNT(*) AS rounds
            FROM vc_rounds r
            JOIN vc_companies c ON c.id = r.company_id
            WHERE c.sector = ?
              AND r.filing_date >= date('now', '-90 days')
            GROUP BY week
            ORDER BY week
        """, (sector,)).fetchall()

    return {
        "ok": True,
        "sector": sector,
        "companies": [dict(c) for c in companies],
        "recent_rounds": [dict(r) for r in recent_rounds],
        "weekly_velocity": [dict(w) for w in weekly],
        "total_companies": len(companies),
        "total_rounds": len(recent_rounds),
    }
