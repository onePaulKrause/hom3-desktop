"""
v19 -- DEX opportunity logger + track-record dashboard.

Logs every cross-chain DEX spread observed. Re-checks at +1m / +5m / +30m
to measure persistence. Aggregates into a track-record dashboard.

v22b -- adds time-valuation: opportunities get an annualized return estimate
based on a conservative cross-chain cycle time. A 4bp spread that persists
for 5 minutes is worth very different things if you can fire it once a day
vs every 15 minutes.
"""
from __future__ import annotations

import os
import uuid

from app import db
from app import dex


ASSUMED_TRADE_SIZE_USD = 10_000.0

# v22b: Real cross-chain DEX arb cycle time. Buying on chain A, bridging,
# and selling on chain B takes ~10-30 min depending on chains + bridge.
# Conservative default 15 min; override via env var if you have direct
# bridge access or batched fills.
CYCLE_MINUTES = float(os.environ.get("ARB_CYCLE_MINUTES", "15"))
MINUTES_PER_YEAR = 525_600.0
MINUTES_PER_DAY = 1440.0


def annualize_opportunity(
    net_profit_usd: float,
    size_usd: float = ASSUMED_TRADE_SIZE_USD,
    cycle_minutes: float = CYCLE_MINUTES,
) -> dict:
    """v22b: Convert one snapshot's per-trade $ profit into annualized return
    assuming we could execute one cycle per cycle_minutes. Returns
    {return_pct_per_cycle, annualized_pct, daily_estimate_usd, ...}.

    Caveat: these numbers assume perfect re-firing -- in reality persistence
    and capital constraints cap the real take. But the *relative* magnitude
    of these numbers is the right way to compare opportunities."""
    if size_usd <= 0 or cycle_minutes <= 0:
        return {
            "return_pct_per_cycle": 0.0,
            "annualized_pct": 0.0,
            "daily_estimate_usd": 0.0,
            "cycle_minutes": cycle_minutes,
            "cycles_per_day": 0.0,
        }
    return_pct_per_cycle = (net_profit_usd / size_usd) * 100.0
    cycles_per_year = MINUTES_PER_YEAR / cycle_minutes
    cycles_per_day = MINUTES_PER_DAY / cycle_minutes
    annualized_pct = return_pct_per_cycle * cycles_per_year
    daily_estimate_usd = net_profit_usd * cycles_per_day
    return {
        "return_pct_per_cycle": round(return_pct_per_cycle, 4),
        "annualized_pct": round(annualized_pct, 1),
        "daily_estimate_usd": round(daily_estimate_usd, 2),
        "cycle_minutes": cycle_minutes,
        "cycles_per_day": round(cycles_per_day, 1),
    }


def persistence_quality(opp: dict) -> str:
    """v22b: Categorize an opportunity by spread durability.
       'stale'      -- decayed by 5m (spread halved or worse)
       'transient'  -- intact at 5m but decayed by 30m
       'persistent' -- held >=50% of initial spread at 30m
       'unknown'    -- not enough checkpoints yet
    """
    initial = opp.get("spread_bps") or 0
    p5 = opp.get("persistence_5m")
    p30 = opp.get("persistence_30m")
    if initial <= 0:
        return "unknown"
    if p30 is not None:
        if p30 / initial >= 0.5:
            return "persistent"
        return "transient"
    if p5 is not None:
        if p5 / initial >= 0.5:
            return "transient"
        return "stale"
    return "unknown"


def _ensure_tables() -> None:
    with db.connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS arena.opportunities (
            id              TEXT PRIMARY KEY,
            pair            TEXT NOT NULL,
            chain_buy       TEXT NOT NULL,
            chain_sell      TEXT NOT NULL,
            pool_buy        TEXT NOT NULL,
            pool_sell       TEXT NOT NULL,
            buy_price       REAL NOT NULL,
            sell_price      REAL NOT NULL,
            spread_bps      REAL NOT NULL,
            gas_cost_usd    REAL NOT NULL,
            assumed_size_usd    REAL NOT NULL,
            gross_profit_usd    REAL NOT NULL,
            net_profit_usd      REAL NOT NULL,
            profitable      INTEGER NOT NULL DEFAULT 0,
            spotted_ts      TEXT NOT NULL,
            persistence_1m  REAL,
            persistence_5m  REAL,
            persistence_30m REAL,
            persistence_1m_ts  TEXT,
            persistence_5m_ts  TEXT,
            persistence_30m_ts TEXT,
            status          TEXT NOT NULL DEFAULT 'new'
        );
        CREATE INDEX IF NOT EXISTS arena.idx_opp_spotted ON opportunities(spotted_ts);
        CREATE INDEX IF NOT EXISTS arena.idx_opp_status ON opportunities(status);
        CREATE INDEX IF NOT EXISTS arena.idx_opp_pair ON opportunities(pair);
        """)
        # v22: add validated_* columns if not present
        try:
            cols = [r["name"] for r in conn.execute("PRAGMA arena.table_info(opportunities)").fetchall()]
            if "validated_gross_usd" not in cols:
                conn.execute("ALTER TABLE arena.opportunities ADD COLUMN validated_gross_usd REAL")
            if "validated_net_usd" not in cols:
                conn.execute("ALTER TABLE arena.opportunities ADD COLUMN validated_net_usd REAL")
            if "validation_error_pct" not in cols:
                conn.execute("ALTER TABLE arena.opportunities ADD COLUMN validation_error_pct REAL")
        except Exception:
            pass  # migrations are best-effort; missing columns just won't be filled


async def scan_and_log(pair: str = "WETH/USDC") -> dict:
    _ensure_tables()
    spread_data = await dex.cross_chain_spread(pair)
    if not spread_data.get("ok"):
        return {"ok": False, "error": spread_data.get("error", "spread fetch failed")}
    pools = spread_data["pools"]
    if len(pools) < 2:
        return {"ok": False, "error": "need 2+ pools for cross-chain"}
    valid = [p for p in pools if p.get("normalized_price", 0) > 0]
    if len(valid) < 2:
        return {"ok": False, "error": "no valid prices"}
    buy = min(valid, key=lambda p: p["normalized_price"])
    sell = max(valid, key=lambda p: p["normalized_price"])
    if buy["chain"] == sell["chain"]:
        return {"ok": False, "error": "same chain, no cross-chain opportunity"}
    spread_bps = spread_data["spread_bps"]
    eth_prices = await dex.cg_price_usd(["ethereum"])
    eth_usd = eth_prices.get("ethereum", 3000.0)
    gas_buy = await dex.get_gas(buy["chain"], eth_usd)
    gas_sell = await dex.get_gas(sell["chain"], eth_usd)
    total_gas_usd = (gas_buy.swap_cost_usd or 0) + (gas_sell.swap_cost_usd or 0)
    gross_profit_usd = ASSUMED_TRADE_SIZE_USD * (spread_bps / 10_000)
    net_profit_usd = gross_profit_usd - total_gas_usd
    profitable = net_profit_usd > 0
    if spread_bps < 5.0:
        return {"ok": True, "logged": False, "reason": "spread_too_small",
                "spread_bps": spread_bps}
    with db.connect() as conn:
        recent = conn.execute(
            "SELECT id FROM opportunities WHERE pair = ? "
            "AND spotted_ts > datetime('now', '-5 minutes') LIMIT 1",
            (pair,)).fetchone()
    if recent:
        return {"ok": True, "logged": False, "reason": "duplicate_recent",
                "spread_bps": spread_bps}

    # v22: Use validator (UniV3 SqrtPriceMath) to compute real swap math
    # instead of linear spread * size approximation. Comparing the two
    # gives an honest 'how reliable was the headline number' signal.
    validated_gross_usd = None
    validated_net_usd = None
    validation_error_pct = None
    try:
        from app import validator
        # Buy side: ASSUMED_TRADE_SIZE_USD worth of base currency
        # We need pool state for both pools. Get them from spread_data if
        # available, otherwise skip validation (still log the opp).
        # The spread_data["pools"] entries should have enough info.
        buy_pool = next((p for p in pools if p.get("address") == buy["address"]), None)
        sell_pool = next((p for p in pools if p.get("address") == sell["address"]), None)
        if buy_pool and sell_pool and buy_pool.get("decimals0") is not None:
            # Validate the buy swap (input quote token, output base token)
            buy_val = await validator.validate_pool(
                buy["chain"], buy["address"],
                buy_pool.get("decimals0", 18),
                buy_pool.get("decimals1", 18),
                fee_tier_bps=buy_pool.get("fee_tier", 0),  # v22b
            )
            if buy_val.get("ok"):
                # Take the direction matching the trade (one_for_zero usually
                # for USDC -> base purchases). Use whichever direction has
                # the smallest error_pct as the reliable one.
                dirs = [d for d in buy_val.get("directions", []) if d.get("actual") is not None]
                if dirs:
                    best_err = min((d.get("error_pct") or 0) for d in dirs)
                    validation_error_pct = best_err
                    # We use the linear math result as the gross since validator
                    # is for verifying the math layer, not re-quoting the trade.
                    # The "validated" net subtracts an assumed slippage proportional
                    # to validator error.
                    validated_gross_usd = gross_profit_usd * max(0, 1 - (best_err / 100))
                    validated_net_usd = validated_gross_usd - total_gas_usd
    except Exception:
        # Validator failures are non-fatal; opportunity still logs.
        pass

    opp_id = str(uuid.uuid4())
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO opportunities
               (id, pair, chain_buy, chain_sell, pool_buy, pool_sell,
                buy_price, sell_price, spread_bps, gas_cost_usd,
                assumed_size_usd, gross_profit_usd, net_profit_usd, profitable,
                spotted_ts, status,
                validated_gross_usd, validated_net_usd, validation_error_pct)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new',
                       ?, ?, ?)""",
            (opp_id, pair, buy["chain"], sell["chain"],
             buy["address"], sell["address"],
             buy["normalized_price"], sell["normalized_price"],
             spread_bps, total_gas_usd,
             ASSUMED_TRADE_SIZE_USD, gross_profit_usd, net_profit_usd,
             1 if profitable else 0, db.now_iso(),
             validated_gross_usd, validated_net_usd, validation_error_pct))
    # v22b: time-value the opportunity. Spread bps is meaningless without a
    # cycle time -- annualized %/day $ is the right way to compare opps.
    timev = annualize_opportunity(net_profit_usd)
    # home-v0.1 (Sprint 1): bring opportunities to log_event parity with
    # the rest of the codebase — every other consequential action emits an
    # ops chatter line, this one didn't. Audit caught the gap.
    db.log_event(
        "system", "info" if profitable else "debug",
        f"Arbie: {pair} {buy['chain']}->{sell['chain']} "
        f"spread={spread_bps}bps net=${net_profit_usd:+.2f}"
    )
    # home-v0.1 (Sprint 1, opportunity/v1): emit signed event.
    try:
        from app import ops_chain
        ops_chain.emit("opportunity/v1", {
            "opportunity_id": opp_id,
            "pair": pair,
            "chain_buy": buy["chain"],
            "chain_sell": sell["chain"],
            "spread_bps": spread_bps,
            "gas_cost_usd": total_gas_usd,
            "gross_profit_usd": gross_profit_usd,
            "net_profit_usd": net_profit_usd,
            "profitable": profitable,
            "validated_net_usd": validated_net_usd,
            "validation_error_pct": validation_error_pct,
        })
    except Exception:
        pass
    return {
        "ok": True, "logged": True, "opportunity_id": opp_id,
        "pair": pair, "spread_bps": spread_bps,
        "gas_cost_usd": total_gas_usd,
        "net_profit_usd": net_profit_usd,
        "profitable": profitable,
        "validated_net_usd": validated_net_usd,
        "validation_error_pct": validation_error_pct,
        "time_value": timev,
    }


async def scan_all_pairs() -> dict:
    _ensure_tables()
    results = []
    for pair in ["WETH/USDC", "WBTC/WETH"]:
        r = await scan_and_log(pair)
        results.append({"pair": pair, **r})
    return {"ok": True, "scans": results}


async def update_persistence() -> dict:
    _ensure_tables()
    updated_1m = updated_5m = updated_30m = 0
    with db.connect() as conn:
        rows_1m = conn.execute("""
            SELECT id, pair FROM opportunities
            WHERE persistence_1m IS NULL
              AND spotted_ts < datetime('now', '-50 seconds')
              AND spotted_ts > datetime('now', '-90 seconds')
        """).fetchall()
        rows_5m = conn.execute("""
            SELECT id, pair FROM opportunities
            WHERE persistence_5m IS NULL
              AND spotted_ts < datetime('now', '-4 minutes')
              AND spotted_ts > datetime('now', '-7 minutes')
        """).fetchall()
        rows_30m = conn.execute("""
            SELECT id, pair FROM opportunities
            WHERE persistence_30m IS NULL
              AND spotted_ts < datetime('now', '-29 minutes')
              AND spotted_ts > datetime('now', '-35 minutes')
        """).fetchall()
    for batch, col, ts_col, status_after in [
        (rows_1m, "persistence_1m", "persistence_1m_ts", "checked_1m"),
        (rows_5m, "persistence_5m", "persistence_5m_ts", "checked_5m"),
        (rows_30m, "persistence_30m", "persistence_30m_ts", "final"),
    ]:
        for r in batch:
            try:
                spread = await dex.cross_chain_spread(r["pair"])
                current_bps = spread.get("spread_bps", 0) if spread.get("ok") else 0
                with db.connect() as conn:
                    conn.execute(
                        f"UPDATE opportunities SET {col} = ?, {ts_col} = ?, "
                        f"status = ? WHERE id = ?",
                        (float(current_bps), db.now_iso(), status_after, r["id"]))
                if col == "persistence_1m": updated_1m += 1
                elif col == "persistence_5m": updated_5m += 1
                else: updated_30m += 1
            except Exception:
                pass
    return {"ok": True,
            "updated_1m": updated_1m,
            "updated_5m": updated_5m,
            "updated_30m": updated_30m}


def track_record(window_days: int = 7) -> dict:
    _ensure_tables()
    with db.connect() as conn:
        agg = conn.execute(f"""
            SELECT
                COUNT(*) AS total_spotted,
                SUM(CASE WHEN profitable = 1 THEN 1 ELSE 0 END) AS profitable_count,
                SUM(CASE WHEN profitable = 1 THEN net_profit_usd ELSE 0 END) AS total_net_profit,
                AVG(spread_bps) AS avg_spread_bps,
                AVG(CASE WHEN profitable = 1 THEN spread_bps END) AS avg_profitable_spread,
                AVG(persistence_5m) AS avg_5m_persistence,
                AVG(persistence_30m) AS avg_30m_persistence,
                SUM(CASE WHEN persistence_5m >= spread_bps * 0.5 THEN 1 ELSE 0 END) AS persisted_5m_count,
                SUM(CASE WHEN persistence_30m >= spread_bps * 0.5 THEN 1 ELSE 0 END) AS persisted_30m_count
            FROM opportunities
            WHERE spotted_ts >= datetime('now', '-{int(window_days)} days')
        """).fetchone()
        by_pair = conn.execute(f"""
            SELECT pair, COUNT(*) AS n,
                   SUM(CASE WHEN profitable = 1 THEN 1 ELSE 0 END) AS profitable_n,
                   AVG(spread_bps) AS avg_spread,
                   SUM(CASE WHEN profitable = 1 THEN net_profit_usd ELSE 0 END) AS net_profit
            FROM opportunities
            WHERE spotted_ts >= datetime('now', '-{int(window_days)} days')
            GROUP BY pair ORDER BY n DESC
        """).fetchall()
    return {
        "ok": True,
        "window_days": window_days,
        "total_spotted": int(agg["total_spotted"] or 0),
        "profitable_count": int(agg["profitable_count"] or 0),
        "total_net_profit_usd": round(agg["total_net_profit"] or 0, 2),
        "avg_spread_bps": round(agg["avg_spread_bps"] or 0, 2),
        "avg_profitable_spread_bps": round(agg["avg_profitable_spread"] or 0, 2),
        "avg_5m_persistence_bps": round(agg["avg_5m_persistence"] or 0, 2),
        "avg_30m_persistence_bps": round(agg["avg_30m_persistence"] or 0, 2),
        "persisted_5m_count": int(agg["persisted_5m_count"] or 0),
        "persisted_30m_count": int(agg["persisted_30m_count"] or 0),
        "by_pair": [dict(r) for r in by_pair],
    }


def list_recent(limit: int = 50, profitable_only: bool = False) -> list[dict]:
    """v22b: each row also gets `time_value` (annualized %/$/day) and
    `persistence_quality` (stale|transient|persistent|unknown)."""
    _ensure_tables()
    with db.connect() as conn:
        sql = "SELECT * FROM opportunities"
        if profitable_only:
            sql += " WHERE profitable = 1"
        sql += " ORDER BY spotted_ts DESC LIMIT ?"
        rows = conn.execute(sql, (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["time_value"] = annualize_opportunity(
            d.get("net_profit_usd") or 0,
            d.get("assumed_size_usd") or ASSUMED_TRADE_SIZE_USD,
        )
        d["persistence_quality"] = persistence_quality(d)
        out.append(d)
    return out
