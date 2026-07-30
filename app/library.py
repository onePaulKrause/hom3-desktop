"""
Library — the operator's compounded knowledge archive.

home1a (Sprint 2 first build): zip-first storage architecture.

Design principle: every artifact lives as a zip file from the moment it
enters the Library.  The zip IS the artifact.  No DB-vs-filesystem drift,
no "extract before viewing" step for normal access.

Storage layout:

    data/library/
        index.db                       SQLite catalog (artifact metadata only)
        artifacts/
            <artifact_id>.zip          The artifact itself
            <artifact_id>.zip.sig      Detached Ed25519 signature
        thumbnails/
            <artifact_id>.png          Optional, generated on ingest

Each artifact zip contains:

    manifest.json                      title, kind, tags, signer, timestamps,
                                       celestial_witness (LIVE as of home2d)
    content/
        <original file or files>       The actual artifact payload
    summary.txt                        Auto-generated for cold search
    README.md                          Human-readable note for portable viewing

Sovereignty guarantee: the zip can be opened by any zip tool on any OS.
The manifest can be read with any JSON parser.  An operator who loses their
HOME install can still recover their Library by unzipping the files directly.
This is intentional — the Library is for keeping things forever, and "forever"
includes "after HOME itself goes away."

Viewing: most artifact types are read directly from the zip without
extraction.  Python's zipfile module supports streaming reads, and modern
browsers/PDF viewers can render content served from a zip-backed endpoint.
Working-document expansion (home1b) is the explicit opt-in path for editing.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import zipfile
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterator


# ---------------------------------------------------------------------------
# Storage layout
# ---------------------------------------------------------------------------

LIBRARY_DIRNAME = "library"
ARTIFACTS_DIRNAME = "artifacts"
THUMBNAILS_DIRNAME = "thumbnails"
BLOBS_DIRNAME = "blobs"          # home1v: content-addressed media store
INDEX_DB_FILENAME = "index.db"

# home1v: media (photo/video/audio) goes to a content-addressed blob
# store at data/library/blobs/<sha256> regardless of size. Documents
# stay in-zip. See SPEC-library-media-CAS-v2.md + Overwatch review.
MEDIA_KINDS = ("image", "video", "audio")
# Streamed-byte-count sanity cap (Overwatch open-item 3): NOT a tier
# boundary, just a reject-with-guidance bound. Checked against actual
# streamed bytes, never a declared Content-Length.
MAX_MEDIA_BLOB_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB
# Fixed chunk size for streaming + the (future) per-chunk-GCM framing
# shape. Range requests map to chunk boundaries.
BLOB_CHUNK_BYTES = 1024 * 1024  # 1 MB


def _data_dir() -> Path:
    p = os.environ.get("LLM_OPS_DATA_DIR")
    if p:
        return Path(p)
    return Path("data")


def library_root() -> Path:
    return _data_dir() / LIBRARY_DIRNAME


def artifacts_dir() -> Path:
    return library_root() / ARTIFACTS_DIRNAME


def thumbnails_dir() -> Path:
    return library_root() / THUMBNAILS_DIRNAME


def blobs_dir() -> Path:
    """home1v: content-addressed media blob store. Files named by sha256."""
    return library_root() / BLOBS_DIRNAME


def index_db_path() -> Path:
    return library_root() / INDEX_DB_FILENAME


def ensure_dirs() -> None:
    artifacts_dir().mkdir(parents=True, exist_ok=True)
    thumbnails_dir().mkdir(parents=True, exist_ok=True)
    blobs_dir().mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Artifact kinds — used for icon selection, viewer routing, shelf grouping
# ---------------------------------------------------------------------------

KIND_DOCUMENT = "document"        # md, txt, pdf, docx
KIND_RESEARCH = "research"        # papers, web archives, notes
KIND_TRANSCRIPT = "transcript"    # conversation logs
KIND_PROJECT = "project"          # project snapshots from v22b migration
KIND_VC = "vc"                    # VC company entries
KIND_IMAGE = "image"              # png, jpg, svg
KIND_VIDEO = "video"              # mp4, mov, webm
KIND_AUDIO = "audio"              # mp3, wav, m4a
KIND_3D = "3d"                    # glb, gltf, obj
KIND_CODE = "code"                # source, snippets
KIND_OTHER = "other"

ALL_KINDS = (
    KIND_DOCUMENT, KIND_RESEARCH, KIND_TRANSCRIPT, KIND_PROJECT, KIND_VC,
    KIND_IMAGE, KIND_VIDEO, KIND_AUDIO, KIND_3D, KIND_CODE, KIND_OTHER,
)


# Extension -> kind mapping for ingest auto-classification
_EXT_KIND_MAP = {
    ".md": KIND_DOCUMENT, ".markdown": KIND_DOCUMENT,
    ".txt": KIND_DOCUMENT, ".rtf": KIND_DOCUMENT,
    ".pdf": KIND_DOCUMENT,
    ".docx": KIND_DOCUMENT, ".doc": KIND_DOCUMENT,
    ".html": KIND_DOCUMENT, ".htm": KIND_DOCUMENT,
    ".png": KIND_IMAGE, ".jpg": KIND_IMAGE, ".jpeg": KIND_IMAGE,
    ".gif": KIND_IMAGE, ".webp": KIND_IMAGE, ".svg": KIND_IMAGE,
    ".mp4": KIND_VIDEO, ".mov": KIND_VIDEO, ".webm": KIND_VIDEO,
    ".mkv": KIND_VIDEO, ".avi": KIND_VIDEO,
    ".mp3": KIND_AUDIO, ".wav": KIND_AUDIO, ".m4a": KIND_AUDIO,
    ".ogg": KIND_AUDIO, ".flac": KIND_AUDIO,
    ".glb": KIND_3D, ".gltf": KIND_3D, ".obj": KIND_3D, ".stl": KIND_3D,
    ".py": KIND_CODE, ".js": KIND_CODE, ".ts": KIND_CODE,
    ".rs": KIND_CODE, ".go": KIND_CODE, ".c": KIND_CODE, ".cpp": KIND_CODE,
}


def classify_by_extension(filename: str) -> str:
    """Determine artifact kind from file extension."""
    ext = Path(filename).suffix.lower()
    return _EXT_KIND_MAP.get(ext, KIND_OTHER)


# ---------------------------------------------------------------------------
# Index DB schema
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS library_artifacts (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    kind            TEXT NOT NULL,
    tags            TEXT NOT NULL DEFAULT '',    -- comma-separated
    created_at      TEXT NOT NULL,
    ingested_at     TEXT NOT NULL,
    size_bytes      INTEGER NOT NULL,
    content_files   INTEGER NOT NULL,
    summary         TEXT NOT NULL DEFAULT '',
    origin          TEXT NOT NULL DEFAULT 'ingest',  -- ingest | v22b_migration | office_send
    signer_pubkey   TEXT,
    chain_event_id  TEXT,
    source_ref      TEXT     -- home1e: fast migration idempotency key
);

CREATE INDEX IF NOT EXISTS idx_lib_kind ON library_artifacts(kind);
CREATE INDEX IF NOT EXISTS idx_lib_ingested_at ON library_artifacts(ingested_at);
CREATE INDEX IF NOT EXISTS idx_lib_tags ON library_artifacts(tags);
-- home1e: idx_lib_source_ref index is created by _ensure_source_ref_column()
-- after the column has been ALTER-added on existing installs. Including the
-- index here would fail on old DBs whose library_artifacts table predates
-- the source_ref column.

-- home1e: FTS5 virtual table for ranked search across title + summary + tags.
-- bm25 ranking surfaces relevance order naturally. Triggers keep the FTS
-- table in sync with the main table on insert/update/delete.
-- Backfill is done by _ensure_fts() on connect() for existing data.
CREATE VIRTUAL TABLE IF NOT EXISTS library_artifacts_fts USING fts5(
    title, summary, tags,
    content='library_artifacts',
    content_rowid='rowid'
);
"""


def _ensure_source_ref_column(conn: sqlite3.Connection) -> None:
    """home1e: add source_ref column to existing installs where the
    table predates the column. Safe to run on every connect.

    home1f: kept for backwards compat with `connect()`. The proper migration
    path now goes through app.migration with explicit PRAGMA user_version.
    This function is the implementation of the v1 -> v2 migration.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(library_artifacts)").fetchall()}
    if "source_ref" not in cols:
        conn.execute("ALTER TABLE library_artifacts ADD COLUMN source_ref TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lib_source_ref ON library_artifacts(source_ref)")
        conn.commit()


# home1f: library DB schema version, per the explicit migration framework.
# Used by scripts\migrate.ps1 via app.migration.run_migrations().
# Version history:
#   v0: pre-tracking (no user_version set)
#   v1: original library schema (home1a-1d)
#   v2: source_ref column + index + FTS5 virtual table + sync triggers (home1e+)
LIBRARY_SCHEMA_VERSION = 2


def _migration_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Add source_ref column + index, FTS5 table + triggers, library_meta."""
    _ensure_source_ref_column(conn)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS library_meta (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS library_artifacts_fts USING fts5(
            title, summary, tags,
            content='library_artifacts',
            content_rowid='rowid'
        );
        CREATE TRIGGER IF NOT EXISTS library_artifacts_fts_insert
        AFTER INSERT ON library_artifacts BEGIN
            INSERT INTO library_artifacts_fts(rowid, title, summary, tags)
            VALUES (new.rowid, new.title, new.summary, new.tags);
        END;
        CREATE TRIGGER IF NOT EXISTS library_artifacts_fts_delete
        AFTER DELETE ON library_artifacts BEGIN
            INSERT INTO library_artifacts_fts(library_artifacts_fts, rowid, title, summary, tags)
            VALUES ('delete', old.rowid, old.title, old.summary, old.tags);
        END;
        CREATE TRIGGER IF NOT EXISTS library_artifacts_fts_update
        AFTER UPDATE ON library_artifacts BEGIN
            INSERT INTO library_artifacts_fts(library_artifacts_fts, rowid, title, summary, tags)
            VALUES ('delete', old.rowid, old.title, old.summary, old.tags);
            INSERT INTO library_artifacts_fts(rowid, title, summary, tags)
            VALUES (new.rowid, new.title, new.summary, new.tags);
        END;
    """)
    # Backfill FTS once
    main_count = conn.execute("SELECT COUNT(*) FROM library_artifacts").fetchone()[0]
    if main_count > 0:
        conn.execute(
            "INSERT INTO library_artifacts_fts(library_artifacts_fts) VALUES ('rebuild')"
        )
    conn.execute(
        "INSERT OR REPLACE INTO library_meta(key, value) VALUES "
        "('fts_backfilled_v1', ?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"),)
    )


def get_migrations() -> list:
    """Return list of migration steps for the library DB.

    Used by app.migration.run_migrations() and scripts\\migrate.ps1.
    """
    from app.migration import Migration
    return [
        Migration(
            name="library_v1_to_v2_source_ref_and_fts",
            from_v=1,
            to_v=2,
            apply=_migration_v1_to_v2,
        ),
    ]


def _ensure_fts(conn: sqlite3.Connection) -> None:
    """home1e+1f: ensure FTS5 sync triggers exist (fast, idempotent) and
    backfill the FTS table on first connect only (tracked via meta flag).

    home1f bug fix: previous version ran a backfill-detection MATCH on
    every connect, which on installs with 600+ artifacts could block an
    HTTP request thread serving the dashboard for seconds. Now we set
    a meta flag after first successful backfill so subsequent connects
    only run the cheap trigger-CREATE-IF-NOT-EXISTS step.
    """
    # Sync triggers — keep library_artifacts_fts mirrored on the main table.
    # CREATE TRIGGER IF NOT EXISTS is fast on subsequent runs (catalog lookup).
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS library_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TRIGGER IF NOT EXISTS library_artifacts_fts_insert
        AFTER INSERT ON library_artifacts BEGIN
            INSERT INTO library_artifacts_fts(rowid, title, summary, tags)
            VALUES (new.rowid, new.title, new.summary, new.tags);
        END;

        CREATE TRIGGER IF NOT EXISTS library_artifacts_fts_delete
        AFTER DELETE ON library_artifacts BEGIN
            INSERT INTO library_artifacts_fts(library_artifacts_fts, rowid, title, summary, tags)
            VALUES ('delete', old.rowid, old.title, old.summary, old.tags);
        END;

        CREATE TRIGGER IF NOT EXISTS library_artifacts_fts_update
        AFTER UPDATE ON library_artifacts BEGIN
            INSERT INTO library_artifacts_fts(library_artifacts_fts, rowid, title, summary, tags)
            VALUES ('delete', old.rowid, old.title, old.summary, old.tags);
            INSERT INTO library_artifacts_fts(rowid, title, summary, tags)
            VALUES (new.rowid, new.title, new.summary, new.tags);
        END;
    """)
    # Check meta flag — if backfill already done, skip the expensive part.
    try:
        row = conn.execute(
            "SELECT value FROM library_meta WHERE key = 'fts_backfilled_v1'"
        ).fetchone()
        if row is not None:
            return  # done previously, fast path
    except Exception:
        return  # table missing — older SQLite; fall through

    # Not yet backfilled. Do it now, but only once.
    try:
        main_count = conn.execute("SELECT COUNT(*) FROM library_artifacts").fetchone()[0]
        if main_count > 0:
            conn.execute(
                "INSERT INTO library_artifacts_fts(library_artifacts_fts) VALUES ('rebuild')"
            )
        conn.execute(
            "INSERT OR REPLACE INTO library_meta(key, value) VALUES ('fts_backfilled_v1', ?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"),)
        )
        conn.commit()
    except Exception:
        # If FTS isn't compiled in or backfill failed, mark anyway so we
        # don't retry on every connect; search_artifacts falls back to LIKE.
        try:
            conn.execute(
                "INSERT OR REPLACE INTO library_meta(key, value) VALUES "
                "('fts_backfilled_v1', 'failed')"
            )
            conn.commit()
        except Exception:
            pass


def connect() -> sqlite3.Connection:
    """Open the Library index DB, creating + initializing if absent.

    home1f migration policy: this connect() still auto-migrates the library
    DB from v0/v1 → v2 for backwards compat with installs upgrading from
    home1e and earlier. Future schema bumps (v2 → v3 and beyond) will
    require explicit `scripts\\migrate.ps1` per Overwatch policy. The
    user_version PRAGMA is the discriminator: code refuses to open DBs
    newer than `LIBRARY_SCHEMA_VERSION`, and `migrate.ps1` is the only
    way to bump it.
    """
    ensure_dirs()
    conn = sqlite3.connect(index_db_path())
    conn.row_factory = sqlite3.Row

    # Refuse to open DBs newer than this code understands.
    from app.migration import get_db_version
    db_v = get_db_version(conn)
    if db_v > LIBRARY_SCHEMA_VERSION:
        conn.close()
        raise RuntimeError(
            f"library DB version {db_v} is newer than code's expected "
            f"{LIBRARY_SCHEMA_VERSION}. Upgrade the code, do not "
            f"downgrade the DB."
        )

    conn.executescript(_SCHEMA)
    _ensure_source_ref_column(conn)
    _ensure_fts(conn)

    # Bring user_version up to current target. This is a no-op on already-
    # current DBs and a one-shot bump for installs that predate user_version
    # tracking. Once everyone is on v2, future bumps go through migrate.ps1.
    if db_v < LIBRARY_SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {LIBRARY_SCHEMA_VERSION}")
        conn.commit()

    return conn


# ---------------------------------------------------------------------------
# Artifact dataclass
# ---------------------------------------------------------------------------

@dataclass
class Artifact:
    id: str
    title: str
    kind: str
    tags: list[str] = field(default_factory=list)
    created_at: str = ""
    ingested_at: str = ""
    size_bytes: int = 0
    content_files: int = 0
    summary: str = ""
    origin: str = "ingest"
    signer_pubkey: str | None = None
    chain_event_id: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Artifact":
        tags = [t for t in (row["tags"] or "").split(",") if t]
        return cls(
            id=row["id"],
            title=row["title"],
            kind=row["kind"],
            tags=tags,
            created_at=row["created_at"],
            ingested_at=row["ingested_at"],
            size_bytes=row["size_bytes"],
            content_files=row["content_files"],
            summary=row["summary"] or "",
            origin=row["origin"] or "ingest",
            signer_pubkey=row["signer_pubkey"],
            chain_event_id=row["chain_event_id"],
        )

    def zip_path(self) -> Path:
        return artifacts_dir() / f"{self.id}.zip"

    def sig_path(self) -> Path:
        return artifacts_dir() / f"{self.id}.zip.sig"


# ---------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------

def _new_artifact_id() -> str:
    """Cryptographically random artifact ID, URL-safe."""
    return secrets.token_urlsafe(12)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _summarize_text(content: str, max_chars: int = 500) -> str:
    """Generate a short summary for the artifact.

    For text content, take the first ~500 characters as the summary.
    More sophisticated summarization is a future enhancement; for now
    this is enough to make search useful without unzipping.
    """
    if not content:
        return ""
    cleaned = " ".join(content.split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars].rsplit(" ", 1)[0] + "…"


def _try_extract_text_summary(file_bytes: bytes, filename: str) -> str:
    """Best-effort text extraction for summary generation.

    For text/markdown files: decode UTF-8 with replacement.
    For PDF/docx: not implemented yet (would need PyPDF2 / python-docx);
                  returns empty summary in this build, full content still searchable
                  on expansion.
    For images/video/3D: returns empty (visual summary not yet implemented).
    """
    ext = Path(filename).suffix.lower()
    if ext in (".md", ".markdown", ".txt", ".html", ".htm", ".py", ".js",
               ".ts", ".rs", ".go", ".c", ".cpp", ".json", ".yaml", ".yml"):
        try:
            text = file_bytes.decode("utf-8", errors="replace")
            return _summarize_text(text)
        except Exception:
            return ""
    return ""


def ingest_file(
    file_bytes: bytes,
    filename: str,
    title: str | None = None,
    kind: str | None = None,
    tags: list[str] | None = None,
    origin: str = "ingest",
    source_ref: str | None = None,
) -> Artifact:
    """Ingest a single file into the Library as a new zip-packaged artifact.

    Returns the Artifact metadata.  The zip file is written to
    data/library/artifacts/<id>.zip.

    home1e: source_ref is an optional idempotency key, stored in the DB
    index for fast dedupe checks during migration. The library_migrate_v22b
    script uses this to skip already-migrated items.

    This function does NOT emit the chain event — the caller is responsible
    for emitting library_artifact/v1 after ingest if a signer is available.
    This separation lets ingest work pre-unlock; the chain event is added
    on demand once the session is unlocked.
    """
    ensure_dirs()
    artifact_id = _new_artifact_id()
    if not title:
        title = Path(filename).stem
    if kind is None:
        kind = classify_by_extension(filename)
    if tags is None:
        tags = []
    now = _now_iso()

    # home1v: split by TYPE. Media (image/video/audio) -> content-addressed
    # blob store; documents -> in-zip (unchanged). Per Overwatch CAS review.
    is_media = kind in MEDIA_KINDS
    content_hash = None
    media_encrypted = False
    if is_media:
        from app import blobstore
        # home1w: encrypt-at-rest when the Vault master key is available.
        # The content address is the PLAINTEXT sha256 (dedup + chain witness
        # are of the original), regardless of at-rest encryption.
        if blobstore.encryption_available():
            content_hash, _ = blobstore.write_encrypted_blob_streamed(
                blobs_dir(), iter([file_bytes]),
            )
            media_encrypted = True
        else:
            content_hash = blobstore.write_blob_from_bytes(blobs_dir(), file_bytes)
        summary = ""  # no text summary for media
    else:
        summary = _try_extract_text_summary(file_bytes, filename)

    manifest = {
        "id": artifact_id,
        "title": title,
        "kind": kind,
        "tags": tags,
        "created_at": now,
        "ingested_at": now,
        "origin": origin,
        "source_ref": source_ref,
        "content_filename": filename,
        "summary": summary,
        # home1v media fields:
        "media_blob": is_media,                 # True => content is in blobs/<hash>
        "content_sha256": content_hash,         # the blob address (media only)
        "media_kind": kind if is_media else None,
        "media_encrypted": media_encrypted,     # home1w: at-rest encryption
        # S4: explicit NON-ownership provenance. The chain asserts
        # "operator added this content at T" -- NOT authorship/ownership.
        "source": "operator-ingest" if is_media else origin,
        # Reserved fields for forward composability:
        "celestial_witness": None,  # Nav Station Phase 3 will populate
        "chain_event_id": None,     # main.py route fills after chain.emit
        "schema_version": 2 if is_media else 1,
    }

    if is_media:
        readme = (
            f"# {title}\n\n"
            f"This is a HOME Library MEDIA artifact (id: `{artifact_id}`).\n\n"
            f"Ingested: {now}\nKind: {kind}\n"
            f"Tags: {', '.join(tags) if tags else '(none)'}\n\n"
            f"The original media is content-addressed at "
            f"`blobs/{content_hash}` (filename: {filename}).\n"
            f"This zip holds the manifest + hash pointer; the bytes live in "
            f"the content-addressed blob store and are witnessed by their "
            f"SHA-256 on the chain.\n\n"
            f"Provenance: operator-ingested at {now}. This does NOT assert "
            f"authorship or ownership of the content itself.\n"
        )
    else:
        readme = (
            f"# {title}\n\n"
            f"This is a HOME Library artifact (id: `{artifact_id}`).\n\n"
            f"Ingested: {now}\n"
            f"Kind: {kind}\n"
            f"Tags: {', '.join(tags) if tags else '(none)'}\n\n"
            f"The original content is in `content/{filename}`.\n"
            f"Metadata is in `manifest.json`.\n\n"
            f"This zip can be opened by any standard zip tool on any operating "
            f"system. The artifact is sovereign — no external service is required "
            f"to read it, today or in the future.\n"
        )

    zip_path = artifacts_dir() / f"{artifact_id}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        if not is_media:
            zf.writestr(f"content/{filename}", file_bytes)
        zf.writestr("README.md", readme)
        if summary:
            zf.writestr("summary.txt", summary)

    size_bytes = zip_path.stat().st_size

    art = Artifact(
        id=artifact_id,
        title=title,
        kind=kind,
        tags=tags,
        created_at=now,
        ingested_at=now,
        size_bytes=size_bytes,
        content_files=1,
        summary=summary,
        origin=origin,
    )

    with connect() as conn:
        conn.execute(
            """
            INSERT INTO library_artifacts
                (id, title, kind, tags, created_at, ingested_at,
                 size_bytes, content_files, summary, origin,
                 signer_pubkey, chain_event_id, source_ref)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (art.id, art.title, art.kind, ",".join(art.tags),
             art.created_at, art.ingested_at,
             art.size_bytes, art.content_files, art.summary, art.origin,
             None, None, source_ref),
        )
        conn.commit()

    return art


def find_by_source_ref(source_ref: str) -> Artifact | None:
    """home1e: fast lookup for migration idempotency. Returns the artifact
    that was previously ingested with this source_ref, or None."""
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM library_artifacts WHERE source_ref = ? LIMIT 1",
            (source_ref,),
        ).fetchone()
    if row is None:
        return None
    return Artifact.from_row(row)


def all_source_refs(origin_filter: str | None = None) -> set[str]:
    """home1e: fast set of all source_refs for bulk dedupe.
    Single query, no per-artifact manifest reads.
    """
    with connect() as conn:
        if origin_filter:
            rows = conn.execute(
                "SELECT source_ref FROM library_artifacts "
                "WHERE source_ref IS NOT NULL AND origin = ?",
                (origin_filter,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT source_ref FROM library_artifacts "
                "WHERE source_ref IS NOT NULL"
            ).fetchall()
    return {r[0] for r in rows if r[0]}


# ---------------------------------------------------------------------------
# Browse / read
# ---------------------------------------------------------------------------

def list_artifacts(
    kind: str | None = None,
    tag: str | None = None,
    limit: int = 100,
    order: str = "ingested_at DESC",
) -> list[Artifact]:
    """List artifacts, optionally filtered by kind or tag.

    Order strings allowed: ingested_at DESC, ingested_at ASC,
    title ASC, title DESC, size_bytes DESC.
    """
    allowed_orders = {
        "ingested_at DESC", "ingested_at ASC",
        "title ASC", "title DESC",
        "size_bytes DESC", "size_bytes ASC",
    }
    if order not in allowed_orders:
        order = "ingested_at DESC"

    sql = "SELECT * FROM library_artifacts WHERE 1=1"
    params: list[Any] = []
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if tag:
        # comma-bracketed match
        sql += " AND (',' || tags || ',') LIKE ?"
        params.append(f"%,{tag},%")
    sql += f" ORDER BY {order} LIMIT ?"
    params.append(limit)

    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [Artifact.from_row(r) for r in rows]


def get_artifact(artifact_id: str) -> Artifact | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM library_artifacts WHERE id = ?",
            (artifact_id,),
        ).fetchone()
    return Artifact.from_row(row) if row else None


def read_content_bytes(artifact_id: str) -> tuple[bytes, str] | None:
    """Read the original content file. For documents, from the zip. For
    media (home1v), from the content-addressed blob store.

    Returns (file_bytes, filename) or None. NOTE: for large media this
    reads the whole blob into memory -- callers serving media to a
    browser should use the streaming reader (get_media_blob_info +
    blobstore.BlobReader), NOT this. This whole-read path remains for
    small documents and for proof-package embedding.
    """
    art = get_artifact(artifact_id)
    if not art:
        return None
    zip_path = art.zip_path()
    if not zip_path.exists():
        return None
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            manifest_raw = zf.read("manifest.json")
            manifest = json.loads(manifest_raw.decode("utf-8"))
            content_filename = manifest.get("content_filename", "")
            if not content_filename:
                return None
            # home1v/w: media lives in the blob store, not the zip
            if manifest.get("media_blob"):
                content_hash = manifest.get("content_sha256")
                if not content_hash:
                    return None
                from app import blobstore
                try:
                    bp = blobstore.blob_path(blobs_dir(), content_hash)
                except ValueError:
                    return None
                if manifest.get("media_encrypted"):
                    enc = bp.with_suffix(".enc")
                    if not enc.exists():
                        return None
                    reader = blobstore.EncryptedBlobReader(path=enc)
                    return b"".join(reader.stream_all()), content_filename
                if not bp.exists():
                    return None
                return bp.read_bytes(), content_filename
            file_bytes = zf.read(f"content/{content_filename}")
            return file_bytes, content_filename
    except (KeyError, json.JSONDecodeError, zipfile.BadZipFile):
        return None


def get_media_blob_info(artifact_id: str) -> dict | None:
    """home1v: for the range-streaming content endpoint. Returns
    {content_hash, content_filename, media_kind, blob_path, size,
     integrity} for a MEDIA artifact, or None if not media / not found.

    The streaming endpoint uses this to build a blobstore.BlobReader and
    range-stream WITHOUT reading the whole file into memory.
    """
    manifest = read_manifest(artifact_id)
    if not manifest or not manifest.get("media_blob"):
        return None
    content_hash = manifest.get("content_sha256")
    if not content_hash:
        return None
    from app import blobstore
    try:
        bp = blobstore.blob_path(blobs_dir(), content_hash)
    except ValueError:
        return None
    encrypted = bool(manifest.get("media_encrypted"))
    integrity = "absent"
    size = 0
    actual_path = bp
    if encrypted:
        enc = bp.with_suffix(".enc")
        if enc.exists():
            actual_path = enc
            try:
                size = blobstore.EncryptedBlobReader(path=enc).size()
                integrity = "present"
            except Exception:
                integrity = "mismatch"
    else:
        if bp.exists():
            size = bp.stat().st_size
            integrity = "present"
    return {
        "content_hash": content_hash,
        "content_filename": manifest.get("content_filename", "media"),
        "media_kind": manifest.get("media_kind"),
        "blob_path": str(actual_path),
        "encrypted": encrypted,
        "size": size,
        "integrity": integrity,
    }


def read_manifest(artifact_id: str) -> dict | None:
    """Read just the manifest.json from the artifact zip."""
    art = get_artifact(artifact_id)
    if not art:
        return None
    zip_path = art.zip_path()
    if not zip_path.exists():
        return None
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            return json.loads(zf.read("manifest.json").decode("utf-8"))
    except (KeyError, json.JSONDecodeError, zipfile.BadZipFile):
        return None


# ---------------------------------------------------------------------------
# Stats for tile display
# ---------------------------------------------------------------------------

def stats() -> dict:
    """Summary stats for the Library — used by dashboard tile."""
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM library_artifacts"
        ).fetchone()[0]
        total_bytes = conn.execute(
            "SELECT COALESCE(SUM(size_bytes), 0) FROM library_artifacts"
        ).fetchone()[0]
        by_kind_rows = conn.execute(
            "SELECT kind, COUNT(*) AS n FROM library_artifacts GROUP BY kind"
        ).fetchall()
        by_kind = {row["kind"]: row["n"] for row in by_kind_rows}
    return {
        "total_artifacts": total,
        "total_bytes": total_bytes,
        "by_kind": by_kind,
    }


# ---------------------------------------------------------------------------
# Search (home1b)
# ---------------------------------------------------------------------------

def search_artifacts(query: str, limit: int = 50) -> list[Artifact]:
    """Full-text-ish search across title, summary, tags.

    home1e: prefers FTS5 with bm25 ranking when available; falls back to
    SQLite LIKE for installs without FTS5 or when the query has special
    chars that confuse the FTS query parser.

    For artifacts whose summary wasn't captured (binary content), title
    + tags are still searched. To search inside binary artifacts (PDF
    text extraction, etc.) is a future enhancement.
    """
    if not query or not query.strip():
        return []

    # Try FTS5 first
    try:
        return search_artifacts_ranked(query, limit=limit)
    except Exception:
        pass

    # Fallback: LIKE-based AND search
    words = [w.strip() for w in query.lower().split() if w.strip()]
    if not words:
        return []
    sql_parts = []
    params: list[Any] = []
    for w in words:
        sql_parts.append(
            "(LOWER(title) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(tags) LIKE ?)"
        )
        wp = f"%{w}%"
        params.extend([wp, wp, wp])
    sql = (
        "SELECT * FROM library_artifacts WHERE "
        + " AND ".join(sql_parts)
        + " ORDER BY ingested_at DESC LIMIT ?"
    )
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [Artifact.from_row(r) for r in rows]


def search_artifacts_ranked(query: str, limit: int = 50) -> list[Artifact]:
    """home1e: FTS5 bm25-ranked search across title/summary/tags.

    Returns artifacts sorted by relevance (best matches first), not by
    ingest time. Handles multi-word queries naturally — FTS5's tokenizer
    treats whitespace-separated terms as AND by default.

    Special chars in the query are sanitized so an operator typing
    'foo: bar' doesn't blow up the FTS parser. Each whitespace token gets
    wrapped in double-quotes for safety.

    Raises if FTS5 is unavailable (older SQLite) so callers can fall back.
    """
    if not query or not query.strip():
        return []

    # Sanitize: quote each whitespace-separated term so punctuation in
    # operator input doesn't trip the FTS5 query parser. e.g.
    #   "ICQ Investments 8TY, LP" -> '"ICQ" "Investments" "8TY," "LP"'
    raw_terms = [t for t in query.split() if t.strip()]
    quoted = []
    for term in raw_terms:
        # Strip leading/trailing quotes the operator might have typed, then
        # escape internal quotes per FTS5: double them.
        clean = term.strip('"').replace('"', '""')
        if clean:
            quoted.append(f'"{clean}"')
    if not quoted:
        return []
    fts_query = " ".join(quoted)

    with connect() as conn:
        rows = conn.execute("""
            SELECT a.*
            FROM library_artifacts a
            JOIN library_artifacts_fts f ON f.rowid = a.rowid
            WHERE library_artifacts_fts MATCH ?
            ORDER BY bm25(library_artifacts_fts) ASC
            LIMIT ?
        """, (fts_query, limit)).fetchall()
    return [Artifact.from_row(r) for r in rows]


def update_tags(artifact_id: str, tags: list[str]) -> bool:
    """Update an artifact's tags. Also updates the manifest inside the zip
    so the source of truth (the zip itself) stays accurate.

    Returns True on success, False if artifact not found.
    """
    art = get_artifact(artifact_id)
    if not art:
        return False

    # Normalize tags
    clean_tags = [t.strip() for t in tags if t.strip()]
    # Dedupe preserving order
    seen = set()
    deduped = []
    for t in clean_tags:
        if t not in seen:
            seen.add(t)
            deduped.append(t)

    # Update index
    with connect() as conn:
        conn.execute(
            "UPDATE library_artifacts SET tags = ? WHERE id = ?",
            (",".join(deduped), artifact_id),
        )
        conn.commit()

    # Update manifest in zip
    zip_path = art.zip_path()
    if zip_path.exists():
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                files = {name: zf.read(name) for name in zf.namelist()}
            manifest = json.loads(files["manifest.json"].decode("utf-8"))
            manifest["tags"] = deduped
            files["manifest.json"] = json.dumps(
                manifest, indent=2, sort_keys=True
            ).encode("utf-8")
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for name, data in files.items():
                    zf.writestr(name, data)
        except (KeyError, json.JSONDecodeError, zipfile.BadZipFile):
            pass  # Index is authoritative if zip manifest is malformed

    return True


def all_tags() -> list[tuple[str, int]]:
    """Return all distinct tags with usage counts, sorted by count desc."""
    counts: dict[str, int] = {}
    with connect() as conn:
        rows = conn.execute(
            "SELECT tags FROM library_artifacts WHERE tags != ''"
        ).fetchall()
    for row in rows:
        for t in row["tags"].split(","):
            t = t.strip()
            if t:
                counts[t] = counts.get(t, 0) + 1
    return sorted(counts.items(), key=lambda x: (-x[1], x[0]))


def edit_artifact(artifact_id: str, new_content_bytes: bytes,
                  new_filename: str | None = None, note: str = "") -> dict | None:
    """home2o: VERSIONED edit -- never a silent overwrite.

    Per Overwatch: edits are versioned, witnessed chain events; the original
    is preserved. This:
      1. snapshots the CURRENT content into versions/<n>/ inside the zip
         (so the prior version is recoverable, never destroyed)
      2. writes the new content as the live content
      3. records the version in manifest.version_history (hashes + ts + note)
      4. emits library_edit/v1 (prev_sha256 -> new_sha256) to the chain
    Returns {ok, version, prev_sha256, new_sha256, chain_event_id} or None.

    Documents only (media artifacts edit via re-ingest -> new content hash =
    new blob; versioning media is a future pass).
    """
    art = get_artifact(artifact_id)
    if not art:
        return None
    zip_path = art.zip_path()
    if not zip_path.exists():
        return None

    with zipfile.ZipFile(zip_path, "r") as zf:
        files = {name: zf.read(name) for name in zf.namelist()}
    try:
        manifest = json.loads(files["manifest.json"].decode("utf-8"))
    except (KeyError, json.JSONDecodeError):
        return None
    if manifest.get("media_blob"):
        # media lives in the CAS; editing media = re-ingest (new hash/blob).
        return {"ok": False, "error": "media edits via re-ingest, not in-place"}

    cur_filename = manifest.get("content_filename")
    if not cur_filename:
        return None
    cur_key = f"content/{cur_filename}"
    cur_bytes = files.get(cur_key, b"")
    prev_sha = hashlib.sha256(cur_bytes).hexdigest()
    new_sha = hashlib.sha256(new_content_bytes).hexdigest()
    if prev_sha == new_sha:
        return {"ok": False, "error": "no change (identical content)"}

    history = manifest.get("version_history", [])
    version_n = len(history) + 1
    now = _now_iso()

    # 1. snapshot CURRENT content into versions/<n>/ (preserve the prior)
    files[f"versions/{version_n}/{cur_filename}"] = cur_bytes
    files[f"versions/{version_n}/meta.json"] = json.dumps({
        "version": version_n, "sha256": prev_sha,
        "archived_at": now, "filename": cur_filename,
    }, indent=2).encode("utf-8")

    # 2. write the new content as live
    live_filename = new_filename or cur_filename
    if live_filename != cur_filename:
        files.pop(cur_key, None)
    files[f"content/{live_filename}"] = new_content_bytes

    # 3. record the version in the manifest
    history.append({
        "version": version_n, "prev_sha256": prev_sha, "new_sha256": new_sha,
        "edited_at": now, "note": note[:200], "prev_filename": cur_filename,
        "new_filename": live_filename,
    })
    manifest["version_history"] = history
    manifest["content_filename"] = live_filename
    manifest["content_sha256"] = new_sha
    manifest["modified_at"] = now
    manifest["current_version"] = version_n
    files["manifest.json"] = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")

    # atomic rewrite
    tmp = zip_path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    tmp.replace(zip_path)

    with connect() as conn:
        conn.execute("UPDATE library_artifacts SET size_bytes=? WHERE id=?",
                     (zip_path.stat().st_size, artifact_id))
        conn.commit()

    # 4. witness the edit on the chain (best-effort; never blocks the edit)
    chain_event_id = None
    try:
        from app import ops_chain
        chain_event_id = ops_chain.emit("library_edit/v1", {
            "artifact_id": artifact_id, "version": version_n,
            "prev_sha256": prev_sha, "new_sha256": new_sha,
            "edited_at_unix_seconds": int(datetime.now(timezone.utc).timestamp()),
            "note": note[:200],
        })
    except Exception:
        pass

    return {"ok": True, "version": version_n, "prev_sha256": prev_sha,
            "new_sha256": new_sha, "chain_event_id": chain_event_id}


def list_versions(artifact_id: str) -> list[dict]:
    """home2o: return an artifact's version history (edits are witnessed)."""
    m = read_manifest(artifact_id)
    if not m:
        return []
    return m.get("version_history", [])


def read_version(artifact_id: str, version: int) -> tuple[bytes, str] | None:
    """home2o: read a PRIOR version's content (originals are never lost)."""
    art = get_artifact(artifact_id)
    if not art or not art.zip_path().exists():
        return None
    try:
        with zipfile.ZipFile(art.zip_path(), "r") as zf:
            meta = json.loads(zf.read(f"versions/{version}/meta.json").decode("utf-8"))
            fn = meta["filename"]
            return zf.read(f"versions/{version}/{fn}"), fn
    except (KeyError, json.JSONDecodeError, zipfile.BadZipFile):
        return None


def update_content(artifact_id: str, new_content_bytes: bytes) -> bool:
    """home1d: update the content file inside an artifact's zip.

    DEPRECATED for direct use (home2o): this is the SILENT-OVERWRITE path
    that destroys the prior version. New edits should go through
    edit_artifact (versioned + witnessed). Retained only for internal
    callers that genuinely need an in-place rewrite; the operator-facing
    edit endpoints use edit_artifact.
    """
    art = get_artifact(artifact_id)
    if not art:
        return False

    zip_path = art.zip_path()
    if not zip_path.exists():
        return False

    # Read everything, update content + manifest, rewrite
    with zipfile.ZipFile(zip_path, "r") as zf:
        files = {name: zf.read(name) for name in zf.namelist()}

    try:
        manifest = json.loads(files["manifest.json"].decode("utf-8"))
    except (KeyError, json.JSONDecodeError):
        return False

    content_filename = manifest.get("content_filename")
    if not content_filename:
        return False

    content_key = f"content/{content_filename}"
    files[content_key] = new_content_bytes

    manifest["modified_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest["size_bytes"] = len(new_content_bytes)
    files["manifest.json"] = json.dumps(
        manifest, indent=2, sort_keys=True
    ).encode("utf-8")

    # Atomic: write to temp, rename
    tmp_path = zip_path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    tmp_path.replace(zip_path)

    # Update size in index
    new_size = zip_path.stat().st_size
    with connect() as conn:
        conn.execute(
            "UPDATE library_artifacts SET size_bytes = ? WHERE id = ?",
            (new_size, artifact_id),
        )
        conn.commit()

    return True


def update_content_binary(
    artifact_id: str,
    new_content_bytes: bytes,
    new_filename: str | None = None,
) -> dict | None:
    """home1g: replace artifact content with new bytes (binary-safe).

    Working-document FULL expansion: operator downloaded the file, edited
    externally (Word/Excel/Photoshop/etc.), uploads the new version. We
    atomically rewrite the artifact's zip with the new content. Unlike
    `update_content` (text-only), this preserves binary data exactly.

    new_filename: optional. If provided, content_filename in the manifest
                  is updated and old content/ entry removed.

    Returns: dict with new_size_bytes + content_filename + kind, or None
             if not found.
    """
    art = get_artifact(artifact_id)
    if not art:
        return None

    zip_path = art.zip_path()
    if not zip_path.exists():
        return None

    with zipfile.ZipFile(zip_path, "r") as zf:
        files = {name: zf.read(name) for name in zf.namelist()}

    try:
        manifest = json.loads(files["manifest.json"].decode("utf-8"))
    except (KeyError, json.JSONDecodeError):
        return None

    old_content_filename = manifest.get("content_filename")
    if not old_content_filename:
        return None

    final_filename = new_filename if new_filename else old_content_filename

    if new_filename and new_filename != old_content_filename:
        files.pop(f"content/{old_content_filename}", None)
        manifest["content_filename"] = new_filename
        manifest["kind"] = classify_by_extension(new_filename)

    files[f"content/{final_filename}"] = new_content_bytes

    manifest["modified_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest["size_bytes"] = len(new_content_bytes)
    files["manifest.json"] = json.dumps(
        manifest, indent=2, sort_keys=True
    ).encode("utf-8")

    tmp_path = zip_path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    tmp_path.replace(zip_path)

    new_size = zip_path.stat().st_size
    with connect() as conn:
        if new_filename and new_filename != old_content_filename:
            conn.execute(
                "UPDATE library_artifacts SET size_bytes = ?, kind = ? WHERE id = ?",
                (new_size, manifest["kind"], artifact_id),
            )
        else:
            conn.execute(
                "UPDATE library_artifacts SET size_bytes = ? WHERE id = ?",
                (new_size, artifact_id),
            )
        conn.commit()

    return {
        "new_size_bytes": new_size,
        "content_filename": final_filename,
        "kind": manifest["kind"],
    }


def export_bundle(artifact_ids: list[str]) -> tuple[bytes, str] | None:
    """home1d: pack a set of artifact zips into a single bundle zip.

    Each artifact zip becomes one entry in the bundle. A bundle-manifest.json
    at the bundle root catalogs included artifacts.

    Returns: (bundle_bytes, suggested_filename) or None if no artifacts found.
    """
    import io
    from datetime import datetime, timezone

    arts: list[Artifact] = []
    for aid in artifact_ids:
        a = get_artifact(aid)
        if a:
            arts.append(a)
    if not arts:
        return None

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle_manifest = {
            "bundle_version": "1",
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "artifact_count": len(arts),
            "artifacts": [],
        }
        for art in arts:
            zip_path = art.zip_path()
            if not zip_path.exists():
                continue
            zip_bytes = zip_path.read_bytes()
            entry_name = f"artifacts/{art.id}.zip"
            bundle.writestr(entry_name, zip_bytes)
            bundle_manifest["artifacts"].append({
                "id": art.id,
                "title": art.title,
                "kind": art.kind,
                "tags": art.tags,
                "entry": entry_name,
                "size_bytes": art.size_bytes,
            })
        bundle.writestr(
            "bundle-manifest.json",
            json.dumps(bundle_manifest, indent=2, sort_keys=True),
        )
        # Top-level README so unzipping the bundle in any tool produces
        # a self-explanatory layout
        readme = (
            f"# HOME Library Bundle\n\n"
            f"Exported: {bundle_manifest['exported_at']}\n"
            f"Artifact count: {len(arts)}\n\n"
            f"## Layout\n"
            f"- `bundle-manifest.json` — catalog of included artifacts\n"
            f"- `artifacts/<id>.zip` — one zip per artifact\n\n"
            f"Each artifact zip is portable and openable with any standard\n"
            f"zip tool. The manifest.json inside each artifact describes\n"
            f"its content; the content/ subdirectory has the actual payload.\n"
        )
        bundle.writestr("README.md", readme)

    filename = (
        f"home-library-bundle-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.zip"
    )
    return buf.getvalue(), filename


def import_bundle(bundle_bytes: bytes) -> dict:
    """home1e: round-trip pair to export_bundle.

    Accepts a bundle zip created by export_bundle. Extracts each inner
    artifact zip, re-ingests it as if newly received. Honors source_ref
    in manifests so re-importing a bundle is idempotent — artifacts
    already present (by source_ref) are skipped.

    For artifacts WITHOUT source_ref (most ingest origins), we use the
    original artifact id as the source_ref key on import so a second
    import of the same bundle deduplicates.

    Returns: {
        "ok": bool,
        "imported": [list of new artifact_ids],
        "skipped": [list of {"source_ref": ..., "reason": ...}],
        "failed": [list of {"entry": ..., "reason": ...}],
        "bundle_manifest": {...} | None,
    }
    """
    import io
    result = {
        "ok": False,
        "imported": [],
        "skipped": [],
        "failed": [],
        "bundle_manifest": None,
    }

    try:
        with zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as bundle:
            names = set(bundle.namelist())
            if "bundle-manifest.json" not in names:
                result["failed"].append({
                    "entry": "(bundle root)",
                    "reason": "missing bundle-manifest.json — not a valid HOME library bundle",
                })
                return result
            try:
                bundle_manifest = json.loads(
                    bundle.read("bundle-manifest.json").decode("utf-8")
                )
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                result["failed"].append({
                    "entry": "bundle-manifest.json",
                    "reason": f"unreadable: {e}",
                })
                return result
            result["bundle_manifest"] = bundle_manifest

            # Pre-compute existing source_refs once for fast dedupe
            existing = all_source_refs()

            for entry in bundle_manifest.get("artifacts", []):
                entry_name = entry.get("entry", "")
                if not entry_name or entry_name not in names:
                    result["failed"].append({
                        "entry": entry_name or "(unnamed)",
                        "reason": "entry not in bundle",
                    })
                    continue
                try:
                    inner_zip_bytes = bundle.read(entry_name)
                    # Parse inner manifest
                    with zipfile.ZipFile(io.BytesIO(inner_zip_bytes), "r") as inner:
                        if "manifest.json" not in inner.namelist():
                            result["failed"].append({
                                "entry": entry_name,
                                "reason": "inner zip missing manifest.json",
                            })
                            continue
                        inner_manifest = json.loads(
                            inner.read("manifest.json").decode("utf-8")
                        )
                        content_filename = inner_manifest.get("content_filename")
                        if not content_filename:
                            result["failed"].append({
                                "entry": entry_name,
                                "reason": "manifest has no content_filename",
                            })
                            continue
                        content_key = f"content/{content_filename}"
                        if content_key not in inner.namelist():
                            result["failed"].append({
                                "entry": entry_name,
                                "reason": f"content file {content_key} missing",
                            })
                            continue
                        content_bytes = inner.read(content_key)

                    # Idempotency: source_ref = manifest's source_ref OR
                    # the original artifact id (so the same bundle reimports
                    # cleanly without piling up duplicates).
                    src_ref = inner_manifest.get("source_ref") or (
                        f"bundle:{inner_manifest.get('id', entry_name)}"
                    )
                    if src_ref in existing:
                        result["skipped"].append({
                            "source_ref": src_ref,
                            "reason": "already in library",
                        })
                        continue

                    # Also check if the original artifact id is itself still
                    # in our library (handles the case where the bundle was
                    # exported from THIS library — originals have no
                    # source_ref but they are the same artifacts).
                    original_id = inner_manifest.get("id")
                    if original_id and get_artifact(original_id) is not None:
                        result["skipped"].append({
                            "source_ref": src_ref,
                            "reason": f"original artifact id {original_id} already in library",
                        })
                        continue

                    new_art = ingest_file(
                        file_bytes=content_bytes,
                        filename=content_filename,
                        title=inner_manifest.get("title") or Path(content_filename).stem,
                        kind=inner_manifest.get("kind"),
                        tags=inner_manifest.get("tags") or [],
                        origin="bundle_import",
                        source_ref=src_ref,
                    )
                    existing.add(src_ref)  # don't re-import within same bundle
                    result["imported"].append(new_art.id)
                except (zipfile.BadZipFile, json.JSONDecodeError,
                        KeyError, UnicodeDecodeError) as e:
                    result["failed"].append({
                        "entry": entry_name,
                        "reason": f"{type(e).__name__}: {e}",
                    })
                    continue

        result["ok"] = True
    except zipfile.BadZipFile:
        result["failed"].append({
            "entry": "(bundle)",
            "reason": "not a valid zip file",
        })
    return result



    """home1d: update the content file inside an artifact's zip.

    The working-document expansion path: extract → edit → re-zip becomes
    a single atomic operation. The zip is rewritten with the new content
    and an updated manifest.modified_at timestamp.

    Returns True on success, False if artifact not found.
    """
    art = get_artifact(artifact_id)
    if not art:
        return False

    zip_path = art.zip_path()
    if not zip_path.exists():
        return False

    # Read everything, update content + manifest, rewrite
    with zipfile.ZipFile(zip_path, "r") as zf:
        files = {name: zf.read(name) for name in zf.namelist()}

    try:
        manifest = json.loads(files["manifest.json"].decode("utf-8"))
    except (KeyError, json.JSONDecodeError):
        return False

    content_filename = manifest.get("content_filename")
    if not content_filename:
        return False

    content_key = f"content/{content_filename}"
    files[content_key] = new_content_bytes

    manifest["modified_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest["size_bytes"] = len(new_content_bytes)
    files["manifest.json"] = json.dumps(
        manifest, indent=2, sort_keys=True
    ).encode("utf-8")

    # Atomic: write to temp, rename
    tmp_path = zip_path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    tmp_path.replace(zip_path)

    # Update size in index
    new_size = zip_path.stat().st_size
    with connect() as conn:
        conn.execute(
            "UPDATE library_artifacts SET size_bytes = ? WHERE id = ?",
            (new_size, artifact_id),
        )
        conn.commit()

    return True



    """Return all distinct tags with usage counts, sorted by count desc."""
    counts: dict[str, int] = {}
    with connect() as conn:
        rows = conn.execute(
            "SELECT tags FROM library_artifacts WHERE tags != ''"
        ).fetchall()
    for row in rows:
        for t in row["tags"].split(","):
            t = t.strip()
            if t:
                counts[t] = counts.get(t, 0) + 1
    return sorted(counts.items(), key=lambda x: (-x[1], x[0]))




def delete_artifact(artifact_id: str) -> bool:
    """Delete an artifact's zip + index row.

    Returns True if deleted, False if not found.
    Caller is responsible for chain-emitting the deletion.
    """
    art = get_artifact(artifact_id)
    if not art:
        return False
    zip_path = art.zip_path()
    sig_path = art.sig_path()
    if zip_path.exists():
        zip_path.unlink()
    if sig_path.exists():
        sig_path.unlink()
    with connect() as conn:
        conn.execute("DELETE FROM library_artifacts WHERE id = ?", (artifact_id,))
        conn.commit()
    return True
