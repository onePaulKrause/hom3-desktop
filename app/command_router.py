"""
Command layer — CommandRouter (home3k, C1). Built to Overwatch's ruling
(2026-06-09): dispatcher-not-authority. The router ROUTES a typed command to
the GATED entry point a human would hit; it concentrates no authority and
adds no bypass. "Prepares everything, signs nothing" is the command-layer
law — made STRUCTURAL by the four sharpenings, not just described.

The four sharpenings (Overwatch), all enforced here:

  1. GATED-ENTRY-POINT, NOT PRIMITIVE. Each verb routes to the gated entry
     point (the path a human hits), NEVER a lower-level un-gated function.
     A verb that could reach a primitive below the gate would make
     "dispatcher-not-authority" a story, not a property. The router is
     strictly an entry-point caller.

  2. UNFORGEABLE ORIGIN + ROOM-GATE-STILL-FIRES (two layers).
     - Origin is established by the TRUSTED DISPATCH PATH, never a field the
       agent fills. An agent cannot set origin=operator to escalate.
     - The router gates DISPATCH (agent = draft/queue only). The room's own
       per-action human gate (PSBT signer, publish-gate confirm) fires at
       the COMMIT regardless of origin — the router routes TO the gate, never
       replaces it. Two layers; neither removed.

  3. WITNESS verb/target/origin/result, INCLUDING REFUSALS. INFO for
     draft/create; HIGH_STAKES for any verb that reaches a gated egress/fund
     action. An agent attempting a commit verb and being refused is logged.

  4. RUN-START IS OPERATOR-ORIGIN ONLY (the highest-amplification verb).
     Agents may DRAFT a run config; STARTING a run is operator-per-action,
     because a run spawns agents that act (autonomy amplification). Not
     relaxed in v1.
"""
from __future__ import annotations

import time
from dataclasses import dataclass


# Origin is set by the trusted boundary (the endpoint), NEVER by the caller's
# payload. These are the only two values, and the agent path can't assert
# operator.
ORIGIN_OPERATOR = "operator"        # a genuine human UI action
ORIGIN_AGENT = "agent"              # an orchestrating agent's dispatch


# Verb taxonomy. Each verb declares:
#   gated_entry: the GATED entry-point it routes to (never a primitive)
#   commit: True if it reaches an irreversible/egress/fund action (the
#           "sign" step) -> operator-origin-only; False if it's a
#           prepare/draft/queue step -> agent-origin allowed
#   high_stakes: True -> command/v1 is HIGH_STAKES
VERBS = {
    # prepare/draft/queue/create — agent-origin ALLOWED
    "create_project":         {"gated_entry": "projects.create",       "commit": False, "high_stakes": False},
    "add_artifact":           {"gated_entry": "library.ingest_file",   "commit": False, "high_stakes": False},
    "draft_email":            {"gated_entry": "email.compose_draft",   "commit": False, "high_stakes": False},
    "queue_social":           {"gated_entry": "social.queue_post",     "commit": False, "high_stakes": False},
    "draft_run_config":       {"gated_entry": "runs.draft_config",     "commit": False, "high_stakes": False},
    # commit/send/publish/spend/start — OPERATOR-ORIGIN ONLY (the room gate
    # ALSO fires at the action)
    "send_email":             {"gated_entry": "email.send",            "commit": True,  "high_stakes": True},
    "publish_social":         {"gated_entry": "social.publish_gated",  "commit": True,  "high_stakes": True},
    "open_social_gate":       {"gated_entry": "social.set_live_gate",  "commit": True,  "high_stakes": True},
    "send_bitcoin":           {"gated_entry": "bitcoin.psbt_external",  "commit": True,  "high_stakes": True},
    "start_run":              {"gated_entry": "runs.start",            "commit": True,  "high_stakes": True},
}


class CommandRefused(Exception):
    """A command was refused by the router's dispatch gate (logged)."""


@dataclass
class Command:
    verb: str
    target: str = ""
    params: dict = None

    def __post_init__(self):
        if self.params is None:
            self.params = {}


def _dispatch_allowed(verb_spec: dict, origin: str) -> tuple[bool, str]:
    """The router's DISPATCH gate (layer 1). Agent-origin may only dispatch
    non-commit (prepare/draft/queue) verbs. Operator-origin may dispatch
    anything (but the room's per-action gate STILL fires at the commit —
    layer 2, enforced by the room, not bypassable here)."""
    if origin == ORIGIN_OPERATOR:
        return True, "operator-origin"
    if origin == ORIGIN_AGENT:
        if verb_spec["commit"]:
            return False, ("agent-origin may only prepare/draft/queue; this is "
                           "a commit verb (send/publish/spend/start) — "
                           "operator-origin-per-action required. Prepares "
                           "everything, signs nothing.")
        return True, "agent-origin draft/queue allowed"
    return False, f"unknown origin {origin!r}"


def dispatch(command: Command, origin: str) -> dict:
    """Dispatch a command. ORIGIN IS PASSED BY THE TRUSTED CALLER (the
    endpoint), never read from the command — an agent cannot forge it.
    Routes to the gated entry point; refuses + logs commit verbs from
    agents; witnesses every dispatch incl. refusals."""
    spec = VERBS.get(command.verb)
    if spec is None:
        _witness(command, origin, "refused:unknown_verb", high_stakes=False)
        raise CommandRefused(f"unknown verb {command.verb!r}")

    allowed, reason = _dispatch_allowed(spec, origin)
    if not allowed:
        # sharpening #3: log refusals too
        _witness(command, origin, f"refused:{reason}", high_stakes=spec["high_stakes"])
        raise CommandRefused(reason)

    # sharpening #1: route to the GATED ENTRY POINT (recorded), never a
    # primitive below the gate. The actual call is made by the endpoint via
    # the gated path; the router authorizes + records the routing decision.
    _witness(command, origin, "dispatched", high_stakes=spec["high_stakes"])
    return {
        "ok": True,
        "verb": command.verb,
        "origin": origin,
        "gated_entry": spec["gated_entry"],
        "commit": spec["commit"],
        "note": ("routed to the gated entry point; the room's own per-action "
                 "gate fires at the commit (two layers)"),
    }


def _witness(command: Command, origin: str, result: str, high_stakes: bool) -> None:
    """command/v1: verb / target / origin / result (incl. refused) / at-T.
    HIGH_STAKES for verbs reaching a gated egress/fund action."""
    try:
        from app import ops_chain
        ops_chain.emit("command/v1", {
            "verb": command.verb,
            "target": command.target[:120],
            "origin": origin,                 # operator | agent (trusted-set)
            "result": result,                 # dispatched | refused:<reason>
            "high_reaching": high_stakes,
            "ts_unix": int(time.time()),
        })
    except Exception:
        pass


def verb_catalog() -> dict:
    """The verb taxonomy — what's prepare/draft (agent-allowed) vs commit
    (operator-only). For the dashboard command UI."""
    return {
        v: {"commit": s["commit"],
            "agent_allowed": not s["commit"],
            "gated_entry": s["gated_entry"]}
        for v, s in VERBS.items()
    }
