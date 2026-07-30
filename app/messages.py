"""
v19 -- Messages tab brief aggregator.

Pulls signal from across the system and assembles a "morning brief":

  - unread watchlist alerts (highest priority)
  - hot VC sectors (velocity > 1.2x)
  - whale convergence signals (3+ traders)
  - polymarket trending markets with Paulie-score >= 50
  - DEX volume movers (>50% 24h change)
  - recent profitable arb opportunities
  - auto-paused Paulie strategies
  - recent system warnings (last 6h)

Each section is a 'card' with title, count, top items, link.
"""
from __future__ import annotations

from app import db


async def build_brief() -> dict:
    """Assemble the brief. Each section gets its own try/except so one
    failure doesn't kill the whole brief."""
    cards = []

    # Section 1: Unread watchlist alerts (top priority)
    try:
        from app import watchlist
        alerts = watchlist.list_alerts(unread_only=True, limit=10)
        unread_total = watchlist.unread_count()
        cards.append({
            "id": "watchlist_alerts",
            "title": "WATCHLIST ALERTS",
            "priority": 1,
            "count": unread_total,
            "items": [
                {"label": a["label"], "kind": a["kind"],
                 "msg": a["message"], "ts": a["triggered_ts"]}
                for a in alerts
            ],
            "link": None,
            "empty_msg": "no unread alerts" if unread_total == 0 else "",
        })
    except Exception as exc:
        cards.append({"id": "watchlist_alerts", "title": "WATCHLIST ALERTS",
                      "priority": 1, "error": str(exc)})

    # v20 Section 1.5: Today's EOD report (highest priority after alerts)
    try:
        from app import eod_report
        rep = eod_report.get_report(None)
        if rep.get("ok"):
            r = rep["report"]
            cards.append({
                "id": "eod_report",
                "title": "EOD REPORT (4pm PT)",
                "priority": 1,
                "count": 1,
                "items": [{
                    "report_date": r.get("report_date"),
                    "paul_value": r.get("paul_value"),
                    "paul_daily_pnl": r.get("paul_daily_pnl"),
                    "paul_alltime_pnl": r.get("paul_alltime_pnl"),
                    "paulie_value": r.get("paulie_value"),
                    "paulie_daily_pnl": r.get("paulie_daily_pnl"),
                    "paulie_alltime_pnl": r.get("paulie_alltime_pnl"),
                    "per_strategy": r.get("per_strategy", []),
                    "arbie_opps": r.get("arbie_opps", {}),
                    "digest_text": r.get("digest_text"),
                }],
                "link": "/messages",
                "empty_msg": "",
            })
        else:
            cards.append({
                "id": "eod_report",
                "title": "EOD REPORT (4pm PT)",
                "priority": 1, "count": 0, "items": [],
                "link": None,
                "empty_msg": "today's EOD report not generated yet · fires automatically at 4pm PT",
            })
    except Exception as exc:
        cards.append({"id": "eod_report", "title": "EOD REPORT",
                      "priority": 1, "error": str(exc)})

    # Section 2: Hot VC sectors
    try:
        from app import research_extras
        velocity = research_extras.get_sector_velocity()
        hot = [s for s in velocity.get("sectors", []) if s.get("is_heating")]
        cooling = [s for s in velocity.get("sectors", []) if s.get("is_cooling")]
        cards.append({
            "id": "vc_sectors",
            "title": "HOT VC SECTORS",
            "priority": 2,
            "count": len(hot),
            "items": [
                {"sector": s["sector"],
                 "velocity": s["velocity_ratio"],
                 "rounds_7d": s["rounds_7d"],
                 "rounds_30d": s["rounds_30d"],
                 "new_companies_7d": s["new_companies_7d"]}
                for s in hot[:5]
            ],
            "extra": {"cooling": [s["sector"] for s in cooling[:3]]},
            "link": "/research#sector-velocity",
            "empty_msg": "no sectors heating up" if not hot else "",
        })
    except Exception as exc:
        cards.append({"id": "vc_sectors", "title": "HOT VC SECTORS",
                      "priority": 2, "error": str(exc)})

    # Section 3: Whale convergence
    try:
        from app import research_extras
        whale = await research_extras.get_whale_activity(top_n=5)
        signals = whale.get("collab_signals", []) if whale.get("ok") else []
        cards.append({
            "id": "whale_convergence",
            "title": "WHALE CONVERGENCE",
            "priority": 2,
            "count": len(signals),
            "items": [
                {"question": s.get("question", ""),
                 "side": s.get("side", ""),
                 "trader_count": s.get("trader_count", 0),
                 "slug": s.get("market_slug", "")}
                for s in signals[:5]
            ],
            "link": "/research#whales-list",
            "empty_msg": "no multi-whale signals right now" if not signals else "",
        })
    except Exception as exc:
        cards.append({"id": "whale_convergence", "title": "WHALE CONVERGENCE",
                      "priority": 2, "error": str(exc)})

    # Section 4: Polymarket trending with high Paulie score
    try:
        from app import research_extras
        trend = await research_extras.get_trending_markets(top_n=20)
        top = [m for m in trend.get("trending", []) if m.get("paulie_score", 0) >= 50]
        cards.append({
            "id": "polymarket_paulie",
            "title": "POLYMARKET -- PAULIE WOULD PICK",
            "priority": 2,
            "count": len(top),
            "items": [
                {"question": m["question"],
                 "yes_price": m["yes_price"],
                 "no_price": m["no_price"],
                 "move_pct_1h": m["move_pct_1h"],
                 "vol_liq_ratio": m["vol_liq_ratio"],
                 "paulie_score": m["paulie_score"],
                 "url": m["url"]}
                for m in top[:6]
            ],
            "link": "/research#polymarket-trending",
            "empty_msg": "no markets matching Paulie's heuristics" if not top else "",
        })
    except Exception as exc:
        cards.append({"id": "polymarket_paulie", "title": "POLYMARKET -- PAULIE WOULD PICK",
                      "priority": 2, "error": str(exc)})

    # Section 5: DEX volume movers (>50% 24h change)
    try:
        from app import research_extras
        dexv = await research_extras.get_dex_volume(top_n=25)
        movers = [d for d in dexv.get("top_dexes", [])
                  if abs(d.get("vol_change_24h_pct", 0)) > 50]
        cards.append({
            "id": "dex_movers",
            "title": "DEX VOLUME MOVERS",
            "priority": 3,
            "count": len(movers),
            "items": [
                {"name": d["name"],
                 "vol_24h": d["vol_24h"],
                 "vol_change_24h_pct": d["vol_change_24h_pct"],
                 "chains": d.get("chains", [])[:2]}
                for d in movers[:5]
            ],
            "link": "/research#dex-volume-list",
            "empty_msg": "no DEXes moving >50% today" if not movers else "",
        })
    except Exception as exc:
        cards.append({"id": "dex_movers", "title": "DEX VOLUME MOVERS",
                      "priority": 3, "error": str(exc)})

    # Section 6: Recent profitable arb opportunities
    try:
        from app import opportunities as opps
        recent = opps.list_recent(limit=10, profitable_only=True)
        record = opps.track_record(window_days=7)
        # v22b: each opp from list_recent now carries time_value + persistence_quality
        cards.append({
            "id": "arb_opportunities",
            "title": "ARB OPPORTUNITIES (7d)",
            "priority": 3,
            "count": record.get("profitable_count", 0),
            "items": [
                {"pair": o["pair"],
                 "spread_bps": o["spread_bps"],
                 "net_profit_usd": o["net_profit_usd"],
                 "chain_buy": o["chain_buy"],
                 "chain_sell": o["chain_sell"],
                 "spotted_ts": o["spotted_ts"],
                 # v22b additions
                 "annualized_pct": (o.get("time_value") or {}).get("annualized_pct"),
                 "daily_estimate_usd": (o.get("time_value") or {}).get("daily_estimate_usd"),
                 "persistence_quality": o.get("persistence_quality", "unknown")}
                for o in recent[:5]
            ],
            "extra": {
                "total_net_profit_usd": record.get("total_net_profit_usd", 0),
                "avg_spread_bps": record.get("avg_spread_bps", 0),
                "total_spotted": record.get("total_spotted", 0),
                # v22b: assume average opp size for a portfolio-level annualized
                "cycle_minutes": opps.CYCLE_MINUTES,
            },
            "link": "/arby",
            "empty_msg": "no profitable opportunities tracked yet" if not recent else "",
        })
    except Exception as exc:
        cards.append({"id": "arb_opportunities", "title": "ARB OPPORTUNITIES (7d)",
                      "priority": 3, "error": str(exc)})

    # Section 7: Auto-paused Paulie strategies
    try:
        from app import capital_allocator
        all_strats = capital_allocator.list_strategies()
        paused = [s for s in all_strats
                  if not s.get("enabled") and s.get("paused_reason")]
        cards.append({
            "id": "paulie_paused",
            "title": "PAULIE -- AUTO-PAUSED STRATEGIES",
            "priority": 3,
            "count": len(paused),
            "items": [
                {"strategy_name": s["strategy_name"],
                 "reason": s["paused_reason"],
                 "roi_pct": s["roi_pct"],
                 "n_picks": s["n_picks_resolved"]}
                for s in paused
            ],
            "link": "/paulie",
            "empty_msg": "no strategies paused" if not paused else "",
        })
    except Exception as exc:
        cards.append({"id": "paulie_paused", "title": "PAULIE -- AUTO-PAUSED",
                      "priority": 3, "error": str(exc)})

    # Section 8: Recent system warnings (last 6h)
    try:
        with db.connect() as conn:
            rows = conn.execute("""
                SELECT * FROM events
                WHERE severity IN ('warn', 'error')
                  AND ts >= datetime('now', '-6 hours')
                ORDER BY ts DESC LIMIT 10
            """).fetchall()
        warnings = [dict(r) for r in rows]
        cards.append({
            "id": "system_warnings",
            "title": "SYSTEM WARNINGS (6h)",
            "priority": 4,
            "count": len(warnings),
            "items": [
                {"ts": w["ts"], "severity": w["severity"], "msg": w["message"]}
                for w in warnings[:8]
            ],
            "link": None,
            "empty_msg": "no warnings or errors" if not warnings else "",
        })
    except Exception as exc:
        cards.append({"id": "system_warnings", "title": "SYSTEM WARNINGS",
                      "priority": 4, "error": str(exc)})

    cards.sort(key=lambda c: (c.get("priority", 9), -c.get("count", 0)))

    return {
        "ok": True,
        "ts": db.now_iso(),
        "cards": cards,
    }
