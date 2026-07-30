"""
HOM3v2a -- Arcade leaderboard (top-3 per game), server-side in data/.

Why server-side and not browser localStorage: the listen port rotates every
launch (app/runtime_port.py), so localStorage -- keyed by origin including
port -- is a different bucket each session and would silently lose every high
score on restart. A high-score table that forgets on restart is a button that
doesn't work. Scores therefore live in ops.db, which is the user's house:
preserved by update.ps1/.sh, provably theirs, and backed up with everything
else. No network, no telemetry; this is purely local persistence.

Table lives in main ops.db (single-user, tiny). One row per recorded run; we
keep a small tail per game and surface the top 3.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app import db


# Only the built-in arcade games may post scores. Keeps the table from
# accumulating arbitrary rows if the endpoint is ever poked directly.
GAMES = {"wormie", "brickfall", "drifter", "stack16", "blackjack", "holdem", "lvl5"}

_KEEP_PER_GAME = 25  # prune tail beyond this; we only ever display top 3
_NAME_RE = re.compile(r"[^A-Z0-9]")


def _ensure() -> None:
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS arcade_scores (
                id     INTEGER PRIMARY KEY AUTOINCREMENT,
                game   TEXT NOT NULL,
                name   TEXT NOT NULL,
                score  INTEGER NOT NULL,
                ts     TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_arcade_scores_game
                ON arcade_scores(game, score DESC);
            """
        )


def _clean_name(name: str) -> str:
    """Classic 3-char arcade initials: A-Z0-9, 1-3 chars, defaulted."""
    n = _NAME_RE.sub("", (name or "").upper())[:3]
    return n or "AAA"


def top(game: str, n: int = 3) -> list[dict]:
    """Top-n rows for a game, highest first, earliest-achieved breaking ties."""
    if game not in GAMES:
        return []
    _ensure()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT name, score, ts FROM arcade_scores "
            "WHERE game = ? ORDER BY score DESC, ts ASC LIMIT ?",
            (game, int(n)),
        ).fetchall()
    return [{"name": r[0], "score": r[1], "ts": r[2]} for r in rows]


def submit(game: str, name: str, score) -> dict:
    """Record a run. Returns {ok, top:[...3], rank:int|None}.

    rank is the 1-based position within the top-3 if the run placed, else None.
    Out-of-whitelist games or non-numeric scores are rejected (ok=False).
    """
    if game not in GAMES:
        return {"ok": False, "error": "unknown game", "top": []}
    try:
        sc = int(round(float(score)))
    except (TypeError, ValueError):
        return {"ok": False, "error": "bad score", "top": []}
    if sc < 0:
        sc = 0
    nm = _clean_name(name)
    ts = datetime.now(timezone.utc).isoformat()
    _ensure()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO arcade_scores (game, name, score, ts) VALUES (?, ?, ?, ?)",
            (game, nm, sc, ts),
        )
        # housekeeping: keep only the strongest _KEEP_PER_GAME rows for this game
        conn.execute(
            "DELETE FROM arcade_scores WHERE game = ? AND id NOT IN ("
            "  SELECT id FROM arcade_scores WHERE game = ? "
            "  ORDER BY score DESC, ts ASC LIMIT ?"
            ")",
            (game, game, _KEEP_PER_GAME),
        )
    leaders = top(game, 3)
    rank = None
    for i, row in enumerate(leaders, 1):
        if row["name"] == nm and row["score"] == sc:
            rank = i
            break
    return {"ok": True, "top": leaders, "rank": rank}


def qualifies(game: str, score) -> bool:
    """True if `score` would land in the top 3 (used to decide whether to
    prompt for initials). Fewer than 3 entries always qualifies."""
    if game not in GAMES:
        return False
    try:
        sc = int(round(float(score)))
    except (TypeError, ValueError):
        return False
    leaders = top(game, 3)
    if len(leaders) < 3:
        return sc > 0
    return sc > leaders[-1]["score"]
