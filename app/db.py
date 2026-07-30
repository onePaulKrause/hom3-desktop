"""
SQLite persistence layer.

We store four things:
  - requests: every call to either model (for the activity feed + error rate)
  - sessions: bounded Kimi agentic sessions with their budgets and status
  - heartbeats: periodic pings from the local Qwen "home base" loop
  - events: general-purpose audit log (budget breaches, session kills, etc.)

SQLite is more than enough for a single-user ops console and keeps the whole
thing zero-dependency beyond the Python packages.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import settings


_LOCK = threading.Lock()

# v15: One-time baseline offset for total tokens shown on dashboard.
# Real token usage from before the v9 wipe + early v8c-e debugging sessions
# isn't recorded in the current DB. This offset brings the displayed total
# closer to actual lifetime usage. Cost is NOT offset (would distort budget tracking).
TOKEN_BASELINE_OFFSET = 2_000_000

# v15: Multi-file architecture using SQLite ATTACH DATABASE.
# Main file is ops.db. The other three are attached as logical schemas
# so queries can still reference them by table name (resolved by SQLite)
# while files stay physically separate on disk for backup isolation.
#
# Schema names (use these to reference cross-file tables explicitly):
#   main      → ops.db (default)
#   arena     → arena.db
#   vc        → vc.db
#   secrets   → secrets.db
#
# But for most queries you don't need to qualify -- SQLite finds the table
# by name across all attached schemas as long as table names are unique.

# home1e: import DATA_DIR from config so LLM_OPS_DATA_DIR env override
# propagates here. Previously this module hardcoded Path("data") which was
# relative to cwd, causing migration script and CI tests to fail when the
# operator's working directory wasn't the repo root.
from app.config import DATA_DIR
ATTACHED_DBS = {
    "arena":   DATA_DIR / "arena.db",
    "vc":      DATA_DIR / "vc.db",
    "secrets": DATA_DIR / "secrets.db",
    # v23a: Logbook chain (Sprint 1). Physically isolated for forensic
    # export and Overwatch independent audit. See app/logbook.py.
    "logbook": DATA_DIR / "logbook.db",
}

# Tables that belong in each attached file. Used by the v14→v15 migration.
TABLES_BY_DB = {
    "arena":   ["arena_accounts", "arena_picks", "arena_pick_fingerprints"],
    "vc":      ["vc_companies", "vc_rounds", "vc_scraper_runs"],
    "secrets": ["secrets"],
    # v23a: logbook tables — no migration entries needed (created fresh,
    # never lived in monolithic ops.db).
    "logbook": [],
}


SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT    NOT NULL,
    model        TEXT    NOT NULL,
    role         TEXT    NOT NULL,   -- 'homebase' | 'session' | 'adhoc'
    session_id   TEXT,
    prompt_tokens   INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    latency_ms   INTEGER DEFAULT 0,
    cost_usd     REAL    DEFAULT 0,
    ok           INTEGER NOT NULL,   -- 1 success, 0 error
    error        TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(ts);
CREATE INDEX IF NOT EXISTS idx_requests_session ON requests(session_id);

CREATE TABLE IF NOT EXISTS sessions (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    goal            TEXT NOT NULL,
    status          TEXT NOT NULL,   -- 'running' | 'done' | 'killed' | 'error'
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    tokens_used     INTEGER DEFAULT 0,
    cost_usd        REAL    DEFAULT 0,
    max_tokens      INTEGER NOT NULL,
    max_cost_usd    REAL    NOT NULL,
    max_seconds     INTEGER NOT NULL,
    last_step       TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status);

CREATE TABLE IF NOT EXISTS heartbeats (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    model   TEXT NOT NULL,
    ok      INTEGER NOT NULL,
    note    TEXT
);
CREATE INDEX IF NOT EXISTS idx_heartbeats_ts ON heartbeats(ts);

CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,
    kind     TEXT NOT NULL,         -- 'budget' | 'session' | 'system'
    severity TEXT NOT NULL,         -- 'info' | 'warn' | 'error'
    message  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);

CREATE TABLE IF NOT EXISTS project_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  TEXT NOT NULL,
    ts          TEXT NOT NULL,
    content     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pnotes_project ON project_notes(project_id);

CREATE TABLE IF NOT EXISTS action_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  TEXT NOT NULL,
    run_id      TEXT,
    ts          TEXT NOT NULL,
    text        TEXT NOT NULL,
    done        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_actions_project ON action_items(project_id);

-- v12/v15 ARENA tables (live in arena.db via ATTACH) ------------------------

CREATE TABLE IF NOT EXISTS arena.arena_accounts (
    id                  TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    starting_bankroll   REAL NOT NULL,
    is_auto             INTEGER NOT NULL DEFAULT 0,
    created_ts          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS arena.arena_picks (
    id                  TEXT PRIMARY KEY,
    account_id          TEXT NOT NULL,
    market_slug         TEXT NOT NULL,
    market_question     TEXT NOT NULL,
    market_url          TEXT NOT NULL,
    side                TEXT NOT NULL,            -- 'YES' or 'NO'
    stake               REAL NOT NULL,
    entry_price         REAL NOT NULL,
    fill_ts             TEXT NOT NULL,
    exit_price          REAL,
    exit_ts             TEXT,
    status              TEXT NOT NULL DEFAULT 'open',
    pnl                 REAL,
    reasoning           TEXT,
    thesis              TEXT,
    end_date            TEXT
);
CREATE INDEX IF NOT EXISTS arena.idx_arena_picks_account ON arena_picks(account_id);
CREATE INDEX IF NOT EXISTS arena.idx_arena_picks_status  ON arena_picks(status);

-- v15: Paulie strategy fingerprinting (1-to-1 with arena_picks) -------------
CREATE TABLE IF NOT EXISTS arena.arena_pick_fingerprints (
    pick_id              TEXT PRIMARY KEY,         -- FK to arena_picks.id
    strategy_name        TEXT NOT NULL,            -- e.g. 'volume_breakout_v1'
    strategy_params      TEXT NOT NULL,            -- JSON: thresholds used
    market_state         TEXT NOT NULL,            -- JSON: snapshot at pick time
    score_breakdown      TEXT,                     -- JSON: which heuristics fired
    expected_resolution  TEXT,                     -- ISO date if known
    created_ts           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS arena.idx_fp_strategy ON arena_pick_fingerprints(strategy_name);

-- v16: monthly bankroll snapshots (for monthly ROI tracking) ----------------
CREATE TABLE IF NOT EXISTS arena.arena_monthly_snapshots (
    id                  TEXT PRIMARY KEY,
    account_id          TEXT NOT NULL,
    month_iso           TEXT NOT NULL,            -- e.g. '2026-05' (first of month)
    bankroll_start      REAL NOT NULL,
    bankroll_end        REAL,                     -- filled when month ends
    picks_made          INTEGER NOT NULL DEFAULT 0,
    realized_pnl        REAL NOT NULL DEFAULT 0,
    snapshot_ts         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS arena.idx_monthly_account ON arena_monthly_snapshots(account_id, month_iso);

-- v13/v15 Secrets vault (lives in secrets.db via ATTACH) --------------------

CREATE TABLE IF NOT EXISTS secrets.secrets (
    id              TEXT PRIMARY KEY,
    name            TEXT UNIQUE NOT NULL,
    kind            TEXT NOT NULL,
    note            TEXT,
    ciphertext      TEXT NOT NULL,
    created_ts      TEXT NOT NULL,
    last_used_ts    TEXT,
    rotation_count  INTEGER NOT NULL DEFAULT 0
);

-- project_socials stays in main ops.db (small, tied to project workflow) ----

CREATE TABLE IF NOT EXISTS project_socials (
    id                  TEXT PRIMARY KEY,
    project_id          TEXT NOT NULL,
    platform            TEXT NOT NULL,
    handle_or_url       TEXT NOT NULL,
    brand_profile_json  TEXT,
    last_research_ts    TEXT,
    created_ts          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_psocials_project ON project_socials(project_id);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Thread-safe connection context. Opens main ops.db and attaches the
    other 3 files as logical schemas. All 4 files visible by table name.

    ===================================================================
    CONNECTION MODEL INVARIANT (do not violate; per Overwatch sign-off):
    There is NO process-wide lock around connections. Concurrency is
    managed entirely by SQLite WAL (many concurrent readers + one writer
    at a time) plus busy_timeout for brief writer contention. Do NOT
    reintroduce a threading.Lock/RLock here thinking you are preventing
    a race -- WAL already handles it, and a Python-level lock held across
    an `await` deadlocks the event loop (this was the home1m bug). If you
    believe you need serialization, you almost certainly need a narrower
    BEGIN IMMEDIATE transaction, not a global lock.
    ===================================================================

    home1m: removed the process-wide threading.Lock that previously
    serialized every connect() call. That lock was added defensively in
    v15 to "serialize writes" but became the cause of an event-loop
    deadlock: when an async background task (notably the anchor scheduler
    submitting to OTS calendars) held the lock across an `await`, every
    subsequent async coroutine attempting connect() blocked the entire
    event loop, freezing the app for up to OTS_SUBMIT_TIMEOUT_SECONDS
    per submission cycle. With the lock removed, we rely on SQLite WAL
    journaling for concurrent readers + busy_timeout for brief writer
    contention. SQLite WAL is specifically designed for this pattern.

    A consequence: connect() callers that perform multi-statement
    transactions must use `BEGIN IMMEDIATE` if they need write-lock
    acquisition up-front (rather than at first write). Most callers do
    a single INSERT/UPDATE which is atomic under WAL.

    v21-demo: if DEMO_MODE=1, opens DB read-only via SQLite URI mode.
    Even if buggy code attempts a write, SQLite refuses at the engine
    level.
    """
    import os as _os
    demo_mode = _os.environ.get("DEMO_MODE", "").strip().lower() in ("1","true","yes","on")
    if demo_mode:
        # SQLite URI read-only mode. immutable=1 also possible but ro is safer
        # since the main process is still writing to the same files.
        uri = f"file:{settings.db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True,
                                check_same_thread=False, timeout=15.0)
    else:
        conn = sqlite3.connect(
            settings.db_path,
            check_same_thread=False,
            timeout=15.0,
        )
    conn.row_factory = sqlite3.Row
    try:
        if not demo_mode:
            conn.execute("PRAGMA journal_mode=WAL")
            # home1m: 15s busy_timeout gives SQLite room to retry under
            # contention before raising OperationalError. Previously 5s.
            conn.execute("PRAGMA busy_timeout=15000")
        # v15: attach the other 3 DB files. Create empty if missing.
        for schema_name, path in ATTACHED_DBS.items():
            if demo_mode:
                if not path.exists():
                    # Demo can't create files; skip silently
                    continue
                att_uri = f"file:{path.as_posix()}?mode=ro"
                conn.execute(
                    f"ATTACH DATABASE '{att_uri}' AS {schema_name}"
                )
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists():
                    sqlite3.connect(str(path)).close()
                conn.execute(f"ATTACH DATABASE '{path.as_posix()}' AS {schema_name}")
                conn.execute(f"PRAGMA {schema_name}.journal_mode=WAL")
                conn.execute(f"PRAGMA {schema_name}.busy_timeout=15000")
        yield conn
        if not demo_mode:
            conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    # home1m: recover stale WAL state from prior force-kill.
    # When the operator force-killed python.exe mid-write, the WAL file
    # (-wal) and shared-memory file (-shm) can be left in a state that
    # makes subsequent boots slow or hang during normal queries. A
    # PRAGMA wal_checkpoint(TRUNCATE) right after opening each DB
    # forces a clean checkpoint and truncates the WAL to zero bytes.
    # Fast on the happy path (no-op), recovers on the unhappy path.
    _wal_recovery_pass()

    with connect() as conn:
        conn.executescript(SCHEMA)
    # v15: ensure VC tables exist (they're created in vc_database._ensure_tables
    # but migration needs them to exist before copying)
    try:
        from app import vc_database
        vc_database._ensure_tables()
    except Exception:
        pass
    # v15: after schema is in place, run one-time migration to move
    # existing rows from monolithic ops.db into the attached files.
    migrate_v14_to_v15_split()
    # v23a (Sprint 1): initialize Logbook chain tables in logbook.db
    # and PIN tables (PIN records co-located with logbook for forensic
    # symmetry; see app/pin.py).
    try:
        from app import logbook as _logbook
        from app import pin as _pin
        from app import peers as _peers
        from app import vault as _vault
        from app import comms as _comms
        from app import inbox as _inbox
        from app import outbox as _outbox
        from app import paul as _paul
        from app import social_publish as _social_publish
        # home3a: each init is independently guarded so one failure can't
        # abort the others (the home2k addr_hmac regression cascaded because
        # a single shared try/except killed the whole chain). Each gets its
        # own connection + commit so a partial failure is isolated.
        for name, mod in (("logbook", _logbook), ("pin", _pin), ("peers", _peers),
                          ("vault", _vault), ("comms", _comms), ("inbox", _inbox),
                          ("outbox", _outbox), ("paul", _paul),
                          ("social_publish", _social_publish)):
            try:
                with connect() as conn:
                    mod.init_db(conn)
                    conn.commit()
            except Exception as exc:
                log_event("system", "error", f"{name} init_db failed: {exc}")
        return
    except Exception as exc:
        log_event("system", "error",
                  f"Logbook/PIN/peers/vault/comms/paul init failed: {exc}")


def _wal_recovery_pass() -> None:
    """home1m: run PRAGMA wal_checkpoint(TRUNCATE) on every DB file at boot.

    Recovers from stale WAL state left by force-kill. SQLite normally
    handles WAL recovery automatically on first connection, but if the
    crash interrupted a checkpoint, the WAL file can grow large and
    subsequent queries are slow as SQLite repeatedly re-walks the WAL.

    TRUNCATE checkpointing returns the WAL to zero size, eliminating
    that slow-path. Operations after this run at normal speed.

    No-op on the happy path (clean shutdown means WAL was already
    checkpointed). Visible recovery on the unhappy path.

    Returns nothing; logs results via _step (visible in PowerShell at boot)
    and via log_event (visible in dashboard event stream).
    """
    import os as _os
    if _os.environ.get("DEMO_MODE", "").strip().lower() in ("1","true","yes","on"):
        return  # demo is read-only; no WAL to checkpoint

    # Each DB file gets a checkpoint pass independently. Failures are
    # logged but never block startup — a stuck DB is the operator's
    # problem to debug from logs, not something we silently work around.
    targets = [
        ("ops", settings.db_path),
    ]
    for schema_name, path in ATTACHED_DBS.items():
        targets.append((schema_name, path))

    for name, path in targets:
        if not path.exists():
            continue
        try:
            c = sqlite3.connect(str(path), timeout=15.0)
            try:
                c.execute("PRAGMA journal_mode=WAL")
                # busy_timeout for the checkpoint itself; if another
                # process holds the lock, we wait briefly then give up.
                c.execute("PRAGMA busy_timeout=5000")
                row = c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                # Row: (busy, log, checkpointed). All ints.
                # busy=0 = success; busy=1 = couldn't acquire lock.
                if row and row[0] == 0 and row[1] > 0:
                    # Real recovery happened — log it so operator sees it.
                    try:
                        log_event(
                            "system", "info",
                            f"WAL recovery: {name}.db checkpointed "
                            f"{row[2]}/{row[1]} pages",
                        )
                    except Exception:
                        pass
            finally:
                c.close()
        except sqlite3.OperationalError as e:
            # Log but don't block startup
            try:
                log_event(
                    "system", "warn",
                    f"WAL recovery: {name}.db could not checkpoint: {e}",
                )
            except Exception:
                pass
        except Exception as e:
            try:
                log_event(
                    "system", "warn",
                    f"WAL recovery: {name}.db unexpected error: {e}",
                )
            except Exception:
                pass


def migrate_v14_to_v15_split() -> None:
    """v15 migration: move tables from monolithic ops.db into attached files.

    Idempotent: detects whether each table still has rows in main db that
    need migrating, and whether the corresponding attached-db table is empty.
    Only migrates when both conditions are true."""
    moves_made = []
    with connect() as conn:
        for schema_name, table_names in TABLES_BY_DB.items():
            for tbl in table_names:
                # Does the OLD location still exist with rows?
                # We check sqlite_master for main.<tbl> (the monolithic copy)
                old_row = conn.execute(
                    f"SELECT name FROM main.sqlite_master "
                    f"WHERE type='table' AND name=?", (tbl,)
                ).fetchone()
                if not old_row:
                    continue   # nothing to migrate
                old_count = conn.execute(
                    f"SELECT COUNT(*) FROM main.{tbl}"
                ).fetchone()[0]
                new_count = conn.execute(
                    f"SELECT COUNT(*) FROM {schema_name}.{tbl}"
                ).fetchone()[0]
                if old_count == 0:
                    # Old table empty -- drop it from main, that's it
                    conn.execute(f"DROP TABLE main.{tbl}")
                    moves_made.append(f"{tbl}: dropped empty main copy")
                    continue
                if new_count > 0:
                    # New table already has data -- assume migration ran before;
                    # leave both alone (manual intervention if mismatched)
                    continue
                # Copy main.<tbl> -> <schema>.<tbl>
                conn.execute(
                    f"INSERT INTO {schema_name}.{tbl} "
                    f"SELECT * FROM main.{tbl}"
                )
                moved = conn.execute(
                    f"SELECT COUNT(*) FROM {schema_name}.{tbl}"
                ).fetchone()[0]
                conn.execute(f"DROP TABLE main.{tbl}")
                moves_made.append(f"{tbl}: moved {moved} rows to {schema_name}.db")
    if moves_made:
        log_event("system", "info",
                  "v15 split migration complete: " + " | ".join(moves_made))


# ---------- write helpers ----------------------------------------------------

def log_request(
    *,
    model: str,
    role: str,
    session_id: str | None,
    prompt_tokens: int,
    completion_tokens: int,
    latency_ms: int,
    cost_usd: float,
    ok: bool,
    error: str | None = None,
) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO requests
               (ts, model, role, session_id, prompt_tokens, completion_tokens,
                latency_ms, cost_usd, ok, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (now_iso(), model, role, session_id, prompt_tokens,
             completion_tokens, latency_ms, cost_usd, 1 if ok else 0, error),
        )


def log_event(kind: str, severity: str, message: str) -> None:
    # v21-demo: silent no-op in demo mode (DB is read-only)
    import os as _os
    if _os.environ.get("DEMO_MODE", "").strip().lower() in ("1","true","yes","on"):
        return
    with connect() as conn:
        conn.execute(
            "INSERT INTO events (ts, kind, severity, message) VALUES (?, ?, ?, ?)",
            (now_iso(), kind, severity, message),
        )


def log_heartbeat(model: str, ok: bool, note: str | None = None) -> None:
    # v21-demo: silent no-op in demo mode (DB is read-only)
    import os as _os
    if _os.environ.get("DEMO_MODE", "").strip().lower() in ("1","true","yes","on"):
        return
    with connect() as conn:
        conn.execute(
            "INSERT INTO heartbeats (ts, model, ok, note) VALUES (?, ?, ?, ?)",
            (now_iso(), model, 1 if ok else 0, note),
        )


def upsert_session(row: dict[str, Any]) -> None:
    cols = ", ".join(row.keys())
    placeholders = ", ".join("?" for _ in row)
    updates = ", ".join(f"{k}=excluded.{k}" for k in row if k != "id")
    with connect() as conn:
        conn.execute(
            f"INSERT INTO sessions ({cols}) VALUES ({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}",
            tuple(row.values()),
        )


# ---------- read helpers -----------------------------------------------------

def recent_requests(limit: int = 25) -> list[sqlite3.Row]:
    with connect() as conn:
        return list(conn.execute(
            "SELECT * FROM requests ORDER BY id DESC LIMIT ?", (limit,)
        ))


def recent_events(limit: int = 15) -> list[sqlite3.Row]:
    with connect() as conn:
        return list(conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
        ))


def active_sessions() -> list[sqlite3.Row]:
    with connect() as conn:
        return list(conn.execute(
            "SELECT * FROM sessions WHERE status='running' ORDER BY started_at DESC"
        ))


def all_sessions(limit: int = 20) -> list[sqlite3.Row]:
    with connect() as conn:
        return list(conn.execute(
            "SELECT * FROM sessions ORDER BY started_at DESC LIMIT ?", (limit,)
        ))


def cost_window(hours: int) -> float:
    with connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS c FROM requests "
            "WHERE ts >= datetime('now', ?)",
            (f"-{hours} hours",),
        ).fetchone()
        return float(row["c"] or 0)


# ---------- all-time totals ---------------------------------------------------

def totals_all_time() -> dict:
    """Total tokens, cost, run count, and request count across the entire DB.
    This is what sits at the top of the dashboard as a permanent headline.
    Revenue = manual entries + sum of sales deals in 'won' stage."""
    with connect() as conn:
        # Request-level totals (all model calls)
        req = conn.execute(
            "SELECT "
            "  COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens, "
            "  COALESCE(SUM(cost_usd), 0) AS cost, "
            "  COUNT(*) AS calls "
            "FROM requests"
        ).fetchone()

        # Run count (sessions that were actually executed)
        runs_row = conn.execute(
            "SELECT COUNT(*) AS n FROM sessions"
        ).fetchone()

        # Revenue = manual entries + closed-won sales deals
        conn.execute(
            """CREATE TABLE IF NOT EXISTS revenue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT,
                ts TEXT NOT NULL,
                amount_usd REAL NOT NULL,
                note TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS sales_deals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                company TEXT,
                contact TEXT,
                value_usd REAL DEFAULT 0,
                stage TEXT NOT NULL DEFAULT 'lead',
                probability INTEGER DEFAULT 10,
                next_step TEXT,
                notes TEXT,
                project_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                close_date TEXT
            )"""
        )
        manual_rev = conn.execute(
            "SELECT COALESCE(SUM(amount_usd), 0) AS total FROM revenue"
        ).fetchone()
        won_rev = conn.execute(
            "SELECT COALESCE(SUM(value_usd), 0) AS total FROM sales_deals WHERE stage='won'"
        ).fetchone()

        return {
            "tokens": int(req["tokens"] or 0) + TOKEN_BASELINE_OFFSET,
            "cost":   float(req["cost"] or 0),
            "calls":  int(req["calls"] or 0),
            "runs":   int(runs_row["n"] or 0),
            "revenue": float(manual_rev["total"] or 0) + float(won_rev["total"] or 0),
            "revenue_manual": float(manual_rev["total"] or 0),
            "revenue_sales":  float(won_rev["total"] or 0),
        }


def totals_project(project_id: str) -> dict:
    """Same metrics, scoped to one project. Used on the project detail page."""
    with connect() as conn:
        # Tokens + cost from requests tied to sessions belonging to this project.
        row = conn.execute(
            "SELECT "
            "  COALESCE(SUM(r.prompt_tokens + r.completion_tokens), 0) AS tokens, "
            "  COALESCE(SUM(r.cost_usd), 0) AS cost, "
            "  COUNT(*) AS calls "
            "FROM requests r "
            "WHERE r.session_id IN (SELECT id FROM sessions WHERE id IN "
            "  (SELECT id FROM runs_meta WHERE project_id=?))",
            (project_id,),
        ).fetchone()

        # Run count for this project
        conn.execute(
            """CREATE TABLE IF NOT EXISTS runs_meta (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                team_id TEXT NOT NULL,
                turn INTEGER NOT NULL,
                final_answer TEXT,
                transcript_json TEXT
            )"""
        )
        runs_row = conn.execute(
            "SELECT COUNT(*) AS n FROM runs_meta WHERE project_id=?",
            (project_id,),
        ).fetchone()

        # Revenue for this project
        conn.execute(
            """CREATE TABLE IF NOT EXISTS revenue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT,
                ts TEXT NOT NULL,
                amount_usd REAL NOT NULL,
                note TEXT
            )"""
        )
        rev_row = conn.execute(
            "SELECT COALESCE(SUM(amount_usd), 0) AS total FROM revenue WHERE project_id=?",
            (project_id,),
        ).fetchone()

        return {
            "tokens":  int(row["tokens"] or 0),
            "cost":    float(row["cost"] or 0),
            "calls":   int(row["calls"] or 0),
            "runs":    int(runs_row["n"] or 0),
            "revenue": float(rev_row["total"] or 0),
        }


def add_revenue(project_id: str | None, amount_usd: float, note: str = "") -> int:
    """Log a revenue entry. project_id=None means unattributed/total-only."""
    with connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS revenue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT,
                ts TEXT NOT NULL,
                amount_usd REAL NOT NULL,
                note TEXT
            )"""
        )
        cur = conn.execute(
            "INSERT INTO revenue (project_id, ts, amount_usd, note) VALUES (?, ?, ?, ?)",
            (project_id, now_iso(), float(amount_usd), note),
        )
        return cur.lastrowid


def revenue_entries(project_id: str | None = None, limit: int = 20) -> list[sqlite3.Row]:
    """List recent revenue entries. Pass project_id=None to see all."""
    with connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS revenue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT,
                ts TEXT NOT NULL,
                amount_usd REAL NOT NULL,
                note TEXT
            )"""
        )
        if project_id:
            return list(conn.execute(
                "SELECT * FROM revenue WHERE project_id=? ORDER BY id DESC LIMIT ?",
                (project_id, limit),
            ))
        return list(conn.execute(
            "SELECT * FROM revenue ORDER BY id DESC LIMIT ?", (limit,),
        ))


def delete_revenue(entry_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM revenue WHERE id=?", (entry_id,))


# ---------- sales pipeline ---------------------------------------------------

SALES_STAGES = ["lead", "qualified", "proposal", "negotiation", "won", "lost"]


def _ensure_sales_table() -> None:
    with connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS sales_deals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                company TEXT,
                contact TEXT,
                value_usd REAL DEFAULT 0,
                stage TEXT NOT NULL DEFAULT 'lead',
                probability INTEGER DEFAULT 10,
                next_step TEXT,
                notes TEXT,
                project_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                close_date TEXT
            )"""
        )


def add_deal(name: str, company: str = "", contact: str = "",
             value_usd: float = 0.0, stage: str = "lead",
             probability: int = 10, next_step: str = "",
             notes: str = "", project_id: str = "",
             close_date: str = "") -> int:
    _ensure_sales_table()
    ts = now_iso()
    if stage not in SALES_STAGES:
        stage = "lead"
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO sales_deals
               (name, company, contact, value_usd, stage, probability,
                next_step, notes, project_id, created_at, updated_at, close_date)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (name, company, contact, float(value_usd), stage, int(probability),
             next_step, notes, project_id or None, ts, ts, close_date or None),
        )
        return cur.lastrowid


def update_deal(deal_id: int, **fields) -> None:
    _ensure_sales_table()
    allowed = {"name", "company", "contact", "value_usd", "stage",
               "probability", "next_step", "notes", "project_id", "close_date"}
    updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not updates:
        return
    if "stage" in updates and updates["stage"] not in SALES_STAGES:
        updates["stage"] = "lead"
    updates["updated_at"] = now_iso()
    cols = ", ".join(f"{k}=?" for k in updates)
    vals = list(updates.values()) + [deal_id]
    with connect() as conn:
        conn.execute(f"UPDATE sales_deals SET {cols} WHERE id=?", vals)


def move_deal_stage(deal_id: int, new_stage: str) -> None:
    if new_stage not in SALES_STAGES:
        return
    update_deal(deal_id, stage=new_stage)


def delete_deal(deal_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM sales_deals WHERE id=?", (deal_id,))


def list_deals() -> list[sqlite3.Row]:
    _ensure_sales_table()
    with connect() as conn:
        return list(conn.execute(
            "SELECT * FROM sales_deals ORDER BY "
            "CASE stage "
            "  WHEN 'won' THEN 5 WHEN 'lost' THEN 6 "
            "  WHEN 'negotiation' THEN 4 WHEN 'proposal' THEN 3 "
            "  WHEN 'qualified' THEN 2 WHEN 'lead' THEN 1 ELSE 7 END, "
            "value_usd DESC"
        ))


def pipeline_summary() -> dict:
    """Totals by stage + weighted pipeline value."""
    _ensure_sales_table()
    with connect() as conn:
        rows = conn.execute(
            "SELECT stage, COUNT(*) AS n, COALESCE(SUM(value_usd), 0) AS total, "
            "COALESCE(SUM(value_usd * probability / 100.0), 0) AS weighted "
            "FROM sales_deals GROUP BY stage"
        ).fetchall()
    out = {s: {"count": 0, "total": 0.0, "weighted": 0.0} for s in SALES_STAGES}
    for r in rows:
        if r["stage"] in out:
            out[r["stage"]] = {
                "count": int(r["n"]),
                "total": float(r["total"] or 0),
                "weighted": float(r["weighted"] or 0),
            }
    open_stages = ("lead", "qualified", "proposal", "negotiation")
    summary = {
        "by_stage": out,
        "open_count": sum(out[s]["count"] for s in open_stages),
        "open_value": sum(out[s]["total"] for s in open_stages),
        "weighted_value": sum(out[s]["weighted"] for s in open_stages),
        "won_value": out["won"]["total"],
        "won_count": out["won"]["count"],
    }
    return summary


def error_rate_window(minutes: int = 60) -> tuple[int, int]:
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS total, SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) AS errs "
            "FROM requests WHERE ts >= datetime('now', ?)",
            (f"-{minutes} minutes",),
        ).fetchone()
        return int(row["total"] or 0), int(row["errs"] or 0)


def last_heartbeat(model: str) -> sqlite3.Row | None:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM heartbeats WHERE model=? ORDER BY id DESC LIMIT 1",
            (model,),
        ).fetchone()


# ---------- project notes ----------------------------------------------------

def add_project_note(project_id: str, content: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO project_notes (project_id, ts, content) VALUES (?, ?, ?)",
            (project_id, now_iso(), content),
        )


def get_project_notes(project_id: str) -> list[sqlite3.Row]:
    with connect() as conn:
        return list(conn.execute(
            "SELECT * FROM project_notes WHERE project_id=? ORDER BY ts DESC",
            (project_id,),
        ))


def delete_project_note(note_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM project_notes WHERE id=?", (note_id,))


def get_project_notes_text(project_id: str) -> str:
    """Return all notes for a project as a single string for memory injection."""
    notes = get_project_notes(project_id)
    if not notes:
        return ""
    parts = [f"[{n['ts'][:10]}] {n['content']}" for n in reversed(notes)]
    return (
        "=== USER NOTES (manually added context) ===\n"
        + "\n".join(parts)
        + "\n=== END USER NOTES ===\n"
    )


# ---------- action items -----------------------------------------------------

def add_action_item(project_id: str, text: str, run_id: str | None = None) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO action_items (project_id, run_id, ts, text, done) VALUES (?, ?, ?, ?, 0)",
            (project_id, run_id, now_iso(), text),
        )
        return cur.lastrowid


def get_action_items(project_id: str) -> list[sqlite3.Row]:
    with connect() as conn:
        return list(conn.execute(
            "SELECT * FROM action_items WHERE project_id=? ORDER BY done ASC, ts DESC",
            (project_id,),
        ))


def toggle_action_item(item_id: int) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE action_items SET done = CASE WHEN done=0 THEN 1 ELSE 0 END WHERE id=?",
            (item_id,),
        )


def delete_action_item(item_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM action_items WHERE id=?", (item_id,))


def project_runs(project_id: str, limit: int = 30) -> list[sqlite3.Row]:
    """All runs for a specific project, with transcript metadata."""
    with connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS runs_meta (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
                team_id TEXT NOT NULL, turn INTEGER NOT NULL,
                final_answer TEXT, transcript_json TEXT
            )"""
        )
        return list(conn.execute(
            "SELECT s.*, rm.project_id AS proj_id, rm.team_id, rm.turn AS rm_turn, "
            "rm.final_answer, rm.transcript_json "
            "FROM sessions s JOIN runs_meta rm ON s.id = rm.id "
            "WHERE rm.project_id = ? ORDER BY s.started_at DESC LIMIT ?",
            (project_id, limit),
        ))
