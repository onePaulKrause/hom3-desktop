"""
v14 VC Database -- custom-built tracking of private funding rounds.

First scraper: SEC Form D filings via EDGAR full-text search.

Form D = the official filing companies make with the SEC when they raise
private capital from US investors. This is the highest-fidelity public source
for funding round data -- it's not journalism, it's regulatory.

Daily ingestion only. Rate-limit-friendly. Builds a database that grows
over time without further work.

Sectors classified by local model (keyword-fallback if model unavailable).

Future scope (saved for v15+):
  - TechCrunch funding RSS (broader coverage, lower fidelity)
  - VentureBeat, Axios Pro Rata, PR Newswire
  - Company drill-down pages (Pitchbook-style)
  - Investor profile pages
  - Trending sector detection
  - SEC EDGAR full-detail filing parsing (currently we only parse the
    summary fields available in the RSS / search index)
"""
from __future__ import annotations

import asyncio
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


# =============================================================================
# Constants
# =============================================================================

# SEC EDGAR Full-Text Search (EFTS) -- free JSON endpoint, returns Form D filings
# Reference: https://efts.sec.gov/LATEST/search-index
SEC_EFTS_URL = "https://efts.sec.gov/LATEST/search-index"

# SEC requires this header. They do NOT block on the value (no real auth) but
# they require *something* identifying you. Format: "AppName Email/Contact Version".
# Per https://www.sec.gov/os/accessing-edgar-data, they ask for:
#   "Sample Company Name AdminContact@example.com"
SEC_HEADERS = {
    "User-Agent": "LLMOpsResearch contact@local.dev 1.0",
    "Accept": "application/json",
    "Accept-Encoding": "gzip, deflate",
}

# Sector keywords for the fallback classifier (used if local model fails)
SECTOR_KEYWORDS = {
    "ai": ["ai", "artificial intelligence", "machine learning", "ml ", "neural", "llm", "generative"],
    "fintech": ["fintech", "financial technology", "payments", "lending", "banking", "trading", "crypto", "defi", "blockchain"],
    "drones": ["drone", "uav", "unmanned aerial", "quadcopter", "autonomous flight"],
    "energy": ["energy", "solar", "wind", "battery", "grid", "renewable", "nuclear", "fusion", "hydrogen"],
    "waste_management": ["waste", "recycling", "circular economy", "landfill", "composting", "trash"],
    "biotech": ["biotech", "pharma", "drug", "therapeutic", "gene", "clinical trial", "molecule"],
    "robotics": ["robot", "automation", "actuator", "manipulator"],
    "space": ["space", "satellite", "orbital", "launch vehicle", "rocket"],
    "logistics": ["logistics", "supply chain", "warehouse", "delivery", "freight"],
    "consumer": ["consumer", "retail", "ecommerce", "marketplace", "dtc"],
    "saas": ["saas", "software as a service", "cloud", "enterprise software"],
    "healthcare": ["healthcare", "medical device", "diagnostic", "telehealth", "wellness"],
}


# =============================================================================
# Data classes
# =============================================================================

@dataclass
class VCCompany:
    id: str
    name: str
    sector: str            # one of SECTOR_KEYWORDS keys, or 'unclassified'
    description: str
    website: str
    cik: str               # SEC CIK (only present for SEC-sourced companies)
    first_seen_ts: str
    last_updated_ts: str

@dataclass
class VCRound:
    id: str
    company_id: str
    source: str            # 'sec_form_d' / 'techcrunch' / etc
    source_url: str
    round_type: str        # 'seed', 'series_a', 'series_b', etc, or '' if unknown
    amount_raised_usd: float | None
    amount_offered_usd: float | None
    filing_date: str       # YYYY-MM-DD
    investor_count: int | None
    raw_excerpt: str       # short excerpt from filing for human verification
    created_ts: str


# =============================================================================
# DB helpers
# =============================================================================

def _ensure_tables():
    """Idempotent schema. v15: tables live in vc.db (attached)."""
    with db.connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS vc.vc_companies (
            id              TEXT PRIMARY KEY,
            name            TEXT NOT NULL,
            sector          TEXT NOT NULL DEFAULT 'unclassified',
            description     TEXT,
            website         TEXT,
            cik             TEXT,
            first_seen_ts   TEXT NOT NULL,
            last_updated_ts TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS vc.idx_vc_companies_sector ON vc_companies(sector);
        CREATE INDEX IF NOT EXISTS vc.idx_vc_companies_cik    ON vc_companies(cik);

        CREATE TABLE IF NOT EXISTS vc.vc_rounds (
            id                  TEXT PRIMARY KEY,
            company_id          TEXT NOT NULL,
            source              TEXT NOT NULL,
            source_url          TEXT,
            round_type          TEXT,
            amount_raised_usd   REAL,
            amount_offered_usd  REAL,
            filing_date         TEXT NOT NULL,
            investor_count      INTEGER,
            raw_excerpt         TEXT,
            created_ts          TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS vc.idx_vc_rounds_company ON vc_rounds(company_id);
        CREATE INDEX IF NOT EXISTS vc.idx_vc_rounds_date    ON vc_rounds(filing_date);

        CREATE TABLE IF NOT EXISTS vc.vc_scraper_runs (
            id              TEXT PRIMARY KEY,
            source          TEXT NOT NULL,
            run_ts          TEXT NOT NULL,
            companies_added INTEGER NOT NULL DEFAULT 0,
            rounds_added    INTEGER NOT NULL DEFAULT 0,
            error           TEXT
        );

        -- v22: Parsed Form D primary_doc.xml fields. One row per filing,
        -- linked to vc_rounds by round_id. Populated by parse pass.
        CREATE TABLE IF NOT EXISTS vc.reg_d_details (
            round_id                    TEXT PRIMARY KEY,
            accession_number            TEXT,
            cik                         TEXT,
            issuer_name                 TEXT,
            jurisdiction                TEXT,
            year_of_inc                 TEXT,
            entity_type                 TEXT,
            industry_group              TEXT,
            issuer_revenue_range        TEXT,
            total_offering_amount       REAL,
            total_amount_sold           REAL,
            total_remaining             REAL,
            min_investment              REAL,
            num_investors_already       INTEGER,
            is_amendment                INTEGER,
            type_of_filing              TEXT,
            date_of_first_sale          TEXT,
            yet_to_occur                INTEGER,
            exemptions_claimed          TEXT,
            sales_compensation          REAL,
            finders_fees                REAL,
            use_of_proceeds_excerpt     TEXT,
            related_persons_json        TEXT,
            primary_doc_url             TEXT,
            parsed_ts                   TEXT NOT NULL,
            parse_error                 TEXT
        );
        CREATE INDEX IF NOT EXISTS vc.idx_reg_d_cik ON reg_d_details(cik);
        CREATE INDEX IF NOT EXISTS vc.idx_reg_d_industry ON reg_d_details(industry_group);
        CREATE INDEX IF NOT EXISTS vc.idx_reg_d_offering ON reg_d_details(total_offering_amount);

        -- v22: Form 13F positions. One row per fund per position per filing
        -- quarter. fund_cik identifies the institutional manager.
        CREATE TABLE IF NOT EXISTS vc.form_13f_positions (
            id                  TEXT PRIMARY KEY,
            fund_cik            TEXT NOT NULL,
            fund_name           TEXT NOT NULL,
            filing_quarter      TEXT NOT NULL,    -- 'YYYY-Q' or 'YYYY-QN'
            filing_date         TEXT NOT NULL,
            accession_number    TEXT,
            issuer_name         TEXT NOT NULL,
            cusip               TEXT,
            value_usd           REAL,
            shares_or_principal REAL,
            class_title         TEXT,
            investment_type     TEXT,            -- e.g. 'SH', 'PRN', 'CALL', 'PUT'
            created_ts          TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS vc.idx_13f_fund ON form_13f_positions(fund_cik, filing_quarter);
        CREATE INDEX IF NOT EXISTS vc.idx_13f_issuer ON form_13f_positions(issuer_name);

        -- v22: Form ADV-derived fund metadata. AUM, fund vintage, etc.
        -- Source can be ADV filings or manual entry (Paul fills gaps).
        CREATE TABLE IF NOT EXISTS vc.form_adv_funds (
            id                  TEXT PRIMARY KEY,
            fund_cik            TEXT,
            fund_name           TEXT NOT NULL,
            adviser_name        TEXT,
            primary_strategy    TEXT,
            aum_usd             REAL,            -- regulatory AUM
            aum_as_of           TEXT,            -- date AUM was reported
            fund_vintage        TEXT,            -- year fund first closed
            min_lp_commitment   REAL,
            num_employees       INTEGER,
            source              TEXT,            -- 'form_adv' or 'manual'
            source_url          TEXT,
            notes               TEXT,
            created_ts          TEXT NOT NULL,
            updated_ts          TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS vc.idx_adv_cik ON form_adv_funds(fund_cik);
        """)


# =============================================================================
# SEC Form D RSS scraper
# =============================================================================

async def fetch_form_d_filings(limit: int = 100) -> list[dict]:
    """Pull recent Form D filings from EDGAR's full-text search API.
    Returns list of raw filing dicts. Free; no key needed; SEC asks ~10req/s max."""
    # Date window: last 30 days. EFTS returns 100 hits max per request.
    from datetime import datetime, timedelta, timezone as _tz
    today = datetime.now(_tz.utc).date()
    start = today - timedelta(days=30)
    params = {
        "q": "",                        # no keyword filter, just form type
        "forms": "D",                   # Form D filings only
        "dateRange": "custom",
        "startdt": start.isoformat(),
        "enddt": today.isoformat(),
    }
    try:
        async with guarded_async_client(timeout=30.0, headers=SEC_HEADERS,
                                     follow_redirects=True) as client:
            r = await client.get(SEC_EFTS_URL, params=params)
        if r.status_code != 200:
            db.log_event("system", "error",
                         f"SEC EFTS returned {r.status_code} on Form D fetch")
            return []
        data = r.json()
    except Exception as exc:
        db.log_event("system", "error", f"Form D fetch failed: {exc}")
        return []

    return _parse_efts_response(data, limit)


def _parse_efts_response(data: dict, limit: int) -> list[dict]:
    """Parse the JSON response from EFTS search-index.

    Hit shape (relevant fields):
      {
        "_id": "0001234567-26-000123:primary_doc.xml",
        "_source": {
            "ciks": ["0001234567"],
            "display_names": ["Acme Corp  (0001234567)"],
            "form": "D",
            "file_date": "2026-04-15",
            "adsh": "0001234567-26-000123",  // accession number
            ...
        }
      }
    """
    hits = (data.get("hits") or {}).get("hits") or []
    filings = []
    for h in hits[:limit]:
        src = h.get("_source") or {}
        if src.get("form") != "D":
            continue
        ciks = src.get("ciks") or []
        cik = ciks[0].lstrip("0") if ciks else ""
        display_names = src.get("display_names") or []
        # Format: "ACME CORP  (0001234567) (Filer)" -- strip the trailing pieces
        company_name = ""
        if display_names:
            raw = display_names[0]
            # Strip "(CIK) (Role)" tail
            company_name = re.sub(r"\s*\(\d{4,}\)\s*\([^)]+\)\s*$", "", raw)
            company_name = re.sub(r"\s*\(\d{4,}\)\s*$", "", company_name)
            company_name = company_name.strip()
        filing_date = src.get("file_date", "")
        adsh = src.get("adsh", "")
        # Build URL to filing index
        if cik and adsh:
            adsh_compact = adsh.replace("-", "")
            url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=D"
            filing_url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{adsh_compact}/{adsh}-index.htm"
        else:
            filing_url = ""
        # Summary: use the entity name + any keyword highlights if present
        highlights = h.get("highlight", {}) or {}
        summary_bits = []
        for k, v in highlights.items():
            if isinstance(v, list):
                summary_bits.extend(v)
        summary_text = " ... ".join(summary_bits)[:500]
        summary_text = re.sub(r"<[^>]+>", "", summary_text)
        if not summary_text:
            summary_text = company_name  # fall back to name for sector classification

        if company_name:
            filings.append({
                "company_name": company_name,
                "cik": cik,
                "url": filing_url,
                "filing_date": filing_date,
                "summary": summary_text,
            })
    return filings


# =============================================================================
# Sector classifier (LLM-first, keyword-fallback)
# =============================================================================

CLASSIFY_PROMPT = """Classify this company's primary sector based on its name and \
filing summary. Output ONLY one of these exact strings, nothing else:

ai, fintech, drones, energy, waste_management, biotech, robotics, space, logistics, \
consumer, saas, healthcare, unclassified

Use 'unclassified' only when no other category clearly fits.

Company: {name}
Summary: {summary}

Sector:"""


async def classify_sector(name: str, summary: str = "") -> str:
    """Classify a company into one of the sectors. Tries local model first
    for speed/cost, falls back to keyword matching if the model fails or
    returns garbage."""
    text = f"{name} {summary}".lower()

    # Keyword pass first (it's free and fast)
    keyword_match = _classify_by_keywords(text)
    if keyword_match != "unclassified":
        return keyword_match

    # Try local model
    try:
        result = await ollama_client.chat(
            model=settings.local_model,
            messages=[
                {"role": "system",
                 "content": "You are a sector classifier. Output only the single sector word."},
                {"role": "user",
                 "content": CLASSIFY_PROMPT.format(name=name, summary=summary[:300])},
            ],
            role="research",
            options={"temperature": 0.1},
            timeout=60.0,
        )
        if result.ok and result.text:
            answer = result.text.strip().lower()
            # Take first token if model rambles
            answer = answer.split()[0] if answer.split() else ""
            answer = answer.strip(".,;:'\"`")
            if answer in SECTOR_KEYWORDS or answer == "unclassified":
                return answer
    except Exception:
        pass

    return "unclassified"


def _classify_by_keywords(text: str) -> str:
    """Pure keyword match fallback."""
    text = text.lower()
    for sector, keywords in SECTOR_KEYWORDS.items():
        for kw in keywords:
            if kw in text:
                return sector
    return "unclassified"


# =============================================================================
# Ingestion pipeline
# =============================================================================

async def ingest_form_d_daily() -> dict:
    """Run once per day. Pulls recent Form D filings, dedupes against existing
    rows by (cik, filing_date), classifies new companies, writes to DB."""
    _ensure_tables()
    run_id = str(uuid.uuid4())
    run_started = db.now_iso()

    filings = await fetch_form_d_filings(limit=100)
    if not filings:
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO vc_scraper_runs (id, source, run_ts, companies_added, "
                "rounds_added, error) VALUES (?, ?, ?, 0, 0, ?)",
                (run_id, "sec_form_d", run_started, "no filings returned"),
            )
        return {"ok": False, "error": "no filings returned", "filings": 0}

    companies_added = 0
    rounds_added = 0

    for filing in filings:
        try:
            # Phase 1: read-only check whether this filing is already in DB
            existing_company_id = None
            existing_round = False
            with db.connect() as conn:
                if filing["cik"]:
                    row = conn.execute(
                        "SELECT r.id FROM vc_rounds r "
                        "JOIN vc_companies c ON r.company_id = c.id "
                        "WHERE c.cik = ? AND r.filing_date = ?",
                        (filing["cik"], filing["filing_date"]),
                    ).fetchone()
                    if row:
                        existing_round = True
                    else:
                        co_row = conn.execute(
                            "SELECT id FROM vc_companies WHERE cik = ?",
                            (filing["cik"],),
                        ).fetchone()
                        if co_row:
                            existing_company_id = co_row["id"]
            if existing_round:
                continue

            # Phase 2: classify (LLM call) WITHOUT holding the DB lock
            if not existing_company_id:
                sector = await classify_sector(filing["company_name"], filing["summary"])
            else:
                sector = None

            # Phase 3: write the row(s)
            with db.connect() as conn:
                if not existing_company_id:
                    company_id = str(uuid.uuid4())
                    conn.execute(
                        "INSERT INTO vc_companies (id, name, sector, description, "
                        "website, cik, first_seen_ts, last_updated_ts) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (company_id, filing["company_name"], sector, filing["summary"],
                         "", filing["cik"], run_started, run_started),
                    )
                    companies_added += 1
                else:
                    company_id = existing_company_id
                    conn.execute(
                        "UPDATE vc_companies SET last_updated_ts = ? WHERE id = ?",
                        (run_started, company_id),
                    )

                round_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO vc_rounds (id, company_id, source, source_url, "
                    "round_type, amount_raised_usd, amount_offered_usd, filing_date, "
                    "investor_count, raw_excerpt, created_ts) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (round_id, company_id, "sec_form_d", filing["url"],
                     "", None, None, filing["filing_date"], None,
                     filing["summary"][:500], run_started),
                )
                rounds_added += 1
        except Exception as exc:
            # Log AFTER the connection block (log_event acquires same lock)
            db.log_event("system", "warn",
                         f"Form D ingest skipped one filing: {exc}")

    with db.connect() as conn:
        conn.execute(
            "INSERT INTO vc_scraper_runs (id, source, run_ts, companies_added, "
            "rounds_added, error) VALUES (?, ?, ?, ?, ?, NULL)",
            (run_id, "sec_form_d", run_started, companies_added, rounds_added),
        )

    db.log_event("system", "info",
                 f"Form D daily ingest: {companies_added} new companies, "
                 f"{rounds_added} new rounds (from {len(filings)} filings)")
    return {
        "ok": True,
        "filings_pulled": len(filings),
        "companies_added": companies_added,
        "rounds_added": rounds_added,
    }


# =============================================================================
# Query API
# =============================================================================

def search_companies(
    sector: str | None = None,
    name_query: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Search the local VC company DB."""
    sql = ["SELECT * FROM vc_companies WHERE 1=1"]
    args = []
    if sector:
        sql.append("AND sector = ?")
        args.append(sector)
    if name_query:
        sql.append("AND lower(name) LIKE ?")
        args.append(f"%{name_query.lower()}%")
    sql.append("ORDER BY last_updated_ts DESC LIMIT ?")
    args.append(min(limit, 500))

    with db.connect() as conn:
        rows = conn.execute(" ".join(sql), tuple(args)).fetchall()
    return [dict(r) for r in rows]


def get_company_rounds(company_id: str) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM vc_rounds WHERE company_id = ? "
            "ORDER BY filing_date DESC",
            (company_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def stats() -> dict:
    """Database overview."""
    _ensure_tables()
    with db.connect() as conn:
        total_companies = conn.execute(
            "SELECT COUNT(*) FROM vc_companies").fetchone()[0]
        total_rounds = conn.execute(
            "SELECT COUNT(*) FROM vc_rounds").fetchone()[0]
        sector_counts = conn.execute(
            "SELECT sector, COUNT(*) AS n FROM vc_companies "
            "GROUP BY sector ORDER BY n DESC"
        ).fetchall()
        recent_run = conn.execute(
            "SELECT * FROM vc_scraper_runs "
            "ORDER BY run_ts DESC LIMIT 1"
        ).fetchone()
    return {
        "total_companies": total_companies,
        "total_rounds": total_rounds,
        "sectors": [{"sector": r["sector"], "count": r["n"]} for r in sector_counts],
        "last_run": dict(recent_run) if recent_run else None,
    }


def list_sectors() -> list[str]:
    return list(SECTOR_KEYWORDS.keys()) + ["unclassified"]


# =============================================================================
# v20: TechCrunch funding RSS (complementary to SEC Form D)
# =============================================================================
# TechCrunch's funding tag RSS catches:
#   - Larger rounds ($10M+) that may not have filed Form D yet
#   - International rounds (SEC Form D is US-only)
#   - Named investors and round type ("Series B", "seed", etc)
# Trade-off: TechCrunch is editorial, not regulatory, so volume varies and
# selection is biased toward what's newsworthy. Complementary to Form D.

TC_FUNDING_RSS_URL = "https://techcrunch.com/category/venture/feed/"

import re as _re_tc
import xml.etree.ElementTree as _ET_tc

# Pattern: dollar amounts in headlines like "$45 million", "$2.5B", "raises $10M"
_AMOUNT_PATTERN = _re_tc.compile(
    r'\$(\d+(?:\.\d+)?)\s*(million|billion|m|b)\b',
    _re_tc.IGNORECASE,
)
# Pattern: round types
_ROUND_PATTERN = _re_tc.compile(
    r'\b(seed|pre-seed|series\s+[a-h]|growth|bridge|extension)\b',
    _re_tc.IGNORECASE,
)


async def fetch_techcrunch_funding(limit: int = 50) -> list[dict]:
    """Fetch recent funding articles from TechCrunch's RSS. Returns list of
    parsed entries with extracted amount and round type."""
    try:
        async with guarded_async_client(timeout=20.0,
                                     headers={"User-Agent": "Mozilla/5.0 LLMOpsResearch"},
                                     follow_redirects=True) as client:
            r = await client.get(TC_FUNDING_RSS_URL)
        if r.status_code != 200:
            db.log_event("system", "warn",
                         f"TechCrunch RSS returned {r.status_code}")
            return []
        return _parse_techcrunch_rss(r.text, limit)
    except Exception as exc:
        db.log_event("system", "warn", f"TechCrunch fetch failed: {exc}")
        return []


def _parse_techcrunch_rss(xml_text: str, limit: int) -> list[dict]:
    """Parse TechCrunch venture RSS. Each item is one funding article."""
    xml_text = _re_tc.sub(r' xmlns(:\w+)?="[^"]*"', '', xml_text, count=20)
    try:
        root = _ET_tc.fromstring(xml_text)
    except _ET_tc.ParseError:
        return []

    out = []
    for item in list(root.iter("item"))[:limit]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pubdate = (item.findtext("pubDate") or "").strip()
        # encoded:content has the article body for some feeds
        desc = (item.findtext("description") or "").strip()
        desc = _re_tc.sub(r"<[^>]+>", " ", desc)
        desc = _re_tc.sub(r"\s+", " ", desc).strip()[:500]

        # Try to extract company name from title.
        # Common formats:
        #   "Acme raises $10M Series A to ..."
        #   "Acme, a fintech startup, raises ..."
        #   "Acme nabs $5M ..."
        #   "Acme grabs ..."
        company_name = _extract_company_from_title(title)

        # Extract amount + round type
        amount_usd = _extract_amount_usd(title + " " + desc)
        round_type = _extract_round_type(title + " " + desc)

        # Filing date YYYY-MM-DD from pubDate
        filing_date = ""
        if pubdate:
            # RFC 822 parse
            try:
                from email.utils import parsedate_to_datetime
                dt = parsedate_to_datetime(pubdate)
                filing_date = dt.strftime("%Y-%m-%d")
            except Exception:
                filing_date = pubdate[:10]

        if title and company_name:
            out.append({
                "company_name": company_name,
                "url": link,
                "filing_date": filing_date,
                "summary": (title + " -- " + desc)[:500],
                "amount_raised_usd": amount_usd,
                "round_type": round_type,
            })

    return out


def _extract_company_from_title(title: str) -> str:
    """Extract likely company name from a TC funding headline.
    Heuristic: take the first proper-noun chunk before a verb like
    'raises', 'nabs', 'grabs', 'closes', 'secures', 'lands'."""
    if not title:
        return ""
    # Cut at common funding verbs
    verbs = (r'\braises?\b|\bnabs?\b|\bgrabs?\b|\bcloses?\b|\bsecures?\b|'
             r'\blands?\b|\bbags?\b|\bpicks\s+up\b|\bgets?\b|\bscores?\b')
    m = _re_tc.search(r'^(.+?)\s+(?:' + verbs + r')', title, _re_tc.IGNORECASE)
    if m:
        candidate = m.group(1).strip()
        # If candidate has comma like "Acme, a fintech startup" trim at comma
        if "," in candidate:
            candidate = candidate.split(",")[0].strip()
        # Drop articles
        candidate = _re_tc.sub(r'^(the|a|an)\s+', '', candidate, flags=_re_tc.IGNORECASE)
        return candidate[:100]
    # Fallback: nothing extractable
    return ""


def _extract_amount_usd(text: str) -> float | None:
    """Extract dollar amount in USD. Returns None if unclear or multiple matches."""
    matches = list(_AMOUNT_PATTERN.finditer(text))
    if not matches:
        return None
    # Use the FIRST match (usually the round size, not pre/post valuations)
    m = matches[0]
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit in ("billion", "b"):
        return val * 1_000_000_000
    if unit in ("million", "m"):
        return val * 1_000_000
    return val


def _extract_round_type(text: str) -> str:
    m = _ROUND_PATTERN.search(text)
    if not m:
        return ""
    raw = m.group(1).lower()
    raw = _re_tc.sub(r'\s+', '_', raw)
    return raw


async def ingest_techcrunch_daily() -> dict:
    """Pull TC funding articles, dedupe by URL, classify, write to vc_rounds.
    Each TC article becomes a vc_round; new companies get classified."""
    _ensure_tables()
    run_id = str(uuid.uuid4())
    run_started = db.now_iso()
    articles = await fetch_techcrunch_funding(limit=50)
    if not articles:
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO vc_scraper_runs (id, source, run_ts, companies_added, "
                "rounds_added, error) VALUES (?, ?, ?, 0, 0, ?)",
                (run_id, "techcrunch", run_started, "no articles returned"),
            )
        return {"ok": False, "error": "no articles", "articles": 0}

    companies_added = 0
    rounds_added = 0
    skipped_dup = 0

    for art in articles:
        try:
            with db.connect() as conn:
                # Dedup by source URL
                existing_round = conn.execute(
                    "SELECT id FROM vc_rounds WHERE source_url = ?",
                    (art["url"],),
                ).fetchone()
                if existing_round:
                    skipped_dup += 1
                    continue

                # Find or create company by lowercase name
                company_id = None
                if art["company_name"]:
                    row = conn.execute(
                        "SELECT id FROM vc_companies WHERE lower(name) = ? LIMIT 1",
                        (art["company_name"].lower(),),
                    ).fetchone()
                    if row:
                        company_id = row["id"]

            if not company_id and art["company_name"]:
                # Classify (LLM call) without holding DB lock
                sector = await classify_sector(art["company_name"], art["summary"])
                with db.connect() as conn:
                    company_id = str(uuid.uuid4())
                    conn.execute(
                        "INSERT INTO vc_companies (id, name, sector, description, "
                        "website, cik, first_seen_ts, last_updated_ts) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (company_id, art["company_name"], sector, art["summary"],
                         "", "", run_started, run_started),
                    )
                    companies_added += 1
            elif company_id:
                with db.connect() as conn:
                    conn.execute(
                        "UPDATE vc_companies SET last_updated_ts = ? WHERE id = ?",
                        (run_started, company_id),
                    )

            if not company_id:
                continue  # couldn't resolve company

            with db.connect() as conn:
                round_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO vc_rounds (id, company_id, source, source_url, "
                    "round_type, amount_raised_usd, amount_offered_usd, filing_date, "
                    "investor_count, raw_excerpt, created_ts) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (round_id, company_id, "techcrunch", art["url"],
                     art.get("round_type") or "",
                     art.get("amount_raised_usd"), None,
                     art["filing_date"] or run_started[:10], None,
                     art["summary"][:500], run_started),
                )
                rounds_added += 1
        except Exception as exc:
            db.log_event("system", "warn",
                         f"TC ingest skipped one article: {exc}")

    with db.connect() as conn:
        conn.execute(
            "INSERT INTO vc_scraper_runs (id, source, run_ts, companies_added, "
            "rounds_added, error) VALUES (?, ?, ?, ?, ?, NULL)",
            (run_id, "techcrunch", run_started, companies_added, rounds_added),
        )
    db.log_event("system", "info",
                 f"TC daily ingest: {companies_added} new co, "
                 f"{rounds_added} new rounds, {skipped_dup} dup skip "
                 f"(from {len(articles)} articles)")
    return {
        "ok": True,
        "articles_pulled": len(articles),
        "companies_added": companies_added,
        "rounds_added": rounds_added,
        "skipped_dup": skipped_dup,
    }


# =============================================================================
# v22: Form D primary_doc.xml parser
# =============================================================================
#
# Each Form D filing has a primary_doc.xml at:
#   https://www.sec.gov/Archives/edgar/data/{cik}/{adsh_compact}/primary_doc.xml
#
# Schema (relevant tags inside <edgarSubmission>):
#   <primaryIssuer>
#     <cik>...</cik>
#     <entityName>...</entityName>
#     <issuerAddress>...</issuerAddress>
#     <jurisdictionOfInc>...</jurisdictionOfInc>
#     <issuerPreviousNameList/>
#     <edgarPreviousNameList/>
#     <entityType>...</entityType>
#     <yearOfInc>
#       <yearOfIncTimespan>...</yearOfIncTimespan>
#     </yearOfInc>
#   </primaryIssuer>
#   <relatedPersonsList>
#     <relatedPersonInfo>
#       <relatedPersonName>
#         <firstName>...</firstName>
#         <lastName>...</lastName>
#       </relatedPersonName>
#       <relatedPersonAddress>...</relatedPersonAddress>
#       <relatedPersonRelationshipList>
#         <relationship>Executive Officer</relationship>
#         <relationship>Director</relationship>
#       </relatedPersonRelationshipList>
#     </relatedPersonInfo>
#     ...
#   </relatedPersonsList>
#   <offeringData>
#     <industryGroup>
#       <industryGroupType>Other Technology</industryGroupType>
#     </industryGroup>
#     <issuerSize>
#       <revenueRange>$1,000,000 - $5,000,000</revenueRange>
#     </issuerSize>
#     <typeOfFiling>
#       <newOrAmendment>
#         <isAmendment>false</isAmendment>
#       </newOrAmendment>
#     </typeOfFiling>
#     <dateOfFirstSale>
#       <yetToOccur>true</yetToOccur>  OR  <value>2026-04-15</value>
#     </dateOfFirstSale>
#     <federalExemptionsExclusions>
#       <item>06b</item>
#     </federalExemptionsExclusions>
#     <offeringSalesAmounts>
#       <totalOfferingAmount>5000000</totalOfferingAmount>
#       <totalAmountSold>2500000</totalAmountSold>
#       <totalRemaining>2500000</totalRemaining>
#     </offeringSalesAmounts>
#     <minimumInvestmentAccepted>25000</minimumInvestmentAccepted>
#     <numberAlreadyInvested>12</numberAlreadyInvested>
#     <salesCommissionsFindersFees>
#       <salesCommissions>...</salesCommissions>
#       <findersFees>...</findersFees>
#     </salesCommissionsFindersFees>
#     <useOfProceeds>...</useOfProceeds>
#   </offeringData>
# =============================================================================

import xml.etree.ElementTree as _ET
import asyncio as _asyncio_v22


def _xml_text(el, path: str, default: str = "") -> str:
    """Safe text extract from optional XML path. Strips whitespace."""
    if el is None:
        return default
    node = el.find(path)
    if node is None or node.text is None:
        return default
    return node.text.strip()


def _xml_float(el, path: str) -> float | None:
    """Parse a numeric XML field, tolerating commas + dollar signs."""
    raw = _xml_text(el, path, "")
    if not raw:
        return None
    cleaned = raw.replace("$", "").replace(",", "").strip()
    try:
        return float(cleaned)
    except (ValueError, TypeError):
        return None


def _xml_int(el, path: str) -> int | None:
    val = _xml_float(el, path)
    return int(val) if val is not None else None


def parse_form_d_xml(xml_bytes: bytes) -> dict:
    """Parse a Form D primary_doc.xml into a flat dict matching our table.
    Returns {ok, fields, error}."""
    try:
        root = _ET.fromstring(xml_bytes)
    except _ET.ParseError as exc:
        return {"ok": False, "error": f"XML parse failed: {exc}"}

    # Strip any namespace prefixes to simplify path lookups
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]

    fields: dict = {}

    # Primary issuer block
    issuer = root.find("primaryIssuer")
    fields["cik"] = _xml_text(issuer, "cik", "")
    fields["issuer_name"] = _xml_text(issuer, "entityName", "")
    fields["jurisdiction"] = _xml_text(issuer, "jurisdictionOfInc", "")
    fields["entity_type"] = _xml_text(issuer, "entityType", "")
    yoi = issuer.find("yearOfInc") if issuer is not None else None
    fields["year_of_inc"] = _xml_text(yoi, "yearOfIncTimespan", "") or \
                            _xml_text(yoi, "value", "")

    # Offering data
    offering = root.find("offeringData")
    ig = offering.find("industryGroup") if offering is not None else None
    fields["industry_group"] = _xml_text(ig, "industryGroupType", "")
    isize = offering.find("issuerSize") if offering is not None else None
    fields["issuer_revenue_range"] = _xml_text(isize, "revenueRange", "") or \
                                      _xml_text(isize, "aggregateNetAssetValueRange", "")

    # Type of filing -- new vs amendment
    tof = offering.find("typeOfFiling") if offering is not None else None
    if tof is not None:
        nora = tof.find("newOrAmendment")
        is_amend_raw = _xml_text(nora, "isAmendment", "false")
        fields["is_amendment"] = 1 if is_amend_raw.lower() == "true" else 0
        fields["type_of_filing"] = "amendment" if fields["is_amendment"] else "new"
    else:
        fields["is_amendment"] = 0
        fields["type_of_filing"] = ""

    # Date of first sale
    dofs = offering.find("dateOfFirstSale") if offering is not None else None
    if dofs is not None:
        yto = _xml_text(dofs, "yetToOccur", "false")
        fields["yet_to_occur"] = 1 if yto.lower() == "true" else 0
        fields["date_of_first_sale"] = _xml_text(dofs, "value", "")
    else:
        fields["yet_to_occur"] = 0
        fields["date_of_first_sale"] = ""

    # Exemptions claimed (list of item codes joined)
    fed = offering.find("federalExemptionsExclusions") if offering is not None else None
    exemptions: list[str] = []
    if fed is not None:
        for item in fed.findall("item"):
            if item.text:
                exemptions.append(item.text.strip())
    fields["exemptions_claimed"] = ",".join(exemptions)

    # Offering sales amounts
    osa = offering.find("offeringSalesAmounts") if offering is not None else None
    fields["total_offering_amount"] = _xml_float(osa, "totalOfferingAmount")
    fields["total_amount_sold"] = _xml_float(osa, "totalAmountSold")
    fields["total_remaining"] = _xml_float(osa, "totalRemaining")

    # Minimum investment + investor count
    fields["min_investment"] = _xml_float(offering, "minimumInvestmentAccepted")
    fields["num_investors_already"] = _xml_int(offering, "numberAlreadyInvested")

    # Sales commissions + finders fees
    scf = offering.find("salesCommissionsFindersFees") if offering is not None else None
    fields["sales_compensation"] = _xml_float(scf, "salesCommissions")
    fields["finders_fees"] = _xml_float(scf, "findersFees")

    # Use of proceeds (free text, often blank)
    fields["use_of_proceeds_excerpt"] = _xml_text(offering, "useOfProceeds", "")[:500]

    # Related persons list
    rpl = root.find("relatedPersonsList")
    related: list[dict] = []
    if rpl is not None:
        for rpi in rpl.findall("relatedPersonInfo"):
            name_el = rpi.find("relatedPersonName")
            first = _xml_text(name_el, "firstName", "")
            last = _xml_text(name_el, "lastName", "")
            middle = _xml_text(name_el, "middleName", "")
            full_name = " ".join(x for x in (first, middle, last) if x)
            rel_list_el = rpi.find("relatedPersonRelationshipList")
            roles: list[str] = []
            if rel_list_el is not None:
                for r in rel_list_el.findall("relationship"):
                    if r.text:
                        roles.append(r.text.strip())
            related.append({"name": full_name, "roles": roles})
    import json as _json
    fields["related_persons_json"] = _json.dumps(related) if related else ""

    return {"ok": True, "fields": fields}


async def fetch_and_parse_form_d_xml(client: httpx.AsyncClient, primary_doc_url: str) -> dict:
    """Fetch a primary_doc.xml from SEC + parse it. Throttle-friendly."""
    try:
        r = await client.get(primary_doc_url, headers=SEC_HEADERS, timeout=30.0)
        if r.status_code != 200:
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        return parse_form_d_xml(r.content)
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


def _build_primary_doc_url(source_url: str) -> str | None:
    """Given a vc_rounds.source_url like
       https://www.sec.gov/Archives/edgar/data/{cik}/{adsh_compact}/{adsh}-index.htm
    extract the primary_doc.xml URL in the same directory."""
    if not source_url:
        return None
    if "-index.htm" not in source_url:
        return None
    base = source_url.rsplit("/", 1)[0]
    return f"{base}/primary_doc.xml"


async def backfill_form_d_details(limit: int = 1000) -> dict:
    """One-shot enrichment: walk existing sec_form_d rows in vc_rounds, fetch
    + parse primary_doc.xml for each, populate reg_d_details + backfill
    amount/investor fields on vc_rounds. Throttled to SEC's 10 req/s limit.

    Returns {ok, attempted, parsed, failed, skipped, errors_sample}.
    """
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT r.id, r.source_url, r.company_id, c.cik
               FROM vc.vc_rounds r
               JOIN vc.vc_companies c ON c.id = r.company_id
               WHERE r.source = 'sec_form_d'
                 AND r.id NOT IN (SELECT round_id FROM vc.reg_d_details)
               LIMIT ?""",
            (limit,),
        ).fetchall()
    pending = [dict(r) for r in rows]

    if not pending:
        return {"ok": True, "attempted": 0, "parsed": 0, "failed": 0,
                "skipped": 0, "message": "nothing to backfill"}

    parsed_count = 0
    failed_count = 0
    skipped_count = 0
    error_samples: list[str] = []

    async with guarded_async_client(timeout=30.0, headers=SEC_HEADERS,
                                  follow_redirects=True) as client:
        for row in pending:
            primary_doc_url = _build_primary_doc_url(row.get("source_url", ""))
            if not primary_doc_url:
                skipped_count += 1
                continue
            result = await fetch_and_parse_form_d_xml(client, primary_doc_url)

            # Always insert a marker row so we don't keep retrying
            now_iso = db.now_iso()
            if result.get("ok"):
                fields = result["fields"]
                try:
                    with db.connect() as conn:
                        conn.execute("""
                            INSERT OR REPLACE INTO vc.reg_d_details (
                                round_id, accession_number, cik, issuer_name,
                                jurisdiction, year_of_inc, entity_type,
                                industry_group, issuer_revenue_range,
                                total_offering_amount, total_amount_sold,
                                total_remaining, min_investment,
                                num_investors_already, is_amendment,
                                type_of_filing, date_of_first_sale, yet_to_occur,
                                exemptions_claimed, sales_compensation,
                                finders_fees, use_of_proceeds_excerpt,
                                related_persons_json, primary_doc_url, parsed_ts
                            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """, (
                            row["id"], "", fields.get("cik", ""),
                            fields.get("issuer_name", ""),
                            fields.get("jurisdiction", ""),
                            fields.get("year_of_inc", ""),
                            fields.get("entity_type", ""),
                            fields.get("industry_group", ""),
                            fields.get("issuer_revenue_range", ""),
                            fields.get("total_offering_amount"),
                            fields.get("total_amount_sold"),
                            fields.get("total_remaining"),
                            fields.get("min_investment"),
                            fields.get("num_investors_already"),
                            fields.get("is_amendment", 0),
                            fields.get("type_of_filing", ""),
                            fields.get("date_of_first_sale", ""),
                            fields.get("yet_to_occur", 0),
                            fields.get("exemptions_claimed", ""),
                            fields.get("sales_compensation"),
                            fields.get("finders_fees"),
                            fields.get("use_of_proceeds_excerpt", ""),
                            fields.get("related_persons_json", ""),
                            primary_doc_url, now_iso,
                        ))
                        # Backfill vc_rounds with amounts + investor count
                        conn.execute("""
                            UPDATE vc.vc_rounds
                            SET amount_offered_usd = COALESCE(?, amount_offered_usd),
                                amount_raised_usd  = COALESCE(?, amount_raised_usd),
                                investor_count     = COALESCE(?, investor_count)
                            WHERE id = ?
                        """, (
                            fields.get("total_offering_amount"),
                            fields.get("total_amount_sold"),
                            fields.get("num_investors_already"),
                            row["id"],
                        ))
                    parsed_count += 1
                except Exception as exc:
                    failed_count += 1
                    if len(error_samples) < 5:
                        error_samples.append(f"db write: {exc}")
            else:
                failed_count += 1
                err = result.get("error", "unknown")
                # Record the failure so we don't retry endlessly
                try:
                    with db.connect() as conn:
                        conn.execute("""
                            INSERT OR REPLACE INTO vc.reg_d_details (
                                round_id, primary_doc_url, parsed_ts, parse_error
                            ) VALUES (?,?,?,?)
                        """, (row["id"], primary_doc_url, now_iso, err))
                except Exception:
                    pass
                if len(error_samples) < 5:
                    error_samples.append(err)

            # Throttle: SEC asks ~10 req/sec max, we go gentler at ~7 req/sec
            await _asyncio_v22.sleep(0.15)

    return {
        "ok": True,
        "attempted": len(pending),
        "parsed": parsed_count,
        "failed": failed_count,
        "skipped": skipped_count,
        "errors_sample": error_samples,
    }


def get_reg_d_detail(round_id: str) -> dict | None:
    """Fetch a parsed Form D detail row for the UI."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM vc.reg_d_details WHERE round_id = ?",
            (round_id,),
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    # Decode related_persons_json
    if d.get("related_persons_json"):
        try:
            import json as _j
            d["related_persons"] = _j.loads(d["related_persons_json"])
        except Exception:
            d["related_persons"] = []
    else:
        d["related_persons"] = []
    return d


def list_biggest_raises(days: int = 90, limit: int = 25) -> list[dict]:
    """v22: Leaderboard -- largest Form D filings by total_offering_amount
    within the last N days."""
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT r.id AS round_id, r.filing_date, r.company_id,
                      c.name, c.sector, d.industry_group,
                      d.total_offering_amount, d.total_amount_sold,
                      d.num_investors_already, d.min_investment,
                      d.is_amendment, d.exemptions_claimed
               FROM vc.vc_rounds r
               JOIN vc.vc_companies c ON c.id = r.company_id
               JOIN vc.reg_d_details d ON d.round_id = r.id
               WHERE r.filing_date >= date('now', ?)
                 AND d.total_offering_amount IS NOT NULL
               ORDER BY d.total_offering_amount DESC
               LIMIT ?""",
            (f"-{days} days", limit),
        ).fetchall()
    return [dict(r) for r in rows]


# =============================================================================
# v22: Form ADV fund metadata (AUM, vintage). Manual entry + future ADV ingest.
# =============================================================================

def upsert_adv_fund(fund_name: str, **kwargs) -> str:
    """Insert or update a fund metadata row. Returns the row id.
    kwargs may include: fund_cik, adviser_name, primary_strategy, aum_usd,
    aum_as_of, fund_vintage, min_lp_commitment, num_employees, source,
    source_url, notes."""
    import uuid as _u
    now_iso = db.now_iso()
    with db.connect() as conn:
        existing = conn.execute(
            "SELECT id FROM vc.form_adv_funds WHERE LOWER(fund_name) = LOWER(?)",
            (fund_name,),
        ).fetchone()
        if existing:
            row_id = existing["id"]
            # Build UPDATE dynamically from provided kwargs
            set_parts = []
            vals = []
            for k, v in kwargs.items():
                if v is None:
                    continue
                set_parts.append(f"{k} = ?")
                vals.append(v)
            if set_parts:
                set_parts.append("updated_ts = ?")
                vals.append(now_iso)
                vals.append(row_id)
                conn.execute(
                    f"UPDATE vc.form_adv_funds SET {', '.join(set_parts)} WHERE id = ?",
                    vals,
                )
        else:
            row_id = str(_u.uuid4())
            cols = ["id", "fund_name", "created_ts", "updated_ts"]
            vals = [row_id, fund_name, now_iso, now_iso]
            for k in ("fund_cik", "adviser_name", "primary_strategy",
                      "aum_usd", "aum_as_of", "fund_vintage",
                      "min_lp_commitment", "num_employees", "source",
                      "source_url", "notes"):
                if k in kwargs and kwargs[k] is not None:
                    cols.append(k)
                    vals.append(kwargs[k])
            placeholders = ", ".join("?" for _ in cols)
            conn.execute(
                f"INSERT INTO vc.form_adv_funds ({', '.join(cols)}) VALUES ({placeholders})",
                vals,
            )
    return row_id


def list_adv_funds(limit: int = 200) -> list[dict]:
    """List all fund metadata rows, biggest AUM first."""
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT * FROM vc.form_adv_funds
               ORDER BY COALESCE(aum_usd, 0) DESC, fund_name ASC
               LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def fund_dry_powder_estimate(fund_id: str) -> dict:
    """v22: Rough dry-powder estimate for a fund.
    Formula: aum_usd  -  sum of 13F position values for that fund's CIK
    Rough because: (a) 13F only covers public equity positions, not private,
    (b) AUM is reported quarterly with lag, (c) commitments vs called
    capital differ for VC funds. Surface as 'rough estimate'.

    Returns {fund_name, aum_usd, deployed_13f_usd, dry_powder_estimate,
             positions_count, last_13f_date, formula_notes}.
    """
    with db.connect() as conn:
        fund = conn.execute(
            "SELECT * FROM vc.form_adv_funds WHERE id = ?", (fund_id,),
        ).fetchone()
        if not fund:
            return {"ok": False, "error": "fund not found"}
        fund_d = dict(fund)
        positions = []
        last_date = None
        if fund_d.get("fund_cik"):
            pos_rows = conn.execute(
                """SELECT SUM(value_usd) AS total_value, COUNT(*) AS n,
                          MAX(filing_date) AS last_date
                   FROM vc.form_13f_positions
                   WHERE fund_cik = ?
                     AND filing_date = (
                         SELECT MAX(filing_date) FROM vc.form_13f_positions
                         WHERE fund_cik = ?
                     )""",
                (fund_d["fund_cik"], fund_d["fund_cik"]),
            ).fetchone()
            positions = dict(pos_rows) if pos_rows else {}

    aum = fund_d.get("aum_usd") or 0
    deployed = (positions or {}).get("total_value") or 0
    dry = max(aum - deployed, 0) if aum else None
    return {
        "ok": True,
        "fund_name": fund_d["fund_name"],
        "fund_cik": fund_d.get("fund_cik"),
        "aum_usd": aum or None,
        "aum_as_of": fund_d.get("aum_as_of"),
        "deployed_13f_usd": deployed or None,
        "dry_powder_estimate": dry,
        "positions_count": (positions or {}).get("n") or 0,
        "last_13f_date": (positions or {}).get("last_date"),
        "formula_notes": (
            "Rough estimate. AUM from ADV (lagging quarterly) minus "
            "sum of 13F public-equity positions (most recent quarter). "
            "Does not account for private holdings, called-vs-committed "
            "capital, or reporting lag. Directional only."
        ),
    }


# =============================================================================
# v22: Form 13F ingest. Pulls top fund positions by CIK from SEC EDGAR.
# =============================================================================

async def ingest_13f_for_fund(cik: str) -> dict:
    """Fetch most recent 13F-HR filing for one fund (by CIK) and ingest
    all reported positions. CIK should be the manager's CIK, not a portfolio
    company's. Returns {ok, positions_added, filing_date, accession}.

    Uses SEC's submissions API + the 13F xml info table.
    """
    if not cik:
        return {"ok": False, "error": "cik required"}
    cik_padded = cik.zfill(10)
    submissions_url = f"https://data.sec.gov/submissions/CIK{cik_padded}.json"
    try:
        async with guarded_async_client(timeout=30.0, headers=SEC_HEADERS,
                                      follow_redirects=True) as client:
            r = await client.get(submissions_url)
            if r.status_code != 200:
                return {"ok": False, "error": f"submissions HTTP {r.status_code}"}
            subm = r.json()
            # Find most recent 13F-HR
            recent = (subm.get("filings") or {}).get("recent") or {}
            forms = recent.get("form") or []
            adshs = recent.get("accessionNumber") or []
            dates = recent.get("filingDate") or []
            target_idx = -1
            for i, f in enumerate(forms):
                if f in ("13F-HR", "13F-HR/A"):
                    target_idx = i
                    break
            if target_idx < 0:
                return {"ok": False, "error": "no 13F-HR filing found"}
            adsh = adshs[target_idx]
            filing_date = dates[target_idx]
            fund_name = subm.get("name", "")
            adsh_compact = adsh.replace("-", "")
            # 13F info table XML lives at the filing's directory
            index_url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=13F"
            # Find the info table file from the filing index
            filing_dir = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{adsh_compact}"
            idx_r = await client.get(f"{filing_dir}/{adsh}-index.htm")
            if idx_r.status_code != 200:
                return {"ok": False, "error": f"filing index HTTP {idx_r.status_code}"}
            # Find an XML link with name containing 'infotable'
            import re as _re
            xml_match = _re.findall(r'href="([^"]+\.xml)"', idx_r.text, _re.IGNORECASE)
            info_xml_url = None
            for href in xml_match:
                low = href.lower()
                if "infotable" in low or "info_table" in low or "form13f" in low:
                    info_xml_url = href if href.startswith("http") else f"https://www.sec.gov{href}"
                    break
            if not info_xml_url and xml_match:
                # fallback: try last xml in list
                href = xml_match[-1]
                info_xml_url = href if href.startswith("http") else f"https://www.sec.gov{href}"
            if not info_xml_url:
                return {"ok": False, "error": "info table XML not found"}
            info_r = await client.get(info_xml_url)
            if info_r.status_code != 200:
                return {"ok": False, "error": f"info table HTTP {info_r.status_code}"}
    except Exception as exc:
        return {"ok": False, "error": f"fetch error: {exc}"}

    # Parse the info table XML
    try:
        root = _ET.fromstring(info_r.content)
    except _ET.ParseError as exc:
        return {"ok": False, "error": f"XML parse: {exc}"}

    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]

    # Each position is an <infoTable> element
    positions = []
    # v22a: SEC changed reporting unit for 13F Value column in Sept 2023.
    # Pre-2023 filings: value in thousands (multiply by 1000).
    # Post-2023 filings: value in whole dollars (do NOT multiply).
    # No reliable schema indicator exists, so we use a heuristic: pre-compute
    # the sum and only multiply by 1000 if the un-multiplied total is implausibly
    # low for a real 13F filer (<$10M total = likely thousands; >=$10M = dollars).
    raw_values: list[float | None] = []
    for it in root.iter("infoTable"):
        v = _xml_float(it, "value")
        raw_values.append(v)
    raw_sum = sum(v for v in raw_values if v is not None)
    # 13F is only required of managers >$100M AUM, so a raw sum <10M strongly
    # suggests values are in thousands (raw_sum * 1000 would be in the $1B-$10B range,
    # plausible for a 13F filer).
    multiply_by_1000 = raw_sum > 0 and raw_sum < 10_000_000
    value_unit_note = "thousands" if multiply_by_1000 else "dollars"

    idx = 0
    for it in root.iter("infoTable"):
        issuer_name = _xml_text(it, "nameOfIssuer", "")
        cusip = _xml_text(it, "cusip", "")
        class_title = _xml_text(it, "titleOfClass", "")
        value = raw_values[idx]
        idx += 1
        if value is not None and multiply_by_1000:
            value = value * 1000.0
        shrs_el = it.find("shrsOrPrnAmt")
        shares = _xml_float(shrs_el, "sshPrnamt") if shrs_el is not None else None
        invest_type = _xml_text(shrs_el, "sshPrnamtType", "") if shrs_el is not None else ""
        positions.append({
            "issuer_name": issuer_name,
            "cusip": cusip,
            "class_title": class_title,
            "value_usd": value,
            "shares": shares,
            "invest_type": invest_type,
        })

    if not positions:
        return {"ok": False, "error": "no positions parsed from XML"}

    # Build filing_quarter label from filing_date
    from datetime import datetime as _dt
    try:
        fdate = _dt.fromisoformat(filing_date)
        q = (fdate.month - 1) // 3 + 1
        quarter_label = f"{fdate.year}-Q{q}"
    except Exception:
        quarter_label = filing_date

    # Insert positions
    import uuid as _u
    added = 0
    now_iso = db.now_iso()
    with db.connect() as conn:
        # Clear any prior rows for this fund+quarter (re-ingest)
        conn.execute(
            "DELETE FROM vc.form_13f_positions WHERE fund_cik = ? AND filing_quarter = ?",
            (cik, quarter_label),
        )
        for pos in positions:
            row_id = str(_u.uuid4())
            conn.execute("""
                INSERT INTO vc.form_13f_positions (
                    id, fund_cik, fund_name, filing_quarter, filing_date,
                    accession_number, issuer_name, cusip, value_usd,
                    shares_or_principal, class_title, investment_type, created_ts
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                row_id, cik, fund_name, quarter_label, filing_date,
                adsh, pos["issuer_name"], pos["cusip"], pos["value_usd"],
                pos["shares"], pos["class_title"], pos["invest_type"],
                now_iso,
            ))
            added += 1

    return {
        "ok": True,
        "fund_name": fund_name,
        "filing_quarter": quarter_label,
        "filing_date": filing_date,
        "accession": adsh,
        "positions_added": added,
        "value_unit_detected": value_unit_note,
    }


def list_13f_positions_for_fund(cik: str, limit: int = 100) -> list[dict]:
    """Fetch positions for one fund (most recent quarter), sorted by value."""
    if not cik:
        return []
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT * FROM vc.form_13f_positions
               WHERE fund_cik = ?
                 AND filing_quarter = (
                     SELECT MAX(filing_quarter) FROM vc.form_13f_positions
                     WHERE fund_cik = ?
                 )
               ORDER BY value_usd DESC
               LIMIT ?""",
            (cik, cik, limit),
        ).fetchall()
    return [dict(r) for r in rows]
