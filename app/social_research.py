"""
Per-project social research.

Each project can be linked to multiple social channels (LinkedIn, X, generic web).
The Watcher bot ingests recent content from each, analyzes voice/themes/audience,
and stores a structured brand profile that the Researcher reads when drafting.

Notes on platform support:
  - LinkedIn: scrapes public-facing content from the URL provided. Auth-walled
    pages return whatever's visible to anonymous viewers (which on LinkedIn is
    increasingly limited; OAuth token use comes in v14).
  - X: same -- public timeline scrape only. Better fidelity once OAuth is wired.
  - Generic web: any URL, full HTML fetch + text extraction.
  - IG/TikTok: deferred to v14 (anti-bot countermeasures make scraping unreliable).

Brand profile structure (intentionally NO frequency field -- user controls cadence,
not the bot):
  {
    "voice": "formal/casual/technical/contrarian descriptor",
    "themes": ["topic 1", "topic 2", ...],
    "engagement_signals": "which posts performed best and why",
    "audience_snapshot": "size, demographic where visible",
    "notes": "free-text",
    "researched_at": "iso ts",
    "raw_excerpts": [<list of recent post snippets used for analysis>]
  }
"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from app.net import guarded_async_client, guarded_client

from app import db
from app import ollama_client
from app.config import settings


SUPPORTED_PLATFORMS = ("linkedin", "x", "web")


@dataclass
class SocialChannel:
    id: str
    project_id: str
    platform: str          # 'linkedin' | 'x' | 'web'
    handle_or_url: str
    brand_profile_json: str | None
    last_research_ts: str | None
    created_ts: str

    def as_dict(self) -> dict:
        bp = None
        if self.brand_profile_json:
            try:
                bp = json.loads(self.brand_profile_json)
            except Exception:
                bp = None
        return {
            "id": self.id,
            "project_id": self.project_id,
            "platform": self.platform,
            "handle_or_url": self.handle_or_url,
            "brand_profile": bp,
            "last_research_ts": self.last_research_ts,
            "created_ts": self.created_ts,
        }


# =============================================================================
# DB layer
# =============================================================================

def add_channel(project_id: str, platform: str, handle_or_url: str) -> dict:
    if platform not in SUPPORTED_PLATFORMS:
        return {"ok": False, "error": f"platform must be one of {SUPPORTED_PLATFORMS}"}
    if not handle_or_url.strip():
        return {"ok": False, "error": "handle or URL required"}
    cid = str(uuid.uuid4())
    now = db.now_iso()
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO project_socials
               (id, project_id, platform, handle_or_url, brand_profile_json,
                last_research_ts, created_ts)
               VALUES (?, ?, ?, ?, NULL, NULL, ?)""",
            (cid, project_id, platform, handle_or_url.strip(), now),
        )
    db.log_event("system", "info",
                 f"Social channel added to project {project_id}: {platform}")
    return {"ok": True, "id": cid}


def list_channels(project_id: str) -> list[SocialChannel]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM project_socials WHERE project_id = ? "
            "ORDER BY created_ts DESC",
            (project_id,)
        ).fetchall()
    return [_row_to_channel(r) for r in rows]


def get_channel(channel_id: str) -> SocialChannel | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM project_socials WHERE id = ?", (channel_id,)
        ).fetchone()
    if not row:
        return None
    return _row_to_channel(row)


def _row_to_channel(row) -> SocialChannel:
    return SocialChannel(
        id=row["id"],
        project_id=row["project_id"],
        platform=row["platform"],
        handle_or_url=row["handle_or_url"],
        brand_profile_json=row["brand_profile_json"],
        last_research_ts=row["last_research_ts"],
        created_ts=row["created_ts"],
    )


def delete_channel(channel_id: str) -> dict:
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM project_socials WHERE id = ?", (channel_id,))
        if cur.rowcount == 0:
            return {"ok": False, "error": "channel not found"}
    return {"ok": True}


def update_brand_profile(channel_id: str, profile: dict) -> dict:
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE project_socials SET brand_profile_json = ?, last_research_ts = ? "
            "WHERE id = ?",
            (json.dumps(profile), db.now_iso(), channel_id),
        )
        if cur.rowcount == 0:
            return {"ok": False, "error": "channel not found"}
    return {"ok": True}


# v14: inline editing of individual brand profile fields
ALLOWED_PROFILE_FIELDS = ("voice", "themes", "engagement_signals", "audience_snapshot", "notes")

def edit_profile_field(channel_id: str, field: str, value: str) -> dict:
    """Update one field of an existing brand profile. Creates the profile if
    none exists (so the user can start filling fields manually before any
    research runs)."""
    if field not in ALLOWED_PROFILE_FIELDS:
        return {"ok": False, "error": f"field must be one of {ALLOWED_PROFILE_FIELDS}"}

    channel = get_channel(channel_id)
    if not channel:
        return {"ok": False, "error": "channel not found"}

    # Load existing profile or start fresh
    if channel.brand_profile_json:
        try:
            profile = json.loads(channel.brand_profile_json)
        except Exception:
            profile = {}
    else:
        profile = {}

    # Themes is a list -- split comma-separated input
    if field == "themes":
        profile[field] = [t.strip() for t in value.split(",") if t.strip()][:8]
    else:
        # Trim & cap length per field for sanity
        max_len = {"voice": 300, "engagement_signals": 1000,
                   "audience_snapshot": 500, "notes": 2000}.get(field, 500)
        profile[field] = (value or "").strip()[:max_len]

    profile["last_manual_edit"] = db.now_iso()
    return update_brand_profile(channel_id, profile)


# =============================================================================
# Content fetching
# =============================================================================

async def fetch_channel_content(platform: str, handle_or_url: str) -> dict:
    """Fetch raw content from a social channel URL.
    Returns {ok, raw_text, excerpts, error?}."""
    url = handle_or_url
    if platform == "linkedin" and not url.startswith("http"):
        # bare handle: linkedin.com/in/<handle>
        url = f"https://www.linkedin.com/in/{url.lstrip('@/')}"
    elif platform == "x" and not url.startswith("http"):
        url = f"https://x.com/{url.lstrip('@/')}"

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; LLMOpsResearcher/1.0)"
    }
    try:
        async with guarded_async_client(timeout=20.0, follow_redirects=True) as client:
            r = await client.get(url, headers=headers)
        if r.status_code != 200:
            return {
                "ok": False,
                "error": f"fetch returned {r.status_code}",
                "raw_text": "",
                "excerpts": [],
            }
        html = r.text
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}", "raw_text": "", "excerpts": []}

    # Strip HTML tags + scripts/styles
    text = _html_to_text(html)
    excerpts = _extract_excerpts(text, platform)
    return {
        "ok": True,
        "raw_text": text[:50_000],
        "excerpts": excerpts,
    }


def _html_to_text(html: str) -> str:
    # Remove scripts and styles
    html = re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<style[^>]*>.*?</style>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    # Strip tags
    html = re.sub(r"<[^>]+>", " ", html)
    # Decode common entities
    for entity, char in [
        ("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
        ("&quot;", '"'), ("&#39;", "'"), ("&apos;", "'"),
    ]:
        html = html.replace(entity, char)
    # Collapse whitespace
    html = re.sub(r"\s+", " ", html).strip()
    return html


def _extract_excerpts(text: str, platform: str) -> list[str]:
    """Pull out post-like snippets. Heuristic -- looks for runs of meaningful
    text between punctuation."""
    if not text:
        return []
    sentences = re.split(r"(?<=[.!?])\s+", text)
    # Filter to substantive ones (real content, not nav chrome)
    excerpts = [
        s.strip() for s in sentences
        if 40 <= len(s) <= 600 and not _looks_like_chrome(s)
    ]
    return excerpts[:30]


def _looks_like_chrome(s: str) -> bool:
    """Filter out obvious nav/footer text."""
    chrome_terms = [
        "sign in", "log in", "join now", "cookie", "privacy policy",
        "terms of service", "all rights reserved", "follow us",
        "subscribe to our", "your browser", "javascript",
    ]
    sl = s.lower()
    return any(term in sl for term in chrome_terms)


# =============================================================================
# Watcher analysis (uses local model)
# =============================================================================

ANALYSIS_PROMPT = """You are analyzing the public-facing content of a social media \
account or website to build a brand profile.

Given the excerpts below, extract:
1. VOICE -- one short descriptor of the tone (e.g. "casual technical with dry humor", \
"formal corporate", "contrarian financial commentary")
2. THEMES -- 3-5 recurring topics
3. ENGAGEMENT_SIGNALS -- what kinds of posts seem to land best, and why (be specific \
if discernible from the excerpts; otherwise note "insufficient signal")
4. AUDIENCE_SNAPSHOT -- size + demographic if visible, otherwise note "not visible"
5. NOTES -- anything else useful for someone trying to draft new content in this voice

Respond with ONLY a JSON object, no markdown fences, with these exact keys:
voice, themes (array), engagement_signals, audience_snapshot, notes

EXCERPTS:
{excerpts}
"""


async def analyze_with_watcher(excerpts: list[str], model_choice: str = "cloud") -> dict:
    """Run excerpts through the watcher model. Returns brand profile dict.

    model_choice: 'cloud' (default -- handles long structured-JSON output reliably)
                  or 'local' (fast but small models often time out on this task).
    """
    if not excerpts:
        return {
            "voice": "insufficient content",
            "themes": [],
            "engagement_signals": "no excerpts available",
            "audience_snapshot": "not visible",
            "notes": "fetch returned no analyzable content",
        }
    excerpt_block = "\n\n".join(f"- {e}" for e in excerpts[:25])
    prompt = ANALYSIS_PROMPT.format(excerpts=excerpt_block)

    chosen_model = settings.cloud_model if model_choice == "cloud" else settings.local_model
    result = await ollama_client.chat(
        model=chosen_model,
        messages=[
            {"role": "system",
             "content": "You are a precise brand analyst. Output strict JSON only."},
            {"role": "user", "content": prompt},
        ],
        role="research",
        options={"temperature": 0.3},
        timeout=480.0,        # 8 min -- long enough for cloud generation under load
    )
    if not result.ok:
        return {
            "voice": "analysis failed",
            "themes": [],
            "engagement_signals": f"model error ({chosen_model}): {result.error}",
            "audience_snapshot": "not visible",
            "notes": "Watcher model failed; retry research or switch model in settings",
        }

    # Parse JSON output
    text = (result.text or "").strip()
    # Strip markdown fences if model added them anyway
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        # Fallback: store raw output so user can salvage
        return {
            "voice": "parse error",
            "themes": [],
            "engagement_signals": "model returned unparseable response",
            "audience_snapshot": "not visible",
            "notes": text[:1000],
        }

    # Normalize
    return {
        "voice": str(parsed.get("voice", ""))[:300],
        "themes": [str(t)[:200] for t in (parsed.get("themes") or [])][:8],
        "engagement_signals": str(parsed.get("engagement_signals", ""))[:1000],
        "audience_snapshot": str(parsed.get("audience_snapshot", ""))[:500],
        "notes": str(parsed.get("notes", ""))[:2000],
    }


async def research_channel(channel_id: str, model_choice: str = "cloud") -> dict:
    """Full pipeline: fetch -> analyze -> persist brand profile.
    model_choice: 'cloud' (default, recommended) or 'local'."""
    channel = get_channel(channel_id)
    if not channel:
        return {"ok": False, "error": "channel not found"}

    fetch_result = await fetch_channel_content(channel.platform, channel.handle_or_url)
    if not fetch_result.get("ok"):
        return {
            "ok": False,
            "error": fetch_result.get("error", "fetch failed"),
            "channel_id": channel_id,
        }

    excerpts = fetch_result["excerpts"]
    analysis = await analyze_with_watcher(excerpts, model_choice=model_choice)
    profile = {
        **analysis,
        "researched_at": db.now_iso(),
        "model_used": model_choice,
        "raw_excerpts": excerpts[:10],
    }
    update_brand_profile(channel_id, profile)
    db.log_event("system", "info",
                 f"Brand profile updated for channel {channel_id[:8]}... "
                 f"(platform={channel.platform}, model={model_choice})")
    return {"ok": True, "profile": profile, "excerpt_count": len(excerpts)}


# =============================================================================
# Helper for Researcher bot -- read brand profiles for a project
# =============================================================================

def project_brand_context(project_id: str) -> str:
    """Build a context block that the Researcher bot can prepend to its prompt
    when drafting content for this project."""
    channels = list_channels(project_id)
    if not channels:
        return ""
    parts = []
    for ch in channels:
        if not ch.brand_profile_json:
            continue
        try:
            profile = json.loads(ch.brand_profile_json)
        except Exception:
            continue
        themes = ", ".join(profile.get("themes", []) or [])
        parts.append(
            f"[{ch.platform.upper()} -- {ch.handle_or_url}]\n"
            f"  Voice: {profile.get('voice', 'unknown')}\n"
            f"  Themes: {themes}\n"
            f"  Engagement signals: {profile.get('engagement_signals', '')[:200]}\n"
            f"  Audience: {profile.get('audience_snapshot', '')[:200]}\n"
            f"  Notes: {profile.get('notes', '')[:300]}"
        )
    if not parts:
        return ""
    return "BRAND PROFILES FOR THIS PROJECT:\n\n" + "\n\n".join(parts)
