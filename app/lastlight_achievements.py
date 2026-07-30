"""
lastlight_achievements: "exploration" / platform-usage achievements that
unlock unique gear when you ACTUALLY use HOM3.

Each achievement is measured against a REAL, DURABLE signal already in the
system -- a DB count or a count of SIGNED logbook events -- never a client
claim and never an ephemeral in-memory flag. The reward gear is minted
server-side onto your charchain (authoritative); the browser cannot grant
itself an achievement. Because the unlock is a signed logbook event, the
gear is verifiable proof that you did the thing.

Signal types (evaluator reads the live source):
  lib_count        -> COUNT(library_artifacts)
  projects         -> number of projects beyond the seeded "default"
  multiagent_runs  -> completed runs whose team has more than one agent
  logbook_kind:K   -> count of signed logbook events of kind K
  pending          -> defined, but its durable signal is not wired yet; shown
                      as "coming soon" and never claimable (honest placeholder)

Adding an achievement is DATA here. Gear is a gameplay item Ed25519-bound to
your character; it is NEVER a financial instrument or anything with monetary
value.
"""
from __future__ import annotations

from typing import Any


ACHIEVEMENTS: list[dict[str, Any]] = [
    {
        "id": "a_archivist",
        "name": "The Archivist",
        "lore": "You have gathered enough of the world's memory that it begins "
                "to keep itself. The library hums when you enter.",
        "signal": "lib_count", "threshold": 100,
        "how": "Hold 100 artifacts in your Library",
        "reward": {"gear": [{"item": "Archivist's Keyring", "slot": "trinket",
                             "rarity": "rare", "ilvl": 14}], "xp": 80},
    },
    {
        "id": "a_deeparchive",
        "name": "Keeper of the Deep Archive",
        "lore": "A thousand fragments, indexed and warded. What you keep, keeps "
                "you. Few hands have ever held this seal.",
        "signal": "lib_count", "threshold": 1000,
        "how": "Hold 1000 artifacts in your Library",
        "reward": {"gear": [{"item": "Vault-Warden's Seal", "slot": "trinket",
                             "rarity": "epic", "ilvl": 20}], "xp": 200},
    },
    {
        "id": "a_convocation",
        "name": "Convocation",
        "lore": "You called more than one mind to a single purpose, and they "
                "answered as one. The constellation remembers being summoned.",
        "signal": "multiagent_runs", "threshold": 1,
        "how": "Complete a multi-agent run (a team of more than one agent)",
        "reward": {"gear": [{"item": "Constellation Sigil", "slot": "cloak",
                             "rarity": "rare", "ilvl": 14}], "xp": 80},
    },
    {
        "id": "a_conductor",
        "name": "Conductor of the Constellation",
        "lore": "Ten convocations. You no longer summon the constellation -- "
                "you conduct it. The baton was waiting for a steady hand.",
        "signal": "multiagent_runs", "threshold": 10,
        "how": "Complete 10 multi-agent runs",
        "reward": {"gear": [{"item": "Conductor's Baton", "slot": "weapon",
                             "rarity": "epic", "ilvl": 20}], "xp": 200},
    },
    {
        "id": "a_founder",
        "name": "Founder",
        "lore": "You raised a new house from nothing but intent and named it. "
                "The signet recognizes its maker.",
        "signal": "projects", "threshold": 1,  # 1 beyond the seeded default
        "how": "Create a project of your own",
        "reward": {"gear": [{"item": "Founder's Signet", "slot": "ring",
                             "rarity": "rare", "ilvl": 14}], "xp": 80},
    },
    {
        "id": "a_envoy",
        "name": "Envoy",
        "lore": "You sent word across the seam and it arrived signed. Speech, "
                "made provable. The cipher-ring warms when you mean it.",
        "signal": "logbook_kind:message/v1", "threshold": 1,
        "how": "Send a signed communication",
        "reward": {"gear": [{"item": "Envoy's Cipher-Ring", "slot": "ring",
                             "rarity": "uncommon", "ilvl": 10}], "xp": 50},
    },
    {
        "id": "a_herald",
        "name": "Herald",
        "lore": "Twenty-five messages, each one witnessed. They know your mark "
                "before they read your name. Wear the mantle of the heard.",
        "signal": "logbook_kind:message/v1", "threshold": 25,
        "how": "Send 25 signed communications",
        "reward": {"gear": [{"item": "Herald's Mantle", "slot": "cloak",
                             "rarity": "epic", "ilvl": 20}], "xp": 200},
    },
    {
        "id": "a_chronicler",
        "name": "Chronicler",
        "lore": "You made something new and let the world witness its making. "
                "The brush keeps a little of every image it draws.",
        "signal": "logbook_kind:media_gen/v1", "threshold": 1,
        "how": "Create a piece of media",
        "reward": {"gear": [{"item": "Lumen Brush", "slot": "weapon",
                             "rarity": "rare", "ilvl": 14}], "xp": 80},
    },
    {
        "id": "a_signaltower",
        "name": "Signal Tower",
        "lore": "When the beacon can speak to the far shore on its own light, "
                "the crown is yours. The tower is not yet lit.",
        "signal": "pending", "threshold": 1,
        "how": "Set up streaming (durable signed signal coming soon)",
        "reward": {"gear": [{"item": "Beacon Crown", "slot": "head",
                             "rarity": "legendary", "ilvl": 25}], "xp": 300},
    },
]

_BY_ID = {a["id"]: a for a in ACHIEVEMENTS}


def by_id(aid: str) -> dict[str, Any] | None:
    return _BY_ID.get(aid)


def all_achievements() -> list[dict[str, Any]]:
    return list(ACHIEVEMENTS)


# ----------------------------------------------------------------------------
# Evaluators -- read the live, durable source for a signal.
# ----------------------------------------------------------------------------
def _lib_count() -> int:
    from app import db
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM library_artifacts").fetchone()
            return int(row[0]) if row else 0
    except Exception:
        return 0


def _projects_beyond_default() -> int:
    try:
        from app.agents import projects
        n = len(projects.all())
        return max(0, n - 1)  # one project is the seeded "default"
    except Exception:
        return 0


def _multiagent_runs() -> int:
    try:
        from app.agents import runs, teams
        count = 0
        for r in runs.list_recent(limit=200):
            if getattr(r, "status", "") != "done":
                continue
            team = teams.get(getattr(r, "team_id", ""))
            if team and len(getattr(team, "bot_ids", []) or []) > 1:
                count += 1
        return count
    except Exception:
        return 0


def _logbook_kind_count(kind: str) -> int:
    from app import db, logbook
    try:
        with db.connect() as conn:
            return len(logbook.list_events(conn, kind=kind, limit=100000))
    except Exception:
        return 0


def evaluate(ach: dict[str, Any]) -> dict[str, Any]:
    """Return live progress for an achievement: current / threshold / met /
    pending. Read-only; no signing."""
    sig = ach.get("signal", "")
    threshold = int(ach.get("threshold", 1))
    pending = (sig == "pending")
    if pending:
        current = 0
    elif sig == "lib_count":
        current = _lib_count()
    elif sig == "projects":
        current = _projects_beyond_default()
    elif sig == "multiagent_runs":
        current = _multiagent_runs()
    elif sig.startswith("logbook_kind:"):
        current = _logbook_kind_count(sig.split(":", 1)[1])
    else:
        current = 0
    return {
        "current": current, "threshold": threshold,
        "met": (not pending) and current >= threshold, "pending": pending,
    }
