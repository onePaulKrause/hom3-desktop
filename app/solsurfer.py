"""
solsurfer -- Paulie's fast twin for Solana spot pairs. Paper money.

Doctrine of the board:
  * NEVER hold past 4 hours. The clock is a hard law, not a preference.
  * Take partial profits ON THE SWING (TP1 +8% sells half, TP2 +15% sells
    another quarter), trail the rest, cut losers at -7%, and dump dead
    money (>3h old, <+2%) before the clock does it for you.
  * Learn FAST: positions resolve in hours, so the fingerprint learning
    layer (capital_allocator v17: class_stats + learning_choice +
    exposure-aware sizing) gets same-day feedback. SolSurfer writes its
    closed positions into arena_picks + arena_pick_fingerprints, so the
    SAME lab that runs Paulie runs this -- test, learn, improve.

Data: Dexscreener public API through the ONE guarded door (app.net).
Honesty: the whale_wake strategy reads whale ACTIVITY (1h buy/sell txn
imbalance + volume surge) from DEX aggregates. Wallet-level follows of a
named whale list need a Solana RPC lane; params.whale_wallets is reserved
for that next drop and the UI says so plainly.

ASCII-only. Soli Deo Gloria.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from app import db

ACCOUNT_ID = "solsurfer"
STARTING_BANKROLL = 1000.0

FEE_PCT = 0.9   # per side: ~DEX swap + priority fee + slippage on Solana memes
MAX_HOLD_S   = 4 * 3600      # the law
TP1_PCT, TP1_SELL = 8.0, 0.50
TP2_PCT, TP2_SELL = 15.0, 0.25
HARD_STOP_PCT = -7.0
TRAIL_GIVEBACK = 0.94        # after TP1: stop = max(entry*1.01, peak*0.94)
DEAD_AGE_S, DEAD_PNL_PCT = 3 * 3600, 2.0

# The four opening strategies. Each scores a normalized Dexscreener pair
# dict and returns (score 0-100, reasoning, breakdown) or None to abstain.
DEFAULT_WATCH = ["SOL", "JUP", "WIF", "BONK", "JTO", "PYTH", "RAY", "ORCA"]


def _ensure() -> None:
    with db.connect() as conn:
        conn.executescript("""
CREATE TABLE IF NOT EXISTS arena.sol_state (
    k TEXT PRIMARY KEY, v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS arena.sol_positions (
    id            TEXT PRIMARY KEY,
    strategy_name TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    pair_addr     TEXT NOT NULL,
    entry_price   REAL NOT NULL,
    qty           REAL NOT NULL,
    remaining_qty REAL NOT NULL,
    stake         REAL NOT NULL,
    opened_ts     REAL NOT NULL,
    peak_price    REAL NOT NULL,
    tp1_done      INTEGER NOT NULL DEFAULT 0,
    tp2_done      INTEGER NOT NULL DEFAULT 0,
    realized      REAL NOT NULL DEFAULT 0,
    exits_json    TEXT NOT NULL DEFAULT '[]',
    fingerprint   TEXT NOT NULL,
    reasoning     TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'open'
);
""")
        conn.commit()
    from app import capital_allocator as ca
    for s in ("whale_wake", "breakout_surf", "dip_reclaim", "vol_squeeze_pop"):
        ca.register_strategy("sol_" + s, {"watch": DEFAULT_WATCH,
                                          "whale_wallets": []})


def _get_bankroll(conn) -> float:
    r = conn.execute("SELECT v FROM sol_state WHERE k='bankroll'").fetchone()
    return float(r[0]) if r else STARTING_BANKROLL


def _set_bankroll(conn, v: float) -> None:
    conn.execute("INSERT OR REPLACE INTO sol_state (k, v) VALUES ('bankroll', ?)",
                 (str(round(v, 2)),))


# ---------------------------------------------------------------------------
# data: Dexscreener through the one door. v2: DISCOVERY of the live Solana
# action (boosted + newly-profiled tokens), batched quotes (3 HTTP calls per
# refresh instead of 8+ sequential searches), one pooled client, 45s cache.
# ---------------------------------------------------------------------------

MIN_LIQ_USD = 30000
MIN_VOL24   = 50000
CACHE_TTL_S = 45
_CACHE: dict[str, Any] = {"ts": 0.0, "quotes": [], "ms": 0}


def _http_json(client, url: str):
    r = client.get(url)
    r.raise_for_status()
    return r.json()


def discover_quotes(watch: list[str] | None = None,
                    now: float | None = None) -> tuple[list[dict], int]:
    """The action universe: Dexscreener boosted + freshly-profiled Solana
    tokens, quoted in ONE batched call. Majors search only as fallback.
    Returns (quotes, fetch_ms). Cached CACHE_TTL_S."""
    from app import net
    now = now or time.time()
    if _CACHE["quotes"] and now - _CACHE["ts"] < CACHE_TTL_S:
        return _CACHE["quotes"], _CACHE["ms"]
    t0 = time.time()
    quotes: list[dict[str, Any]] = []
    try:
        with net.guarded_client(timeout=6) as client:
            addrs: list[str] = []
            for url in ("https://api.dexscreener.com/token-boosts/top/v1",
                        "https://api.dexscreener.com/token-profiles/latest/v1"):
                try:
                    for it in (_http_json(client, url) or []):
                        if it.get("chainId") == "solana" and it.get("tokenAddress"):
                            a = it["tokenAddress"]
                            if a not in addrs:
                                addrs.append(a)
                except Exception:
                    continue
            addrs = addrs[:30]
            if addrs:
                try:
                    data = _http_json(client,
                        "https://api.dexscreener.com/latest/dex/tokens/" + ",".join(addrs))
                    best: dict[str, dict] = {}
                    for p in (data.get("pairs") or []):
                        if p.get("chainId") != "solana":
                            continue
                        liq = float((p.get("liquidity") or {}).get("usd") or 0)
                        key = ((p.get("baseToken") or {}).get("address") or p.get("pairAddress") or "")
                        if key and (key not in best or liq > float((best[key].get("liquidity") or {}).get("usd") or 0)):
                            best[key] = p
                    quotes = [normalize_pair(p) for p in best.values()]
                except Exception:
                    quotes = []
            # fallback lane: per-symbol search ONLY when discovery is fully
            # starved (outage) -- a thin-but-real board must not double-fetch
            if len(quotes) == 0:
                for sym in (watch or DEFAULT_WATCH)[:8]:
                    try:
                        data = _http_json(client,
                            "https://api.dexscreener.com/latest/dex/search?q=" + sym)
                        pairs = [p for p in (data.get("pairs") or [])
                                 if p.get("chainId") == "solana"]
                        if pairs:
                            quotes.append(normalize_pair(max(
                                pairs, key=lambda x: float((x.get("liquidity") or {}).get("usd") or 0))))
                    except Exception:
                        continue
    except Exception:
        pass
    quotes = [q for q in quotes
              if q["price"] > 0 and q["liq"] >= MIN_LIQ_USD and q["vol24"] >= MIN_VOL24]
    seen: set[str] = set()
    quotes = [q for q in quotes if not (q["symbol"] in seen or seen.add(q["symbol"]))]
    ms = int((time.time() - t0) * 1000)
    _CACHE.update({"ts": now, "quotes": quotes, "ms": ms})
    return quotes, ms


def fetch_pairs(watch: list[str] | None = None) -> list[dict[str, Any]]:
    """Back-compat shim -> discovery."""
    return discover_quotes(watch)[0]


def normalize_pair(p: dict[str, Any]) -> dict[str, Any]:
    ch = p.get("priceChange") or {}
    tx = p.get("txns") or {}
    vol = p.get("volume") or {}
    def f(x):
        try:
            return float(x or 0)
        except Exception:
            return 0.0
    h1tx = tx.get("h1") or {}
    m5tx = tx.get("m5") or {}
    v24 = f(vol.get("h24")); v1 = f(vol.get("h1")); v5 = f(vol.get("m5"))
    return {
        "symbol": ((p.get("baseToken") or {}).get("symbol") or "?").upper(),
        "pair_addr": p.get("pairAddress") or "",
        "price": f(p.get("priceUsd")),
        "m5": f(ch.get("m5")), "h1": f(ch.get("h1")),
        "h6": f(ch.get("h6")), "h24": f(ch.get("h24")),
        "liq": f((p.get("liquidity") or {}).get("usd")),
        "vol1h": v1, "vol24": v24,
        "vol_ratio_1h": (v1 / (v24 / 24.0)) if v24 > 0 else 0.0,
        "vol_ratio_5m": (v5 / (v1 / 12.0)) if v1 > 0 else 0.0,
        "buys1h": f(h1tx.get("buys")), "sells1h": f(h1tx.get("sells")),
        "buys5m": f(m5tx.get("buys")), "sells5m": f(m5tx.get("sells")),
    }


# ---------------------------------------------------------------------------
# the four openers
# ---------------------------------------------------------------------------

def s_whale_wake(q: dict) -> tuple[float, str, dict] | None:
    imb = q["buys1h"] / q["sells1h"] if q["sells1h"] > 0 else (2.0 if q["buys1h"] > 10 else 0)
    if q["liq"] < 75000 or imb < 1.8 or q["vol_ratio_1h"] < 3.0:
        return None
    score = min(100.0, 40 + (imb - 1.8) * 25 + (q["vol_ratio_1h"] - 3) * 6)
    return (score,
            "whales waking: 1h buy/sell %.2f, 1h vol %.1fx daily pace" % (imb, q["vol_ratio_1h"]),
            {"imbalance": round(imb, 2), "vol_ratio_1h": round(q["vol_ratio_1h"], 2)})


def s_breakout_surf(q: dict) -> tuple[float, str, dict] | None:
    if q["m5"] < 2.0 or q["h1"] < 5.0 or q["h6"] > 12.0 or q["liq"] < 40000:
        return None
    score = min(100.0, 35 + q["m5"] * 6 + q["h1"] * 2.5)
    return (score,
            "fresh leg: +%.1f%% 5m on +%.1f%% 1h, 6h still early (%.1f%%)" % (q["m5"], q["h1"], q["h6"]),
            {"m5": q["m5"], "h1": q["h1"], "h6": q["h6"]})


def s_dip_reclaim(q: dict) -> tuple[float, str, dict] | None:
    imb5 = q["buys5m"] / q["sells5m"] if q["sells5m"] > 0 else (1.5 if q["buys5m"] > 5 else 0)
    if q["h1"] > -8.0 or q["m5"] < 1.5 or imb5 < 1.4 or q["liq"] < 40000:
        return None
    score = min(100.0, 30 + abs(q["h1"]) * 2 + q["m5"] * 8 + (imb5 - 1.4) * 20)
    return (score,
            "capitulation reclaim: %.1f%% 1h flush, +%.1f%% 5m snap, 5m buys %.2fx" % (q["h1"], q["m5"], imb5),
            {"h1": q["h1"], "m5": q["m5"], "imb5": round(imb5, 2)})


def s_vol_squeeze_pop(q: dict) -> tuple[float, str, dict] | None:
    if abs(q["h6"]) > 3.0 or q["vol_ratio_5m"] < 4.0 or q["m5"] < 1.0 or q["liq"] < 40000:
        return None
    score = min(100.0, 35 + q["vol_ratio_5m"] * 7 + q["m5"] * 5)
    return (score,
            "squeeze pops: 6h flat (%.1f%%), 5m volume %.1fx hourly pace, breaking up" % (q["h6"], q["vol_ratio_5m"]),
            {"h6": q["h6"], "vol_ratio_5m": round(q["vol_ratio_5m"], 2)})


OPENERS = {
    "sol_whale_wake": s_whale_wake,
    "sol_breakout_surf": s_breakout_surf,
    "sol_dip_reclaim": s_dip_reclaim,
    "sol_vol_squeeze_pop": s_vol_squeeze_pop,
}


def _fingerprint(strategy: str, q: dict, score: float, breakdown: dict) -> dict:
    return {
        "strategy_name": strategy,
        "strategy_params": {},
        "market_state": {
            "liquidity": q["liq"],
            "vol_ratio": round(q["vol_ratio_1h"], 3),
            "days_to_end": round(MAX_HOLD_S / 86400.0, 3),   # the 4h law -> 'near'
            "chosen_side": "long",
            "yes_price": q["price"], "no_price": 0,
            "volume_24h": q["vol24"], "move_pct_1h": q["h1"],
            "sol": {"m5": q["m5"], "h6": q["h6"], "symbol": q["symbol"]},
        },
        "score_breakdown": breakdown,
        "total_score": score,
        "expected_resolution": None,
    }


# ---------------------------------------------------------------------------
# lifecycle
# ---------------------------------------------------------------------------

def open_positions(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM sol_positions WHERE status='open' ORDER BY opened_ts").fetchall()
    return [dict(r) for r in rows]


def _open_exposure(conn) -> float:
    r = conn.execute("SELECT COALESCE(SUM(stake - realized), 0) FROM sol_positions WHERE status='open'").fetchone()
    return max(float(r[0] or 0), 0.0)


def try_open(quotes: list[dict], now: float | None = None) -> list[dict]:
    """One pick per strategy per cycle, chosen by the shared learning layer,
    sized by the shared exposure-aware allocator."""
    from types import SimpleNamespace as NS
    from app import capital_allocator as ca
    _ensure()
    now = now or time.time()
    opened = []
    with db.connect() as conn:
        held = {r["symbol"] + "/" + r["strategy_name"] for r in open_positions(conn)}
        bankroll = _get_bankroll(conn)
        exposure = _open_exposure(conn)
        for strat, fn in OPENERS.items():
            cands = []
            for q in quotes:
                if q["symbol"] + "/" + strat in held or q["price"] <= 0:
                    continue
                hit = fn(q)
                if hit:
                    sc, why, br = hit
                    cands.append(NS(score=sc, fingerprint=_fingerprint(strat, q, sc, br),
                                    q=q, why=why))
            if not cands:
                continue
            i, tag = ca.learning_choice(strat, cands)
            top = cands[i]
            scores = [c.score for c in cands]
            lo, hi = min(scores), max(scores)
            edge = (top.score - lo) / (hi - lo) if hi > lo else 0.5
            stake = ca.compute_stake(strat, bankroll, open_exposure=exposure, edge=edge)
            if stake <= 0:
                continue
            pid = "sol-" + uuid.uuid4().hex[:12]
            eff = stake * (1.0 - FEE_PCT / 100.0)   # entry fee taken off the top
            qty = eff / top.q["price"]
            conn.execute(
                "INSERT INTO sol_positions (id, strategy_name, symbol, pair_addr, entry_price, "
                "qty, remaining_qty, stake, opened_ts, peak_price, fingerprint, reasoning) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, strat, top.q["symbol"], top.q["pair_addr"], top.q["price"],
                 qty, qty, stake, now, top.q["price"],
                 json.dumps(top.fingerprint),
                 "[%s %s score %.0f] %s" % (strat, tag, top.score, top.why)))
            exposure += stake
            opened.append({"id": pid, "symbol": top.q["symbol"], "strategy": strat,
                           "stake": stake, "tag": tag})
        conn.commit()
    return opened


def _record_exit(conn, pos: dict, px: float, frac_of_remaining: float,
                 why: str, now: float) -> float:
    sell_qty = pos["remaining_qty"] * frac_of_remaining
    proceeds = sell_qty * px * (1.0 - FEE_PCT / 100.0)   # exit fee net
    cost = sell_qty * pos["entry_price"]
    pnl = proceeds - cost
    exits = json.loads(pos["exits_json"])
    exits.append({"ts": now, "px": px, "qty": sell_qty, "pnl": round(pnl, 4), "why": why})
    pos["remaining_qty"] -= sell_qty
    pos["realized"] += pnl
    pos["exits_json"] = json.dumps(exits)
    conn.execute("UPDATE sol_positions SET remaining_qty=?, realized=?, exits_json=?, "
                 "tp1_done=?, tp2_done=?, peak_price=? WHERE id=?",
                 (pos["remaining_qty"], pos["realized"], pos["exits_json"],
                  pos["tp1_done"], pos["tp2_done"], pos["peak_price"], pos["id"]))
    return pnl


def _close(conn, pos: dict, px: float, why: str, now: float) -> None:
    if pos["remaining_qty"] > 1e-12:
        _record_exit(conn, pos, px, 1.0, why, now)
    conn.execute("UPDATE sol_positions SET status='closed' WHERE id=?", (pos["id"],))
    _set_bankroll(conn, _get_bankroll(conn) + pos["realized"])
    # feed the shared lab: a resolved arena pick + its fingerprint
    conn.execute(
        "INSERT OR REPLACE INTO arena_picks (id, account_id, market_slug, market_question, "
        "market_url, side, stake, entry_price, fill_ts, status, reasoning, thesis, end_date, pnl) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pos["id"], ACCOUNT_ID, pos["symbol"].lower() + "-" + pos["id"][-6:],
         "SOL surf: " + pos["symbol"], "", "LONG", pos["stake"], pos["entry_price"],
         db.now_iso(), "resolved", pos["reasoning"], why, None, round(pos["realized"], 4)))
    fp = json.loads(pos["fingerprint"])
    conn.execute(
        "INSERT OR REPLACE INTO arena_pick_fingerprints (pick_id, strategy_name, "
        "strategy_params, market_state, score_breakdown, expected_resolution, created_ts) "
        "VALUES (?,?,?,?,?,?,?)",
        (pos["id"], pos["strategy_name"], json.dumps(fp.get("strategy_params", {})),
         json.dumps(fp.get("market_state", {})),
         json.dumps({"breakdown": fp.get("score_breakdown", {}),
                     "total": fp.get("total_score", 0)}),
         None, db.now_iso()))


def manage(prices: dict[str, float], now: float | None = None) -> list[dict]:
    """Run the exit doctrine over every open position. prices: symbol->px."""
    _ensure()
    now = now or time.time()
    events = []
    with db.connect() as conn:
        for pos in open_positions(conn):
            px = float(prices.get(pos["symbol"], 0) or 0)
            if px <= 0:
                continue
            if px > pos["peak_price"]:
                pos["peak_price"] = px
                conn.execute("UPDATE sol_positions SET peak_price=? WHERE id=?", (px, pos["id"]))
            chg = (px / pos["entry_price"] - 1.0) * 100.0
            age = now - pos["opened_ts"]
            if age >= MAX_HOLD_S:
                _close(conn, pos, px, "4h law: time's up", now)
                events.append({"id": pos["id"], "ev": "close", "why": "4h law", "pnl": round(pos["realized"], 4)})
                continue
            if chg <= HARD_STOP_PCT:
                _close(conn, pos, px, "hard stop %.1f%%" % chg, now)
                events.append({"id": pos["id"], "ev": "close", "why": "hard stop", "pnl": round(pos["realized"], 4)})
                continue
            if not pos["tp1_done"] and chg >= TP1_PCT:
                pos["tp1_done"] = 1
                pnl = _record_exit(conn, pos, px, TP1_SELL, "TP1 +%.1f%%: half off on the swing" % chg, now)
                events.append({"id": pos["id"], "ev": "tp1", "pnl": round(pnl, 4)})
            if pos["tp1_done"] and not pos["tp2_done"] and chg >= TP2_PCT:
                pos["tp2_done"] = 1
                pnl = _record_exit(conn, pos, px, TP2_SELL, "TP2 +%.1f%%: quarter more" % chg, now)
                events.append({"id": pos["id"], "ev": "tp2", "pnl": round(pnl, 4)})
            if pos["tp1_done"]:
                trail = max(pos["entry_price"] * 1.01, pos["peak_price"] * TRAIL_GIVEBACK)
                if px <= trail:
                    _close(conn, pos, px, "trail: gave back to %.6f off peak" % trail, now)
                    events.append({"id": pos["id"], "ev": "close", "why": "trail", "pnl": round(pos["realized"], 4)})
                    continue
            if age >= DEAD_AGE_S and chg < DEAD_PNL_PCT:
                _close(conn, pos, px, "dead money: %.0f min old, only %.1f%%" % (age / 60, chg), now)
                events.append({"id": pos["id"], "ev": "close", "why": "dead money", "pnl": round(pos["realized"], 4)})
        conn.commit()
    return events


def _scan_report(quotes: list[dict]) -> dict[str, Any]:
    """The engine's view of the board, fired or not -- so a quiet cycle is
    LEGIBLE instead of mysterious."""
    per: dict[str, Any] = {}
    for strat, fn in OPENERS.items():
        hits = []
        for q in quotes:
            h = fn(q)
            if h:
                hits.append({"symbol": q["symbol"], "score": round(h[0], 1)})
        hits.sort(key=lambda x: -x["score"])
        per[strat] = {"fired": len(hits), "best": hits[0] if hits else None}
    movers = sorted(quotes, key=lambda q: -abs(q["h1"]))[:6]
    return {"per_strategy": per,
            "movers": [{"symbol": q["symbol"], "h1": round(q["h1"], 1),
                        "m5": round(q["m5"], 1), "liq": int(q["liq"]),
                        "vr1h": round(q["vol_ratio_1h"], 1)} for q in movers]}


def cycle() -> dict[str, Any]:
    """One full surf cycle: fetch (discovery, batched, cached), manage exits
    FIRST (the clock rules), then consider openings with fresh exposure."""
    _ensure()
    quotes, ms = discover_quotes(DEFAULT_WATCH)
    prices = {q["symbol"]: q["price"] for q in quotes}
    ev = manage(prices)
    opened = try_open(quotes)
    scan = _scan_report(quotes)
    scan["quotes"] = len(quotes)
    scan["fetch_ms"] = ms
    scan["ts"] = time.time()
    try:
        with db.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO sol_state (k, v) VALUES ('last_scan', ?)",
                         (json.dumps(scan),))
            conn.commit()
    except Exception:
        pass
    return {"quotes": len(quotes), "fetch_ms": ms, "exits": ev,
            "opened": opened, "scan": scan}


def state() -> dict[str, Any]:
    _ensure()
    from app import capital_allocator as ca
    with db.connect() as conn:
        bankroll = _get_bankroll(conn)
        opens = open_positions(conn)
        closed = conn.execute(
            "SELECT symbol, strategy_name, stake, realized, reasoning, exits_json "
            "FROM sol_positions WHERE status='closed' ORDER BY opened_ts DESC LIMIT 20").fetchall()
        exposure = _open_exposure(conn)
        agg = conn.execute(
            "SELECT COUNT(*) n, "
            "SUM(CASE WHEN realized > 0 THEN 1 ELSE 0 END) wins, "
            "SUM(CASE WHEN realized < 0 THEN 1 ELSE 0 END) losses, "
            "COALESCE(SUM(realized), 0) net "
            "FROM sol_positions WHERE status='closed'").fetchone()
        n_closed = int(agg["n"] or 0); wins = int(agg["wins"] or 0)
        losses = int(agg["losses"] or 0); net = float(agg["net"] or 0)
        by_strat = conn.execute(
            "SELECT strategy_name, COUNT(*) n, "
            "SUM(CASE WHEN realized > 0 THEN 1 ELSE 0 END) wins, "
            "COALESCE(SUM(realized), 0) net "
            "FROM sol_positions WHERE status='closed' GROUP BY strategy_name").fetchall()
    learn = {}
    for s in OPENERS:
        cs = ca.class_stats(s)
        learn[s] = sorted(
            [{"cls": k, **{x: round(v[x], 2) for x in ("resolved", "pnl", "roi")}}
             for k, v in cs.items() if v.get("resolved")],
            key=lambda r: -r["roi"])[:4]
    last_scan = {}
    try:
        with db.connect() as conn:
            r = conn.execute("SELECT v FROM sol_state WHERE k='last_scan'").fetchone()
            if r:
                last_scan = json.loads(r[0])
    except Exception:
        pass
    return {"bankroll": round(bankroll, 2), "exposure": round(exposure, 2),
            "scan": last_scan,
            "record": {
                "closed": n_closed, "wins": wins, "losses": losses,
                "scratch": n_closed - wins - losses,
                "winrate": round(wins / n_closed * 100.0, 1) if n_closed else 0.0,
                "net_pnl": round(net, 2),
                "return_pct": round((bankroll - STARTING_BANKROLL) / STARTING_BANKROLL * 100.0, 2),
                "by_strategy": [
                    {"strategy": r["strategy_name"].replace("sol_", ""),
                     "n": int(r["n"]), "wins": int(r["wins"] or 0),
                     "winrate": round(int(r["wins"] or 0) / int(r["n"]) * 100.0, 1) if r["n"] else 0.0,
                     "net": round(float(r["net"] or 0), 2)} for r in by_strat]},
            "fee_pct": FEE_PCT,
            "open": [{k: p[k] for k in ("id", "symbol", "strategy_name", "entry_price",
                                        "remaining_qty", "stake", "realized", "opened_ts",
                                        "tp1_done", "tp2_done", "reasoning")} for p in opens],
            "closed": [dict(r) for r in closed],
            "learning": learn,
            "max_hold_s": MAX_HOLD_S,
            "honesty": {"mode": "paper", "data": "Dexscreener via the one guarded door",
                        "whale_follow": "activity proxy (txn imbalance) today; "
                                        "wallet-level follow lands with the RPC lane",
                        "phantom": "paper board -- when the RPC lane opens, your "
                                   "Phantom address becomes a read-only whale/"
                                   "portfolio source; keys never leave Phantom"}}
