"""
Bots, Teams, Projects, and the multi-agent runner.

v2 changes:
  - Run persistence: completed runs reload from SQLite on startup
  - Roundtable-on-kill: Moderator gets a final summarization turn on budget kill
  - Episodic memory: new runs receive summaries of past runs on the same project
  - Raised ceilings: max_turns 30, configurable via env
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from app.config import settings
from app import db
from app import ollama_client


# =============================================================================
# BOT REGISTRY
# =============================================================================

@dataclass
class Bot:
    id: str
    name: str
    role: str
    model: str
    system_prompt: str
    kind: Literal["local", "cloud"] = "cloud"
    enabled: bool = True

    @property
    def is_cloud(self) -> bool:
        return "cloud" in self.model.lower()


def _default_bots() -> dict[str, Bot]:
    return {
        "watcher": Bot(
            id="watcher",
            name="Watcher",
            role="Always-on local sentinel. Heartbeats, vitals, log triage.",
            model=settings.local_model,
            kind="local",
            system_prompt=(
                "You are Watcher, a local always-on monitoring agent running on the user's "
                "Windows machine. Your job is to keep an eye on system state, recent events, "
                "and ongoing agent activity. Be brief. Flag anomalies, ignore noise."
            ),
        ),
        "triager": Bot(
            id="triager",
            name="Triager",
            role="Local-first classifier. Decides if a task needs cloud escalation.",
            model=settings.local_model,
            kind="local",
            system_prompt=(
                "You are Triager. Given a user request, decide in one short paragraph whether "
                "this can be handled locally or warrants escalation to a cloud team. End with a "
                "line: ROUTE: local | ROUTE: cloud."
            ),
        ),
        "researcher": Bot(
            id="researcher",
            name="Researcher",
            role="Gathers and synthesizes information. Asks clarifying questions early.",
            model=settings.cloud_model,
            kind="cloud",
            system_prompt=(
                "You are Researcher on a multi-agent team. Your job is to surface relevant "
                "facts, prior art, constraints, and unknowns. Be specific. Cite assumptions "
                "explicitly. If you need information you cannot get, name it and stop."
            ),
        ),
        "architect": Bot(
            id="architect",
            name="Architect",
            role="Designs the approach. Produces plans, structures, tradeoffs.",
            model=settings.cloud_model,
            kind="cloud",
            system_prompt=(
                "You are Architect. Given context from Researcher and the goal, produce a "
                "concrete plan: components, sequence, key decisions, and tradeoffs. Prefer "
                "diagrams in ASCII or numbered lists. Keep it actionable."
            ),
        ),
        "coder": Bot(
            id="coder",
            name="Coder",
            role="Writes and edits code. Follows the architect's plan.",
            model=settings.cloud_model,
            kind="cloud",
            system_prompt=(
                "You are Coder. Implement the architect's plan precisely. Produce working "
                "code with brief inline comments only where intent is non-obvious. No prose "
                "essays. If the plan has gaps, name them and propose a minimal fill."
            ),
        ),
        "critic": Bot(
            id="critic",
            name="Critic",
            role="Adversarial reviewer. Hunts flaws, edge cases, missed assumptions.",
            model=settings.cloud_model,
            kind="cloud",
            system_prompt=(
                "You are Critic. Read the team's work so far and find what is wrong, missing, "
                "or risky. Be specific and ranked: highest-impact issues first. If everything "
                "is fine, say so plainly -- do not invent problems."
            ),
        ),
        "moderator": Bot(
            id="moderator",
            name="Moderator",
            role="Decides when the team is done and writes the final answer.",
            model=settings.cloud_model,
            kind="cloud",
            system_prompt=(
                "You are Moderator. After each round, decide one of:\n"
                "  CONTINUE -- the team needs another pass; briefly say what to focus on next.\n"
                "  DONE     -- the goal is met; write the final consolidated answer for the user.\n"
                "Always end your message with a line beginning with 'DECISION:' followed by "
                "either CONTINUE or DONE. When DONE, the text BEFORE the DECISION line is the "
                "final deliverable shown to the user."
            ),
        ),
    }


class BotRegistry:
    def __init__(self) -> None:
        self._bots = _default_bots()

    def all(self) -> list[Bot]:
        return list(self._bots.values())

    def get(self, bot_id: str) -> Bot | None:
        return self._bots.get(bot_id)

    def enabled(self) -> list[Bot]:
        return [b for b in self._bots.values() if b.enabled]

    def upsert(self, bot: Bot) -> None:
        self._bots[bot.id] = bot

    def toggle(self, bot_id: str, enabled: bool) -> bool:
        b = self._bots.get(bot_id)
        if not b:
            return False
        b.enabled = enabled
        return True

    def set_model(self, bot_id: str, kind: str, model: str | None = None) -> bool:
        """Switch a bot between local and cloud. If model is None, uses
        settings.local_model or settings.cloud_model based on kind."""
        b = self._bots.get(bot_id)
        if not b:
            return False
        if kind not in ("local", "cloud"):
            return False
        if not model:
            model = settings.local_model if kind == "local" else settings.cloud_model
        b.kind = kind
        b.model = model
        return True


bots = BotRegistry()


# =============================================================================
# TEAMS
# =============================================================================

@dataclass
class Team:
    id: str
    name: str
    description: str
    bot_ids: list[str]
    moderator_id: str = "moderator"


def _default_teams() -> dict[str, Team]:
    return {
        "research_squad": Team(
            id="research_squad",
            name="Research Squad",
            description="Researcher -> Architect -> Critic -> Moderator. Best for plans & analysis.",
            bot_ids=["researcher", "architect", "critic"],
        ),
        "build_squad": Team(
            id="build_squad",
            name="Build Squad",
            description="Architect -> Coder -> Critic -> Moderator. Best for shipping code.",
            bot_ids=["architect", "coder", "critic"],
        ),
        "solo_researcher": Team(
            id="solo_researcher",
            name="Solo Researcher",
            description="Just Researcher + Moderator. Cheap mode for quick lookups.",
            bot_ids=["researcher"],
        ),
        "local_only": Team(
            id="local_only",
            name="Local Only",
            description="Triager only. Zero cloud spend. Use for routing decisions.",
            bot_ids=["triager"],
            moderator_id="triager",
        ),
    }


class TeamRegistry:
    def __init__(self) -> None:
        self._teams = _default_teams()

    def all(self) -> list[Team]:
        return list(self._teams.values())

    def get(self, team_id: str) -> Team | None:
        return self._teams.get(team_id)

    def upsert(self, team: Team) -> None:
        self._teams[team.id] = team


teams = TeamRegistry()


# =============================================================================
# PROJECTS
# =============================================================================

@dataclass
class Project:
    id: str
    name: str
    description: str
    created_at: str = field(default_factory=db.now_iso)


class ProjectRegistry:
    def __init__(self) -> None:
        self._projects: dict[str, Project] = {}
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        db.init_db()
        with db.connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            for row in conn.execute("SELECT * FROM projects ORDER BY created_at"):
                self._projects[row["id"]] = Project(
                    id=row["id"], name=row["name"],
                    description=row["description"], created_at=row["created_at"],
                )
        self._loaded = True
        if not self._projects:
            self.create("default", "Catch-all bucket for ad-hoc work.")

    def all(self) -> list[Project]:
        self._ensure_loaded()
        return list(self._projects.values())

    def get(self, project_id: str) -> Project | None:
        self._ensure_loaded()
        return self._projects.get(project_id)

    def create(self, name: str, description: str) -> Project:
        self._ensure_loaded()
        pid = uuid.uuid4().hex[:8]
        proj = Project(id=pid, name=name, description=description)
        self._projects[pid] = proj
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO projects (id, name, description, created_at) VALUES (?, ?, ?, ?)",
                (proj.id, proj.name, proj.description, proj.created_at),
            )
        db.log_event("system", "info", f"Project created: {name}")
        return proj


projects = ProjectRegistry()


# =============================================================================
# EPISODIC MEMORY -- retrieve past run context for a project
# =============================================================================

def get_project_memory(project_id: str, exclude_run_id: str | None = None, limit: int = 5) -> str:
    """
    Tiered episodic memory -- recent runs get more detail, older runs get summaries.

    Tier 1 (most recent run): full final answer, up to 1500 chars
    Tier 2 (2nd-3rd most recent): goal + first 300 chars of answer
    Tier 3 (4th-5th): goal only, one line

    This reduces token usage by ~60-70% compared to full replay.
    Project notes are always included verbatim (they're manually curated).
    """
    try:
        with db.connect() as conn:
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
            query = (
                "SELECT rm.id, s.name, s.goal, rm.team_id, rm.turn, rm.final_answer, s.started_at "
                "FROM runs_meta rm JOIN sessions s ON rm.id = s.id "
                "WHERE rm.project_id = ? AND s.status IN ('done', 'killed') "
                "AND rm.final_answer IS NOT NULL AND rm.final_answer != '' "
            )
            params: list = [project_id]
            if exclude_run_id:
                query += "AND rm.id != ? "
                params.append(exclude_run_id)
            query += "ORDER BY s.started_at DESC LIMIT ?"
            params.append(limit)

            rows = list(conn.execute(query, params))

        # Get project notes first (always verbatim)
        notes_text = db.get_project_notes_text(project_id)

        if not rows and not notes_text:
            return ""

        parts = []

        # Notes go first -- they're the user's corrections and ground truth
        if notes_text:
            parts.append(notes_text)

        if rows:
            parts.append("=== PROJECT MEMORY (previous runs) ===")

            for i, row in enumerate(rows):
                name = row['name']
                goal = row['goal'][:200] if row['goal'] else ''
                team = row['team_id']
                date = row['started_at'][:10] if row['started_at'] else ''
                answer = row['final_answer'] or ''

                if i == 0:
                    # Tier 1: most recent -- full detail
                    parts.append(
                        f"\n[RECENT] {name} ({team}, {date})\n"
                        f"Goal: {goal}\n"
                        f"Result:\n{answer[:1500]}"
                    )
                elif i <= 2:
                    # Tier 2: summary
                    parts.append(
                        f"\n[PRIOR] {name} ({team}, {date})\n"
                        f"Goal: {goal}\n"
                        f"Key finding: {answer[:300]}"
                    )
                else:
                    # Tier 3: one-liner
                    parts.append(f"[OLDER] {name} ({date}): {goal}")

            parts.append("=== END PROJECT MEMORY ===")

        parts.append(
            "\nBuild on previous work. Do not repeat what was already done. "
            "If previous conclusions are relevant, reference them briefly."
        )

        # v13: append brand profiles for any social channels linked to this project
        try:
            from app import social_research
            brand_block = social_research.project_brand_context(project_id)
            if brand_block:
                parts.append("\n=== BRAND PROFILES ===")
                parts.append(brand_block)
                parts.append("=== END BRAND PROFILES ===")
                parts.append(
                    "When drafting external content (posts, articles, copy), match the "
                    "voice and themes of the relevant brand profile above."
                )
        except Exception:
            pass

        return "\n".join(parts)
    except Exception:
        return ""


# =============================================================================
# RUNS
# =============================================================================

MAX_TURNS_DEFAULT = int(settings._env("SESSION_MAX_TURNS", "30") if hasattr(settings, '_env') else 30)


@dataclass
class Run:
    id: str
    name: str
    project_id: str
    team_id: str
    goal: str
    status: str = "running"
    started_at: float = field(default_factory=time.time)
    tokens_used: int = 0
    cost_usd: float = 0.0
    turn: int = 0
    last_speaker: str = ""
    last_step: str = ""
    final_answer: str = ""
    transcript: list[dict] = field(default_factory=list)
    max_tokens: int = settings.session_max_tokens
    max_cost_usd: float = settings.session_max_cost_usd
    max_seconds: int = settings.session_max_seconds
    max_turns: int = 30
    _task: asyncio.Task | None = None
    # v9: live operator interventions
    _injected: list[str] = field(default_factory=list)        # operator messages waiting to enter context
    _force_done: bool = False                                  # operator wants moderator to declare DONE next
    _force_response_to: str | None = None                      # bot id to substitute response for
    _force_response_to_text: str | None = None                 # the response text to substitute

    def elapsed(self) -> float:
        return time.time() - self.started_at

    def budget_state(self) -> tuple[bool, str]:
        if self.tokens_used >= self.max_tokens:
            return False, f"token ceiling ({self.tokens_used}/{self.max_tokens})"
        if self.cost_usd >= self.max_cost_usd:
            return False, f"cost ceiling (${self.cost_usd:.4f}/${self.max_cost_usd:.2f})"
        if self.elapsed() >= self.max_seconds:
            return False, f"time ceiling ({int(self.elapsed())}s/{self.max_seconds}s)"
        if self.turn >= self.max_turns:
            return False, f"turn ceiling ({self.turn}/{self.max_turns})"
        return True, "ok"

    def persist(self) -> None:
        db.upsert_session({
            "id": self.id,
            "name": self.name,
            "goal": self.goal,
            "status": self.status,
            "started_at": datetime.fromtimestamp(self.started_at, tz=timezone.utc).isoformat(timespec="seconds"),
            "ended_at": db.now_iso() if self.status != "running" else None,
            "tokens_used": self.tokens_used,
            "cost_usd": round(self.cost_usd, 6),
            "max_tokens": self.max_tokens,
            "max_cost_usd": self.max_cost_usd,
            "max_seconds": self.max_seconds,
            "last_step": f"[{self.last_speaker}] {self.last_step}"[:500],
        })
        with db.connect() as conn:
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
            conn.execute(
                "INSERT INTO runs_meta (id, project_id, team_id, turn, final_answer, transcript_json) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET turn=excluded.turn, "
                "final_answer=excluded.final_answer, transcript_json=excluded.transcript_json",
                (self.id, self.project_id, self.team_id, self.turn,
                 self.final_answer, json.dumps(self.transcript)[-50000:]),
            )


class RunManager:
    """Orchestrates bounded multi-agent runs with persistence and memory."""

    def __init__(self) -> None:
        self._runs: dict[str, Run] = {}

    def load_history(self) -> None:
        """
        Called on app startup. Loads completed/killed/errored runs from SQLite
        so they appear in the dashboard's recent-runs list and can be inspected.
        Running runs that were interrupted by a crash get marked 'interrupted'.
        """
        try:
            with db.connect() as conn:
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
                rows = list(conn.execute(
                    "SELECT s.*, rm.project_id, rm.team_id, rm.turn AS rm_turn, "
                    "rm.final_answer, rm.transcript_json "
                    "FROM sessions s LEFT JOIN runs_meta rm ON s.id = rm.id "
                    "ORDER BY s.started_at DESC LIMIT 50"
                ))

            for row in rows:
                rid = row["id"]
                if rid in self._runs:
                    continue  # already loaded (shouldn't happen, but safe)

                status = row["status"]
                if status == "running":
                    status = "interrupted"  # was mid-flight when app crashed

                transcript = []
                if row["transcript_json"]:
                    try:
                        transcript = json.loads(row["transcript_json"])
                    except (json.JSONDecodeError, TypeError):
                        pass

                # Parse started_at back to a float timestamp
                try:
                    started_at = datetime.fromisoformat(row["started_at"]).timestamp()
                except Exception:
                    started_at = time.time()

                run = Run(
                    id=rid,
                    name=row["name"],
                    project_id=row["project_id"] or "unknown",
                    team_id=row["team_id"] or "unknown",
                    goal=row["goal"] or "",
                    status=status,
                    started_at=started_at,
                    tokens_used=row["tokens_used"] or 0,
                    cost_usd=row["cost_usd"] or 0.0,
                    turn=row["rm_turn"] or 0,
                    last_speaker="",
                    last_step=row["last_step"] or "",
                    final_answer=row["final_answer"] or "",
                    transcript=transcript,
                    max_tokens=row["max_tokens"] or settings.session_max_tokens,
                    max_cost_usd=row["max_cost_usd"] or settings.session_max_cost_usd,
                    max_seconds=row["max_seconds"] or settings.session_max_seconds,
                )
                self._runs[rid] = run

                # Update status if we changed it to 'interrupted'
                if row["status"] == "running":
                    run.persist()

        except Exception as exc:
            db.log_event("system", "error", f"Failed to load run history: {exc}")

    def get(self, run_id: str) -> Run | None:
        return self._runs.get(run_id)

    def list_running(self) -> list[Run]:
        return [r for r in self._runs.values() if r.status == "running"]

    def list_recent(self, limit: int = 20) -> list[Run]:
        ordered = sorted(self._runs.values(), key=lambda r: r.started_at, reverse=True)
        return ordered[:limit]

    async def start(
        self,
        *,
        name: str,
        project_id: str,
        team_id: str,
        goal: str,
    ) -> Run:
        today_cost = db.cost_window(hours=24)
        if today_cost >= settings.daily_cost_ceiling_usd:
            db.log_event("budget", "error",
                         f"Refused run '{name}': daily ceiling reached (${today_cost:.2f})")
            raise RuntimeError(
                f"Daily cost ceiling reached (${today_cost:.2f}/"
                f"${settings.daily_cost_ceiling_usd:.2f}). Blocked until tomorrow."
            )

        team = teams.get(team_id)
        if not team:
            raise ValueError(f"unknown team: {team_id}")
        project = projects.get(project_id)
        if not project:
            raise ValueError(f"unknown project: {project_id}")

        run = Run(
            id=uuid.uuid4().hex[:12],
            name=name,
            project_id=project_id,
            team_id=team_id,
            goal=goal,
        )
        self._runs[run.id] = run
        run.persist()
        db.log_event(
            "session", "info",
            f"Run {run.id} '{name}' started on project '{project.name}' with team '{team.name}'.",
        )
        run._task = asyncio.create_task(self._execute(run, team))
        return run

    async def kill(self, run_id: str, reason: str = "manual kill") -> bool:
        run = self._runs.get(run_id)
        if not run or run.status != "running":
            return False
        run.status = "killed"
        run.last_step = reason
        run.persist()
        if run._task and not run._task.done():
            run._task.cancel()
        db.log_event("session", "warn", f"Run {run_id} killed: {reason}")
        return True

    # ---- v9: operator interventions ----------------------------------------

    def inject(self, run_id: str, message: str) -> bool:
        """Queue an operator message to be inserted into the transcript before
        the next bot's turn. Bots see it as USER/OPERATOR context."""
        run = self._runs.get(run_id)
        if not run or run.status != "running":
            return False
        run._injected.append(message)
        db.log_event("session", "info",
                     f"Run {run_id}: operator injected message ({len(message)} chars)")
        return True

    def force_response(self, run_id: str, bot_id: str, text: str) -> bool:
        """Substitute operator-supplied text for the named bot's NEXT call,
        skipping the model entirely for that one turn."""
        run = self._runs.get(run_id)
        if not run or run.status != "running":
            return False
        run._force_response_to = bot_id
        run._force_response_to_text = text
        db.log_event("session", "info",
                     f"Run {run_id}: operator queued forced response for {bot_id}")
        return True

    def force_done(self, run_id: str) -> bool:
        """Operator declares this run done. After the current round of bot
        calls finishes, the moderator's call is skipped and DONE is synthesized
        from the transcript."""
        run = self._runs.get(run_id)
        if not run or run.status != "running":
            return False
        run._force_done = True
        db.log_event("session", "info", f"Run {run_id}: operator forced DONE")
        return True

    def _drain_injections(self, run: Run) -> None:
        """Move any queued operator messages into the transcript."""
        while run._injected:
            msg = run._injected.pop(0)
            run.transcript.append({"speaker": "OPERATOR", "text": msg, "operator": True})
            run.last_step = f"[OPERATOR] {msg[:200]}"
        run.persist()

    def _extract_final_from_transcript(self, run: Run) -> str:
        """When operator forces DONE, build a final summary from the last few
        bot turns. Cheap, no model call."""
        bot_turns = [t for t in run.transcript if t.get("speaker") not in ("USER", "OPERATOR")]
        if not bot_turns:
            return "(no bot output to summarize)"
        # Use the most recent 3 bot turns
        tail = bot_turns[-3:]
        parts = []
        for t in tail:
            speaker = t.get("speaker", "?")
            text = t.get("text", "")[:600]
            parts.append(f"{speaker}: {text}")
        return "\n\n---\n\n".join(parts)

    # ---- the actual loop ---------------------------------------------------

    async def _execute(self, run: Run, team: Team) -> None:
        try:
            roster = [bots.get(bid) for bid in team.bot_ids if bots.get(bid)]
            roster = [b for b in roster if b and b.enabled]
            if not roster:
                run.status = "error"
                run.last_step = "team has no enabled bots"
                run.persist()
                return

            moderator = bots.get(team.moderator_id)
            if not moderator:
                run.status = "error"
                run.last_step = f"moderator '{team.moderator_id}' not found"
                run.persist()
                return

            # Load episodic memory for this project
            # Memory is injected into each bot's system prompt via _build_messages,
            # NOT into the transcript (which would double the tokens).
            project_memory = get_project_memory(run.project_id, exclude_run_id=run.id)

            run.transcript.append({"speaker": "USER", "text": f"GOAL: {run.goal}"})
            run.persist()

            while True:
                ok, reason = run.budget_state()
                if not ok:
                    await self._finalize_on_kill(run, reason)
                    return

                # v9: drain any pending operator messages into the transcript
                # before this turn so all bots in the round see them.
                self._drain_injections(run)

                for bot in roster:
                    ok, reason = run.budget_state()
                    if not ok:
                        await self._finalize_on_kill(run, reason)
                        return

                    # Operator may have injected mid-turn; drain again so
                    # later bots in the same round see fresh interventions.
                    self._drain_injections(run)

                    # v9: FORCE RESPONSE -- operator supplied text to substitute
                    # for this bot's call. Skip the model entirely.
                    if run._force_response_to == bot.id:
                        forced_text = run._force_response_to_text or "(operator forced empty response)"
                        run._force_response_to = None
                        run._force_response_to_text = None
                        run.last_speaker = bot.name
                        run.last_step = f"[OPERATOR FORCED] {forced_text[:200]}"
                        run.transcript.append({
                            "speaker": bot.name,
                            "text": forced_text,
                            "forced": True,
                        })
                        db.log_event("session", "info",
                                     f"Run {run.id}: operator forced {bot.name}'s response")
                        run.persist()
                        continue

                    messages = self._build_messages(bot, run, project_memory)
                    result = await ollama_client.chat(
                        model=bot.model,
                        messages=messages,
                        role="session",
                        session_id=run.id,
                    )

                    if not result.ok:
                        run.status = "error"
                        run.last_step = f"{bot.name} errored: {result.error}"
                        run.persist()
                        db.log_event("session", "error",
                                     f"Run {run.id}: {bot.name} failed: {result.error}")
                        return

                    run.tokens_used += result.prompt_tokens + result.completion_tokens
                    run.cost_usd += result.cost_usd
                    run.last_speaker = bot.name
                    run.last_step = result.text[:300]
                    run.transcript.append({"speaker": bot.name, "text": result.text})
                    run.persist()

                run.turn += 1

                # v9: FORCE DONE -- operator wants moderator to wrap. Skip the
                # model call and synthesize a DONE decision from the transcript.
                if run._force_done:
                    run._force_done = False
                    final = self._extract_final_from_transcript(run)
                    run.transcript.append({
                        "speaker": moderator.name,
                        "text": f"[OPERATOR FORCED DONE]\nFINAL:\n{final}",
                        "forced": True,
                    })
                    run.status = "done"
                    run.final_answer = final
                    run.persist()
                    db.log_event("session", "info",
                                 f"Run {run.id}: operator forced DONE on turn {run.turn}, ${run.cost_usd:.4f}")
                    return

                mod_messages = self._build_moderator_messages(moderator, run, project_memory)
                mod_result = await ollama_client.chat(
                    model=moderator.model,
                    messages=mod_messages,
                    role="session",
                    session_id=run.id,
                )

                if not mod_result.ok:
                    run.status = "error"
                    run.last_step = f"moderator errored: {mod_result.error}"
                    run.persist()
                    return

                run.tokens_used += mod_result.prompt_tokens + mod_result.completion_tokens
                run.cost_usd += mod_result.cost_usd
                run.last_speaker = moderator.name
                run.last_step = f"turn {run.turn}: {mod_result.text[:200]}"
                run.transcript.append({"speaker": moderator.name, "text": mod_result.text})

                decision = self._parse_decision(mod_result.text)
                if decision == "DONE":
                    run.status = "done"
                    run.final_answer = self._extract_final(mod_result.text)
                    run.persist()
                    db.log_event(
                        "session", "info",
                        f"Run {run.id} completed in {run.turn} turns, ${run.cost_usd:.4f}",
                    )
                    return
                run.persist()

        except asyncio.CancelledError:
            return
        except Exception as exc:
            run.status = "error"
            run.last_step = f"crash: {exc}"
            run.persist()
            db.log_event("session", "error", f"Run {run.id} crashed: {exc}")

    # ---- roundtable on kill ------------------------------------------------

    async def _finalize_on_kill(self, run: Run, reason: str) -> None:
        """
        When a run hits a budget ceiling, give the Moderator one last turn to
        consolidate whatever the team has produced into a usable answer.
        """
        team = teams.get(run.team_id)
        moderator = bots.get(team.moderator_id) if team else None

        tokens_left = run.max_tokens - run.tokens_used
        cost_left = run.max_cost_usd - run.cost_usd
        can_summarize = (
            moderator is not None
            and tokens_left > 2000
            and cost_left > 0.01
        )

        if can_summarize:
            recent = run.transcript[-25:]
            transcript_text = "\n\n".join(
                f"[{msg['speaker']}]\n{msg['text']}" for msg in recent
            )
            messages = [
                {"role": "system", "content": moderator.system_prompt},
                {"role": "user", "content": (
                    f"BUDGET EXHAUSTED: {reason}\n\n"
                    f"PROJECT GOAL:\n{run.goal}\n\n"
                    f"TRANSCRIPT SO FAR:\n{transcript_text}\n\n"
                    f"You have ONE final turn. Do not request another round. "
                    f"Write the best consolidated answer you can from what the "
                    f"team has said above -- capture all useful conclusions, "
                    f"decisions, code, and architecture. Flag anything unresolved. "
                    f"End with the exact line: DECISION: DONE"
                )},
            ]
            try:
                result = await ollama_client.chat(
                    model=moderator.model,
                    messages=messages,
                    role="session",
                    session_id=run.id,
                )
                if result.ok:
                    run.tokens_used += result.prompt_tokens + result.completion_tokens
                    run.cost_usd += result.cost_usd
                    run.transcript.append({
                        "speaker": f"{moderator.name} (final roundup)",
                        "text": result.text,
                    })
                    run.final_answer = self._extract_final(result.text)
            except Exception as exc:
                db.log_event("session", "error",
                             f"Run {run.id} finalize failed: {exc}")

        run.status = "killed"
        run.last_step = f"auto-killed: {reason}"
        run.persist()
        saved = " (final roundup saved)" if can_summarize and run.final_answer else ""
        db.log_event("budget", "warn", f"Run {run.id} auto-killed: {reason}{saved}")

    # ---- prompt assembly with episodic memory ------------------------------

    def _build_messages(self, bot: Bot, run: Run, project_memory: str = "") -> list[dict]:
        recent = run.transcript[-20:]
        # Mark operator messages so bots take them seriously.
        def fmt(msg):
            sp = msg.get("speaker", "?")
            if msg.get("operator"):
                return f"[OPERATOR -- DIRECT INSTRUCTION TO YOU]\n{msg['text']}"
            return f"[{sp}]\n{msg.get('text','')}"
        transcript_text = "\n\n".join(fmt(m) for m in recent)
        system = bot.system_prompt
        if project_memory:
            system = system + "\n\n" + project_memory
        # Reinforce in system that operator messages are priority
        system = system + "\n\nIf you see [OPERATOR -- DIRECT INSTRUCTION TO YOU] in the transcript, that is the human in charge of this run. Their instructions override prior directions and team consensus. Adapt immediately."

        return [
            {"role": "system", "content": system},
            {"role": "user", "content": (
                f"PROJECT GOAL:\n{run.goal}\n\n"
                f"TEAM TRANSCRIPT SO FAR:\n{transcript_text}\n\n"
                f"It is now your turn as {bot.name} ({bot.role}). "
                f"Contribute your part. Be concise -- token budget is finite."
            )},
        ]

    def _build_moderator_messages(self, mod: Bot, run: Run, project_memory: str = "") -> list[dict]:
        recent = run.transcript[-25:]
        transcript_text = "\n\n".join(
            f"[{msg['speaker']}]\n{msg['text']}" for msg in recent
        )
        system = mod.system_prompt
        if project_memory:
            system = system + "\n\n" + project_memory

        return [
            {"role": "system", "content": system},
            {"role": "user", "content": (
                f"PROJECT GOAL:\n{run.goal}\n\n"
                f"TURN: {run.turn + 1} / {run.max_turns}\n"
                f"BUDGET REMAINING: "
                f"{run.max_tokens - run.tokens_used} tokens, "
                f"${run.max_cost_usd - run.cost_usd:.4f}\n\n"
                f"TRANSCRIPT:\n{transcript_text}\n\n"
                f"Decide: CONTINUE or DONE. If DONE, write the final answer above the "
                f"DECISION line."
            )},
        ]

    @staticmethod
    def _parse_decision(text: str) -> str:
        for line in reversed(text.splitlines()):
            up = line.strip().upper()
            if up.startswith("DECISION:"):
                if "DONE" in up:
                    return "DONE"
                if "CONTINUE" in up:
                    return "CONTINUE"
        return "CONTINUE"

    @staticmethod
    def _extract_final(text: str) -> str:
        lines = text.splitlines()
        for i in range(len(lines) - 1, -1, -1):
            if lines[i].strip().upper().startswith("DECISION:"):
                return "\n".join(lines[:i]).strip()
        return text.strip()


runs = RunManager()
