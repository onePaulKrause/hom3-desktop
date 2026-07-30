"""
Migrate v22b operational data into the Library as zip-packaged artifacts.

home1b (Sprint 2 second build): brings the operator's compounded knowledge
forward into the new room metaphor.

What gets migrated:
  - Each Project (id, name, description, creation date) → kind=project
  - Each VC company (with all rounds rolled up) → kind=vc
  - Each Paulie order history snapshot → kind=transcript (chronological view)
  - Optional: arena pick history → kind=transcript

Idempotent: artifacts with origin='v22b_migration' for a given source_ref
are not re-ingested. Safe to run multiple times.

Each migrated artifact:
  - Wrapped as a zip with manifest + markdown content + README
  - Tagged ['v22b', '<kind>'] for easy filtering
  - origin='v22b_migration' in the manifest
  - source_ref field in manifest captures the original row id
  - Chain-emitted as library_artifact/v1 if session is unlocked

Usage:
    python scripts/library_migrate_v22b.py                    # all sources
    python scripts/library_migrate_v22b.py --projects-only
    python scripts/library_migrate_v22b.py --vc-only
    python scripts/library_migrate_v22b.py --dry-run          # show what would happen
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _existing_source_refs(origin_filter: str = "v22b_migration") -> set[str]:
    """Find every artifact whose manifest's source_ref is set, so we don't
    re-migrate the same source twice.

    Reads the manifests directly so we don't need a new index column.
    """
    from app import library
    # home1e: use fast indexed lookup instead of per-artifact manifest reads.
    # Falls back to manifest scan if source_ref column doesn't exist (older
    # installs pre-home1e).
    try:
        return library.all_source_refs(origin_filter=origin_filter)
    except Exception:
        pass
    existing: set[str] = set()
    for art in library.list_artifacts(limit=10000):
        if art.origin != origin_filter:
            continue
        m = library.read_manifest(art.id)
        if m and m.get("source_ref"):
            existing.add(m["source_ref"])
    return existing


def _ingest_with_source_ref(
    content_bytes: bytes,
    filename: str,
    title: str,
    kind: str,
    tags: list[str],
    source_ref: str,
    extra_manifest: dict | None = None,
) -> str | None:
    """Ingest with the v22b_migration origin and source_ref for fast dedupe.

    home1e: source_ref is now stored directly in the DB index column
    (indexed), so dedupe queries are O(1) instead of O(N) zip reads.
    The manifest also gets source_ref + extras for round-trip portability.
    """
    from app import library

    art = library.ingest_file(
        file_bytes=content_bytes,
        filename=filename,
        title=title,
        kind=kind,
        tags=tags,
        origin="v22b_migration",
        source_ref=source_ref,
    )

    # Patch the manifest inside the zip to add extras (source_ref is
    # already there from ingest_file's manifest dict).
    if extra_manifest:
        import zipfile
        zip_path = art.zip_path()
        with zipfile.ZipFile(zip_path, "r") as zf:
            files = {name: zf.read(name) for name in zf.namelist()}
        manifest = json.loads(files["manifest.json"].decode("utf-8"))
        manifest.update(extra_manifest)
        files["manifest.json"] = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, data in files.items():
                zf.writestr(name, data)

    # Try to emit chain event if unlocked
    try:
        from app import ops_chain
        if ops_chain.is_unlocked():
            event_id = ops_chain.emit("library_artifact/v1", {
                "artifact_id": art.id,
                "title": art.title,
                "kind": art.kind,
                "tags": art.tags,
                "size_bytes": art.size_bytes,
                "origin": "v22b_migration",
                "source_ref": source_ref,
            })
            with library.connect() as conn:
                conn.execute(
                    "UPDATE library_artifacts SET chain_event_id = ? WHERE id = ?",
                    (event_id, art.id),
                )
                conn.commit()
    except Exception:
        pass

    return art.id


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

def migrate_projects(dry_run: bool = False, since: str | None = None) -> int:
    """Each project becomes one Library artifact with kind='project'.

    home1e: optional `since` filter (ISO date) only migrates projects
    created on or after that date.
    """
    from app import db
    existing = _existing_source_refs()
    count = 0

    with db.connect() as conn:
        try:
            if since:
                rows = list(conn.execute(
                    "SELECT id, name, description, created_at FROM projects "
                    "WHERE created_at >= ? ORDER BY created_at",
                    (since,),
                ))
            else:
                rows = list(conn.execute(
                    "SELECT id, name, description, created_at FROM projects "
                    "ORDER BY created_at"
                ))
        except Exception:
            print("  (no projects table — skipping)")
            return 0

    for row in rows:
        source_ref = f"projects:{row['id']}"
        if source_ref in existing:
            print(f"  skip (already migrated): {row['name']}")
            continue

        # Build markdown content
        md_lines = [
            f"# {row['name']}",
            "",
            f"_Project from v22b · created {row['created_at']}_",
            "",
            "## Description",
            "",
            row["description"] or "_(no description)_",
            "",
            "---",
            "",
            "## Provenance",
            "",
            f"- Source: v22b `projects` table",
            f"- Original ID: `{row['id']}`",
            f"- Migrated: {_now()}",
        ]
        content = "\n".join(md_lines).encode("utf-8")

        if dry_run:
            print(f"  WOULD migrate project: {row['name']} ({len(content)} bytes)")
        else:
            art_id = _ingest_with_source_ref(
                content_bytes=content,
                filename=f"{row['name'].replace('/', '_')[:60]}.md",
                title=row["name"],
                kind="project",
                tags=["v22b", "project"],
                source_ref=source_ref,
            )
            print(f"  migrated project: {row['name']} → {art_id}")
        count += 1

    return count


# ---------------------------------------------------------------------------
# VC companies
# ---------------------------------------------------------------------------

def migrate_vc_companies(dry_run: bool = False,
                         sectors: list[str] | None = None,
                         since: str | None = None) -> int:
    """Each VC company (with its rounds rolled in) becomes one artifact.

    home1e: optional filters:
      - sectors: only migrate companies in the listed sectors (e.g. ['fintech', 'ai'])
      - since: only migrate companies first seen on or after this ISO date
    """
    from app import db
    existing = _existing_source_refs()
    count = 0
    sectors_set = {s.strip().lower() for s in sectors} if sectors else None

    with db.connect() as conn:
        try:
            sql = "SELECT * FROM vc.vc_companies"
            params: list = []
            where_clauses = []
            if since:
                where_clauses.append("first_seen_ts >= ?")
                params.append(since)
            if sectors_set:
                placeholders = ",".join("?" for _ in sectors_set)
                where_clauses.append(f"LOWER(sector) IN ({placeholders})")
                params.extend(sectors_set)
            if where_clauses:
                sql += " WHERE " + " AND ".join(where_clauses)
            sql += " ORDER BY name"
            companies = list(conn.execute(sql, params))
        except Exception:
            print("  (no vc.vc_companies table — skipping)")
            return 0

    for c in companies:
        source_ref = f"vc_companies:{c['id']}"
        if source_ref in existing:
            print(f"  skip (already migrated): {c['name']}")
            continue

        # Roll in all rounds for this company
        with db.connect() as conn:
            try:
                rounds = list(conn.execute(
                    "SELECT * FROM vc.vc_rounds WHERE company_id = ? "
                    "ORDER BY filing_date DESC",
                    (c["id"],),
                ))
            except Exception:
                rounds = []

        # Build markdown
        md_lines = [
            f"# {c['name']}",
            "",
            f"_VC company · sector: **{c['sector']}** · "
            f"first seen {c['first_seen_ts'][:10]}_",
            "",
        ]
        if c["website"]:
            md_lines += [f"Website: {c['website']}", ""]
        if c["description"]:
            md_lines += ["## Description", "", c["description"], ""]
        if c["cik"]:
            md_lines += [f"SEC CIK: `{c['cik']}`", ""]

        if rounds:
            md_lines += ["## Funding Rounds", ""]
            for r in rounds:
                amt = r["amount_raised_usd"]
                amt_str = f"${amt:,.0f}" if amt else "undisclosed"
                rt = r["round_type"] or "round"
                md_lines.append(
                    f"- **{r['filing_date'][:10]}** — {rt}: {amt_str}"
                )
                if r["raw_excerpt"]:
                    excerpt = r["raw_excerpt"][:200].replace("\n", " ")
                    md_lines.append(f"  > {excerpt}")
            md_lines.append("")
        md_lines += [
            "---",
            "",
            "## Provenance",
            "",
            f"- Source: v22b `vc.vc_companies` + `vc.vc_rounds`",
            f"- Original ID: `{c['id']}`",
            f"- Rounds rolled in: {len(rounds)}",
            f"- Migrated: {_now()}",
        ]
        content = "\n".join(md_lines).encode("utf-8")

        if dry_run:
            print(f"  WOULD migrate VC: {c['name']} ({len(content)} bytes, {len(rounds)} rounds)")
        else:
            tags = ["v22b", "vc", c["sector"]]
            art_id = _ingest_with_source_ref(
                content_bytes=content,
                filename=f"vc-{c['name'].replace('/', '_')[:60]}.md",
                title=f"VC: {c['name']}",
                kind="vc",
                tags=tags,
                source_ref=source_ref,
                extra_manifest={"vc_sector": c["sector"], "vc_rounds_count": len(rounds)},
            )
            print(f"  migrated VC: {c['name']} ({len(rounds)} rounds) → {art_id}")
        count += 1

    return count


# ---------------------------------------------------------------------------
# Paulie history snapshot
# ---------------------------------------------------------------------------

def migrate_paulie_history(dry_run: bool = False) -> int:
    """Roll all Paulie picks into a single chronological transcript artifact.

    Single artifact instead of per-pick because a transcript reads more
    naturally as one document the operator can scroll through.
    """
    from app import db
    existing = _existing_source_refs()
    source_ref = f"paulie:history:{_now()[:10]}"

    # If already migrated today, skip
    today_key = source_ref
    for ref in existing:
        if ref.startswith("paulie:history:"):
            print(f"  skip (paulie history already migrated: {ref})")
            return 0

    with db.connect() as conn:
        try:
            picks = list(conn.execute(
                "SELECT * FROM arena.arena_picks "
                "WHERE account_id = 'paulie' "
                "ORDER BY opened_at DESC"
            ))
        except Exception:
            print("  (no arena.arena_picks table — skipping)")
            return 0

    if not picks:
        print("  (no Paulie picks found — skipping)")
        return 0

    md_lines = [
        f"# Paulie Pick History",
        "",
        f"_Migrated from v22b on {_now()[:10]} · {len(picks)} picks total_",
        "",
        "---",
        "",
    ]
    open_count = 0
    resolved_count = 0
    total_pnl = 0.0
    for p in picks:
        status = "OPEN" if p["status"] == "open" else "RESOLVED"
        if p["status"] == "open":
            open_count += 1
        else:
            resolved_count += 1
            pnl = p["pnl"] or 0
            total_pnl += pnl

        md_lines.append(f"## {p['market_slug']}")
        md_lines.append("")
        md_lines.append(f"- Status: **{status}**")
        md_lines.append(f"- Opened: {p['opened_at']}")
        md_lines.append(f"- Side: {p.get('side', 'yes')} @ {p['entry_price']}")
        md_lines.append(f"- Stake: ${p['stake']:.2f}")
        if p["status"] != "open":
            md_lines.append(f"- P&L: ${(p['pnl'] or 0):+,.2f}")
        if p.get("reasoning"):
            md_lines.append(f"- Reasoning: {p['reasoning'][:200]}")
        md_lines.append("")

    md_lines = [
        f"# Paulie Pick History",
        "",
        f"_Migrated from v22b on {_now()[:10]} · {len(picks)} picks total_",
        f"_{open_count} open · {resolved_count} resolved · "
        f"total P&L: ${total_pnl:+,.2f}_",
        "",
        "---",
        "",
    ] + md_lines[6:]
    content = "\n".join(md_lines).encode("utf-8")

    if dry_run:
        print(f"  WOULD migrate Paulie history: {len(picks)} picks, "
              f"{len(content)} bytes")
        return 1

    art_id = _ingest_with_source_ref(
        content_bytes=content,
        filename=f"paulie-history-{_now()[:10]}.md",
        title=f"Paulie History ({len(picks)} picks)",
        kind="transcript",
        tags=["v22b", "paulie", "trading", "history"],
        source_ref=source_ref,
        extra_manifest={
            "paulie_open_count": open_count,
            "paulie_resolved_count": resolved_count,
            "paulie_total_pnl": total_pnl,
        },
    )
    print(f"  migrated Paulie history: {len(picks)} picks → {art_id}")
    return 1


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Migrate v22b data into Library as zip artifacts"
    )
    parser.add_argument("--dry-run", action="store_true",
        help="Show what would be migrated without doing it")
    parser.add_argument("--projects-only", action="store_true")
    parser.add_argument("--vc-only", action="store_true")
    parser.add_argument("--paulie-only", action="store_true")
    parser.add_argument("--vc-sectors", default="",
        help="Comma-separated list of VC sectors to include "
             "(e.g. 'fintech,ai'). Empty = all sectors.")
    parser.add_argument("--since", default="",
        help="ISO date (YYYY-MM-DD). Only migrate projects/VC entries "
             "from this date onward. Does not affect Paulie history.")
    parser.add_argument("--purge-previous", action="store_true",
        help="Delete all previously-migrated v22b artifacts before "
             "migrating fresh. Useful when curating the import.")
    args = parser.parse_args()

    do_projects = args.projects_only or not (args.vc_only or args.paulie_only)
    do_vc = args.vc_only or not (args.projects_only or args.paulie_only)
    do_paulie = args.paulie_only or not (args.projects_only or args.vc_only)

    vc_sectors_list: list[str] = []
    if args.vc_sectors:
        vc_sectors_list = [s.strip() for s in args.vc_sectors.split(",") if s.strip()]
    since_value = args.since.strip() if args.since else None

    print("=" * 60)
    print("Library migration from v22b")
    print(f"Dry run: {args.dry_run}")
    if vc_sectors_list:
        print(f"VC sectors filter: {vc_sectors_list}")
    if since_value:
        print(f"Since: {since_value}")
    if args.purge_previous:
        print(f"PURGE PREVIOUS: will delete prior v22b_migration artifacts first")
    print("=" * 60)
    print()

    if args.purge_previous and not args.dry_run:
        purged = _purge_previous_migration()
        print(f"Purged {purged} previously-migrated artifact(s).")
        print()
    elif args.purge_previous and args.dry_run:
        from app import library
        count = sum(1 for a in library.list_artifacts(limit=10000) if a.origin == "v22b_migration")
        print(f"WOULD purge {count} previously-migrated artifact(s).")
        print()

    total = 0
    if do_projects:
        print("[1] Projects")
        total += migrate_projects(dry_run=args.dry_run, since=since_value)
        print()
    if do_vc:
        print("[2] VC companies")
        total += migrate_vc_companies(
            dry_run=args.dry_run,
            sectors=vc_sectors_list if vc_sectors_list else None,
            since=since_value,
        )
        print()
    if do_paulie:
        print("[3] Paulie history")
        total += migrate_paulie_history(dry_run=args.dry_run)
        print()

    action = "Would migrate" if args.dry_run else "Migrated"
    print("=" * 60)
    print(f"{action} {total} artifact(s) total")
    print("=" * 60)
    if not args.dry_run and total > 0:
        print()
        print("Open the Library: http://127.0.0.1:<port>/library")
        print("Filter by tag 'v22b' to see migrated artifacts.")


def _purge_previous_migration() -> int:
    """home1e: delete all artifacts whose origin is 'v22b_migration'.
    Returns count deleted. Used by --purge-previous flag for clean re-runs.
    """
    from app import library
    count = 0
    for a in library.list_artifacts(limit=10000):
        if a.origin == "v22b_migration":
            if library.delete_artifact(a.id):
                count += 1
    return count


if __name__ == "__main__":
    main()
