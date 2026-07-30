"""
v19 -- Watchlist + Alerts.

Threshold-based monitoring across stocks, crypto, polymarket, VC sectors,
DEX pools, FRED series. Background tick re-evaluates enabled items every
~5min and creates alerts surfaced to the Messages tab.

Schema lives in arena.db.
"""
from __future__ import annotations

import json
import uuid

from app import db


WATCHLIST_KINDS = {
    "stock": "Stock (Yahoo Finance)",
    "crypto": "Crypto (CoinGecko)",
    "polymarket": "Polymarket market",
    "vc_sector": "VC sector",
    "dex_pool": "DEX pool",
    "fred": "FRED economic indicator",
}

OPS = {
    "gt": "greater than",
    "lt": "less than",
    "abs_change_gt": "absolute % change >",
    "cross_above": "crosses above",
    "cross_below": "crosses below",
}


def _ensure_tables() -> None:
    with db.connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS arena.watchlist_items (
            id              TEXT PRIMARY KEY,
            kind            TEXT NOT NULL,
            label           TEXT NOT NULL,
            target          TEXT NOT NULL,
            params_json     TEXT,
            threshold_op    TEXT NOT NULL,
            threshold_value REAL NOT NULL,
            enabled         INTEGER NOT NULL DEFAULT 1,
            last_value      REAL,
            last_eval_ts    TEXT,
            created_ts      TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS arena.idx_watchlist_kind ON watchlist_items(kind);

        CREATE TABLE IF NOT EXISTS arena.watchlist_alerts (
            id              TEXT PRIMARY KEY,
            item_id         TEXT NOT NULL,
            label           TEXT NOT NULL,
            kind            TEXT NOT NULL,
            triggered_ts    TEXT NOT NULL,
            triggered_value REAL NOT NULL,
            threshold_value REAL NOT NULL,
            threshold_op    TEXT NOT NULL,
            message         TEXT NOT NULL,
            read_flag       INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS arena.idx_alerts_unread
            ON watchlist_alerts(read_flag, triggered_ts);
        """)


def add_item(kind: str, label: str, target: str, threshold_op: str,
             threshold_value: float, params: dict | None = None) -> dict:
    if kind not in WATCHLIST_KINDS:
        return {"ok": False, "error": f"unknown kind: {kind}"}
    if threshold_op not in OPS:
        return {"ok": False, "error": f"unknown threshold_op: {threshold_op}"}
    _ensure_tables()
    item_id = str(uuid.uuid4())
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO watchlist_items
               (id, kind, label, target, params_json, threshold_op,
                threshold_value, enabled, created_ts)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (item_id, kind, label, target, json.dumps(params or {}),
             threshold_op, float(threshold_value), db.now_iso()),
        )
    return {"ok": True, "id": item_id}


def list_items(kind: str | None = None) -> list[dict]:
    _ensure_tables()
    with db.connect() as conn:
        if kind:
            rows = conn.execute(
                "SELECT * FROM watchlist_items WHERE kind = ? ORDER BY created_ts DESC",
                (kind,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM watchlist_items ORDER BY created_ts DESC").fetchall()
    return [dict(r) for r in rows]


def delete_item(item_id: str) -> dict:
    with db.connect() as conn:
        conn.execute("DELETE FROM watchlist_alerts WHERE item_id = ?", (item_id,))
        cur = conn.execute("DELETE FROM watchlist_items WHERE id = ?", (item_id,))
    return {"ok": cur.rowcount > 0}


def toggle_item(item_id: str, enabled: bool) -> dict:
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE watchlist_items SET enabled = ? WHERE id = ?",
            (1 if enabled else 0, item_id))
    return {"ok": cur.rowcount > 0}


def list_alerts(unread_only: bool = False, limit: int = 50) -> list[dict]:
    _ensure_tables()
    with db.connect() as conn:
        if unread_only:
            rows = conn.execute(
                "SELECT * FROM watchlist_alerts WHERE read_flag = 0 "
                "ORDER BY triggered_ts DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM watchlist_alerts ORDER BY triggered_ts DESC LIMIT ?",
                (limit,)).fetchall()
    return [dict(r) for r in rows]


def mark_read(alert_id: str | None = None) -> dict:
    with db.connect() as conn:
        if alert_id:
            conn.execute("UPDATE watchlist_alerts SET read_flag = 1 WHERE id = ?",
                         (alert_id,))
        else:
            conn.execute("UPDATE watchlist_alerts SET read_flag = 1 WHERE read_flag = 0")
    return {"ok": True}


def unread_count() -> int:
    _ensure_tables()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM watchlist_alerts WHERE read_flag = 0").fetchone()
    return int(row["n"]) if row else 0


async def evaluate_all() -> dict:
    """Evaluate all enabled items, fire alerts on threshold breaches."""
    _ensure_tables()
    items = [i for i in list_items() if i["enabled"]]
    fired = skipped = errors = 0

    for item in items:
        try:
            current_value = await _fetch_current_value(item)
            if current_value is None:
                skipped += 1
                continue
            triggered, msg = _check_threshold(item, current_value)
            with db.connect() as conn:
                conn.execute(
                    "UPDATE watchlist_items SET last_value = ?, last_eval_ts = ? "
                    "WHERE id = ?",
                    (float(current_value), db.now_iso(), item["id"]))
            if triggered:
                # Don't re-fire same item within 1 hour
                with db.connect() as conn:
                    recent = conn.execute(
                        "SELECT id FROM watchlist_alerts WHERE item_id = ? "
                        "AND triggered_ts > datetime('now', '-1 hour') LIMIT 1",
                        (item["id"],)).fetchone()
                if recent:
                    continue
                with db.connect() as conn:
                    conn.execute(
                        """INSERT INTO watchlist_alerts
                           (id, item_id, label, kind, triggered_ts,
                            triggered_value, threshold_value, threshold_op, message)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (str(uuid.uuid4()), item["id"], item["label"], item["kind"],
                         db.now_iso(), float(current_value),
                         item["threshold_value"], item["threshold_op"], msg))
                fired += 1
        except Exception as exc:
            errors += 1
            db.log_event("system", "warn",
                         f"watchlist eval error for {item.get('label')}: {exc}")

    return {"ok": True, "evaluated": len(items),
            "fired": fired, "skipped": skipped, "errors": errors}


async def _fetch_current_value(item: dict) -> float | None:
    kind = item["kind"]
    target = item["target"]
    op = item["threshold_op"]
    try:
        params = json.loads(item.get("params_json") or "{}")
    except Exception:
        params = {}

    if kind == "stock":
        from app import research
        q = await research.yahoo_quote(target)
        if not q.get("ok"):
            return None
        if op == "abs_change_gt":
            return abs(q.get("change_pct", 0) or 0)
        return q.get("regular_price")

    if kind == "crypto":
        from app import research
        q = await research.crypto_quote(target)
        if not q.get("ok"):
            return None
        if op == "abs_change_gt":
            return abs(q.get("change_24h_pct", 0) or 0)
        return q.get("price_usd")

    if kind == "polymarket":
        from app import polymarket as poly
        snap = await poly.polymarket.get_snapshot()
        m = next((m for m in snap.markets if m.slug == target), None)
        if not m:
            return None
        if op == "abs_change_gt":
            return abs(m.move_pct_1h)
        return m.yes_price

    if kind == "vc_sector":
        from app import research_extras
        data = research_extras.get_sector_velocity()
        if not data.get("ok"):
            return None
        sec = next((s for s in data["sectors"] if s["sector"] == target), None)
        if not sec:
            return None
        return sec.get("velocity_ratio", 0)

    if kind == "dex_pool":
        from app import dex
        chain = params.get("chain")
        if not chain:
            return None
        state = await dex.read_pool_state(
            chain, target,
            decimals0=params.get("decimals0", 18),
            decimals1=params.get("decimals1", 18))
        if state.error:
            return None
        return state.price_human

    if kind == "fred":
        from app import research
        data = await research.fred_series(target, observations=1)
        if not data.get("ok") or not data.get("observations"):
            return None
        return data["observations"][-1].get("value")

    return None


def _check_threshold(item: dict, current: float) -> tuple[bool, str]:
    op = item["threshold_op"]
    th = item["threshold_value"]
    last = item.get("last_value")
    label = item["label"]

    if op == "gt":
        triggered = current > th
        msg = f"{label}: {current:.4f} > {th:.4f}"
    elif op == "lt":
        triggered = current < th
        msg = f"{label}: {current:.4f} < {th:.4f}"
    elif op == "abs_change_gt":
        triggered = current > th
        msg = f"{label}: |Δ| {current:.2f}% > {th:.2f}%"
    elif op == "cross_above":
        triggered = (last is not None and last <= th and current > th)
        msg = f"{label}: crossed above {th:.4f} (now {current:.4f})"
    elif op == "cross_below":
        triggered = (last is not None and last >= th and current < th)
        msg = f"{label}: crossed below {th:.4f} (now {current:.4f})"
    else:
        return False, ""

    return triggered, msg
