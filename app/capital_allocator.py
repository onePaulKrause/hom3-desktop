"""
v16 -- Paulie capital allocator.

Tracks each strategy's track record. Decides stake size per pick based on
a 3-phase lifecycle:

  SEED       - first 5 resolved picks  - flat 5% of bankroll per pick
  PROBATION  - 5-19 resolved picks      - winners 2-3x base, losers min stake
  CONVICTION - 20+ resolved picks       - top performers 4-5x base

Auto-pause: strategy with ROI <= -20% over 10 resolved picks gets paused.
Revive is manual (requires API call), never automatic.

Aggressive parameters: this is play money.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from app import db


# =============================================================================
# Tunables -- all aggressive since this is shadow-mode play money
# =============================================================================

BASE_STAKE_PCT      = 0.10      # v18: 10% baseline (doubled -- too much capital sat idle)
MAX_STAKE_PCT       = 0.30      # v18: 30% conviction cap (doubled)
MIN_STAKE_PCT       = 0.02      # 2% floor (probation losers stay alive cheaply)

PHASE_THRESHOLDS = {
    "seed":       (0,  4),       # 0-4 resolved picks
    "probation":  (5,  19),      # 5-19 resolved picks
    "conviction": (20, 999_999), # 20+ resolved picks
}

# Probation tier stake multipliers (applied to base stake)
PROBATION_WINNER_MULT  = 2.0    # ROI > 0%
PROBATION_NEUTRAL_MULT = 1.0    # ROI between -10% and 0%
PROBATION_LOSER_MULT   = 0.4    # ROI < -10% (still alive, smaller stake)

# Conviction tier multipliers
CONVICTION_TOP_MULT    = 3.0    # ROI > 25%, hit_rate > 0.5
CONVICTION_GOOD_MULT   = 2.0    # ROI > 10%
CONVICTION_OK_MULT     = 1.0    # ROI > 0%
CONVICTION_BAD_MULT    = 0.4    # ROI < 0% (still alive)

# Auto-pause: -20% ROI over 10+ resolved picks → pause
AUTO_PAUSE_ROI_PCT     = -20.0
AUTO_PAUSE_MIN_PICKS   = 10


# =============================================================================
# Strategy state DB schema (lives in arena.db)
# =============================================================================

def _ensure_tables() -> None:
    """Create v16 tables if missing. Idempotent."""
    with db.connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS arena.arena_strategy_state (
            strategy_name        TEXT PRIMARY KEY,
            enabled              INTEGER NOT NULL DEFAULT 1,
            params_json          TEXT NOT NULL,            -- current params (JSON)
            created_ts           TEXT NOT NULL,
            last_evaluated_ts    TEXT,
            -- Cached perf metrics (recalculated on every resolved pick)
            phase                TEXT NOT NULL DEFAULT 'seed',
            n_picks_total        INTEGER NOT NULL DEFAULT 0,
            n_picks_resolved     INTEGER NOT NULL DEFAULT 0,
            n_wins               INTEGER NOT NULL DEFAULT 0,
            n_losses             INTEGER NOT NULL DEFAULT 0,
            total_pnl            REAL NOT NULL DEFAULT 0,
            total_staked         REAL NOT NULL DEFAULT 0,
            roi_pct              REAL NOT NULL DEFAULT 0,
            hit_rate             REAL NOT NULL DEFAULT 0,
            current_stake_mult   REAL NOT NULL DEFAULT 1.0,
            paused_reason        TEXT
        );
        """)


# =============================================================================
# Phase + multiplier logic
# =============================================================================

def _phase_for(n_resolved: int) -> str:
    for phase, (lo, hi) in PHASE_THRESHOLDS.items():
        if lo <= n_resolved <= hi:
            return phase
    return "conviction"  # fallback


def _stake_multiplier(phase: str, roi_pct: float, hit_rate: float) -> float:
    """Decide the stake multiplier given the strategy's track record."""
    if phase == "seed":
        return 1.0  # everyone gets equal allocation while seeding
    if phase == "probation":
        if roi_pct > 0:
            return PROBATION_WINNER_MULT
        elif roi_pct >= -10:
            return PROBATION_NEUTRAL_MULT
        else:
            return PROBATION_LOSER_MULT
    if phase == "conviction":
        if roi_pct > 25 and hit_rate > 0.5:
            return CONVICTION_TOP_MULT
        elif roi_pct > 10:
            return CONVICTION_GOOD_MULT
        elif roi_pct > 0:
            return CONVICTION_OK_MULT
        else:
            return CONVICTION_BAD_MULT
    return 1.0


# =============================================================================
# Strategy state CRUD
# =============================================================================

def register_strategy(strategy_name: str, default_params: dict) -> None:
    """Idempotent: ensures the strategy row exists. Doesn't override existing
    params (so user param tweaks survive restarts)."""
    _ensure_tables()
    with db.connect() as conn:
        existing = conn.execute(
            "SELECT strategy_name FROM arena_strategy_state WHERE strategy_name = ?",
            (strategy_name,),
        ).fetchone()
        if existing:
            return
        conn.execute(
            """INSERT INTO arena_strategy_state
               (strategy_name, enabled, params_json, created_ts, phase)
               VALUES (?, 1, ?, ?, 'seed')""",
            (strategy_name, json.dumps(default_params), db.now_iso()),
        )
    db.log_event("system", "info",
                 f"Strategy registered: {strategy_name} (phase=seed)")


def list_strategies() -> list[dict]:
    _ensure_tables()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM arena_strategy_state ORDER BY strategy_name"
        ).fetchall()
    return [dict(r) for r in rows]


def get_strategy_state(strategy_name: str) -> dict | None:
    _ensure_tables()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM arena_strategy_state WHERE strategy_name = ?",
            (strategy_name,),
        ).fetchone()
    return dict(row) if row else None


def set_enabled(strategy_name: str, enabled: bool) -> bool:
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE arena_strategy_state SET enabled = ?, "
            "paused_reason = CASE WHEN ? = 1 THEN NULL ELSE paused_reason END "
            "WHERE strategy_name = ?",
            (1 if enabled else 0, 1 if enabled else 0, strategy_name),
        )
    return cur.rowcount > 0


def update_params(strategy_name: str, params: dict) -> bool:
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE arena_strategy_state SET params_json = ? WHERE strategy_name = ?",
            (json.dumps(params), strategy_name),
        )
    return cur.rowcount > 0


# =============================================================================
# Performance recalculation
# =============================================================================

def recalculate_all_performance() -> dict:
    """Sweep all strategies and recompute their track record from
    arena_pick_fingerprints + arena_picks. Called after every resolved pick
    and on startup. Returns summary dict."""
    _ensure_tables()
    summary = {"updated": 0, "auto_paused": 0}

    with db.connect() as conn:
        # Pull aggregate stats joined on fingerprints + picks
        rows = conn.execute("""
            SELECT
                f.strategy_name,
                COUNT(*) AS n_picks_total,
                SUM(CASE WHEN p.status = 'resolved' THEN 1 ELSE 0 END) AS n_resolved,
                SUM(CASE WHEN p.status = 'resolved' AND p.pnl > 0 THEN 1 ELSE 0 END) AS n_wins,
                SUM(CASE WHEN p.status = 'resolved' AND p.pnl <= 0 THEN 1 ELSE 0 END) AS n_losses,
                SUM(CASE WHEN p.status = 'resolved' THEN p.pnl ELSE 0 END) AS total_pnl,
                SUM(CASE WHEN p.status = 'resolved' THEN p.stake ELSE 0 END) AS total_staked
            FROM arena_pick_fingerprints f
            JOIN arena_picks p ON p.id = f.pick_id
            GROUP BY f.strategy_name
        """).fetchall()

        for r in rows:
            strategy_name = r["strategy_name"]
            n_total      = int(r["n_picks_total"] or 0)
            n_resolved   = int(r["n_resolved"] or 0)
            n_wins       = int(r["n_wins"] or 0)
            n_losses     = int(r["n_losses"] or 0)
            total_pnl    = float(r["total_pnl"] or 0)
            total_staked = float(r["total_staked"] or 0)
            hit_rate = (n_wins / max(n_resolved, 1)) if n_resolved > 0 else 0
            roi_pct  = (total_pnl / max(total_staked, 1) * 100) if total_staked > 0 else 0
            phase    = _phase_for(n_resolved)
            stake_mult = _stake_multiplier(phase, roi_pct, hit_rate)

            # Auto-pause check
            paused_reason = None
            current_state = conn.execute(
                "SELECT enabled, paused_reason FROM arena_strategy_state "
                "WHERE strategy_name = ?", (strategy_name,)
            ).fetchone()
            currently_enabled = bool(current_state and current_state["enabled"])

            if (currently_enabled
                    and n_resolved >= AUTO_PAUSE_MIN_PICKS
                    and roi_pct <= AUTO_PAUSE_ROI_PCT):
                paused_reason = (f"auto-paused: ROI {roi_pct:.1f}% over "
                                 f"{n_resolved} resolved picks (threshold "
                                 f"{AUTO_PAUSE_ROI_PCT}%)")
                conn.execute(
                    "UPDATE arena_strategy_state SET enabled = 0, paused_reason = ? "
                    "WHERE strategy_name = ?",
                    (paused_reason, strategy_name),
                )
                summary["auto_paused"] += 1

            conn.execute(
                """UPDATE arena_strategy_state SET
                   phase = ?, n_picks_total = ?, n_picks_resolved = ?,
                   n_wins = ?, n_losses = ?, total_pnl = ?, total_staked = ?,
                   roi_pct = ?, hit_rate = ?,
                   current_stake_mult = ?, last_evaluated_ts = ?
                   WHERE strategy_name = ?""",
                (phase, n_total, n_resolved, n_wins, n_losses, total_pnl,
                 total_staked, roi_pct, hit_rate, stake_mult, db.now_iso(),
                 strategy_name),
            )
            summary["updated"] += 1

            if paused_reason:
                # Log AFTER the connection closes (db.log_event acquires same lock)
                pass  # logged below

    # Post-loop logging
    if summary["auto_paused"] > 0:
        db.log_event("system", "warn",
                     f"Capital allocator auto-paused {summary['auto_paused']} "
                     f"strategy/strategies. Manual revive available in UI.")
    return summary


# =============================================================================
# Stake sizing for a new pick
# =============================================================================

def compute_stake(strategy_name: str, bankroll: float,
                  open_exposure: float = 0.0,
                  edge: float | None = None) -> float:
    """v17: dollar stake for a new pick, sized off AVAILABLE capital.

    Fixes the two sizing sins of v16:
      1) sizes were computed off TOTAL bankroll, ignoring capital already
         deployed in open picks -> concurrent picks over-deployed. Now every
         percentage is of (bankroll - open_exposure).
      2) the candidate's edge never mattered. Now a normalized edge in [0,1]
         scales the stake 0.7x..1.4x, so conviction in the PICK compounds
         with conviction in the STRATEGY, and weak edges size down.
    Hard rails: never above half of what's actually free, never above the
    MAX pct of free capital, zero when nothing is free."""
    state = get_strategy_state(strategy_name)
    if not state or not state["enabled"]:
        return 0.0
    available = max(bankroll - max(open_exposure, 0.0), 0.0)
    if available < 1.0:
        return 0.0
    base = available * BASE_STAKE_PCT
    mult = float(state.get("current_stake_mult", 1.0))
    edge_scale = 1.0
    if edge is not None:
        e = min(max(float(edge), 0.0), 1.0)
        edge_scale = 0.7 + 0.7 * e
    stake = base * mult * edge_scale
    stake = max(stake, available * MIN_STAKE_PCT)
    stake = min(stake, available * MAX_STAKE_PCT, available * 0.5)
    return round(stake, 2)


# =============================================================================
# v17 -- the learning layer: Paulie tests strategies on market FINGERPRINT
# CLASSES, tracks what actually resolved, and explores what it hasn't tried.
# =============================================================================

EXPLORE_BONUS_UNTRIED = 0.35   # a class this strategy has never traded gets a real shot
UCB_C                 = 0.25   # exploration pressure on under-sampled classes
SCORE_WEIGHT          = 0.60   # raw signal still carries most of the decision
ROI_TILT              = 0.50   # learned per-class ROI tilts the choice


def fp_class(fingerprint: dict) -> str:
    """Coarse, stable class from a pick fingerprint's market_state.
    Buckets: liquidity, time-to-resolution, 24h heat, chosen side."""
    ms = (fingerprint or {}).get("market_state", {}) or {}
    liq = float(ms.get("liquidity") or 0)
    days = float(ms.get("days_to_end") or 0)
    vr = float(ms.get("vol_ratio") or 0)
    side = str(ms.get("chosen_side") or "?").lower()
    lb = "hiliq" if liq >= 50000 else ("midliq" if liq >= 5000 else "loliq")
    db_ = "near" if days <= 2 else ("mid" if days <= 14 else "far")
    hb = "hot" if vr >= 3 else ("warm" if vr >= 1 else "calm")
    return "%s/%s/%s/%s" % (lb, db_, hb, side)


def class_stats(strategy_name: str) -> dict[str, dict[str, float]]:
    """Per-fingerprint-class record for one strategy, learned from what has
    actually RESOLVED. Reads the stored market_state JSON -- no new schema."""
    out: dict[str, dict[str, float]] = {}
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT f.market_state, p.status, COALESCE(p.pnl, 0) AS pnl, p.stake "
                "FROM arena_pick_fingerprints f "
                "JOIN arena_picks p ON p.id = f.pick_id "
                "WHERE f.strategy_name = ?", (strategy_name,)).fetchall()
        for r in rows:
            try:
                ms = json.loads(r["market_state"] or "{}")
            except Exception:
                ms = {}
            cls = fp_class({"market_state": ms})
            st = out.setdefault(cls, {"n": 0, "resolved": 0, "pnl": 0.0, "staked": 0.0})
            st["n"] += 1
            if r["status"] == "resolved":
                st["resolved"] += 1
                st["pnl"] += float(r["pnl"] or 0)
                st["staked"] += float(r["stake"] or 0)
        for st in out.values():
            st["roi"] = (st["pnl"] / st["staked"] * 100.0) if st["staked"] > 0 else 0.0
    except Exception:
        return {}
    return out


def learning_choice(strategy_name: str, candidates: list) -> tuple[int, str]:
    """Choose among scored candidates: mostly the signal, but with a real
    exploration budget so untried fingerprint classes get TESTED, and a tilt
    toward classes this strategy has PROVEN. Returns (index, tag)."""
    if not candidates:
        return 0, "exploit"
    stats = class_stats(strategy_name)
    total_resolved = sum(int(s.get("resolved", 0)) for s in stats.values()) or 0
    scores = [float(getattr(c, "score", 0.0)) for c in candidates]
    lo, hi = min(scores), max(scores)
    spread = (hi - lo) or 1.0
    # Guaranteed test budget: if an UNTRIED class is on the board and its raw
    # signal clears 55% of the best, it gets this cycle's trial. Learning
    # requires trials; a proven favourite must not starve the lab forever.
    untried = [(i, scores[i]) for i, c in enumerate(candidates)
               if int((stats.get(fp_class(getattr(c, "fingerprint", {}) or {}), {})
                       ).get("resolved", 0)) == 0]
    worthy = [(i, sc) for i, sc in untried if sc >= 0.55 * hi]
    if worthy:
        i = max(worthy, key=lambda t: t[1])[0]
        return i, "explore:" + fp_class(getattr(candidates[i], "fingerprint", {}) or {})
    best_i, best_v, best_tag = 0, -1e9, "exploit"
    import math
    for i, c in enumerate(candidates):
        cls = fp_class(getattr(c, "fingerprint", {}) or {})
        st = stats.get(cls, {})
        resolved = int(st.get("resolved", 0))
        norm = (scores[i] - lo) / spread
        v = SCORE_WEIGHT * norm
        tag = "exploit"
        if resolved == 0:
            v += EXPLORE_BONUS_UNTRIED
            tag = "explore:" + cls
        else:
            v += UCB_C * math.sqrt(math.log(total_resolved + 1.0) / resolved)
            roi = float(st.get("roi", 0.0))
            v += ROI_TILT * min(max(roi / 100.0, -0.2), 0.3)
            if roi > 10:
                tag = "proven:" + cls
        if v > best_v:
            best_i, best_v, best_tag = i, v, tag
    return best_i, best_tag
