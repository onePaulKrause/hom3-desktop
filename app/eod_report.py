"""
v20 -- End-of-Day report + Daily Digest.

Fires at 4pm PT (market close) every weekday + weekend.

Two products:
  1. EOD Report (numerical, SQL-driven): per-strategy, per-account ROI for
     daily / monthly / all-time. Persistent record.
  2. Daily Digest (LLM synthesis): cloud model summarizes today's signals
     into 3-5 highlights. Saved to messages_daily table.

Both surface as cards on the Messages tab.

PT close handling:
  - 4pm PT = 23:00 UTC during PST (winter)
  - 4pm PT = 23:00 UTC during PDT (summer)  -- wait, that's 23:00 UTC daylight = 4pm PDT
  Wait: PT = UTC-8 standard, UTC-7 daylight.
  4pm PT standard = 00:00 UTC next day
  4pm PT daylight = 23:00 UTC same day
  We use zoneinfo to get this right automatically.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from app import db


PT_ZONE = "America/Los_Angeles"
EOD_HOUR_PT = 16  # 4pm PT


def _now_pt() -> datetime:
    """Current time in Pacific."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(tz=ZoneInfo(PT_ZONE))
    except Exception:
        # Fallback if zoneinfo unavailable: UTC-7 (close enough)
        from datetime import timedelta
        return datetime.now(tz=timezone.utc) - timedelta(hours=7)


def _today_pt_iso() -> str:
    """Today's date in PT, ISO format YYYY-MM-DD."""
    return _now_pt().strftime("%Y-%m-%d")


def _ensure_tables() -> None:
    with db.connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS arena.eod_reports (
            id              TEXT PRIMARY KEY,
            report_date     TEXT NOT NULL,           -- YYYY-MM-DD in PT
            generated_ts    TEXT NOT NULL,
            -- Paul stats
            paul_value          REAL,
            paul_daily_pnl      REAL,
            paul_monthly_pnl    REAL,
            paul_alltime_pnl    REAL,
            paul_open_count     INTEGER,
            paul_resolved_today INTEGER,
            -- Paulie stats
            paulie_value          REAL,
            paulie_daily_pnl      REAL,
            paulie_monthly_pnl    REAL,
            paulie_alltime_pnl    REAL,
            paulie_open_count     INTEGER,
            paulie_resolved_today INTEGER,
            -- Per-strategy + Arbie opportunities (JSON)
            per_strategy_json   TEXT NOT NULL,
            arbie_opps_json     TEXT,
            -- Daily Digest (LLM synthesis)
            digest_text         TEXT,
            digest_model        TEXT,
            -- Bookkeeping
            UNIQUE(report_date)
        );
        CREATE INDEX IF NOT EXISTS arena.idx_eod_date ON eod_reports(report_date);
        """)


# =============================================================================
# Per-account performance (mark-to-market based daily ROI)
# =============================================================================

async def _account_perf(account_id: str) -> dict:
    """Compute daily / monthly / all-time stats for one account.
    Daily uses mark-to-market change (yesterday's value -> today's value)."""
    from app import arena
    today_pt = _today_pt_iso()

    with db.connect() as conn:
        acct_row = conn.execute(
            "SELECT * FROM arena_accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if not acct_row:
            return {"error": f"account {account_id} not found"}
        starting = float(acct_row["starting_bankroll"])

        # Picks resolved today (in PT day)
        # SQLite datetime() works in UTC; we approximate PT day with UTC range
        resolved_today = conn.execute("""
            SELECT * FROM arena_picks
            WHERE account_id = ? AND status = 'resolved'
              AND date(exit_ts, '-7 hours') = ?
        """, (account_id, today_pt)).fetchall()
        # Picks resolved this calendar month (PT)
        month_iso = today_pt[:7]
        resolved_month = conn.execute("""
            SELECT * FROM arena_picks
            WHERE account_id = ? AND status = 'resolved'
              AND substr(date(exit_ts, '-7 hours'), 1, 7) = ?
        """, (account_id, month_iso)).fetchall()
        # All resolved
        resolved_all = conn.execute("""
            SELECT * FROM arena_picks
            WHERE account_id = ? AND status = 'resolved'
        """, (account_id,)).fetchall()
        # Open positions count
        open_count = conn.execute("""
            SELECT COUNT(*) AS n FROM arena_picks
            WHERE account_id = ? AND status = 'open'
        """, (account_id,)).fetchone()["n"]
        # Yesterday's EOD report (for mark-to-market daily delta)
        yesterday_row = conn.execute(
            "SELECT paul_value, paulie_value FROM eod_reports "
            "WHERE report_date < ? ORDER BY report_date DESC LIMIT 1",
            (today_pt,)
        ).fetchone()

    # Current mark-to-market value
    mtm = await arena.mark_to_market(account_id)
    current_value = mtm.get("current_value", starting)

    # Daily P&L: today's MTM minus yesterday's reported value if exists,
    # else realized P&L today
    daily_pnl = 0.0
    if yesterday_row:
        prev_val = yesterday_row["paul_value"] if account_id == "paul" else yesterday_row["paulie_value"]
        if prev_val is not None:
            daily_pnl = current_value - float(prev_val)
    else:
        daily_pnl = sum(float(r["pnl"] or 0) for r in resolved_today)

    monthly_realized = sum(float(r["pnl"] or 0) for r in resolved_month)
    alltime_realized = sum(float(r["pnl"] or 0) for r in resolved_all)
    alltime_pnl_total = current_value - starting  # realized + unrealized

    return {
        "account_id": account_id,
        "starting_bankroll": starting,
        "current_value": round(current_value, 2),
        "daily_pnl": round(daily_pnl, 2),
        "monthly_pnl": round(monthly_realized, 2),
        "alltime_pnl": round(alltime_pnl_total, 2),
        "open_count": int(open_count),
        "resolved_today": len(resolved_today),
        "daily_roi_pct": round((daily_pnl / max(current_value - daily_pnl, 1)) * 100, 2),
        "alltime_roi_pct": round((alltime_pnl_total / starting) * 100, 2) if starting > 0 else 0,
    }


# =============================================================================
# Per-strategy performance
# =============================================================================

def _strategy_perf() -> list[dict]:
    """For each Paulie strategy, compute daily/monthly/all-time stats."""
    today_pt = _today_pt_iso()
    month_iso = today_pt[:7]

    with db.connect() as conn:
        rows = conn.execute("""
            SELECT
                f.strategy_name,
                COUNT(*) AS picks_total,
                SUM(CASE WHEN p.status = 'resolved' THEN 1 ELSE 0 END) AS resolved_total,
                SUM(CASE WHEN p.status = 'resolved' THEN p.pnl ELSE 0 END) AS pnl_alltime,
                SUM(CASE WHEN p.status = 'resolved' THEN p.stake ELSE 0 END) AS staked_alltime,
                SUM(CASE WHEN p.status = 'resolved' AND p.pnl > 0 THEN 1 ELSE 0 END) AS wins
            FROM arena_pick_fingerprints f
            JOIN arena_picks p ON p.id = f.pick_id
            GROUP BY f.strategy_name
            ORDER BY f.strategy_name
        """).fetchall()
        # Daily and monthly slices
        daily = conn.execute("""
            SELECT f.strategy_name,
                   COUNT(*) AS picks_today,
                   SUM(CASE WHEN p.status = 'resolved' THEN p.pnl ELSE 0 END) AS pnl_today
            FROM arena_pick_fingerprints f
            JOIN arena_picks p ON p.id = f.pick_id
            WHERE date(p.exit_ts, '-7 hours') = ?
            GROUP BY f.strategy_name
        """, (today_pt,)).fetchall()
        monthly = conn.execute("""
            SELECT f.strategy_name,
                   COUNT(*) AS picks_month,
                   SUM(CASE WHEN p.status = 'resolved' THEN p.pnl ELSE 0 END) AS pnl_month
            FROM arena_pick_fingerprints f
            JOIN arena_picks p ON p.id = f.pick_id
            WHERE substr(date(p.exit_ts, '-7 hours'), 1, 7) = ?
            GROUP BY f.strategy_name
        """, (month_iso,)).fetchall()

    daily_by = {r["strategy_name"]: dict(r) for r in daily}
    monthly_by = {r["strategy_name"]: dict(r) for r in monthly}

    out = []
    for r in rows:
        name = r["strategy_name"]
        d = daily_by.get(name, {})
        m = monthly_by.get(name, {})
        resolved = int(r["resolved_total"] or 0)
        wins = int(r["wins"] or 0)
        staked = float(r["staked_alltime"] or 0)
        pnl_all = float(r["pnl_alltime"] or 0)
        out.append({
            "strategy_name": name,
            "picks_total": int(r["picks_total"] or 0),
            "resolved_total": resolved,
            "wins": wins,
            "hit_rate": round(wins / resolved, 3) if resolved else 0,
            "alltime_pnl": round(pnl_all, 2),
            "alltime_roi_pct": round((pnl_all / staked) * 100, 2) if staked else 0,
            "monthly_pnl": round(float(m.get("pnl_month") or 0), 2),
            "monthly_picks": int(m.get("picks_month") or 0),
            "daily_pnl": round(float(d.get("pnl_today") or 0), 2),
            "daily_picks": int(d.get("picks_today") or 0),
        })
    return out


# =============================================================================
# Arbie (opportunities) stats
# =============================================================================

def _arbie_stats() -> dict:
    """Arbie's track record: opportunities spotted today / month / all-time."""
    today_pt = _today_pt_iso()
    month_iso = today_pt[:7]
    with db.connect() as conn:
        # Need to handle case where opportunities table doesn't exist yet
        try:
            today_row = conn.execute("""
                SELECT COUNT(*) AS n,
                       SUM(CASE WHEN profitable = 1 THEN 1 ELSE 0 END) AS prof,
                       SUM(CASE WHEN profitable = 1 THEN net_profit_usd ELSE 0 END) AS profit
                FROM opportunities
                WHERE date(spotted_ts, '-7 hours') = ?
            """, (today_pt,)).fetchone()
            month_row = conn.execute("""
                SELECT COUNT(*) AS n,
                       SUM(CASE WHEN profitable = 1 THEN 1 ELSE 0 END) AS prof,
                       SUM(CASE WHEN profitable = 1 THEN net_profit_usd ELSE 0 END) AS profit
                FROM opportunities
                WHERE substr(date(spotted_ts, '-7 hours'), 1, 7) = ?
            """, (month_iso,)).fetchone()
            all_row = conn.execute("""
                SELECT COUNT(*) AS n,
                       SUM(CASE WHEN profitable = 1 THEN 1 ELSE 0 END) AS prof,
                       SUM(CASE WHEN profitable = 1 THEN net_profit_usd ELSE 0 END) AS profit
                FROM opportunities
            """).fetchone()
        except Exception:
            return {"daily": {}, "monthly": {}, "alltime": {}}
    def _p(row):
        return {
            "spotted": int(row["n"] or 0),
            "profitable": int(row["prof"] or 0),
            "profit_usd": round(float(row["profit"] or 0), 2),
        }
    return {
        "daily": _p(today_row),
        "monthly": _p(month_row),
        "alltime": _p(all_row),
    }


# =============================================================================
# Daily Digest (LLM synthesis)
# =============================================================================

async def _generate_digest() -> dict:
    """Cloud model synthesizes today's signals into 3-5 highlights."""
    from app import messages as msg_module
    from app import ollama_client
    from app.config import settings
    try:
        brief = await msg_module.build_brief()
    except Exception as exc:
        return {"text": "", "model": "", "error": f"brief failed: {exc}"}
    # Compose a compact prompt: feed the LLM only counts + headlines, not whole datasets
    cards_summary = []
    for c in brief.get("cards", []):
        if c.get("error") or c.get("count", 0) == 0:
            continue
        items_short = []
        for it in (c.get("items") or [])[:5]:
            # Pick the most informative fields per card type
            cid = c.get("id", "")
            if cid == "watchlist_alerts":
                items_short.append(it.get("msg", ""))
            elif cid == "vc_sectors":
                items_short.append(f"{it.get('sector')} {it.get('velocity')}x ({it.get('rounds_7d')} rounds 7d)")
            elif cid == "whale_convergence":
                items_short.append(f"{it.get('trader_count')} traders on {it.get('side')}: {it.get('question','')[:80]}")
            elif cid == "polymarket_paulie":
                items_short.append(f"{it.get('question','')[:80]} paulie={it.get('paulie_score')}")
            elif cid == "dex_movers":
                items_short.append(f"{it.get('name')} 24h {it.get('vol_change_24h_pct',0):+.1f}%")
            elif cid == "arb_opportunities":
                items_short.append(f"{it.get('pair')} {it.get('spread_bps',0):.1f}bps ${it.get('net_profit_usd',0):.2f}")
            elif cid == "paulie_paused":
                items_short.append(f"{it.get('strategy_name')} ROI {it.get('roi_pct')}%")
        cards_summary.append({
            "title": c.get("title", ""),
            "count": c.get("count", 0),
            "items": items_short,
        })

    prompt = (
        "You are a financial research assistant writing the EOD digest for a "
        "single user (the operator). Below are signals from across their "
        "research console as of market close.\n\n"
        "Identify the 3-5 MOST INTERESTING items and explain why each matters "
        "in 1 sentence. Be direct, no fluff. Focus on signal worth acting on. "
        "If nothing is interesting, say so.\n\n"
        "SIGNALS:\n"
    )
    for c in cards_summary:
        prompt += f"\n[{c['title']}] {c['count']} items\n"
        for it in c["items"]:
            prompt += f"  - {it}\n"
    prompt += "\nWrite the digest as a concise plain-text summary (no headers, no markdown):"

    model = settings.cloud_model or settings.local_model
    try:
        result = await ollama_client.chat(
            model=model,
            messages=[
                {"role": "system",
                 "content": "You write concise, signal-rich summaries. No fluff."},
                {"role": "user", "content": prompt},
            ],
            role="research",
            options={"temperature": 0.3},
            timeout=60.0,
        )
        if result.ok and result.text:
            return {"text": result.text.strip(), "model": model, "error": ""}
        return {"text": "", "model": model, "error": result.error or "no text"}
    except Exception as exc:
        return {"text": "", "model": model, "error": str(exc)}


# =============================================================================
# Generate + persist a complete EOD report
# =============================================================================

async def generate_eod_report(force: bool = False, include_digest: bool = True) -> dict:
    """Build today's full EOD report and persist. If a report already exists
    for today's PT date, returns it unless force=True."""
    _ensure_tables()
    today = _today_pt_iso()
    with db.connect() as conn:
        existing = conn.execute(
            "SELECT * FROM eod_reports WHERE report_date = ?", (today,)
        ).fetchone()
    if existing and not force:
        return {"ok": True, "report": dict(existing), "from_cache": True}

    # Compute fresh
    paul = await _account_perf("paul")
    paulie = await _account_perf("paulie")
    strategies = _strategy_perf()
    arbie_stats = _arbie_stats()

    digest = {"text": "", "model": ""}
    if include_digest:
        digest = await _generate_digest()

    report_id = str(uuid.uuid4())
    generated_ts = db.now_iso()

    with db.connect() as conn:
        # Upsert
        conn.execute("""
            INSERT INTO eod_reports (
                id, report_date, generated_ts,
                paul_value, paul_daily_pnl, paul_monthly_pnl, paul_alltime_pnl,
                paul_open_count, paul_resolved_today,
                paulie_value, paulie_daily_pnl, paulie_monthly_pnl, paulie_alltime_pnl,
                paulie_open_count, paulie_resolved_today,
                per_strategy_json, arbie_opps_json,
                digest_text, digest_model
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(report_date) DO UPDATE SET
                generated_ts = excluded.generated_ts,
                paul_value = excluded.paul_value,
                paul_daily_pnl = excluded.paul_daily_pnl,
                paul_monthly_pnl = excluded.paul_monthly_pnl,
                paul_alltime_pnl = excluded.paul_alltime_pnl,
                paul_open_count = excluded.paul_open_count,
                paul_resolved_today = excluded.paul_resolved_today,
                paulie_value = excluded.paulie_value,
                paulie_daily_pnl = excluded.paulie_daily_pnl,
                paulie_monthly_pnl = excluded.paulie_monthly_pnl,
                paulie_alltime_pnl = excluded.paulie_alltime_pnl,
                paulie_open_count = excluded.paulie_open_count,
                paulie_resolved_today = excluded.paulie_resolved_today,
                per_strategy_json = excluded.per_strategy_json,
                arbie_opps_json = excluded.arbie_opps_json,
                digest_text = excluded.digest_text,
                digest_model = excluded.digest_model
        """, (
            report_id, today, generated_ts,
            paul.get("current_value"), paul.get("daily_pnl"),
            paul.get("monthly_pnl"), paul.get("alltime_pnl"),
            paul.get("open_count"), paul.get("resolved_today"),
            paulie.get("current_value"), paulie.get("daily_pnl"),
            paulie.get("monthly_pnl"), paulie.get("alltime_pnl"),
            paulie.get("open_count"), paulie.get("resolved_today"),
            json.dumps(strategies),
            json.dumps(arbie_stats),
            digest["text"], digest["model"],
        ))
    db.log_event("system", "info",
                 f"EOD report generated for {today} (digest model: {digest.get('model','none')})")
    return {
        "ok": True,
        "report_date": today,
        "paul": paul,
        "paulie": paulie,
        "strategies": strategies,
        "arbie": arbie_stats,
        "digest": digest,
        "from_cache": False,
    }


def get_report(date_iso: str | None = None) -> dict:
    """Get a stored report. If date_iso is None, returns today's."""
    _ensure_tables()
    target = date_iso or _today_pt_iso()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM eod_reports WHERE report_date = ?", (target,)
        ).fetchone()
    if not row:
        return {"ok": False, "error": f"no report for {target}"}
    r = dict(row)
    try:
        r["per_strategy"] = json.loads(r.get("per_strategy_json") or "[]")
    except Exception:
        r["per_strategy"] = []
    try:
        r["arbie_opps"] = json.loads(r.get("arbie_opps_json") or "{}")
    except Exception:
        r["arbie_opps"] = {}
    return {"ok": True, "report": r}


def list_reports(limit: int = 30) -> list[dict]:
    """List recent EOD report dates."""
    _ensure_tables()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT report_date, paul_value, paulie_value, generated_ts "
            "FROM eod_reports ORDER BY report_date DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# =============================================================================
# Background tick -- fire when PT clock crosses 4pm
# =============================================================================

# We track last fired date so we only fire once per PT calendar day.
_last_fired_date: str = ""


async def maybe_fire() -> dict | None:
    """Called from the arena loop every minute. Fires generate_eod_report()
    if PT clock is past 4pm and we haven't fired today yet."""
    global _last_fired_date
    now_pt = _now_pt()
    today = now_pt.strftime("%Y-%m-%d")
    if _last_fired_date == today:
        return None  # already fired today
    if now_pt.hour < EOD_HOUR_PT:
        return None  # not yet 4pm PT
    # Fire
    try:
        result = await generate_eod_report(force=False, include_digest=True)
        _last_fired_date = today
        return result
    except Exception as exc:
        db.log_event("system", "warn", f"EOD report fire failed: {exc}")
        return None
