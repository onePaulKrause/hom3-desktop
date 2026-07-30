"""
v12 -- Arena: Paul vs Paulie head-to-head competition.

Two virtual accounts run side-by-side on Polymarket data:
  - PAUL: human-driven, no constraints, manual entries
  - ARBIE: rule-driven, auto-picks every 6h via mechanical scoring (no LLM)

Both:
  - Start at $1,000 virtual bankroll
  - Use real Polymarket prices for entry fill (auto-fetched at click time)
  - Mark-to-market every 5 min off live prices
  - P&L locks when market resolves (auto-detected)

Paulie's brain (cheap mode):
  - Score markets by: whale-backed (≥$10K from top-50 wallet) OR volume breakout (≥10x)
  - Filter: 5-25¢ entry, ≥7 days to resolution
  - Position sizing: max 5% bankroll per pick, max 10 active positions
  - Picks 1-3 top-scored markets every 6h
  - No model tokens used -- purely mechanical
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any

import httpx
from app.net import guarded_async_client, guarded_client

from app import db
from app.polymarket import polymarket, PolyMarket


# home1q: cache for single-market price lookups (the slug-not-in-top-25
# fallback in mark_to_market). Diagnostics (home1m request-timing
# middleware) showed arena_dashboard_tile taking 2-4s because every
# render re-fetched every off-snapshot market's price sequentially, and
# the tile renders mark_to_market twice (Paul + Paulie). This cache +
# the parallelized fetch below removes that cost. TTL matches the
# polymarket snapshot cache (markets don't move fast enough on the
# scale of a dashboard refresh to need fresher than this).
_SINGLE_PRICE_CACHE: dict[str, tuple[float, float]] = {}  # slug -> (price, ts)
_SINGLE_PRICE_TTL = 120.0  # seconds


# ----- Config -----
STARTING_BANKROLL = 1000.0
ARBIE_AUTO_PICK_CADENCE_SECONDS = 6 * 3600          # every 6h
ARBIE_MAX_POSITION_PCT = 0.05                       # 5% of bankroll
ARBIE_MAX_ACTIVE_POSITIONS = 10
ARBIE_MIN_ENTRY_PRICE = 0.05
ARBIE_MAX_ENTRY_PRICE = 0.25
ARBIE_MIN_DAYS_TO_RESOLUTION = 7
ARBIE_VOLUME_BREAKOUT_X = 10.0
ARBIE_WHALE_MIN_USD = 10000.0
MARK_TO_MARKET_INTERVAL_SECONDS = 300               # 5 min

PAUL_ACCOUNT_ID = "paul"
PAULIE_ACCOUNT_ID = "paulie"     # v14: was "arbie"; renamed for clarity since Arbie is now the DeFi arb engine


# ============================================================================
# Data shapes
# ============================================================================

@dataclass
class Account:
    id: str
    name: str
    starting_bankroll: float
    is_auto: bool
    created_ts: str

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "starting_bankroll": self.starting_bankroll,
            "is_auto": self.is_auto,
            "created_ts": self.created_ts,
        }


@dataclass
class Pick:
    id: str
    account_id: str
    market_slug: str
    market_question: str
    market_url: str
    side: str                # 'YES' or 'NO'
    stake: float
    entry_price: float
    fill_ts: str
    exit_price: float | None = None
    exit_ts: str | None = None
    status: str = "open"     # open / resolved / cancelled
    pnl: float | None = None
    reasoning: str | None = None
    thesis: str | None = None
    end_date: str | None = None
    # mark-to-market fields (computed, not stored)
    current_price: float | None = None
    mark_value: float | None = None
    mark_pnl: float | None = None
    mark_pnl_pct: float | None = None

    def as_dict(self) -> dict:
        d = self.__dict__.copy()
        return d


# ============================================================================
# DB helpers
# ============================================================================

def ensure_accounts_seeded() -> None:
    """First-run setup: create PAUL and PAULIE if they don't exist.
    Also handles v13→v14 migration: renames any old 'arbie' account to 'paulie'
    so existing picks/bankroll history are preserved.

    v14b: Fixed deadlock -- db.log_event acquires the same lock as db.connect,
    so calling it inside `with db.connect()` deadlocked. All log_event calls
    now happen AFTER the connection block closes."""
    migration_did_run = False
    with db.connect() as conn:
        # Confirm tables exist before any migration work
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        if "arena_accounts" not in tables:
            return

        # v14 migration: rename legacy 'arbie' -> 'paulie' in both tables.
        try:
            old_exists = conn.execute(
                "SELECT id FROM arena_accounts WHERE id = 'arbie'"
            ).fetchone()
            new_exists = conn.execute(
                "SELECT id FROM arena_accounts WHERE id = 'paulie'"
            ).fetchone()
            if old_exists and not new_exists:
                conn.execute(
                    "UPDATE arena_accounts SET id = 'paulie', name = 'Paulie' "
                    "WHERE id = 'arbie'"
                )
                if "arena_picks" in tables:
                    conn.execute(
                        "UPDATE arena_picks SET account_id = 'paulie' "
                        "WHERE account_id = 'arbie'"
                    )
                migration_did_run = True
        except Exception:
            # Migration failure is non-fatal; just skip
            pass

        existing = {row["id"] for row in conn.execute(
            "SELECT id FROM arena_accounts").fetchall()}
        now = db.now_iso()
        if PAUL_ACCOUNT_ID not in existing:
            conn.execute(
                "INSERT INTO arena_accounts(id, name, starting_bankroll, is_auto, created_ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (PAUL_ACCOUNT_ID, "Paul", STARTING_BANKROLL, 0, now),
            )
        if PAULIE_ACCOUNT_ID not in existing:
            conn.execute(
                "INSERT INTO arena_accounts(id, name, starting_bankroll, is_auto, created_ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (PAULIE_ACCOUNT_ID, "Paulie", STARTING_BANKROLL, 1, now),
            )

    # Log AFTER the connection block has released the lock.
    if migration_did_run:
        db.log_event("system", "info",
                     "v14 migration: renamed 'arbie' account -> 'paulie' "
                     "(arbie name reserved for DeFi arb engine).")


def get_account(account_id: str) -> Account | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM arena_accounts WHERE id = ?", (account_id,)
        ).fetchone()
    if not row:
        return None
    return Account(
        id=row["id"],
        name=row["name"],
        starting_bankroll=row["starting_bankroll"],
        is_auto=bool(row["is_auto"]),
        created_ts=row["created_ts"],
    )


def list_picks(account_id: str, status: str | None = None) -> list[Pick]:
    sql = "SELECT * FROM arena_picks WHERE account_id = ?"
    params: list = [account_id]
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY fill_ts DESC"
    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_pick(r) for r in rows]


def _row_to_pick(row) -> Pick:
    return Pick(
        id=row["id"],
        account_id=row["account_id"],
        market_slug=row["market_slug"],
        market_question=row["market_question"],
        market_url=row["market_url"],
        side=row["side"],
        stake=row["stake"],
        entry_price=row["entry_price"],
        fill_ts=row["fill_ts"],
        exit_price=row["exit_price"],
        exit_ts=row["exit_ts"],
        status=row["status"],
        pnl=row["pnl"],
        reasoning=row["reasoning"],
        thesis=row["thesis"],
        end_date=row["end_date"],
    )


def insert_pick(pick: Pick) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO arena_picks
               (id, account_id, market_slug, market_question, market_url,
                side, stake, entry_price, fill_ts, status, reasoning, thesis, end_date)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (pick.id, pick.account_id, pick.market_slug, pick.market_question,
             pick.market_url, pick.side, pick.stake, pick.entry_price,
             pick.fill_ts, pick.status, pick.reasoning, pick.thesis, pick.end_date),
        )


def update_pick_resolution(pick_id: str, exit_price: float, pnl: float) -> None:
    with db.connect() as conn:
        conn.execute(
            """UPDATE arena_picks
               SET exit_price = ?, exit_ts = ?, status = 'resolved', pnl = ?
               WHERE id = ?""",
            (exit_price, db.now_iso(), pnl, pick_id),
        )


def cancel_pick(pick_id: str) -> bool:
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE arena_picks SET status = 'cancelled', exit_ts = ? "
            "WHERE id = ? AND status = 'open'",
            (db.now_iso(), pick_id),
        )
        return cur.rowcount > 0


# v20: Manual sell at current Polymarket mark
async def sell_pick(pick_id: str, override_price: float | None = None) -> dict:
    """Manually close an open pick at current market price (or override).

    v22: Layered price resolution to handle the most common Polymarket
    edge case -- pick on a market that has fallen off the top-50 active
    snapshot (long-tail positions, near-resolution markets, low-volume
    re-listings, etc). Resolution order:

      1. If override_price provided -> use it directly.
      2. Check snapshot cache (fast path, top markets).
      3. Force-refresh snapshot, recheck.
      4. Per-market lookup by slug (bypasses snapshot, tries active first,
         then closed markets).
      5. If the per-market lookup returns a CLOSED market with a definitive
         outcome, settle at 1.0 (won) or 0.0 (lost) rather than the live
         mid price. This is the "the market actually resolved" path.
      6. Final fallback: return an error with diagnostic detail.
    """
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM arena_picks WHERE id = ?", (pick_id,),
        ).fetchone()
    if not row:
        return {"ok": False, "error": "pick not found"}
    if row["status"] != "open":
        return {"ok": False, "error": f"pick is {row['status']}, not open"}

    pick = Pick(**dict(row))

    exit_price: float | None = None
    price_source = ""

    if override_price is not None:
        exit_price = float(override_price)
        price_source = "override"
    else:
        # Step 2: snapshot cache
        snap = await polymarket.get_snapshot()
        m = next((m for m in snap.markets if m.slug == pick.market_slug), None)
        if m:
            exit_price = m.yes_price if pick.side == "YES" else m.no_price
            price_source = "snapshot_cache"
        else:
            # Step 3: force-refresh snapshot
            snap = await polymarket.get_snapshot(force=True)
            m = next((m for m in snap.markets if m.slug == pick.market_slug), None)
            if m:
                exit_price = m.yes_price if pick.side == "YES" else m.no_price
                price_source = "snapshot_refresh"
            else:
                # Step 4: per-market lookup (bypass snapshot)
                lookup = await polymarket.get_market_by_slug(pick.market_slug)
                if lookup is None:
                    return {
                        "ok": False,
                        "error": (f"market {pick.market_slug} not found on "
                                  "Polymarket (active or closed). Use "
                                  "override_price or /force_resolve."),
                        "diagnostic": "all_lookups_failed",
                    }
                # Step 5: if the market is CLOSED with a definitive outcome
                # we treat it as settled and lock in win/loss.
                if lookup.is_closed and lookup.resolved_outcome in ("yes", "no"):
                    won = (lookup.resolved_outcome == "yes" and pick.side == "YES") or \
                          (lookup.resolved_outcome == "no" and pick.side == "NO")
                    exit_price = 1.0 if won else 0.0
                    price_source = f"resolved_outcome_{lookup.resolved_outcome}"
                else:
                    # Closed but no outcome, or off-snapshot but still tradable.
                    # Use live mid price from lookup.
                    exit_price = (lookup.yes_price if pick.side == "YES"
                                  else lookup.no_price)
                    price_source = ("offsnapshot_closed" if lookup.is_closed
                                    else "offsnapshot_active")

    if pick.entry_price <= 0:
        return {"ok": False, "error": "invalid entry price"}
    if exit_price is None:
        return {"ok": False, "error": "could not resolve exit price"}

    shares = pick.stake / pick.entry_price
    revenue = shares * exit_price
    pnl = revenue - pick.stake

    update_pick_resolution(pick.id, exit_price=exit_price, pnl=pnl)
    db.log_event("system", "info",
                 f"Manual sell ({price_source}): {pick.market_slug} {pick.side} "
                 f"entry {pick.entry_price:.3f} -> exit {exit_price:.3f} "
                 f"P&L ${pnl:+.2f}")
    # home-v0.1 (Sprint 1, trade/v1): emit signed event for the close.
    try:
        from app import ops_chain
        ops_chain.emit("trade/v1", {
            "trigger": "manual_sell",
            "pick_id": pick.id,
            "market_slug": pick.market_slug,
            "side": pick.side,
            "entry_price_bps": int(round(pick.entry_price * 10000)),
            "exit_price_bps": int(round(exit_price * 10000)),
            "pnl_millicents": int(round(pnl * 100000)),
            "price_source": price_source,
        })
    except Exception:
        pass
    return {
        "ok": True,
        "pick_id": pick.id,
        "exit_price": exit_price,
        "pnl": round(pnl, 2),
        "pnl_pct": round((pnl / pick.stake) * 100, 1) if pick.stake > 0 else 0,
        "price_source": price_source,
    }


async def force_resolve_pick(pick_id: str, outcome: str) -> dict:
    """v22: Manual override -- mark a pick as resolved with explicit YES/NO/CANCEL
    outcome when auto-detection has clearly failed. Use sparingly; this is the
    "I checked Polymarket and the market obviously resolved this way but our
    system didn't notice" escape hatch."""
    outcome = outcome.upper().strip()
    if outcome not in ("YES", "NO", "CANCEL"):
        return {"ok": False, "error": "outcome must be YES, NO, or CANCEL"}
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM arena_picks WHERE id = ?", (pick_id,),
        ).fetchone()
    if not row:
        return {"ok": False, "error": "pick not found"}
    if row["status"] != "open":
        return {"ok": False, "error": f"pick is {row['status']}, not open"}
    pick = Pick(**dict(row))

    if outcome == "CANCEL":
        # Refund stake exactly
        update_pick_resolution(pick.id, exit_price=pick.entry_price, pnl=0.0)
        db.log_event("system", "info",
                     f"Force-resolved (CANCEL): {pick.market_slug} {pick.side} "
                     f"refund ${pick.stake:.2f}")
        # home-v0.1 (Sprint 1, trade/v1):
        try:
            from app import ops_chain
            ops_chain.emit("trade/v1", {
                "trigger": "force_resolve_cancel",
                "pick_id": pick.id,
                "market_slug": pick.market_slug,
                "side": pick.side,
                "entry_price_bps": int(round(pick.entry_price * 10000)),
                "exit_price_bps": int(round(pick.entry_price * 10000)),
                "pnl_millicents": 0,
            })
        except Exception:
            pass
        return {"ok": True, "pick_id": pick.id, "outcome": "cancelled", "pnl": 0.0}

    # YES or NO resolution
    settle_price = 1.0 if outcome == pick.side else 0.0
    shares = pick.stake / pick.entry_price if pick.entry_price > 0 else 0
    pnl = shares * settle_price - pick.stake
    update_pick_resolution(pick.id, exit_price=settle_price, pnl=pnl)
    db.log_event("system", "info",
                 f"Force-resolved ({outcome}): {pick.market_slug} {pick.side} "
                 f"entry {pick.entry_price:.3f} settle {settle_price:.1f} "
                 f"P&L ${pnl:+.2f}")
    # home-v0.1 (Sprint 1, trade/v1):
    try:
        from app import ops_chain
        ops_chain.emit("trade/v1", {
            "trigger": "force_resolve",
            "pick_id": pick.id,
            "market_slug": pick.market_slug,
            "side": pick.side,
            "entry_price_bps": int(round(pick.entry_price * 10000)),
            "exit_price_bps": int(round(settle_price * 10000)),
            "pnl_millicents": int(round(pnl * 100000)),
            "outcome": outcome,
        })
    except Exception:
        pass
    return {
        "ok": True,
        "pick_id": pick.id,
        "outcome": outcome,
        "settle_price": settle_price,
        "pnl": round(pnl, 2),
        "pnl_pct": round((pnl / pick.stake) * 100, 1) if pick.stake > 0 else 0,
    }


async def detect_and_resolve_settled_markets() -> dict:
    """v22: Background sweep. For every open Paulie/Paul pick, check if the
    underlying market has resolved. If yes, lock in the settlement. Designed
    to run on a slow cadence (every 10 min) since most picks have long resolve
    windows.

    Strategy: only check picks whose end_date has passed OR who fell out of
    the top-50 snapshot (the most likely-to-have-resolved set). For each,
    fetch via per-market lookup. If closed with a YES/NO outcome, resolve.
    """
    from datetime import datetime, timezone as _tz
    now_dt = datetime.now(tz=_tz.utc)

    open_picks: list[Pick] = []
    for account_id in (PAUL_ACCOUNT_ID, PAULIE_ACCOUNT_ID):
        open_picks.extend(list_picks(account_id, status="open"))
    if not open_picks:
        return {"ok": True, "checked": 0, "resolved": 0}

    snap = await polymarket.get_snapshot()
    snap_slugs = {m.slug for m in snap.markets}

    candidates: list[Pick] = []
    for p in open_picks:
        if p.market_slug in snap_slugs:
            # Still actively tradable in top snapshot -- not a likely resolve
            continue
        candidates.append(p)

    resolved_count = 0
    resolved_details = []
    for p in candidates:
        try:
            lookup = await polymarket.get_market_by_slug(p.market_slug)
        except Exception:
            continue
        if lookup is None:
            continue
        if not lookup.is_closed or lookup.resolved_outcome not in ("yes", "no"):
            continue
        # Settle
        won = (lookup.resolved_outcome == "yes" and p.side == "YES") or \
              (lookup.resolved_outcome == "no" and p.side == "NO")
        settle_price = 1.0 if won else 0.0
        shares = p.stake / p.entry_price if p.entry_price > 0 else 0
        pnl = shares * settle_price - p.stake
        update_pick_resolution(p.id, exit_price=settle_price, pnl=pnl)
        resolved_count += 1
        resolved_details.append({
            "pick_id": p.id,
            "market_slug": p.market_slug,
            "side": p.side,
            "outcome": lookup.resolved_outcome.upper(),
            "pnl": round(pnl, 2),
        })

    if resolved_count > 0:
        db.log_event("system", "info",
                     f"Auto-resolved {resolved_count} settled market(s)")
    return {
        "ok": True,
        "checked": len(candidates),
        "resolved": resolved_count,
        "details": resolved_details,
    }


# v20: Auto profit-taking
# Default rule: if open position is up >=75% AND >=14 days to resolution, sell.
# Tunable per strategy via params (future); single global default for v20.
AUTO_TP_GAIN_PCT = 75.0
AUTO_TP_MIN_DAYS_TO_RESOLVE = 14


async def auto_take_profits() -> dict:
    """Check Paulie's open positions; sell ones meeting the auto-TP rule.
    Returns count of picks sold + total P&L taken."""
    open_picks = list_picks(PAULIE_ACCOUNT_ID, status="open")
    if not open_picks:
        return {"ok": True, "checked": 0, "sold": 0, "pnl_taken": 0}

    snap = await polymarket.get_snapshot()
    sold_count = 0
    pnl_total = 0.0
    sold_details = []
    now_dt = datetime.now(tz=timezone.utc)

    for pick in open_picks:
        m = next((m for m in snap.markets if m.slug == pick.market_slug), None)
        if not m or not m.end_dt:
            continue

        # Days to resolution
        days = (m.end_dt - now_dt).total_seconds() / 86400
        if days < AUTO_TP_MIN_DAYS_TO_RESOLVE:
            continue  # too close to resolution; let it resolve naturally

        current_price = m.yes_price if pick.side == "YES" else m.no_price
        if pick.entry_price <= 0:
            continue
        shares = pick.stake / pick.entry_price
        current_value = shares * current_price
        gain_pct = ((current_value - pick.stake) / pick.stake) * 100

        if gain_pct < AUTO_TP_GAIN_PCT:
            continue

        # Sell it
        result = await sell_pick(pick.id)
        if result.get("ok"):
            sold_count += 1
            pnl_total += result["pnl"]
            sold_details.append({
                "market_slug": pick.market_slug,
                "side": pick.side,
                "gain_pct": round(gain_pct, 1),
                "pnl": result["pnl"],
                "days_to_resolve": round(days, 1),
            })

    if sold_count > 0:
        db.log_event("system", "info",
                     f"Auto profit-take: sold {sold_count} position(s), "
                     f"locked in ${pnl_total:+.2f}")
    return {
        "ok": True,
        "checked": len(open_picks),
        "sold": sold_count,
        "pnl_taken": round(pnl_total, 2),
        "details": sold_details,
    }


# ============================================================================
# Mark-to-market & ROI
# ============================================================================

def calc_pnl_for_pick(pick: Pick, current_yes_price: float | None) -> Pick:
    """Stamp mark-to-market fields on a Pick (in place + returned)."""
    if pick.status == "resolved":
        # Locked P&L
        pick.current_price = pick.exit_price
        pick.mark_pnl = pick.pnl
        pick.mark_value = pick.stake + (pick.pnl or 0)
        pick.mark_pnl_pct = ((pick.pnl or 0) / pick.stake * 100) if pick.stake else 0
        return pick
    if pick.status == "cancelled":
        pick.current_price = pick.entry_price
        pick.mark_pnl = 0.0
        pick.mark_value = pick.stake
        pick.mark_pnl_pct = 0.0
        return pick
    # Open: mark off live price
    if current_yes_price is None:
        pick.current_price = None
        pick.mark_pnl = 0.0
        pick.mark_value = pick.stake
        pick.mark_pnl_pct = 0.0
        return pick
    # Convert to the price for THIS pick's side
    side_price = current_yes_price if pick.side == "YES" else (1.0 - current_yes_price)
    # Entry was at pick.entry_price; if that was already side-adjusted at fill we're consistent.
    # P&L = stake * (current_side_price / entry_price - 1)
    if pick.entry_price <= 0:
        pick.mark_pnl = 0.0
    else:
        pick.mark_pnl = pick.stake * (side_price / pick.entry_price - 1.0)
    pick.current_price = side_price
    pick.mark_value = pick.stake + pick.mark_pnl
    pick.mark_pnl_pct = (pick.mark_pnl / pick.stake * 100) if pick.stake else 0.0
    return pick


async def mark_to_market(account_id: str) -> dict:
    """Compute current bankroll + ROI for one account using live polymarket prices."""
    account = get_account(account_id)
    if not account:
        return {"error": "account not found"}

    open_picks = list_picks(account_id, status="open")
    resolved = list_picks(account_id, status="resolved")

    # Resolved P&L (locked)
    resolved_pnl = sum((p.pnl or 0) for p in resolved)
    resolved_stake_returned = sum(p.stake for p in resolved)

    # For open picks, fetch current price for each market
    snap = await polymarket.get_snapshot()
    price_lookup: dict[str, float] = {m.slug: m.yes_price for m in snap.markets}

    # If a market isn't in the cached snapshot's top-25, fetch it directly.
    # home1q: check the single-price cache first, then fetch only the
    # still-missing slugs CONCURRENTLY (was sequential, which made the
    # dashboard tile slow when several open picks were off-snapshot).
    missing_slugs = [p.market_slug for p in open_picks if p.market_slug not in price_lookup]
    if missing_slugs:
        now = time.time()
        still_missing: list[str] = []
        for slug in missing_slugs:
            cached = _SINGLE_PRICE_CACHE.get(slug)
            if cached and (now - cached[1]) < _SINGLE_PRICE_TTL:
                price_lookup[slug] = cached[0]
            else:
                still_missing.append(slug)

        if still_missing:
            async with guarded_async_client(timeout=10.0) as client:
                # Fetch concurrently rather than one-at-a-time.
                results = await asyncio.gather(
                    *[_fetch_single_market_yes_price(client, slug)
                      for slug in still_missing],
                    return_exceptions=True,
                )
            fetch_ts = time.time()
            for slug, price in zip(still_missing, results):
                if isinstance(price, Exception):
                    continue
                if price is not None:
                    price_lookup[slug] = price
                    _SINGLE_PRICE_CACHE[slug] = (price, fetch_ts)

    open_pnl = 0.0
    open_stake = 0.0
    marked_open: list[Pick] = []
    for p in open_picks:
        yes_price = price_lookup.get(p.market_slug)
        marked = calc_pnl_for_pick(p, yes_price)
        open_pnl += marked.mark_pnl or 0
        open_stake += marked.stake
        marked_open.append(marked)

    # Cash = starting bankroll - all stakes-into-positions + resolved-pnl + resolved-stake-returned
    cash = account.starting_bankroll - open_stake - sum(p.stake for p in resolved) \
           + resolved_stake_returned + resolved_pnl
    current_value = cash + open_stake + open_pnl
    roi_pct = (current_value - account.starting_bankroll) / account.starting_bankroll * 100

    # Hit rate over resolved
    wins = sum(1 for p in resolved if (p.pnl or 0) > 0)
    losses = sum(1 for p in resolved if (p.pnl or 0) <= 0)
    hit_rate = (wins / (wins + losses) * 100) if (wins + losses) else 0.0

    return {
        "account_id": account.id,
        "name": account.name,
        "is_auto": account.is_auto,
        "starting_bankroll": account.starting_bankroll,
        "cash": round(cash, 2),
        "open_stake": round(open_stake, 2),
        "open_pnl": round(open_pnl, 2),
        "current_value": round(current_value, 2),
        "roi_pct": round(roi_pct, 2),
        "open_count": len(open_picks),
        "resolved_count": len(resolved),
        "wins": wins,
        "losses": losses,
        "hit_rate": round(hit_rate, 1),
        "open_picks": [_pick_to_dict(p) for p in marked_open],
        "resolved_picks": [_pick_to_dict(p) for p in resolved],
    }


def _pick_to_dict(p: Pick) -> dict:
    return {
        "id": p.id,
        "market_slug": p.market_slug,
        "market_question": p.market_question,
        "market_url": p.market_url,
        "side": p.side,
        "stake": round(p.stake, 2),
        "entry_price": round(p.entry_price, 4),
        "fill_ts": p.fill_ts,
        "exit_price": round(p.exit_price, 4) if p.exit_price is not None else None,
        "exit_ts": p.exit_ts,
        "status": p.status,
        "pnl": round(p.pnl, 2) if p.pnl is not None else None,
        "reasoning": p.reasoning,
        "thesis": p.thesis,
        "end_date": p.end_date,
        "current_price": round(p.current_price, 4) if p.current_price is not None else None,
        "mark_pnl": round(p.mark_pnl, 2) if p.mark_pnl is not None else None,
        "mark_pnl_pct": round(p.mark_pnl_pct, 2) if p.mark_pnl_pct is not None else None,
        "mark_value": round(p.mark_value, 2) if p.mark_value is not None else None,
    }


async def _fetch_single_market_yes_price(
    client: httpx.AsyncClient, slug: str
) -> float | None:
    """Fallback fetch when a market isn't in the cached top-25 snapshot."""
    try:
        r = await client.get(
            f"https://gamma-api.polymarket.com/markets",
            params={"slug": slug, "limit": 1},
        )
        if r.status_code != 200:
            return None
        data = r.json()
        if not data:
            return None
        m = data[0] if isinstance(data, list) else data
        prices = m.get("outcomePrices")
        if isinstance(prices, str):
            import json
            try:
                prices = json.loads(prices)
            except Exception:
                return None
        if isinstance(prices, list) and len(prices) >= 2:
            return float(prices[0]) if prices[0] else None
    except Exception:
        return None
    return None


# ============================================================================
# Auto-resolution detection
# ============================================================================

async def auto_resolve_finished_markets() -> int:
    """Check all open picks for markets that have resolved on Polymarket.
    Lock in P&L. Returns count resolved."""
    open_picks: list[Pick] = []
    for acct in (PAUL_ACCOUNT_ID, PAULIE_ACCOUNT_ID):
        open_picks.extend(list_picks(acct, status="open"))

    if not open_picks:
        return 0

    resolved_count = 0
    async with guarded_async_client(timeout=10.0) as client:
        for pick in open_picks:
            outcome = await _fetch_market_resolution(client, pick.market_slug)
            if outcome is None:
                continue
            # outcome: 1.0 = YES won, 0.0 = NO won
            won = (pick.side == "YES" and outcome >= 0.99) or \
                  (pick.side == "NO" and outcome <= 0.01)
            if won:
                # Stake at entry_price returns 1.0/entry × stake gross; net = stake × (1/entry - 1)
                gross_payout = pick.stake / pick.entry_price if pick.entry_price > 0 else pick.stake
                pnl = gross_payout - pick.stake
                update_pick_resolution(pick.id, exit_price=1.0, pnl=pnl)
                _emit_auto_resolve(pick, exit_price=1.0, pnl=pnl, won=True)
            else:
                # Lost the stake
                update_pick_resolution(pick.id, exit_price=0.0, pnl=-pick.stake)
                _emit_auto_resolve(pick, exit_price=0.0, pnl=-pick.stake, won=False)
            resolved_count += 1
    return resolved_count


def _emit_auto_resolve(pick: Pick, exit_price: float, pnl: float, won: bool) -> None:
    """home-v0.1 (Sprint 1, trade/v1): emit signed event for auto-resolved
    settlement. Pulled into a helper so both win and loss branches use the
    same payload schema."""
    try:
        from app import ops_chain
        ops_chain.emit("trade/v1", {
            "trigger": "auto_resolve",
            "pick_id": pick.id,
            "market_slug": pick.market_slug,
            "side": pick.side,
            "entry_price_bps": int(round(pick.entry_price * 10000)),
            "exit_price_bps": int(round(exit_price * 10000)),
            "pnl_millicents": int(round(pnl * 100000)),
            "won": won,
        })
    except Exception:
        pass


async def _fetch_market_resolution(
    client: httpx.AsyncClient, slug: str
) -> float | None:
    """Return 1.0/0.0 if market resolved, None if still open."""
    try:
        r = await client.get(
            f"https://gamma-api.polymarket.com/markets",
            params={"slug": slug, "limit": 1},
        )
        if r.status_code != 200:
            return None
        data = r.json()
        if not data:
            return None
        m = data[0] if isinstance(data, list) else data
        # Closed flag + outcomePrices crystallized to 0/1
        closed = bool(m.get("closed"))
        if not closed:
            return None
        prices = m.get("outcomePrices")
        if isinstance(prices, str):
            import json
            try:
                prices = json.loads(prices)
            except Exception:
                return None
        if isinstance(prices, list) and len(prices) >= 2:
            try:
                return float(prices[0])
            except (TypeError, ValueError):
                return None
    except Exception:
        return None
    return None


# ============================================================================
# Pick recording
# ============================================================================

async def record_fill(
    *,
    account_id: str,
    market_slug: str,
    side: str,
    stake: float,
    thesis: str | None = None,
    reasoning: str | None = None,
    override_price: float | None = None,
) -> dict:
    """Log a new pick. Auto-fetches current price unless override_price given."""
    account = get_account(account_id)
    if not account:
        return {"ok": False, "error": "account not found"}
    if side not in ("YES", "NO"):
        return {"ok": False, "error": "side must be YES or NO"}
    if stake <= 0:
        return {"ok": False, "error": "stake must be positive"}

    # Fetch market metadata + current price
    async with guarded_async_client(timeout=10.0) as client:
        try:
            r = await client.get(
                "https://gamma-api.polymarket.com/markets",
                params={"slug": market_slug, "limit": 1},
            )
            if r.status_code != 200:
                return {"ok": False, "error": f"polymarket API returned {r.status_code}"}
            data = r.json()
            if not data:
                return {"ok": False, "error": f"market not found: {market_slug}"}
            m = data[0] if isinstance(data, list) else data
        except Exception as exc:
            return {"ok": False, "error": f"fetch failed: {exc}"}

    prices = m.get("outcomePrices")
    if isinstance(prices, str):
        import json
        try:
            prices = json.loads(prices)
        except Exception:
            prices = []
    if not isinstance(prices, list) or len(prices) < 2:
        return {"ok": False, "error": "could not read market prices"}

    yes_price = float(prices[0]) if prices[0] else 0.0
    no_price = float(prices[1]) if prices[1] else 0.0
    side_price = yes_price if side == "YES" else no_price
    if override_price is not None and override_price > 0:
        side_price = override_price

    if side_price <= 0:
        return {"ok": False, "error": "fill price must be > 0"}

    pick = Pick(
        id=str(uuid.uuid4()),
        account_id=account_id,
        market_slug=market_slug,
        market_question=str(m.get("question", ""))[:400],
        market_url=f"https://polymarket.com/event/{market_slug}",
        side=side,
        stake=stake,
        entry_price=side_price,
        fill_ts=db.now_iso(),
        thesis=thesis,
        reasoning=reasoning,
        end_date=str(m.get("endDate", "") or ""),
    )
    insert_pick(pick)
    db.log_event("system", "info",
                 f"Arena: {account.name} opened {side} on '{pick.market_question[:60]}' "
                 f"@ {side_price:.3f} for ${stake:.2f}")
    # home-v0.1 (Sprint 1, pick/v1): emit signed Logbook event after the pick
    # is durably inserted. Best-effort; never blocks the open.
    # home1h: v1 canonical bytes forbid floats. Convert money to integer
    # millicents (1.00 USD = 100000) and prices to integer basis-points
    # (0.42 = 4200 bps). Display layer converts back at render time.
    try:
        from app import ops_chain
        ops_chain.emit("pick/v1", {
            "pick_id": pick.id,
            "account_id": account_id,
            "account_name": account.name,
            "market_slug": market_slug,
            "market_question": pick.market_question,
            "side": side,
            "stake_millicents": int(round(stake * 100000)),
            "entry_price_bps": int(round(side_price * 10000)),
            "thesis": (thesis or "")[:200],
        })
    except Exception:
        pass
    return {"ok": True, "pick": _pick_to_dict(pick)}


# ============================================================================
# Paulie's brain (cheap mode, mechanical)
# ============================================================================

PAULIE_STRATEGY_NAME = "volume_breakout_v1"


async def paulie_score_markets(snap) -> list[tuple[float, PolyMarket, str, dict]]:
    """Score markets for Paulie's lottery-ticket-with-whale-or-volume thesis.
    Returns list of (score, market, reasoning, fingerprint) sorted desc.

    v15: Each candidate carries a rich fingerprint dict with strategy params,
    market state at pick time, and score breakdown -- saved to
    arena_pick_fingerprints when the pick is committed."""
    candidates: list[tuple[float, PolyMarket, str, dict]] = []
    now_dt = datetime.now(tz=timezone.utc)

    # Strategy parameters in effect for this scoring run
    strategy_params = {
        "entry_band":         [ARBIE_MIN_ENTRY_PRICE, ARBIE_MAX_ENTRY_PRICE],
        "min_days_to_resolution": ARBIE_MIN_DAYS_TO_RESOLUTION,
        "volume_breakout_x":  ARBIE_VOLUME_BREAKOUT_X,
        "min_liquidity":      1000,
        "sweet_spot_band":    [0.08, 0.18],
    }

    for m in snap.markets:
        # Filter: price band
        if not (ARBIE_MIN_ENTRY_PRICE <= m.yes_price <= ARBIE_MAX_ENTRY_PRICE):
            if not (ARBIE_MIN_ENTRY_PRICE <= m.no_price <= ARBIE_MAX_ENTRY_PRICE):
                continue
        if m.end_dt is None:
            continue
        days_to_end = (m.end_dt - now_dt).total_seconds() / 86400
        if days_to_end < ARBIE_MIN_DAYS_TO_RESOLUTION:
            continue
        if m.liquidity < 1000:
            continue

        score = 0.0
        bits: list[str] = []
        score_breakdown = {}

        vol_ratio = m.volume_24h / max(m.liquidity, 1)
        if vol_ratio >= ARBIE_VOLUME_BREAKOUT_X:
            score += 50
            score_breakdown["volume_breakout"] = 50
            bits.append(f"vol breakout {vol_ratio:.1f}x liq")
        elif vol_ratio >= 3:
            score += 20
            score_breakdown["volume_elevated"] = 20
            bits.append(f"vol elevated {vol_ratio:.1f}x liq")

        if abs(m.move_pct_1h) >= 5:
            score += 15
            score_breakdown["one_hour_move"] = 15
            bits.append(f"1h move {m.move_pct_1h:+.1f}%")

        target = m.yes_price if m.yes_price <= 0.5 else m.no_price
        if 0.08 <= target <= 0.18:
            score += 10
            score_breakdown["sweet_spot"] = 10
            bits.append(f"sweet spot price")

        if days_to_end < 30:
            score += 5
            score_breakdown["time_urgency"] = 5
            bits.append(f"{days_to_end:.0f}d to resolve")

        if score > 0:
            chosen_side = "YES" if m.yes_price <= m.no_price else "NO"
            chosen_price = m.yes_price if chosen_side == "YES" else m.no_price
            reasoning = (
                f"Paulie auto-pick: {chosen_side} @ {chosen_price:.3f} | "
                + " · ".join(bits)
            )

            # v15: full market state snapshot + score detail for learning
            fingerprint = {
                "strategy_name": PAULIE_STRATEGY_NAME,
                "strategy_params": strategy_params,
                "market_state": {
                    "yes_price":      m.yes_price,
                    "no_price":       m.no_price,
                    "liquidity":      m.liquidity,
                    "volume_24h":     m.volume_24h,
                    "vol_ratio":      round(vol_ratio, 3),
                    "move_pct_1h":    round(m.move_pct_1h, 3),
                    "days_to_end":    round(days_to_end, 2),
                    "chosen_side":    chosen_side,
                    "chosen_price":   chosen_price,
                },
                "score_breakdown": score_breakdown,
                "total_score":     score,
                "expected_resolution": m.end_dt.isoformat() if m.end_dt else None,
            }
            candidates.append((score, m, reasoning, fingerprint))

    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates


async def paulie_auto_pick(force: bool = False) -> dict:
    """Run Paulie's pick logic. Picks 1-3 top-scored markets if any pass."""
    arbie = get_account(PAULIE_ACCOUNT_ID)
    if not arbie:
        return {"ok": False, "error": "arbie account not seeded"}

    # Position cap check
    open_picks = list_picks(PAULIE_ACCOUNT_ID, status="open")
    open_slugs = {p.market_slug for p in open_picks}
    slots_available = max(0, ARBIE_MAX_ACTIVE_POSITIONS - len(open_picks))
    if slots_available == 0 and not force:
        return {"ok": False, "error": "paulie at max positions", "picks_made": 0}

    # Mark-to-market to know current bankroll
    mtm = await mark_to_market(PAULIE_ACCOUNT_ID)
    current_bankroll = mtm.get("current_value", arbie.starting_bankroll)

    # v16: load market snapshot once, reuse across all strategies
    snap = await polymarket.get_snapshot()
    if not snap.markets:
        return {"ok": False, "error": "no market data available", "picks_made": 0}

    # v16: run every enabled strategy, collect ranked candidates per strategy
    from app import strategies
    from app import capital_allocator

    # Make sure all strategies are registered
    for s_name in strategies.list_strategy_names():
        s_cls = strategies.STRATEGY_CLASSES[s_name]
        capital_allocator.register_strategy(
            f"{s_cls.name}_{s_cls.version}", s_cls.default_params
        )

    # Recompute performance before picking so stake mults are fresh
    capital_allocator.recalculate_all_performance()

    states_by_full_name = {s["strategy_name"]: s for s in capital_allocator.list_strategies()}

    picks_made = []
    per_strategy_results = {}
    open_exposure = 0.0
    placed_now = 0.0
    try:
        with db.connect() as _c:
            _r = _c.execute("SELECT COALESCE(SUM(stake),0) FROM arena_picks "
                            "WHERE account_id = ? AND status = 'open'", (PAULIE_ACCOUNT_ID,)).fetchone()
            open_exposure = float(_r[0] or 0.0)
    except Exception:
        open_exposure = 0.0

    for s_name in strategies.list_strategy_names():
        s_cls = strategies.STRATEGY_CLASSES[s_name]
        full_name = f"{s_cls.name}_{s_cls.version}"
        state = states_by_full_name.get(full_name)
        if not state or not state["enabled"]:
            per_strategy_results[full_name] = {"picked": 0, "skipped": "disabled"}
            continue
        if slots_available <= 0:
            per_strategy_results[full_name] = {"picked": 0, "skipped": "no slots"}
            continue

        # Instantiate with persisted params (allows future tuning)
        try:
            params = json.loads(state.get("params_json") or "{}")
        except Exception:
            params = None
        strategy = strategies.get_strategy(s_name, params=params)
        if not strategy:
            continue

        # Score markets with this strategy
        try:
            candidates = await strategy.score_markets(snap)
        except Exception as exc:
            db.log_event("system", "warn",
                         f"Strategy {full_name} failed to score: {exc}")
            per_strategy_results[full_name] = {"picked": 0, "skipped": f"error: {exc}"}
            continue

        # Skip markets paulie already has open
        candidates = [c for c in candidates if c.market.slug not in open_slugs]
        if not candidates:
            per_strategy_results[full_name] = {"picked": 0, "skipped": "no candidates"}
            continue

        # v17: each strategy gets ONE pick per cycle -- chosen by the
        # LEARNING layer (signal + exploration of untried fingerprint
        # classes + tilt toward proven ones), not blind argmax.
        pick_i, pick_tag = capital_allocator.learning_choice(full_name, candidates)
        top = candidates[pick_i]
        _scores = [float(getattr(c, "score", 0.0)) for c in candidates]
        _lo, _hi = min(_scores), max(_scores)
        edge = ((top.score - _lo) / (_hi - _lo)) if _hi > _lo else 0.5
        stake = capital_allocator.compute_stake(
            full_name, current_bankroll,
            open_exposure=open_exposure + placed_now, edge=edge)
        if stake <= 0:
            per_strategy_results[full_name] = {"picked": 0, "skipped": "stake=0 (no free capital)"}
            continue

        result = await record_fill(
            account_id=PAULIE_ACCOUNT_ID,
            market_slug=top.market.slug,
            side=top.side,
            stake=round(stake, 2),
            reasoning=f"[{full_name} {pick_tag} score {top.score:.0f}] {top.reasoning}",
        )
        if result.get("ok"):
            picks_made.append(result["pick"])
            placed_now += stake
            slots_available -= 1
            open_slugs.add(top.market.slug)  # don't double-pick same market
            try:
                pick_id = result["pick"].get("id") if isinstance(result.get("pick"), dict) else None
                if pick_id:
                    save_pick_fingerprint(pick_id, top.fingerprint)
            except Exception as exc:
                db.log_event("system", "warn", f"fingerprint save failed: {exc}")
            per_strategy_results[full_name] = {
                "picked": 1, "score": top.score, "stake": stake,
                "phase": state.get("phase"), "stake_mult": state.get("current_stake_mult"),
            }
        else:
            per_strategy_results[full_name] = {
                "picked": 0, "skipped": result.get("error", "record_fill failed"),
            }

    return {
        "ok": True,
        "picks_made": len(picks_made),
        "picks": picks_made,
        "per_strategy": per_strategy_results,
        "bankroll": current_bankroll,
    }


def save_pick_fingerprint(pick_id: str, fingerprint: dict) -> None:
    """v15: persist a Paulie pick's strategy fingerprint to arena_pick_fingerprints."""
    import json
    with db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO arena_pick_fingerprints "
            "(pick_id, strategy_name, strategy_params, market_state, "
            "score_breakdown, expected_resolution, created_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                pick_id,
                fingerprint.get("strategy_name", "unknown"),
                json.dumps(fingerprint.get("strategy_params", {})),
                json.dumps(fingerprint.get("market_state", {})),
                json.dumps({
                    "breakdown": fingerprint.get("score_breakdown", {}),
                    "total":     fingerprint.get("total_score", 0),
                }),
                fingerprint.get("expected_resolution"),
                db.now_iso(),
            ),
        )


# ============================================================================
# Background loop
# ============================================================================

class ArenaLoop:
    """Background task: periodic mark-to-market + Paulie auto-pick + auto-resolve
    + daily VC scraper."""

    def __init__(self) -> None:
        self._last_arbie_pick: float = 0.0
        self._last_resolution_check: float = 0.0
        self._last_vc_ingest: float = 0.0
        self._last_tc_ingest: float = 0.0
        self._last_auto_snapshot: float = time.time()  # startup snapshot just ran
        self._last_watchlist_eval: float = 0.0
        self._last_opp_scan: float = 0.0
        self._last_persistence_update: float = 0.0
        self._last_auto_tp: float = 0.0
        self._last_resolution_sweep: float = 0.0  # v22: settled-market detector
        self._last_status: dict = {}
        self._task: asyncio.Task | None = None

    async def run(self) -> None:
        """Main loop. Started by main.py lifespan."""
        ensure_accounts_seeded()
        while True:
            try:
                now = time.time()
                # Auto-resolve every 5 min
                if now - self._last_resolution_check > 300:
                    self._last_resolution_check = now
                    resolved = await auto_resolve_finished_markets()
                    if resolved > 0:
                        db.log_event("system", "info",
                                     f"Arena: auto-resolved {resolved} pick(s)")
                # Paulie picks every 6h
                if now - self._last_arbie_pick > ARBIE_AUTO_PICK_CADENCE_SECONDS:
                    self._last_arbie_pick = now
                    result = await paulie_auto_pick()
                    if result.get("picks_made", 0) > 0:
                        db.log_event("system", "info",
                                     f"Arena: Paulie auto-picked {result['picks_made']} market(s)")

                # v14: Daily SEC Form D scraper (24h cadence)
                if now - self._last_vc_ingest > 86400:
                    self._last_vc_ingest = now
                    try:
                        from app import vc_database
                        result = await vc_database.ingest_form_d_daily()
                        if result.get("ok"):
                            db.log_event("system", "info",
                                         f"VC SEC: +{result['companies_added']} co, "
                                         f"+{result['rounds_added']} rounds")
                    except Exception as exc:
                        db.log_event("system", "warn", f"VC SEC scraper failed: {exc}")

                # v20: Daily TechCrunch scraper (24h cadence, offset 12h to spread load)
                if now - self._last_tc_ingest > 86400:
                    self._last_tc_ingest = now
                    try:
                        from app import vc_database
                        result = await vc_database.ingest_techcrunch_daily()
                        if result.get("ok"):
                            db.log_event("system", "info",
                                         f"VC TC: +{result['companies_added']} co, "
                                         f"+{result['rounds_added']} rounds")
                    except Exception as exc:
                        db.log_event("system", "warn", f"VC TC scraper failed: {exc}")

                # v15: Daily auto-snapshot (24h cadence)
                if now - self._last_auto_snapshot > 86400:
                    self._last_auto_snapshot = now
                    try:
                        from app import backup
                        snap_path = backup.take_auto_snapshot()
                        if snap_path:
                            from pathlib import Path
                            db.log_event("system", "info",
                                         f"24h auto-snapshot: {Path(snap_path).name}")
                    except Exception as exc:
                        db.log_event("system", "warn", f"24h auto-snapshot failed: {exc}")

                # v19: Watchlist evaluation (every 5 min)
                if now - self._last_watchlist_eval > 300:
                    self._last_watchlist_eval = now
                    try:
                        from app import watchlist
                        r = await watchlist.evaluate_all()
                        if r.get("fired", 0) > 0:
                            db.log_event("system", "info",
                                         f"Watchlist: {r['fired']} alert(s) fired")
                    except Exception as exc:
                        db.log_event("system", "warn", f"Watchlist eval failed: {exc}")

                # v19: DEX opportunity scan (every 2 min)
                if now - self._last_opp_scan > 120:
                    self._last_opp_scan = now
                    try:
                        from app import opportunities as opps
                        await opps.scan_all_pairs()
                    except Exception as exc:
                        db.log_event("system", "warn", f"Opportunity scan failed: {exc}")

                # v19: Update persistence checkpoints (every 30s)
                if now - self._last_persistence_update > 30:
                    self._last_persistence_update = now
                    try:
                        from app import opportunities as opps
                        await opps.update_persistence()
                    except Exception:
                        pass  # silent -- runs constantly

                # v20: Auto profit-taking (every 15 min)
                if now - self._last_auto_tp > 900:
                    self._last_auto_tp = now
                    try:
                        r = await auto_take_profits()
                        if r.get("sold", 0) > 0:
                            db.log_event("system", "info",
                                         f"Auto-TP: sold {r['sold']} position(s), "
                                         f"locked ${r['pnl_taken']:+.2f}")
                    except Exception as exc:
                        db.log_event("system", "warn", f"Auto-TP failed: {exc}")

                # v22: Settled-market detection (every 10 min)
                # Catches picks where the market has resolved but our system
                # didn't notice (because the market fell off the top-50 snap).
                if now - self._last_resolution_sweep > 600:
                    self._last_resolution_sweep = now
                    try:
                        r = await detect_and_resolve_settled_markets()
                        # logging happens inside the function if anything resolved
                    except Exception as exc:
                        db.log_event("system", "warn",
                                     f"Settled-market sweep failed: {exc}")

                # v20: EOD report fires once after 4pm PT
                try:
                    from app import eod_report
                    await eod_report.maybe_fire()
                except Exception:
                    pass
            except Exception as exc:
                db.log_event("system", "error", f"Arena loop error: {exc}")
            await asyncio.sleep(60)


arena_loop = ArenaLoop()
