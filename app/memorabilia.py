"""Memorabilia registry (homev1q). Physical collections, sovereignly
cataloged: Pokemon cards, baseball cards, graded slabs, anything. Each item
is a record in data/memorabilia.json — category, grader + cert number
(Beckett/PSA/CGC: stored and LINKED OUT to the grader's own lookup, never
scraped), photos (media files by name; hash-sidecarred, witness-able into
the Ed25519 chain), notes, est value. Bulk paths: CSV import for
spreadsheet collections; photo ingest rides the uncapped media pipe.
A cert + a photo hash + a chain witness = provenance you hold yourself.
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
import uuid
from pathlib import Path

_REG = Path(__file__).resolve().parent.parent / "data" / "memorabilia.json"
CATEGORIES = ("pokemon-card", "baseball-card", "tcg-other", "graded-slab", "other")
GRADER_LOOKUP = {
    "beckett": "https://www.beckett.com/grading/card-lookup",
    "psa": "https://www.psacard.com/cert/",
    "cgc": "https://www.cgccards.com/certlookup/",
}


def _load() -> list:
    try:
        return json.loads(_REG.read_text()).get("items", [])
    except (OSError, ValueError):
        return []


def _save(items: list) -> None:
    _REG.parent.mkdir(parents=True, exist_ok=True)
    _REG.write_text(json.dumps({"items": items}, indent=1))


def list_items() -> list:
    return _load()


def add_item(fields: dict) -> dict:
    name = str(fields.get("name", "")).strip()[:160]
    if not name:
        return {"ok": False, "error": "name required"}
    cat = str(fields.get("category", "other"))
    if cat not in CATEGORIES:
        cat = "other"
    grader = str(fields.get("grader", "")).strip().lower()[:20]
    cert = re.sub(r"[^\w-]", "", str(fields.get("cert", "")))[:40]
    item = {
        "id": uuid.uuid4().hex[:12],
        "name": name, "category": cat,
        "grader": grader, "cert": cert,
        "grade": str(fields.get("grade", "")).strip()[:20],
        "photos": [str(p)[:160] for p in fields.get("photos", []) if p][:12],
        "notes": str(fields.get("notes", "")).strip()[:1000],
        "est_value": str(fields.get("est_value", "")).strip()[:40],
        "added_unix": int(time.time()),
    }
    items = _load()
    items.append(item)
    _save(items)
    return {"ok": True, "item": item}


def remove_item(item_id: str) -> dict:
    items = [i for i in _load() if i.get("id") != item_id]
    _save(items)
    return {"ok": True}


def import_csv(text: str) -> dict:
    """Columns (header row, any order, extras ignored):
    name, category, grader, cert, grade, est_value, notes, photos
    (photos = ;-separated media file names)."""
    added, skipped = 0, 0
    try:
        rows = csv.DictReader(io.StringIO(text))
        for row in rows:
            row = { (k or "").strip().lower(): (v or "").strip() for k, v in row.items() }
            if not row.get("name"):
                skipped += 1
                continue
            res = add_item({**row,
                            "photos": [p.strip() for p in row.get("photos", "").split(";") if p.strip()]})
            added += 1 if res.get("ok") else 0
    except csv.Error as e:
        return {"ok": False, "error": f"CSV parse failed: {e}", "added": added}
    return {"ok": True, "added": added, "skipped_no_name": skipped}


def grader_link(item: dict) -> str | None:
    g = item.get("grader", "")
    return GRADER_LOOKUP.get(g) if item.get("cert") else None
