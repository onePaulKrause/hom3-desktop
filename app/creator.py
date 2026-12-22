"""
creator -- the Studio tab: your releases,
stamped in your logbook.

A release is a folder under data/creator/<id>/ holding release.json and the
files you added: your tracks, a cover, also a video, an image or text.
Nothing is uploaded anywhere; HOM3 only reads and writes that folder.

Stamp. HOM3 hashes every file (SHA-256) and writes ONE signed entry in your
logbook (kind creator_release/v1) with this device's signing key: the
release's title, artist and notes, and each file's name, kind, size and
SHA-256. The entry is chained after the key's previous entry and goes into
the next anchor batch like every other entry. Once stamped a release is
frozen: its files and words are what the entry says, and the release page
checks that again whenever you open it (the signature, the link to the
key's previous entry, every file against its fingerprint, the anchor).

Proof kit. One zip to post anywhere: the files, release.json (the signed
entry, exactly as signed, plus plain information), SHA256SUMS.txt, a
checker anyone can run with Python 3 alone (check_release.py, from
app/creator_check.py) and HOW_TO_CHECK.txt. It proves that these exact
files were signed by this key, in an entry that says when it was made. It
does not say who holds the key: that is for you to publish. Tamper-evident,
not tamper-proof.

Your releases also show in MUSIC: data/creator is one of the folders the
music library always reads (app/music.py), and a track with no tags of its
own takes the release's title and artist there.

Pure module: no FastAPI at import (app/creator_routes.py has the routes).
ASCII-only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

KIND = "creator_release/v1"
FORMAT = "hom3-creator-proof/1"
RELEASE_FILE = "release.json"
MAX_RELEASES = 500
MAX_FILES = 100
MAX_FILE_BYTES = 4 * 1024 * 1024 * 1024
MAX_RELEASE_BYTES = 16 * 1024 * 1024 * 1024
MAX_TITLE = 120
MAX_ARTIST = 120
MAX_NOTES = 4000
MAX_TEXT_SHOWN = 64 * 1024
GENESIS = "0" * 64

AUDIO = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
         ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav",
         ".weba": "audio/webm"}
VIDEO = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
         ".mov": "video/quicktime", ".mkv": "video/x-matroska"}
IMAGE = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
         ".webp": "image/webp", ".gif": "image/gif"}
TEXT = {".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
        ".pdf": "application/pdf"}
KINDS = {}
for _k, _m in (("audio", AUDIO), ("video", VIDEO), ("image", IMAGE), ("text", TEXT)):
    for _e in _m:
        KINDS[_e] = _k
MIME = dict(AUDIO, **VIDEO, **IMAGE, **TEXT)
# names the music library takes as a folder's cover picture: kept for the
# release's own cover (added as the cover), never for a file added as a file
COVER_STEMS = ("cover", "folder", "front", "album", "albumart", "albumartsmall")
COVER_TYPES = (".jpg", ".jpeg", ".png", ".webp")

_ID = re.compile(r"[0-9a-f]{12}")
_LOCK = threading.RLock()
_HASHES: dict = {}            # (path, size, mtime_ns) -> sha256: a file is re-read only once changed


class CreatorError(Exception):
    """A refusal with a plain reason and the HTTP status that fits it."""

    def __init__(self, code: int, message: str, **extra):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.extra = extra


# ------------------------------------------------------------- hooks
def root() -> Path:
    """data/creator (the music library's data folder, so tests that move one
    move both)."""
    from app import music
    return music._data_dir() / "creator"


def _connect():
    """A database connection with the logbook attached (a context manager)."""
    from app import db
    return db.connect()


def _signer():
    """The session signer (the device key, unlocked with the home PIN), or None."""
    from app import ops_chain
    return ops_chain._get_session_signer()


def _exif_note(path: str, name: str) -> str:
    """What an image would disclose in a proof kit (EXIF), in a few words."""
    try:
        from app.proof_export import _scan_exif_disclosure
    except Exception:
        return ""
    try:
        with open(path, "rb") as f:
            data = f.read(32 * 1024 * 1024)
        r = _scan_exif_disclosure(data, name) or {}
    except Exception:
        return ""
    if r.get("has_gps"):
        return ("carries GPS location (EXIF): anyone you give the proof kit can read where it "
                "was taken; a stamp keeps the file exactly as it is")
    if r.get("has_exif"):
        return "carries photo details (EXIF), such as when it was taken and the camera"
    return ""


# ------------------------------------------------------------- helpers
def _now() -> int:
    return int(time.time())


def _text(s, n: int, lines: bool = False) -> str:
    s = "" if s is None else str(s)
    if lines:
        s = s.replace("\r\n", "\n").replace("\r", "\n")
        s = "".join(ch for ch in s if ch == "\n" or ch == "\t" or (ch >= " " and ch != "\x7f"))
        s = re.sub(r"[ \t]+\n", "\n", s)
        s = re.sub(r"\n{3,}", "\n\n", s).strip()
    else:
        s = "".join(ch if (ch >= " " and ch != "\x7f") else " " for ch in s)
        s = re.sub(r"\s+", " ", s).strip()
    return s[:n]


def _utc(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _rdir(rid) -> Path:
    rid = str(rid or "")
    if not _ID.fullmatch(rid):
        raise CreatorError(404, "no such release")
    return root() / rid


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".release.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _clean_file(f) -> dict | None:
    if not isinstance(f, dict):
        return None
    name, sha = f.get("name"), f.get("sha256")
    if not (isinstance(name, str) and name and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
        return None
    ext = os.path.splitext(name)[1].lower()
    if ext not in KINDS or name != os.path.basename(name) or name.startswith("."):
        return None
    size = f.get("size")
    return {"name": name, "kind": KINDS[ext], "size": size if isinstance(size, int) and size >= 0 else 0,
            "sha256": sha, "added": f.get("added") if isinstance(f.get("added"), int) else 0,
            "note": _text(f.get("note"), 300)}


def _load(rid) -> dict:
    """The release as kept in release.json, tidied; CreatorError when there
    is none or it cannot be read (it is never rewritten then)."""
    d = _rdir(rid)
    try:
        with open(d / RELEASE_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise CreatorError(404, "no such release")
    except (OSError, ValueError):
        raise CreatorError(409, "this release's release.json cannot be read; HOM3 leaves it as it is")
    if not isinstance(raw, dict) or raw.get("id") != d.name:
        raise CreatorError(409, "this release's release.json cannot be read; HOM3 leaves it as it is")
    files = [x for x in (_clean_file(f) for f in raw.get("files") or []) if x]
    names = [f["name"] for f in files]
    stamp = raw.get("stamp") if isinstance(raw.get("stamp"), dict) else None
    if stamp is not None and not (isinstance(stamp.get("event"), str) and isinstance(stamp.get("entry"), int)):
        stamp = None
    cover = raw.get("cover") if raw.get("cover") in names else None
    return {"version": 1, "id": d.name,
            "title": _text(raw.get("title"), MAX_TITLE), "artist": _text(raw.get("artist"), MAX_ARTIST),
            "notes": _text(raw.get("notes"), MAX_NOTES, lines=True),
            "created": raw.get("created") if isinstance(raw.get("created"), int) else 0,
            "made_us": raw.get("made_us") if isinstance(raw.get("made_us"), int) else 0,
            "updated": raw.get("updated") if isinstance(raw.get("updated"), int) else 0,
            "files": files, "cover": cover, "stamp": stamp}


def _save(rel: dict) -> None:
    rel["updated"] = _now()
    _atomic_json(_rdir(rel["id"]) / RELEASE_FILE, rel)


def _draft(rid) -> dict:
    rel = _load(rid)
    if rel["stamp"]:
        raise CreatorError(409, "this release is stamped: its files and words are what the logbook entry "
                                "says, so they no longer change. Make a new release for a new version.")
    return rel


def sha256_file(path: str) -> str:
    st = os.stat(path)
    key = (os.path.normcase(os.path.realpath(path)), st.st_size, st.st_mtime_ns)
    with _LOCK:
        if key in _HASHES:
            return _HASHES[key]
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    out = h.hexdigest()
    with _LOCK:
        if len(_HASHES) > 4096:
            _HASHES.clear()
        _HASHES[key] = out
    return out


def remember_hash(path: str, sha: str) -> None:
    """A file that was just read and found to have this SHA-256 (then moved
    to `path` unchanged): sha256_file need not read it again."""
    try:
        st = os.stat(path)
    except OSError:
        return
    with _LOCK:
        _HASHES[(os.path.normcase(os.path.realpath(path)), st.st_size, st.st_mtime_ns)] = sha


def _music():
    try:
        from app import music
        return music
    except Exception:
        return None


def _index(path: str) -> str | None:
    m = _music()
    if m is None:
        return None
    try:
        return m.add_release_track(path)["id"]
    except Exception:
        return None


def _unindex(paths) -> None:
    m = _music()
    if m is not None:
        try:
            m.drop_from_index(paths)
        except Exception:
            pass


def _new_cover() -> None:
    """The release's cover was set, replaced or removed. The player shows it
    as its tracks' art: music forgets the covers it has read."""
    m = _music()
    if m is not None:
        try:
            m.forget_covers()
        except Exception:
            pass


def _track_id(path: str) -> str | None:
    m = _music()
    try:
        return m.track_id(path) if m else None
    except Exception:
        return None


# --------------------------------------------------------------- names
def safe_name(name, cover: bool = False) -> str:
    base = os.path.basename(str(name or "").replace("\\", "/"))
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "", base)
    base = re.sub(r"\s+", " ", base).strip(" .")
    stem, ext = os.path.splitext(base)
    ext = ext.lower()
    if ext not in KINDS:
        raise CreatorError(415, "Studio takes tracks (%s), video (%s), images (%s) and text (%s)" % (
            ", ".join(sorted(AUDIO)), ", ".join(sorted(VIDEO)), ", ".join(sorted(IMAGE)), ", ".join(sorted(TEXT))))
    if cover:
        if ext not in COVER_TYPES:                # what the music player shows as a folder's cover
            raise CreatorError(415, "a cover is a JPEG, PNG or WebP picture")
        return "cover" + ext
    stem = stem[:120].strip(" .") or "file"
    if stem.lower() in COVER_STEMS and ext in IMAGE:
        stem += " (image)"                        # the music library would take it for the cover
    if (stem + ext).lower() == RELEASE_FILE:
        stem += " (file)"
    return stem + ext


def _looks_right(kind: str, ext: str, head: bytes) -> bool:
    if kind == "audio":
        m = _music()
        if m is not None:
            return m._looks_like_audio(head)
        return True
    if kind == "video":
        if ext in (".webm", ".mkv"):
            return head[:4] == b"\x1aE\xdf\xa3"
        return head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")
    if kind == "image":
        return {".jpg": head[:3] == b"\xff\xd8\xff", ".jpeg": head[:3] == b"\xff\xd8\xff",
                ".png": head[:8] == b"\x89PNG\r\n\x1a\n", ".gif": head[:6] in (b"GIF87a", b"GIF89a"),
                ".webp": head[:4] == b"RIFF" and head[8:12] == b"WEBP"}.get(ext, False)
    if ext == ".pdf":
        return head[:5] == b"%PDF-"
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):        # UTF-16 text (Notepad's "Unicode")
        return True
    return b"\x00" not in head                    # plain text


# ------------------------------------------------------------ releases
def _rid_dirs():
    try:
        return sorted(p for p in root().iterdir() if p.is_dir() and _ID.fullmatch(p.name))
    except OSError:
        return []


def _summary(rel: dict) -> dict:
    d = _rdir(rel["id"])
    tracks = []
    for f in rel["files"]:
        if f["kind"] == "audio":
            tracks.append({"name": f["name"], "track": _track_id(str(d / f["name"]))})
    st = rel["stamp"]
    return {"id": rel["id"], "title": rel["title"], "artist": rel["artist"],
            "created": rel["created"], "made_us": rel["made_us"], "files": len(rel["files"]),
            "bytes": sum(f["size"] for f in rel["files"]), "tracks": tracks,
            "cover": bool(rel["cover"]), "stamped": bool(st),
            "signed": st.get("signed") if st else None, "entry": st.get("entry") if st else None}


def releases() -> dict:
    """Every release, newest first; one that cannot be read is counted, not shown."""
    out, damaged = [], 0
    for d in _rid_dirs():
        try:
            out.append(_summary(_load(d.name)))
        except CreatorError:
            damaged += 1
    out.sort(key=lambda r: (r["made_us"] or r["created"] * 1000000, r["id"]), reverse=True)
    return {"releases": out, "damaged": damaged}


def get(rid) -> dict:
    rel = _load(rid)
    d = _rdir(rid)
    files = []
    for f in rel["files"]:
        p = d / f["name"]
        x = dict(f, cover=(f["name"] == rel["cover"]), present=p.is_file())
        if f["kind"] == "audio":
            x["track"] = _track_id(str(p))
        files.append(x)
    m = _music()
    ids = [x["track"] for x in files if x.get("track")]
    if m is not None and ids:
        try:
            meta = m.public_by_ids(ids)
        except Exception:
            meta = {}
        for x in files:
            if x.get("track"):
                x["meta"] = meta.get(x["track"])         # title, artist, length... as MUSIC shows them
    out = dict(rel, files=files)
    out["bytes"] = sum(f["size"] for f in rel["files"])
    if rel["stamp"]:
        out["stamp"] = dict(rel["stamp"], signed_utc=_utc(rel["stamp"].get("signed")))
    return out


def create(title, artist="") -> dict:
    title = _text(title, MAX_TITLE)
    if not title:
        raise CreatorError(400, "give the release a title")
    with _LOCK:
        if len(_rid_dirs()) >= MAX_RELEASES:
            raise CreatorError(409, "up to %d releases" % MAX_RELEASES)
        while True:
            rid = secrets.token_hex(6)
            if not (root() / rid).exists():
                break
        (root() / rid).mkdir(parents=True)
        now = _now()
        rel = {"version": 1, "id": rid, "title": title, "artist": _text(artist, MAX_ARTIST),
               "notes": "", "created": now, "made_us": int(time.time() * 1000000), "updated": now,
               "files": [], "cover": None, "stamp": None}
        _save(rel)
    return get(rid)


def update(rid, title=None, artist=None, notes=None) -> dict:
    with _LOCK:
        rel = _draft(rid)
        if title is not None:
            t = _text(title, MAX_TITLE)
            if not t:
                raise CreatorError(400, "a release needs a title")
            rel["title"] = t
        if artist is not None:
            rel["artist"] = _text(artist, MAX_ARTIST)
        if notes is not None:
            rel["notes"] = _text(notes, MAX_NOTES, lines=True)
        _save(rel)
    if title is not None or artist is not None:
        _reindex(rid)
    return get(rid)


def _reindex(rid) -> None:
    """The release's tracks take its new title/artist where they have no tags."""
    try:
        rel = _load(rid)
    except CreatorError:
        return
    d = _rdir(rid)
    for f in rel["files"]:
        if f["kind"] == "audio" and (d / f["name"]).is_file():
            _index(str(d / f["name"]))


def delete(rid) -> None:
    """Remove a release and its files from HOM3 (its logbook entry, if it was
    stamped, stays: entries are never deleted)."""
    d = _rdir(rid)
    with _LOCK:
        if not d.is_dir():
            raise CreatorError(404, "no such release")
        real = os.path.realpath(str(d))
        base = os.path.realpath(str(root()))
        if os.path.dirname(real) != base:
            raise CreatorError(409, "that folder is not where HOM3 keeps releases; left as it is")
        # the files first, release.json last: a file in use (Windows will not
        # delete a file that is being played) leaves the release in place
        gone, busy = [], []
        for p in sorted(d.iterdir()):
            if p.is_file() and p.name != RELEASE_FILE:
                try:
                    p.unlink()
                    gone.append(str(p))
                except FileNotFoundError:
                    gone.append(str(p))
                except OSError:
                    busy.append(p.name)
        if busy:
            _unindex(gone)
            raise CreatorError(409, "in use, so the release stays (with the rest removed): %s. Stop what is "
                                    "playing or showing it, then remove the release again." % ", ".join(busy[:5]))
        shutil.rmtree(real)
    _unindex(gone)


def remove_file(rid, name) -> dict:
    with _LOCK:
        rel = _draft(rid)
        hit = [f for f in rel["files"] if f["name"] == name]
        if not hit:
            raise CreatorError(404, "that file is not in this release")
        p = _rdir(rid) / name
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            raise CreatorError(409, "%s is in use (playing or showing?); stop it, then remove it again" % name)
        rel["files"] = [f for f in rel["files"] if f["name"] != name]
        was_cover = rel["cover"] == name
        if was_cover:
            rel["cover"] = None
        _save(rel)
    _unindex([str(p)])
    if was_cover:
        _new_cover()
    return get(rid)


def move_file(rid, name, to) -> dict:
    with _LOCK:
        rel = _draft(rid)
        names = [f["name"] for f in rel["files"]]
        if name not in names:
            raise CreatorError(404, "that file is not in this release")
        try:
            to = int(to)
        except (TypeError, ValueError):
            raise CreatorError(400, "to: a place in the list")
        i = names.index(name)
        to = max(0, min(to, len(names) - 1))
        f = rel["files"].pop(i)
        rel["files"].insert(to, f)
        _save(rel)
    return get(rid)


def file_path(rid, name) -> tuple:
    """(path, kind, content type) of one file of a release, by its name in
    the release (never a path from outside)."""
    rel = _load(rid)
    for f in rel["files"]:
        if f["name"] == name:
            p = _rdir(rid) / f["name"]
            if not p.is_file():
                raise CreatorError(404, "that file is gone from the release's folder")
            return str(p), f["kind"], MIME[os.path.splitext(f["name"])[1].lower()]
    raise CreatorError(404, "that file is not in this release")


def cover_path(rid) -> tuple:
    rel = _load(rid)
    if not rel["cover"]:
        raise CreatorError(404, "no cover")
    return file_path(rid, rel["cover"])


def text_of(rid, name) -> dict:
    """A text file's words, to show on the page (the first 64 KB)."""
    path, kind, ctype = file_path(rid, name)
    if kind != "text" or not name.lower().endswith((".txt", ".md")):
        raise CreatorError(415, "only .txt and .md are shown as text")
    return words_of(path)


def words_of(path: str) -> dict:
    """The first 64 KB of a text file, decoded (UTF-8, UTF-16 with a mark, or
    Windows-1252)."""
    with open(path, "rb") as f:
        raw = f.read(MAX_TEXT_SHOWN + 1)
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        s = raw[:MAX_TEXT_SHOWN - (MAX_TEXT_SHOWN % 2)].decode("utf-16", "replace")
    else:
        try:
            s = raw[:MAX_TEXT_SHOWN].decode("utf-8-sig")
        except UnicodeDecodeError:
            s = raw[:MAX_TEXT_SHOWN].decode("cp1252", "replace")
    return {"text": s, "more": len(raw) > MAX_TEXT_SHOWN}


class Upload:
    """One file arriving from the browser for a draft release: written straight
    to disk next to the release, hashed as it arrives, kept only when whole."""

    def __init__(self, rid, name, cover: bool = False):
        rel = _draft(rid)
        self.rid = rel["id"]
        self.cover = bool(cover)
        self.name = safe_name(name, self.cover)
        self.ext = os.path.splitext(self.name)[1].lower()
        self.kind = KINDS[self.ext]
        if not self.cover and len(rel["files"]) >= MAX_FILES:
            raise CreatorError(409, "a release holds up to %d files" % MAX_FILES)
        self.dir = _rdir(self.rid)
        self.tmp = self.dir / (".%s.part" % secrets.token_hex(6))
        self.f = open(self.tmp, "wb")
        self.h = hashlib.sha256()
        self.n = 0
        self.head = b""

    def write(self, chunk: bytes) -> None:
        self.n += len(chunk)
        if self.n > MAX_FILE_BYTES:
            self.abort()
            raise CreatorError(413, "a single file can be up to 4 GB")
        if len(self.head) < 64:
            self.head += chunk[:64 - len(self.head)]
        self.h.update(chunk)
        self.f.write(chunk)

    def abort(self) -> None:
        try:
            self.f.close()
        finally:
            try:
                self.tmp.unlink()
            except OSError:
                pass

    def finish(self) -> dict:
        self.f.close()
        if self.n == 0 or not _looks_right(self.kind, self.ext, self.head):
            self.abort()
            raise CreatorError(415, "that file does not look like %s (nothing was kept)" % (
                {"audio": "a track", "video": "a video", "image": "a picture"}.get(self.kind, "text")
                if self.ext != ".pdf" else "a PDF"))
        sha = self.h.hexdigest()
        old_cover = None
        with _LOCK:
            try:
                rel = _draft(self.rid)
            except CreatorError:
                self.abort()
                raise
            total = sum(f["size"] for f in rel["files"] if not (self.cover and f["name"] == rel["cover"]))
            if total + self.n > MAX_RELEASE_BYTES:
                self.abort()
                raise CreatorError(413, "a release holds up to 16 GB")
            taken = {f["name"].lower() for f in rel["files"]}
            if self.cover:
                old_cover = rel["cover"]
                if old_cover:
                    rel["files"] = [f for f in rel["files"] if f["name"] != old_cover]
                    taken.discard(old_cover.lower())
                name = self.name
                if name.lower() in taken:             # a file added as a file under this name earlier
                    name = "cover (release)" + self.ext
            else:
                stem, ext = os.path.splitext(self.name)
                name, k = self.name, 2
                while name.lower() in taken:
                    name, k = "%s (%d)%s" % (stem, k, ext), k + 1
            dest = self.dir / name
            try:
                os.replace(self.tmp, dest)
            except OSError:
                self.abort()
                raise CreatorError(409, "%s is in use (being shown?); try again in a moment" % name)
            if old_cover and old_cover != name:
                try:
                    (self.dir / old_cover).unlink()
                except OSError:
                    pass                                 # left on disk; no longer part of the release
            entry = {"name": name, "kind": self.kind, "size": self.n, "sha256": sha, "added": _now(),
                     "note": _exif_note(str(dest), name) if self.kind == "image" else ""}
            if self.cover:
                rel["files"].insert(0, entry)
                rel["cover"] = name
            else:
                rel["files"].append(entry)
            _save(rel)
        if old_cover and old_cover != name:
            _unindex([str(self.dir / old_cover)])
        if self.cover:
            _new_cover()
        if self.kind == "audio":
            _index(str(dest))
        return get(self.rid)


# --------------------------------------------------------------- stamp
def _payload(rel: dict) -> dict:
    return {"release": rel["id"], "title": rel["title"], "artist": rel["artist"], "notes": rel["notes"],
            "cover": rel["cover"],
            "files": [{"name": f["name"], "kind": f["kind"], "bytes": f["size"], "sha256": f["sha256"]}
                      for f in rel["files"]]}


def _row(conn, event_id_or_cid):
    q = ("SELECT id, ts, kind, payload_json, signer, prev_hash, signature, anchor_batch_id, "
         "client_event_id, timestamp_unix_seconds FROM logbook.logbook_events WHERE ")
    if isinstance(event_id_or_cid, int):
        return conn.execute(q + "id = ?", (event_id_or_cid,)).fetchone()
    return conn.execute(q + "client_event_id = ?", (event_id_or_cid,)).fetchone()


def _envelope(row, with_sig: bool = True) -> dict:
    return {"client_event_id": row["client_event_id"], "kind": row["kind"],
            "payload": json.loads(row["payload_json"]), "prev_hash": row["prev_hash"],
            "signer_pubkey": row["signer"], "timestamp_unix_seconds": row["timestamp_unix_seconds"],
            "signature": row["signature"] if with_sig else ""}


def _entry_hash(row) -> str:
    from app.canonical import canonicalize
    return hashlib.sha256(canonicalize(_envelope(row))).hexdigest()


def stamp(rid) -> dict:
    """Hash every file again and write the one signed logbook entry."""
    signer = _signer()
    if signer is None:
        raise CreatorError(423, "your signing key is locked: unlock it with its PIN to stamp", locked=True)
    rel = _draft(rid)
    if not rel["files"]:
        raise CreatorError(400, "add at least one file before you stamp")
    d = _rdir(rid)
    for f in rel["files"]:
        p = d / f["name"]
        if not p.is_file():
            raise CreatorError(409, "%s is missing from the release's folder; remove it or add it again" % f["name"])
        if os.path.getsize(p) != f["size"] or sha256_file(str(p)) != f["sha256"]:
            raise CreatorError(409, "%s changed on disk after you added it; remove it and add it again" % f["name"])
    payload = _payload(rel)
    from app.canonical import canonicalize
    cid = "creator-%s-%s" % (rel["id"], hashlib.sha256(canonicalize(payload)).hexdigest()[:20])
    from app import logbook
    try:
        with _connect() as conn:
            eid = logbook.emit(conn, KIND, payload, signer, client_event_id=cid)
            conn.commit()
            row = _row(conn, cid)
    except CreatorError:
        raise
    except Exception as e:
        raise CreatorError(500, "the logbook did not take the entry (%s); nothing was stamped" % _text(e, 160))
    if row is None or row["id"] != eid:
        raise CreatorError(500, "the logbook entry could not be read back; nothing was stamped")
    with _LOCK:
        rel2 = _load(rid)
        if not rel2["stamp"]:
            if _payload(rel2) != payload:
                raise CreatorError(409, "the release changed while it was being stamped; stamp it again")
            rel2["stamp"] = {"entry": int(row["id"]), "event": cid, "signed": int(row["timestamp_unix_seconds"]),
                             "key": row["signer"], "key_name": _text(getattr(signer, "name", ""), 80)}
            _save(rel2)
    return get(rid)


# --------------------------------------------------------------- check
def _anchor(conn, row) -> dict:
    bid = row["anchor_batch_id"]
    if bid is None:
        return {"state": "waiting", "batch": None,
                "text": "Waiting for the next anchor batch. HOM3 makes one when 10 entries are waiting "
                        "or the oldest has waited an hour, and sends it to OpenTimestamps."}
    b = conn.execute("SELECT id, submitted_ts, calendar_urls, merkle_root, event_count, receipt_blob, "
                     "confirmed_ts, bitcoin_height FROM logbook.logbook_anchors WHERE id = ?", (bid,)).fetchone()
    if b is None:
        return {"state": "missing", "batch": bid, "text": "The entry names anchor batch %s, which the logbook "
                                                         "does not have." % bid}
    from app import anchors
    rows = conn.execute("SELECT id, signature FROM logbook.logbook_events WHERE anchor_batch_id = ? "
                        "ORDER BY id ASC", (bid,)).fetchall()
    leaves = [hashlib.sha256(bytes.fromhex(r["signature"])).hexdigest() for r in rows]
    ids = [r["id"] for r in rows]
    # The path is made in the batch's own tree: RFC 6962, or
    # the older Bitcoin-style tree for an older batch (app/merkle6962.py)
    from app import merkle6962
    tree = merkle6962.version(conn, bid)
    proof, in_root, place = None, False, {}
    if row["id"] in ids:
        i = ids.index(row["id"])
        p = merkle6962.proof_hex(leaves, i, tree)
        proof = p["steps"]
        in_root = merkle6962.verify_hex(leaves[i], p, b["merkle_root"])
        if tree != merkle6962.V1:
            place = {"leaf_index": i, "tree_size": len(leaves)}
    out = {"batch": bid, "merkle_root": b["merkle_root"], "made": b["submitted_ts"], "in_root": in_root,
           "merkle_tree": tree, **place,
           "leaf": hashlib.sha256(bytes.fromhex(row["signature"])).hexdigest(), "proof": proof,
           "calendars": [], "bitcoin_height": b["bitcoin_height"], "confirmed": b["confirmed_ts"]}
    sent = []
    if b["receipt_blob"] is not None:
        try:
            rec = json.loads(bytes(b["receipt_blob"]).decode("utf-8") if not isinstance(b["receipt_blob"], str)
                             else b["receipt_blob"])
            for url, r in (rec.items() if isinstance(rec, dict) else []):
                status = r.get("status") if isinstance(r, dict) else str(r)
                out["calendars"].append({"url": _text(url, 120), "status": _text(status, 40)})
                if status == "submitted":
                    sent.append(url)
        except (ValueError, TypeError, AttributeError):
            pass
    parts = None
    try:                                 # What the calendars' proofs say (app/anchor_proofs.py)
        from app import anchor_proofs
        parts = anchor_proofs.proof_parts(conn, bid)
    except Exception:
        parts = None
    if not in_root:
        out.update(state="mismatch", text="This entry is not where batch %s says it is: the batch's "
                                          "fingerprint (Merkle root) does not cover it." % bid)
    elif parts is not None:
        # checked: a Bitcoin block HOM3 has checked; bitcoin: a block the proof names;
        # sent: held by calendars; queued: no answer that can be completed, to be sent again
        state = {"checked": "checked", "bitcoin": "bitcoin", "waiting": "sent"}.get(parts["state"], "queued")
        out.update(state=state, text=parts["text"], block_height=parts["block_height"], ots_hex=parts["ots_hex"],
                   bitcoin={"proofs": parts["proofs"], "waiting": parts["waiting"], "blocks": parts["blocks"]})
        blk = parts["blocks"].get(str(parts["block_height"])) if parts["block_height"] else None
        if blk:
            out["block"] = {"height": parts["block_height"], "hash": blk["hash"], "time": blk["time"],
                            "time_utc": blk["time_utc"], "checked_utc": blk["checked_utc"],
                            "sources": blk["sources"]}
    elif b["bitcoin_height"]:
        out.update(state="confirmed", text="In batch %s, confirmed in Bitcoin block %s." % (bid, b["bitcoin_height"]))
    elif sent:
        out.update(state="sent", text="In batch %s, sent to %d of %d OpenTimestamps calendars on %s. They put "
                                      "batches into Bitcoin; HOM3 does not record that confirmation yet." % (
                                          bid, len(sent), len(out["calendars"]), b["submitted_ts"]))
    elif out["calendars"]:
        out.update(state="refused", text="In batch %s (made %s); the calendars did not take it (%s)." % (
            bid, b["submitted_ts"], ", ".join(sorted({c["status"] for c in out["calendars"]}))))
    else:
        out.update(state="made", text="In batch %s (made %s); not sent to the calendars yet (offline, or "
                                      "airgap on)." % (bid, b["submitted_ts"]))
    return out


def check(rid) -> dict:
    """Everything the release page shows about the stamp, checked now."""
    rel = _load(rid)
    d = _rdir(rid)
    files = []
    for f in rel["files"]:
        p = d / f["name"]
        if not p.is_file():
            files.append({"name": f["name"], "state": "missing"})
            continue
        now = sha256_file(str(p))
        files.append({"name": f["name"], "state": "matches" if now == f["sha256"] else "changed",
                      "sha256_now": now})
    out = {"id": rel["id"], "stamped": bool(rel["stamp"]), "files": files,
           "files_ok": all(x["state"] == "matches" for x in files)}
    if not rel["stamp"]:
        return out
    from app import logbook
    with _connect() as conn:
        row = _row(conn, rel["stamp"]["event"])
        if row is None:
            out["entry"] = None
            out["signature"] = {"ok": False, "why": "your logbook has no entry for this stamp (was the logbook "
                                                    "replaced or restored from an older copy?)"}
            return out
        ok, why = logbook.verify_event(conn, row["id"])
        payload = json.loads(row["payload_json"])
        mine = {k: v for k, v in payload.items() if not k.startswith("_")}
        out["entry"] = {"number": row["id"], "signed": row["timestamp_unix_seconds"],
                        "signed_utc": _utc(row["timestamp_unix_seconds"]), "key": row["signer"],
                        "key_name": rel["stamp"].get("key_name", ""), "prev_hash": row["prev_hash"],
                        "entry_sha256": _entry_hash(row), "kind": row["kind"],
                        "same_as_release": mine == _payload(rel) and row["kind"] == KIND}
        # An entry of a key that signs with ML-DSA-87 too carries that
        # signature, and verify_event above has checked it (app/pq_sign.py).
        # The key's pq-key/v1 entry, which carries its ML-DSA-87 public key,
        # must check out as well: a kit hands it on with the stamp.
        from app import pq_sign
        pq = pq_sign.export_block(conn, row["id"], row["signer"])
        if pq and ok:
            kok, kwhy = logbook.verify_event(conn, pq["key_entry_number"])
            if not kok:
                ok, why = False, ("this key's post-quantum key entry (no. %s) does not check out: %s"
                                  % (pq["key_entry_number"], kwhy))
        out["signature"] = {"ok": bool(ok), "why": "" if ok else why,
                            "with": "Ed25519 and ML-DSA-87" if pq else "Ed25519"}
        out["post_quantum"] = {"alg": pq["alg"], "fingerprint": pq["fingerprint"]} if pq else None
        # The root that certifies this key, when its key entry names one.
        # verify_event of the key entry (above) has checked the certificate.
        cert = pq.get("root_certificate") if pq else None
        if cert and ok:
            from app import root_sign
            out["post_quantum"]["root"] = root_sign.root_identity_of(cert)
            out["post_quantum"]["root_algs"] = root_sign.TEXT
        # the link to the key's previous entry, and the next entry's link to this one
        prev = conn.execute("SELECT id, ts, kind, payload_json, signer, prev_hash, signature, anchor_batch_id, "
                            "client_event_id, timestamp_unix_seconds FROM logbook.logbook_events "
                            "WHERE signer = ? AND id < ? ORDER BY id DESC LIMIT 1",
                            (row["signer"], row["id"])).fetchone()
        if prev is None:
            out["chain"] = {"ok": row["prev_hash"] == GENESIS, "prev": None,
                            "text": "the first entry of this key" if row["prev_hash"] == GENESIS
                            else "links to an entry this logbook does not have"}
        else:
            try:
                good = _entry_hash(prev) == row["prev_hash"]
                text = ("links to entry no. %s, the key's entry before it" % prev["id"]) if good else \
                       ("does not link to entry no. %s, the key's entry before it" % prev["id"])
            except Exception:
                good, text = None, "entry no. %s is in an older format; the link was not checked" % prev["id"]
            out["chain"] = {"ok": good, "prev": prev["id"], "text": text}
        nxt = conn.execute("SELECT id FROM logbook.logbook_events WHERE signer = ? AND prev_hash = ? "
                           "ORDER BY id ASC LIMIT 1", (row["signer"], out["entry"]["entry_sha256"])).fetchone()
        out["chain"]["next"] = nxt["id"] if nxt is not None else None
        out["anchor"] = _anchor(conn, row)
    return out


# ----------------------------------------------------------- proof kit
def _ascii_name(s: str, n: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9 ._()&+,'-]", "", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:n].strip(" .")


def _how_to(rel: dict, chk: dict, stamp_info: dict) -> str:
    e = chk["entry"]
    a = chk.get("anchor") or {}
    done = (a.get("bitcoin") or {}).get("proofs") or []
    blocks = (a.get("bitcoin") or {}).get("blocks") or {}
    by_then = ""
    if a.get("state") == "waiting" or not a:
        anchor = ("When this kit was made, the entry was still waiting for HOM3's next anchor batch\n"
                  "(OpenTimestamps). A kit made later carries the batch record.")
    elif not done:
        anchor = ("HOM3 put the entry into anchor batch %s. release.json > anchor holds the batch's\n"
                  "Merkle root and this entry's path to it; check_release.py checks that path. The\n"
                  "root goes to OpenTimestamps calendars, which put batches into Bitcoin; when this\n"
                  "kit was made no calendar's proof had reached a block yet. A kit made later\n"
                  "carries that proof. What HOM3 recorded: %s" % (a.get("batch"), a.get("text", "")))
    else:
        first = done[0]
        h = first["block_height"]
        blk = blocks.get(str(h))
        anchor = ("HOM3 put the entry into anchor batch %s and sent the batch's Merkle root to\n"
                  "OpenTimestamps calendars. A calendar's proof ties that root to Bitcoin block %s.\n"
                  "release.json > anchor holds this entry's path to the root and the proof's steps\n"
                  "from the root to the block's Merkle root; check_release.py takes them all.\n"
                  % (a.get("batch"), h))
        if blk:
            anchor += ("The block's 80-byte header is in the kit too: the checker checks its proof-of-work\n"
                       "at Bitcoin's difficulty and prints the block's hash and time.\n"
                       "  block %s, hash %s\n  mined %s\n"
                       "To be certain it is the real block, compare that hash at that height in any\n"
                       "block explorer or your own node." % (h, blk["hash"], blk["time_utc"]))
            by_then = "Bitcoin block %s, mined %s" % (h, blk["time_utc"])
        else:
            anchor += ("Look block %s up in any block explorer or your own node: its Merkle root must be\n"
                       "  %s\nThe block's time is then the latest this entry can have been made."
                       % (h, first["block_merkle_root"]))
            by_then = "Bitcoin block %s" % h
        if first.get("sent_again"):
            anchor += ("\nNote: this batch's root was sent to the calendars again on %s (their first\n"
                       "answers had not been kept whole), so the Bitcoin date counts from then."
                       % first.get("sent_utc"))
        anchor += ("\nanchor.ots is the same proof as a standard OpenTimestamps file for the batch's\n"
                   "Merkle root; OpenTimestamps tools read it.")
    title = rel["title"] + ((" by " + rel["artist"]) if rel["artist"] else "")
    lines = [
        "HOW TO CHECK THIS RELEASE",
        "=========================",
        "",
        title,
        "Stamped in HOM3 Studio: logbook entry no. %s, %s." % (e["number"], e["signed_utc"]),
        "",
        "WHAT THIS KIT PROVES",
        "--------------------",
        "- The files in files/ are exactly the files named in a signed logbook entry:",
        "  the same bytes, because their SHA-256 fingerprints match.",
        "- The entry was signed with the key below. Nobody can make that signature",
        "  without the key, and changing any file, the title, the artist, the notes",
        "  or the date in the entry breaks the check. Tamper-evident, not tamper-proof.",
    ] + (["- It is signed twice: with Ed25519 and with ML-DSA-87, a post-quantum",
          "  signature (NIST FIPS 204). Both must check, and the checker checks both."]
         if chk.get("post_quantum") else []) + (
         ["- The key belongs to the root named below: a certificate from that root, made",
          "  from the maker's 24 words, names this key, and carries three signatures",
          "  (Ed25519, ML-DSA-87 and SLH-DSA-SHA2-256s). The checker checks all three."]
         if (chk.get("post_quantum") or {}).get("root") else []) + [
        "- The date in the entry is the one the signing device recorded.",
    ] + (["- The entry existed no later than %s. That does not depend on the" % by_then,
          "  signing device's clock: it follows from the anchor (see THE ANCHOR below)."] if by_then else []) + [
        "",
        "LOOK AT IT",
        "----------",
        "Open index.html in any browser: the cover, the tracks with a player, the notes",
        "and the stamp. It loads nothing from the internet. It is a convenience made by",
        "HOM3 Studio and is not signed; what the stamp covers are the files in files/.",
        "",
        "WHAT IT DOES NOT PROVE",
        "----------------------",
    ] + (["- Who holds the root. The maker should publish the root identity below",
          "  somewhere that is clearly theirs (their site, their profiles), so anyone",
          "  can match it. One root stands for every device key made from the same",
          "  24 words, so it is published once.",
          "- That the root still stands by this key today. A certificate has no end",
          "  date and cannot be taken back."]
         if (chk.get("post_quantum") or {}).get("root") else
         ["- Who holds the key. The maker should publish the key and the identity",
          "  below somewhere that is clearly theirs (their site, their profiles), so",
          "  anyone can match them."]
         if chk.get("post_quantum") else
         ["- Who holds the key. The maker should publish the key below somewhere that",
          "  is clearly theirs (their site, their profiles), so anyone can match it."]) + [
        "- That nobody made the same thing earlier. It shows what this key signed,",
        "  and when the entry says it was signed.",
        "",
        "CHECK IT (any computer with Python 3, nothing to install)",
        "----------------------------------------------------------",
        "  python3 check_release.py        (Windows: py check_release.py)",
        "It checks the signature, every file, and the anchor as far as the kit carries it",
        "(the path to the batch, the steps to the Bitcoin block, the block's header), and",
        "says OK or exactly what does not match.",
        "",
        "CHECK IT BY HAND",
        "----------------",
        "1. Fingerprints. Linux: sha256sum -c SHA256SUMS.txt   macOS: shasum -a 256 -c",
        "   SHA256SUMS.txt   Windows: certutil -hashfile \"files\\NAME\" SHA256",
        "   Each must equal the sha256 for that file in release.json > entry > payload",
        "   > files (SHA256SUMS.txt is a copy for these tools; the entry is what is",
        "   signed).",
        "2. Signature: Ed25519, with the public key below. The signed bytes are the",
        "   \"entry\" object in release.json with its \"signature\" set to \"\" (empty),",
        "   written as canonical JSON: keys sorted, no spaces, UTF-8, integers only",
        "   (RFC 8785 style). The signature is entry.signature (hex).",
    ] + (["   The second signature: ML-DSA-87 (FIPS 204, empty context) over the bytes",
          "   \"HOM3 logbook entry pq v1\" and a newline, followed by the same \"entry\"",
          "   object in the same canonical JSON, this time WITH its signature. It is",
          "   post_quantum.signature in release.json (base64). The ML-DSA-87 public key",
          "   is post_quantum.key_entry.payload.pub (base64); key_entry is a logbook",
          "   entry of the same key, signed both ways like this one."]
         if chk.get("post_quantum") else []) + (
         ["   The root's certificate: post_quantum.root_certificate. Its SHA-256 (as",
          "   canonical JSON) is key_entry.payload.root_cert_sha256. Its \"statement\"",
          "   names the root's three public keys, the root identity and this key. Each",
          "   root key signs the bytes \"HOM3 device certificate v1\" and a newline,",
          "   followed by the statement as canonical JSON: Ed25519; ML-DSA-87 (FIPS 204)",
          "   and SLH-DSA-SHA2-256s (FIPS 205), both with an empty context."]
         if (chk.get("post_quantum") or {}).get("root") else []) + [
        "",
        "THE KEY",
        "-------",
        "Public key (Ed25519, hex): %s" % e["key"],
    ] + (["Identity (SHA-256 over both public keys): %s" % chk["post_quantum"]["fingerprint"],
          "  Forging Ed25519 alone is not enough to make a kit with this identity.",
          "  Match it against the one the maker published."]
         if chk.get("post_quantum") else []) + (
         ["Root identity (SHA-256 over the root's three public keys):",
          "  %s" % chk["post_quantum"]["root"],
          "  The root is made from the maker's 24 words and certifies each device key",
          "  made from them. Match it against the one the maker published."]
         if (chk.get("post_quantum") or {}).get("root") else []) + [
        "Name of the key on the signing device: %s" % (stamp_info.get("key_name") or "-"),
        "",
        "THE ANCHOR",
        "----------",
        anchor,
        "",
        "Made by HOM3 Studio. Nothing in this kit was sent anywhere by HOM3.",
        ""]
    return "\n".join(lines)


_PAGE_CSS = """
:root{color-scheme:dark light}
*{box-sizing:border-box}
body{margin:0;background:#0f1114;color:#e6e8eb;font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:860px;margin:0 auto;padding:28px 16px 64px}
.top{display:flex;flex-wrap:wrap;gap:22px;align-items:flex-end}
.cover{width:220px;height:220px;object-fit:cover;border-radius:8px;background:#1b1f24}
h1{margin:0;font-size:32px;line-height:1.15;word-break:break-word}
.by{font-size:18px;opacity:.8}
.stamp{display:inline-block;margin-top:12px;padding:3px 11px;border:1px solid #3a7;border-radius:13px;color:#6c9;font-size:13px}
h2{margin:34px 0 10px;font-size:13px;letter-spacing:2px;text-transform:uppercase;opacity:.7}
audio,video{width:100%;margin:4px 0 10px}
ol.tracks{list-style:none;margin:0;padding:0;counter-reset:t}
ol.tracks li{display:flex;align-items:center;gap:10px;padding:6px 8px;border-radius:6px;counter-increment:t}
ol.tracks li::before{content:counter(t);width:22px;text-align:right;opacity:.55;font-variant-numeric:tabular-nums}
ol.tracks li.on{background:rgba(60,170,120,.16)}
button.t{flex:1;min-width:0;text-align:left;background:none;border:0;color:inherit;font:inherit;cursor:pointer;padding:6px 0;word-break:break-word}
button.t:hover{text-decoration:underline}
.d{opacity:.6;font-variant-numeric:tabular-nums}
a{color:#6c9}
.pics{display:flex;flex-wrap:wrap;gap:10px}
.pics img{width:150px;height:150px;object-fit:cover;border-radius:6px;background:#1b1f24}
pre{margin:0;white-space:pre-wrap;word-break:break-word;font:inherit}
details{margin:6px 0;padding:8px 12px;border:1px solid rgba(128,128,128,.35);border-radius:6px}
summary{cursor:pointer}
details pre{margin-top:8px}
table{width:100%;border-collapse:collapse;font-size:14px}
td{padding:6px 8px;border-bottom:1px solid rgba(128,128,128,.25);vertical-align:top}
td.k{width:150px;opacity:.7;white-space:nowrap}
code{font:12px ui-monospace,SFMono-Regular,Consolas,monospace;word-break:break-all}
.foot{margin-top:34px;font-size:13px;opacity:.65}
@media (prefers-color-scheme: light){body{background:#f7f8f9;color:#15181c}.cover,.pics img{background:#e3e6ea}.stamp{color:#17794a;border-color:#17794a}a{color:#17794a}ol.tracks li.on{background:rgba(23,121,74,.12)}}
@media (max-width:560px){.cover{width:100%;height:auto;aspect-ratio:1}h1{font-size:26px}td.k{width:auto;white-space:normal}}
"""

_PAGE_JS = """(function(){var a=document.getElementById("player");if(!a){return;}
var b=[].slice.call(document.querySelectorAll("button.t")),cur=-1;
function play(i){if(i<0||i>=b.length){return;}cur=i;
b.forEach(function(x,k){x.parentNode.className=k===i?"on":"";});
a.src=b[i].getAttribute("data-src");var p=a.play();if(p&&p.catch){p.catch(function(){});}}
b.forEach(function(x,i){x.addEventListener("click",function(){play(i);});});
a.addEventListener("ended",function(){play(cur+1);});})();"""

MAX_PAGE_TEXT = 200 * 1024               # words of one text file shown on the kit's page


def _album_page(rel: dict, chk: dict, d: Path) -> bytes:
    """index.html for the proof kit: the release as a page anyone can open --
    the cover, the tracks with a player, video, pictures, the words, the
    notes and what the stamp says. One file, no network, plain ASCII (every
    other character is written as a character reference). Every word that
    came from the release is escaped. The page is a convenience: it is not
    signed and checks nothing, and it says so."""
    import html
    from urllib.parse import quote

    def h(x) -> str:
        return html.escape(str(x), quote=True)

    def src(name) -> str:
        return "files/" + quote(name, safe="")

    def clock(sec) -> str:
        try:
            sec = int(sec)
        except (TypeError, ValueError):
            return ""
        return "%d:%02d" % (sec // 60, sec % 60) if sec > 0 else ""

    def size(n) -> str:
        n = int(n)
        for unit, div in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
            if n >= div:
                return ("%.1f %s" % (n / div, unit)).replace(".0 ", " ")
        return "%d bytes" % n

    meta = {}
    try:
        meta = {f["name"]: (f.get("meta") or {}) for f in get(rel["id"])["files"]}
    except Exception:
        meta = {}
    e, a = chk["entry"], chk.get("anchor") or {}
    title, artist = rel["title"], rel["artist"]
    by = {k: [f for f in rel["files"] if f["kind"] == k] for k in ("audio", "video", "image", "text")}
    out = ['<!doctype html>', '<html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<title>%s</title>' % h(title + ((" - " + artist) if artist else "")),
           '<style>%s</style></head><body><main>' % _PAGE_CSS, '<div class="top">']
    if rel.get("cover"):
        out.append('<img class="cover" src="%s" alt="Cover">' % h(src(rel["cover"])))
    out.append('<div><h1>%s</h1>' % h(title))
    if artist:
        out.append('<div class="by">%s</div>' % h(artist))
    out.append('<div class="stamp">Stamped %s &middot; logbook entry no. %s</div></div></div>'
               % (h(e["signed_utc"]), h(e["number"])))

    if by["audio"]:
        out.append('<h2>Tracks</h2><audio id="player" controls preload="none"></audio><ol class="tracks">')
        for f in by["audio"]:
            m = meta.get(f["name"], {})
            name = m.get("title") or os.path.splitext(f["name"])[0]
            who = m.get("artist") or ""
            label = name + ((" - " + who) if who and who != artist else "")
            out.append('<li><button type="button" class="t" data-src="%s">%s</button><span class="d">%s</span>'
                       '<a href="%s" download>file</a></li>'
                       % (h(src(f["name"])), h(label), h(clock(m.get("duration"))), h(src(f["name"]))))
        out.append('</ol>')
    if by["video"]:
        out.append('<h2>Video</h2>')
        for f in by["video"]:
            out.append('<div>%s</div><video controls preload="none" src="%s"></video>'
                       % (h(f["name"]), h(src(f["name"]))))
    pics = [f for f in by["image"] if f["name"] != rel.get("cover")]
    if pics:
        out.append('<h2>Pictures</h2><div class="pics">')
        for f in pics:
            out.append('<a href="%s"><img loading="lazy" src="%s" alt="%s"></a>'
                       % (h(src(f["name"])), h(src(f["name"])), h(f["name"])))
        out.append('</div>')
    if by["text"]:
        out.append('<h2>Words</h2>')
        for f in by["text"]:
            words = None
            if f["name"].lower().endswith((".txt", ".md")) and f["size"] <= MAX_PAGE_TEXT:
                try:
                    raw = (d / f["name"]).read_bytes()[:MAX_PAGE_TEXT]
                    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                        words = raw.decode("utf-16", "replace")
                    else:
                        try:
                            words = raw.decode("utf-8-sig")
                        except UnicodeDecodeError:
                            words = raw.decode("cp1252", "replace")
                except OSError:
                    words = None
            if words is None:
                out.append('<div><a href="%s">%s</a></div>' % (h(src(f["name"])), h(f["name"])))
            else:
                words = "".join(c if c in "\n\t" or ord(c) >= 32 else " " for c in words.replace("\r\n", "\n"))
                out.append('<details%s><summary>%s</summary><pre>%s</pre></details>'
                           % (" open" if len(by["text"]) == 1 else "", h(f["name"]), h(words)))
    if rel["notes"]:
        out.append('<h2>Notes</h2><pre>%s</pre>' % h(rel["notes"]))

    done = (a.get("bitcoin") or {}).get("proofs") or []
    blk = a.get("block")
    if blk:
        btc = ("Bitcoin block %s, mined %s (hash <code>%s</code>). The maker's HOM3 checked that block's header on %s. "
               "The entry existed by then; the checker in this folder checks it again."
               % (h(blk["height"]), h(blk["time_utc"]), h(blk["hash"]), h(blk["checked_utc"])))
    elif done:
        btc = ("A calendar's proof ties the stamp's anchor batch to Bitcoin block %s. The checker in this folder "
               "takes the proof's steps and says what to look up." % h(done[0]["block_height"]))
    elif a.get("batch") is not None:
        btc = ("In anchor batch %s, which was at the OpenTimestamps calendars when this kit was made; no "
               "Bitcoin block yet. A kit made later carries that proof." % h(a["batch"]))
    else:
        btc = "Not in an anchor batch yet when this kit was made."
    out.append('<h2>The stamp</h2><p>These files are named, by their SHA-256 fingerprints, in one signed entry of '
               'the maker\'s HOM3 logbook. Changing any of them, the title, the artist, the notes or the date '
               'breaks the signature: tamper-evident proof of what this key signed.</p><table>')
    for k, v in (("Signed", "%s (the signing device's clock)" % h(e["signed_utc"])),
                 ("Key", "<code>%s</code>%s" % (h(e["key"]), (" &middot; " + h(e["key_name"])) if e.get("key_name") else "")),
                 ("Signed with", ("Ed25519 and ML-DSA-87 (post-quantum) &middot; identity <code>%s</code>"
                                  % h(chk["post_quantum"]["fingerprint"])) if chk.get("post_quantum") else "Ed25519"),
                 ("Root", ("this key is certified by the maker's root (%s) &middot; root identity <code>%s</code>"
                           % (h(chk["post_quantum"]["root_algs"]), h(chk["post_quantum"]["root"])))
                  if (chk.get("post_quantum") or {}).get("root") else None),
                 ("Entry", "no. %s &middot; fingerprint <code>%s</code>" % (h(e["number"]), h(e["entry_sha256"]))),
                 ("Bitcoin", btc)):
        if v is None:
            continue
        out.append('<tr><td class="k">%s</td><td>%s</td></tr>' % (k, v))
    out.append('</table><h2>Files in the stamp</h2><table>')
    for f in rel["files"]:
        out.append('<tr><td><a href="%s">%s</a></td><td class="d">%s</td><td><code>%s</code></td></tr>'
                   % (h(src(f["name"])), h(f["name"]), h(size(f["size"])), h(f["sha256"])))
    out.append('</table><h2>Check it</h2><p>This page is a convenience made by HOM3 Studio. It is not signed and '
               'it checks nothing. The check is <code>check_release.py</code> in this folder: on any computer with '
               'Python 3, <code>python3 check_release.py</code> (Windows: <code>py check_release.py</code>). It says '
               'whether the files in <code>files/</code> are exactly the ones in the signed entry, and takes the '
               'anchor as far as this kit carries it. <code>HOW_TO_CHECK.txt</code> says how to do it by hand, and '
               'what the stamp does and does not prove.</p>')
    out.append('<p class="foot">Made by HOM3 Studio. This page loads nothing from the internet.</p></main>')
    if by["audio"]:
        out.append('<script>%s</script>' % _PAGE_JS)
    out.append('</body></html>')
    return ("\n".join(out) + "\n").encode("ascii", "xmlcharrefreplace")


def proof_kit(rid) -> tuple:
    """Write the proof kit for a stamped release to a temporary zip in
    data/creator/.kits/ (the caller sends it, then deletes it). Returns
    (path, download name). Refused unless the stamp checks out now."""
    rel = _load(rid)
    if not rel["stamp"]:
        raise CreatorError(409, "stamp the release first: the kit carries its signed entry")
    chk = check(rid)
    if not chk.get("entry"):
        raise CreatorError(409, chk.get("signature", {}).get("why") or "the stamp's entry is missing")
    if not chk["signature"]["ok"] or not chk["entry"]["same_as_release"]:
        raise CreatorError(409, "the stamp does not check out (%s); no kit" % (
            chk["signature"]["why"] or "the entry and the release differ"))
    if not chk["files_ok"]:
        bad = [f["name"] + " " + f["state"] for f in chk["files"] if f["state"] != "matches"]
        raise CreatorError(409, "these files no longer match the stamp: %s; no kit" % "; ".join(bad))
    d = _rdir(rid)
    with _connect() as conn:
        row = _row(conn, rel["stamp"]["event"])
        env = _envelope(row)
        from app import pq_sign                              # The entry's second signature and its key
        pq = pq_sign.export_block(conn, row["id"], row["signer"])
    a = chk.get("anchor") or {}
    anchor = None
    if a.get("batch") is not None and a.get("in_root"):
        anchor = {"batch": a["batch"], "merkle_root": a["merkle_root"], "leaf": a["leaf"], "proof": a["proof"],
                  "leaf_is": "sha256 of the signature bytes", "made": a.get("made"),
                  # Which tree the batch uses; RFC 6962 names the leaf's place
                  "merkle_tree": a.get("merkle_tree", 1),
                  **({"leaf_index": a["leaf_index"], "tree_size": a["tree_size"],
                      "tree_is": "RFC 6962: leaf = SHA-256(0x00 || leaf), node = SHA-256(0x01 || left || right)"}
                     if a.get("merkle_tree", 1) == 2 else
                     {"tree_is": "Bitcoin style: node = SHA-256(left || right), a lone last node paired with itself"}),
                  "calendars": a.get("calendars"), "bitcoin_height": a.get("block_height") or a.get("bitcoin_height"),
                  "hom3_says": a.get("text"),
                  # The calendars' finished proofs (steps from merkle_root to a Bitcoin
                  # block's Merkle root) and the headers of the blocks HOM3 has checked
                  "bitcoin": ({"proofs": a["bitcoin"]["proofs"], "blocks": a["bitcoin"]["blocks"],
                               "steps_are": "taken in order on the bytes of merkle_root; the result, "
                                            "byte-reversed, is block_merkle_root as explorers show it"}
                              if (a.get("bitcoin") or {}).get("proofs") else None),
                  "ots_file": "anchor.ots" if a.get("ots_hex") else None}
    doc = {"format": FORMAT,
           "about": "A release stamped in HOM3 Studio. 'entry' is the signed logbook entry exactly as "
                    "signed; everything else here is plain information. HOW_TO_CHECK.txt says how to check it.",
           "entry": env, "entry_number": chk["entry"]["number"], "entry_sha256": chk["entry"]["entry_sha256"],
           "signed_utc": chk["entry"]["signed_utc"], "key_name": rel["stamp"].get("key_name", ""),
           "anchor": anchor}
    if pq is not None:
        # The entry's ML-DSA-87 signature (over b"HOM3 logbook entry pq v1\n" plus the entry in
        # canonical JSON, with its Ed25519 signature) and the signer's pq-key/v1 entry, which carries
        # the ML-DSA-87 public key and is signed with both keys
        doc["post_quantum"] = dict(pq, about="This key signs each entry twice: Ed25519 (entry.signature) and "
                                             "ML-DSA-87, a post-quantum signature (NIST FIPS 204). Both must "
                                             "check. 'signature' is this entry's (base64); 'key_entry' is the "
                                             "signer's logbook entry that carries its ML-DSA-87 public key."
                                   + (" 'root_certificate' is the certificate of the maker's root for "
                                      "this key: the key entry names the root and the certificate's SHA-256, "
                                      "and the root's three keys (Ed25519, ML-DSA-87, SLH-DSA-SHA2-256s) "
                                      "sign its statement." if pq.get("root_certificate") else ""))
    signed = int(row["timestamp_unix_seconds"])
    when = time.gmtime(max(signed, 315532800))[:6]          # zip dates start in 1980
    base = _ascii_name(rel["title"]) or ("release " + rel["id"])
    folder = base + " - proof kit"
    kits = root() / ".kits"
    kits.mkdir(parents=True, exist_ok=True)
    for old in kits.glob("*.zip"):                           # a kit left by an interrupted download
        try:
            if time.time() - old.stat().st_mtime > 3600:
                old.unlink()
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(prefix="kit-", suffix=".zip", dir=str(kits))
    os.close(fd)
    try:
        from app import creator_check
        checker = Path(creator_check.__file__).read_bytes()
        sums = "".join("%s  files/%s\n" % (f["sha256"], f["name"]) for f in rel["files"])

        def put(name, data: bytes, deflate=True):
            zi = zipfile.ZipInfo(folder + "/" + name, date_time=when)
            zi.compress_type = zipfile.ZIP_DEFLATED if deflate else zipfile.ZIP_STORED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, data)

        with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
            put("HOW_TO_CHECK.txt", _how_to(rel, chk, rel["stamp"]).encode("utf-8"))
            put("release.json", (json.dumps(doc, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
            put("SHA256SUMS.txt", sums.encode("utf-8"))
            put("check_release.py", checker)
            put("index.html", _album_page(rel, chk, d))
            if anchor is not None and anchor.get("ots_file"):
                put("anchor.ots", bytes.fromhex(a["ots_hex"]))
            for f in rel["files"]:
                p = d / f["name"]
                zi = zipfile.ZipInfo(folder + "/files/" + f["name"], date_time=when)
                zi.compress_type = zipfile.ZIP_DEFLATED if f["kind"] == "text" else zipfile.ZIP_STORED
                zi.external_attr = 0o644 << 16
                zi.file_size = f["size"]
                h = hashlib.sha256()
                with open(p, "rb") as src, zf.open(zi, "w", force_zip64=f["size"] > 0x7FFFFFFF) as dst:
                    while True:
                        b = src.read(1024 * 1024)
                        if not b:
                            break
                        h.update(b)
                        dst.write(b)
                if h.hexdigest() != f["sha256"]:
                    raise CreatorError(409, "%s changed while the kit was being made; no kit" % f["name"])
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return tmp, folder + ".zip"
