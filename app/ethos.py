"""
ethos: the HOM3 doctrine, as a first-class verifiable artifact.

Most platforms publish values as marketing. HOM3's values are load-bearing:
each tenet below names the mechanism in THIS codebase that holds it, and
state() gathers live evidence so the Ethos room can show receipts, not
slogans. Trust, then verify -- about ourselves first.

The tenets are DATA (id, title, line, held_by) so a change
to them is a reviewable diff.

Soli Deo Gloria. ASCII-only.
"""
from __future__ import annotations

from typing import Any

TENETS: list[dict[str, str]] = [
    {"id": "sdg", "title": "For Heaven's Sake",
     "line": "We offer our work upward. It is not about self-promotion, ego, or "
             "decoration -- every screen and creation starts with the intention "
             "of pointing to something higher than ourselves.",
     "held_by": "the blessing banner on every rendered page; the first-run gate"},
    {"id": "one_door", "title": "Sovereignty",
     "line": "Sovereignty is not a promise we make -- it is how the system is "
             "constructed. Nothing leaves your device or gets shared unless you "
             "explicitly allow it. Your control is protected by the architecture "
             "itself, not by trust.",
     "held_by": "egress_guard.check() as the single chokepoint; net.py guarded "
                "clients; the airgap CSP"},
    {"id": "local_first", "title": "Works on Your Device First",
     "line": "The system is designed to run locally and offline. Your models, "
             "data, and tools stay with you -- self-contained and usable even "
             "without an internet connection. Core functions do not depend on "
             "the cloud.",
     "held_by": "vendored wheels; DE440s ephemeris; starcat_v2 (193 stars, "
                "shipped frozen)"},
    {"id": "consent", "title": "Ask Before Anything Leaves",
     "line": "Nothing gets out or accessed externally without your clear, "
             "deliberate permission. Sharing or opening doors to the outside is "
             "always a conscious, signed action -- never automatic or hidden.",
     "held_by": "home_web_allow/v1; portal_session/v1 (origin + timestamps only)"},
    {"id": "verbs", "title": "Keep Commands Safe and Limited",
     "line": "The interface only lets you do specific, approved actions. You "
             "cannot type arbitrary instructions or run dangerous operations "
             "through text. The system protects you by intentionally limiting "
             "what words can trigger.",
     "held_by": "the PlainSpeak terminal; commands built from a fixed list, never "
                "through a shell; command_exec/v1 signed AFTER, with the real exit code"},
    {"id": "proposal", "title": "Suggestions Need Your Approval",
     "line": "The AI or system can propose ideas, but proposals do not equal "
             "permission to act. Important decisions and changes always require "
             "your explicit confirmation. You stay the final authority.",
     "held_by": "propose, then confirm, wherever something changes; nothing runs "
                "on a proposal and nothing is signed without a confirm"},
    {"id": "tamper_evident", "title": "Tampering Leaves a Trace",
     "line": "If someone tries to alter records or the system, it will be "
             "visible and logged. We use transparent, tamper-evident records "
             "(like blockchain timestamps) so changes cannot happen in secret "
             "-- though we do not claim the system is impossible to break.",
     "held_by": "the signed logbook; the celestial witness; OpenTimestamps "
                "anchors"},
    {"id": "never_clobber", "title": "Protect History and Data",
     "line": "The system will not secretly overwrite, delete, or clobber your "
             "important information, settings, or past work. Changes are handled "
             "carefully, with respect for what you have already created and the "
             "ability to recover it.",
     "held_by": "updates that keep data/ and .env; files written whole or not at "
                "all; a database copy at every start; PlainSpeak trash and undo"},
    {"id": "honest_badges", "title": "Be Honest About Limitations",
     "line": "We label capabilities truthfully. If something is best-effort, "
             "partial, degraded, or still in progress, we say so clearly. No "
             "hype, no hidden weaknesses, no overselling what it can actually "
             "do. To the best of our ability, honestly.",
     "held_by": "the portal containment badge; plain messages when the sky cannot "
                "be computed; what airgap does not cover, in the Security room"},
    {"id": "positions_only", "title": "Ground Truth in Reality",
     "line": "Important calculations and reference points are based on your "
             "actual location and local data -- not on what some distant server "
             "or authority claims. Your real-world position and context matter "
             "and are respected by the system.",
     "held_by": "celestial + stars endpoints (alt/az out, coordinates never); "
                "location.json stays local"},
    {"id": "operator", "title": "You are Captain",
     "line": "The human operator is the highest privilege and the central "
             "decision-maker by design. The technology exists to serve you in "
             "the loop -- not to replace your judgment or take control away "
             "from you.",
     "held_by": "the office lock; session signers; every CONFIRM button in "
                "the house"},
]


def state() -> dict[str, Any]:
    """Live evidence for the ethos page. Cheap reads only -- receipts, not a
    full audit (the Audit room owns deep verification)."""
    out: dict[str, Any] = {"tenet_count": len(TENETS)}
    try:
        from app import sec_tools
        out["airgap_on"] = bool(sec_tools.airgap_on())
    except Exception:
        out["airgap_on"] = None
    try:
        from app import ops_chain
        out["unlocked"] = bool(ops_chain.is_unlocked())
    except Exception:
        out["unlocked"] = None
    try:
        from app import db, logbook
        with db.connect() as conn:
            r = conn.execute("SELECT COUNT(*), MAX(id) FROM logbook.logbook_events").fetchone()
            out["events"] = int(r[0] or 0)
            out["latest_event"] = int(r[1] or 0)
            s = conn.execute("SELECT COUNT(*) FROM logbook.logbook_signers").fetchone()
            out["signers"] = int(s[0] or 0)
            try:
                a = conn.execute("SELECT COUNT(*) FROM logbook.logbook_anchors").fetchone()
                out["anchors"] = int(a[0] or 0)
            except Exception:
                out["anchors"] = 0
            # Of those batches, the ones a calendar's proof ties to a
            # Bitcoin block (app/anchor_proofs.py sets bitcoin_height)
            try:
                a = conn.execute("SELECT COUNT(*) FROM logbook.logbook_anchors "
                                 "WHERE bitcoin_height IS NOT NULL").fetchone()
                out["anchors_in_bitcoin"] = int(a[0] or 0)
            except Exception:
                out["anchors_in_bitcoin"] = 0
            # Batches no calendar holds (every answer unsent or refused)
            try:
                a = conn.execute(
                    "SELECT COUNT(*) FROM (SELECT batch_id FROM logbook.logbook_anchor_proofs "
                    "GROUP BY batch_id HAVING SUM(CASE WHEN state IN ('unsent', 'refused') "
                    "THEN 0 ELSE 1 END) = 0)").fetchone()
                out["anchors_not_sent"] = int(a[0] or 0)
            except Exception:
                out["anchors_not_sent"] = 0
        out["kinds"] = len(logbook.KIND_REGISTRY)
    except Exception:
        out["events"] = None
    try:
        from app import stars
        cs = stars.catalog_status()
        out["catalog"] = {"stars": cs.get("star_count", 0),
                          "figures": cs.get("constellation_count", 0)}
    except Exception:
        out["catalog"] = None
    try:
        from app import portal
        out["web_sessions"] = len(portal.sessions())
    except Exception:
        out["web_sessions"] = None
    try:
        from app.version import VERSION
        out["version"] = VERSION
    except Exception:
        out["version"] = "?"
    return out
