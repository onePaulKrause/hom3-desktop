"""
Paul — operator's live Polymarket trading.

Where Paulie is the bot, Paul is the operator competing with the bot.
Same markets, same surface — but Paul is human discretion + manual orders.

Architecture:
  - Market data: reuse app/polymarket.py (already fetches markets, prices,
    leaderboards, top traders)
  - Trading: POST to Polymarket's CLOB API with operator's signed orders
  - PIN-gated: every order requires room:office PIN at point of placement
    (spending real money == destructive action)
  - Chain-signed: every order emits paul/v1 event so forensic trail matches
    Paulie's trade/v1 trail; direct comparison of operator vs bot P&L

Scope discipline (per home0d scope):
  - Read markets, see positions, place trades — that's it
  - No fancy charting, no portfolio analytics in v0.1
  - Operator's API credentials live in .env (POLYMARKET_API_KEY, etc.)

Schema:
  logbook.paul_orders
    id                INTEGER PRIMARY KEY
    market_slug       TEXT     — which market
    outcome           TEXT     — YES / NO
    side              TEXT     — BUY / SELL
    size_usdc         REAL     — order size
    limit_price       REAL     — limit price 0..1
    status            TEXT     — pending | placed | filled | failed | cancelled
    polymarket_order_id TEXT   — once placed, the CLOB's order id
    placed_ts         TEXT
    filled_ts         TEXT
    notes             TEXT

  logbook.paul_positions
    market_slug       TEXT PRIMARY KEY (composite with outcome)
    outcome           TEXT
    shares            REAL
    avg_cost          REAL
    last_updated_ts   TEXT
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from typing import Any


PAUL_SCHEMA = """
CREATE TABLE IF NOT EXISTS logbook.paul_orders (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    market_slug           TEXT NOT NULL,
    outcome               TEXT NOT NULL,
    side                  TEXT NOT NULL,        -- 'BUY' | 'SELL'
    size_usdc             REAL NOT NULL,
    limit_price           REAL NOT NULL,        -- 0.0 .. 1.0
    status                TEXT NOT NULL DEFAULT 'pending',
    polymarket_order_id   TEXT,
    placed_ts             TEXT,
    filled_ts             TEXT,
    last_error            TEXT,
    notes                 TEXT,
    created_ts            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS logbook.idx_paul_orders_status
    ON paul_orders(status, created_ts);

CREATE TABLE IF NOT EXISTS logbook.paul_positions (
    market_slug       TEXT NOT NULL,
    outcome           TEXT NOT NULL,
    shares            REAL NOT NULL DEFAULT 0,
    avg_cost          REAL NOT NULL DEFAULT 0,
    last_updated_ts   TEXT NOT NULL,
    PRIMARY KEY (market_slug, outcome)
);
"""


VALID_OUTCOMES = ("YES", "NO")
VALID_SIDES = ("BUY", "SELL")
VALID_STATUSES = ("pending", "placed", "filled", "failed", "cancelled")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db(conn: sqlite3.Connection) -> None:
    """Create paul tables.  Idempotent."""
    conn.executescript(PAUL_SCHEMA)


# ---------------------------------------------------------------------------
# Order creation — DB record only, not placement
# ---------------------------------------------------------------------------

def create_order(
    conn: sqlite3.Connection,
    *,
    market_slug: str,
    outcome: str,
    side: str,
    size_usdc: float,
    limit_price: float,
    notes: str = "",
) -> dict[str, Any]:
    """Record an order in the DB.  Does NOT place it on Polymarket yet —
    placement happens via place_order() which is PIN-gated.

    Validates inputs.  Emits paul/v1 with action='created'.
    """
    outcome = outcome.upper().strip()
    side = side.upper().strip()
    if outcome not in VALID_OUTCOMES:
        raise ValueError(f"outcome must be one of {VALID_OUTCOMES}")
    if side not in VALID_SIDES:
        raise ValueError(f"side must be one of {VALID_SIDES}")
    if size_usdc <= 0:
        raise ValueError("size_usdc must be > 0")
    if not (0.0 <= limit_price <= 1.0):
        raise ValueError("limit_price must be in [0.0, 1.0]")
    if not market_slug.strip():
        raise ValueError("market_slug required")

    cur = conn.execute(
        """INSERT INTO logbook.paul_orders
           (market_slug, outcome, side, size_usdc, limit_price,
            status, notes, created_ts)
           VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)""",
        (
            market_slug.strip(), outcome, side, size_usdc, limit_price,
            notes, _now_iso(),
        ),
    )
    order_id = cur.lastrowid

    try:
        from app import ops_chain
        ops_chain.emit("paul/v1", {
            "action": "created",
            "order_id": order_id,
            "market_slug": market_slug,
            "outcome": outcome,
            "side": side,
            "size_usdc": size_usdc,
            "limit_price": limit_price,
        })
    except Exception:
        pass

    return {"ok": True, "order_id": order_id}


# ---------------------------------------------------------------------------
# Order placement — actually hits Polymarket
# ---------------------------------------------------------------------------

async def place_order(
    order_id: int, conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Place a previously-created order on Polymarket.

    Reads operator's API credentials from .env.  Returns dict with
    polymarket_order_id on success.

    NOTE: this is the PIN-gated endpoint at the FastAPI layer.  By the
    time we reach this function, the room:office PIN has been verified.

    home1q: manages its own connection rather than receiving one held
    open by the caller across the `await`. The body is currently all
    synchronous (L1 placement is deferred), but when the network
    placement lands it MUST follow the phased pattern: read in a short
    connection, close, await the network, reopen to write. The optional
    `conn` param is retained for backward-compat but not used to span
    any await.
    """
    from app import db as _db
    with _db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM logbook.paul_orders WHERE id = ?", (order_id,),
        ).fetchone()
        if row is None:
            return {"ok": False, "error": "order not found"}
        order = dict(row) if hasattr(row, "keys") else {
            "id": row[0], "market_slug": row[1], "outcome": row[2],
            "side": row[3], "size_usdc": row[4], "limit_price": row[5],
            "status": row[6],
        }
        if order["status"] != "pending":
            return {"ok": False, "error": f"order already {order['status']}"}

        api_key = os.environ.get("POLYMARKET_API_KEY", "").strip()
        if not api_key:
            return {
                "ok": False,
                "error": "POLYMARKET_API_KEY not set in .env — configure first",
            }

        # Polymarket CLOB API: https://docs.polymarket.com/
        # Real placement requires resolving market_slug -> condition_id ->
        # outcome token_id, then signing an L1 order with the operator's
        # Polygon wallet.  Full implementation lives in a future sprint
        # when the operator's wallet integration is wired.
        #
        # For now: this stub records the placement attempt and emits
        # paul/v1 so the audit trail is complete, but returns
        # 'placement_deferred' status until the L1 wallet integration
        # ships.  Operator can still place orders manually on
        # polymarket.com and reconcile via
        # /api/paul/orders/{id}/manual_filled.
        conn.execute(
            """UPDATE logbook.paul_orders
               SET status = 'pending',
                   last_error = ?,
                   placed_ts = ?
               WHERE id = ?""",
            (
                "L1 wallet integration deferred — place manually on polymarket.com "
                "and call /api/paul/orders/{id}/manual_filled when filled.",
                _now_iso(),
                order_id,
            ),
        )
        conn.commit()
        market_slug = order["market_slug"]

    try:
        from app import ops_chain
        ops_chain.emit("paul/v1", {
            "action": "placement_deferred",
            "order_id": order_id,
            "market_slug": market_slug,
            "reason": "L1 wallet integration pending",
        })
    except Exception:
        pass

    return {
        "ok": True,
        "order_id": order_id,
        "status": "placement_deferred",
        "note": "L1 wallet integration not yet wired. Use /api/paul/orders/{id}/manual_filled.",
    }


def manual_filled(
    conn: sqlite3.Connection,
    order_id: int,
    *,
    polymarket_order_id: str = "",
    actual_fill_price: float | None = None,
) -> dict[str, Any]:
    """Mark an order as manually filled (operator placed on polymarket.com).

    Updates the order, updates the position, emits paul/v1.
    """
    row = conn.execute(
        "SELECT * FROM logbook.paul_orders WHERE id = ?", (order_id,),
    ).fetchone()
    if row is None:
        return {"ok": False, "error": "order not found"}
    order = dict(row) if hasattr(row, "keys") else {
        "id": row[0], "market_slug": row[1], "outcome": row[2],
        "side": row[3], "size_usdc": row[4], "limit_price": row[5],
        "status": row[6],
    }

    fill_price = actual_fill_price if actual_fill_price is not None else order["limit_price"]
    shares = order["size_usdc"] / fill_price if fill_price > 0 else 0

    conn.execute(
        """UPDATE logbook.paul_orders
           SET status = 'filled',
               polymarket_order_id = ?,
               filled_ts = ?
           WHERE id = ?""",
        (polymarket_order_id, _now_iso(), order_id),
    )

    # Update position
    _update_position(
        conn, order["market_slug"], order["outcome"],
        side=order["side"], shares=shares, fill_price=fill_price,
    )

    try:
        from app import ops_chain
        ops_chain.emit("paul/v1", {
            "action": "filled",
            "order_id": order_id,
            "market_slug": order["market_slug"],
            "outcome": order["outcome"],
            "side": order["side"],
            "shares": shares,
            "fill_price": fill_price,
            "size_usdc": order["size_usdc"],
        })
    except Exception:
        pass

    return {
        "ok": True, "order_id": order_id,
        "shares": shares, "fill_price": fill_price,
    }


def cancel_order(conn: sqlite3.Connection, order_id: int) -> dict[str, Any]:
    cur = conn.execute(
        """UPDATE logbook.paul_orders SET status = 'cancelled'
           WHERE id = ? AND status IN ('pending', 'placed')""",
        (order_id,),
    )
    if cur.rowcount > 0:
        try:
            from app import ops_chain
            ops_chain.emit("paul/v1", {
                "action": "cancelled", "order_id": order_id,
            })
        except Exception:
            pass
        return {"ok": True}
    return {"ok": False, "error": "order not cancellable"}


def _update_position(
    conn: sqlite3.Connection,
    market_slug: str, outcome: str,
    *, side: str, shares: float, fill_price: float,
) -> None:
    """Update Paul's position after a fill.  Handles BUY adds, SELL reduces."""
    row = conn.execute(
        """SELECT shares, avg_cost FROM logbook.paul_positions
           WHERE market_slug = ? AND outcome = ?""",
        (market_slug, outcome),
    ).fetchone()

    if side == "BUY":
        delta = shares
    else:  # SELL
        delta = -shares

    if row is None:
        new_shares = max(delta, 0)
        new_avg = fill_price if delta > 0 else 0
        conn.execute(
            """INSERT INTO logbook.paul_positions
               (market_slug, outcome, shares, avg_cost, last_updated_ts)
               VALUES (?, ?, ?, ?, ?)""",
            (market_slug, outcome, new_shares, new_avg, _now_iso()),
        )
    else:
        existing_shares = row[0] if not hasattr(row, "keys") else row["shares"]
        existing_avg = row[1] if not hasattr(row, "keys") else row["avg_cost"]
        if side == "BUY":
            total_cost = existing_shares * existing_avg + shares * fill_price
            new_shares = existing_shares + shares
            new_avg = total_cost / new_shares if new_shares > 0 else 0
        else:
            new_shares = max(existing_shares + delta, 0)
            new_avg = existing_avg  # avg cost unchanged on sells
        conn.execute(
            """UPDATE logbook.paul_positions
               SET shares = ?, avg_cost = ?, last_updated_ts = ?
               WHERE market_slug = ? AND outcome = ?""",
            (new_shares, new_avg, _now_iso(), market_slug, outcome),
        )


# ---------------------------------------------------------------------------
# Read-side
# ---------------------------------------------------------------------------

def list_orders(
    conn: sqlite3.Connection,
    *,
    status_filter: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    q = "SELECT * FROM logbook.paul_orders"
    params: tuple = ()
    if status_filter:
        q += " WHERE status = ?"
        params = (status_filter,)
    q += " ORDER BY created_ts DESC LIMIT ?"
    params = params + (limit,)
    rows = conn.execute(q, params).fetchall()
    return [_row_to_dict(r) for r in rows]


def list_positions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT * FROM logbook.paul_positions
           WHERE shares > 0
           ORDER BY last_updated_ts DESC"""
    ).fetchall()
    out = []
    for r in rows:
        if hasattr(r, "keys"):
            out.append({k: r[k] for k in r.keys()})
        else:
            out.append({
                "market_slug": r[0], "outcome": r[1],
                "shares": r[2], "avg_cost": r[3],
                "last_updated_ts": r[4],
            })
    return out


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """High-level summary for Dashboard tile + PAUL header."""
    open_orders = conn.execute(
        "SELECT COUNT(*) FROM logbook.paul_orders WHERE status = 'pending'"
    ).fetchone()[0]
    filled_orders = conn.execute(
        "SELECT COUNT(*) FROM logbook.paul_orders WHERE status = 'filled'"
    ).fetchone()[0]
    total_invested = conn.execute(
        """SELECT COALESCE(SUM(size_usdc), 0)
           FROM logbook.paul_orders WHERE status = 'filled'"""
    ).fetchone()[0]
    position_count = conn.execute(
        "SELECT COUNT(*) FROM logbook.paul_positions WHERE shares > 0"
    ).fetchone()[0]
    return {
        "open_orders": open_orders,
        "filled_orders": filled_orders,
        "total_invested_usdc": total_invested,
        "open_positions": position_count,
    }


def _row_to_dict(r) -> dict[str, Any]:
    if hasattr(r, "keys"):
        return {k: r[k] for k in r.keys()}
    return {
        "id": r[0], "market_slug": r[1], "outcome": r[2],
        "side": r[3], "size_usdc": r[4], "limit_price": r[5],
        "status": r[6], "polymarket_order_id": r[7],
        "placed_ts": r[8], "filled_ts": r[9],
        "last_error": r[10], "notes": r[11], "created_ts": r[12],
    }
