"""
creator_received -- Studio: a release you were sent. ASCII-only.

Someone gives you a proof kit: the zip Studio makes for a stamped release.
HOM3 checks it with its OWN copy of the checker (app/creator_check.py, the
same code the kit carries as check_release.py) and, when everything checks,
keeps the release in data/received/<id>/ so it shows in Studio and plays in
MUSIC. A kit that does not check out is not kept.

How a kit is opened:
  - it is read with Python's zipfile; nothing in it is ever run or shown as
    a page (not its check_release.py, not its index.html)
  - only two things are read out of it: release.json (at most 4 MB), and
    the files the signed entry names, from files/<name>
  - a file is written under the name the signed entry gives it, and only
    when that name is one Studio itself would write (no folders, no
    reserved names, a known file type); never under a path from the zip
  - a file is read up to the size the entry states and no further, so a
    zip that unpacks to more than it says is stopped
  - password-protected zips and unusual compression are refused

What is kept (data/received/<id>/, <id> = first 12 hex digits of the signed
entry's SHA-256):
  release.json     the kit's, byte for byte (the checker reads it again
                   every time you open the release)
  files/<name>     the files the entry names
  received.json    HOM3's own notes: when it arrived, the zip's name, the
                   Bitcoin blocks you had HOM3 check for it
data/received/keys.json holds the names you gave to signing keys.

What a kit proves is what HOW_TO_CHECK.txt says: these exact files were
signed by this key, in an entry that says when. It does not say who holds
the key; you can name a key here once you have matched it against one its
maker published. Tamper-evident, not tamper-proof.

Nothing here reaches the network. Checking a Bitcoin block is a click
(app/creator_routes.py asks app/anchor_proofs.fetch_block for that one
block and hands the answer to record_block).

Pure module: no FastAPI at import.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import zipfile
import zlib
from pathlib import Path

from app import creator as cr
from app import creator_check as cc

MAX_RECEIVED = 500
MAX_KIT_BYTES = cr.MAX_RELEASE_BYTES + 256 * 1024 * 1024
MAX_DOC_BYTES = 4 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_NAME = 180
MAX_DEPTH = 64
MAX_KEYS = 500
MAX_KEY_NAME = 80
STALE_AFTER = 6 * 3600
SPARE_BYTES = 64 * 1024 * 1024         # free space left over after a kit is opened
DOC = "release.json"
OWN = "received.json"
KEYS = "keys.json"

_ID = re.compile(r"[0-9a-f]{12}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEX128 = re.compile(r"[0-9a-f]{128}")
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)}
_LOCK = threading.RLock()

Error = cr.CreatorError


# ------------------------------------------------------------- places
def root() -> Path:
    """data/received (next to data/creator, so tests that move one move both)."""
    from app import music
    return music._data_dir() / "received"


def _inbox() -> Path:
    return root() / ".in"


def _dir(rid) -> Path:
    rid = str(rid or "")
    if not _ID.fullmatch(rid):
        raise Error(404, "no such release")
    return root() / rid


def _dirs() -> list:
    try:
        return sorted(p for p in root().iterdir() if p.is_dir() and _ID.fullmatch(p.name))
    except OSError:
        return []


def _sweep() -> None:
    """Remove what an interrupted intake left in data/received/.in/."""
    try:
        left = list(_inbox().iterdir())
    except OSError:
        return
    for p in left:
        try:
            if time.time() - p.stat().st_mtime < STALE_AFTER:
                continue
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()
        except OSError:
            pass


# ------------------------------------------------- what a kit may say
def usable_name(name) -> bool:
    """A file name HOM3 will write to disk: one Studio's own safe_name()
    would have made. No folders, no reserved names, a known file type."""
    if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME:
        return False
    if _BAD_CHARS.search(name) or name[0] in ". " or name[-1] in ". ":
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    stem, ext = os.path.splitext(name)
    if ext.lower() not in cr.KINDS or not stem:
        return False
    return stem.split(".")[0].strip().upper() not in _RESERVED


def _too_deep(value, limit: int = MAX_DEPTH) -> bool:
    todo = [(value, 1)]
    while todo:
        v, depth = todo.pop()
        if depth > limit:
            return True
        if isinstance(v, dict):
            todo.extend((x, depth + 1) for x in v.values())
        elif isinstance(v, list):
            todo.extend((x, depth + 1) for x in v)
    return False


def _int(v, top: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= top


def _shape(raw: bytes) -> tuple:
    """(doc, entry, files) from a kit's release.json, or Error(422) when it
    is not in the form Studio writes. files: [{name, kind, size, sha256}]."""
    def no(why):
        return Error(422, "this is not a proof kit HOM3 can check: %s" % why)

    try:
        doc = json.loads(raw.decode("utf-8"), parse_float=cc._no_floats, parse_constant=cc._no_floats,
                         object_pairs_hook=cc._pairs)
    except (ValueError, RecursionError) as e:
        raise no("its release.json cannot be read (%s)" % cr._text(e, 120)) from None
    if not isinstance(doc, dict) or not isinstance(doc.get("entry"), dict):
        raise no("its release.json has no signed entry")
    if _too_deep(doc):
        raise no("its release.json is nested deeper than a kit's is")
    e = doc["entry"]
    if sorted(e) != sorted(cc.ENTRY_KEYS):
        raise no("the entry does not have exactly the fields a logbook entry has")
    p = e["payload"]
    if e["kind"] != cc.KIND or not isinstance(p, dict):
        raise no("the entry is not a HOM3 Studio release")
    if not (isinstance(e["signer_pubkey"], str) and _HEX64.fullmatch(e["signer_pubkey"])
            and isinstance(e["signature"], str) and _HEX128.fullmatch(e["signature"])):
        raise no("the key or the signature is not the right length of hex")
    if not (_int(e["timestamp_unix_seconds"], 2 ** 62) and isinstance(e["client_event_id"], str)
            and isinstance(e["prev_hash"], str)):
        raise no("the entry's date or links are not in the form a logbook entry has")
    for k in ("title", "artist", "notes"):
        if not isinstance(p.get(k, ""), str):
            raise no("the entry's %s is not text" % k)
    listed = p.get("files")
    if not isinstance(listed, list) or not 0 < len(listed) <= cr.MAX_FILES:
        raise no("the entry lists no files, or more than a release holds (%d)" % cr.MAX_FILES)
    files, seen, total = [], set(), 0
    for item in listed:
        name = item.get("name") if isinstance(item, dict) else None
        if not usable_name(name):
            raise no("the entry names a file HOM3 will not write to disk (%s)" % cr._text(repr(name), 80))
        if name.casefold() in seen:
            raise no("the entry names %s twice" % cr._text(name, 80))
        seen.add(name.casefold())
        if not (isinstance(item.get("sha256"), str) and _HEX64.fullmatch(item["sha256"])
                and _int(item.get("bytes"), cr.MAX_FILE_BYTES)):
            raise no("the entry gives no usable size or SHA-256 for %s" % cr._text(name, 80))
        total += item["bytes"]
        files.append({"name": name, "kind": cr.KINDS[os.path.splitext(name)[1].lower()],
                      "size": item["bytes"], "sha256": item["sha256"]})
    if total > cr.MAX_RELEASE_BYTES:
        raise no("its files add up to more than a release holds (16 GB)")
    cover = p.get("cover")
    if cover is not None and cover not in [f["name"] for f in files]:
        raise no("the entry names a cover that is not one of its files")
    try:
        cc.canonical(e)
    except (ValueError, RecursionError) as exc:
        raise no("the entry cannot be written in the signing form (%s)" % cr._text(exc, 120)) from None
    return doc, e, files


def _rid(entry: dict) -> str:
    return hashlib.sha256(cc.canonical(entry)).hexdigest()[:12]


# ------------------------------------------------------ opening the zip
def _members(zf) -> tuple:
    """({name inside the kit's folder: ZipInfo}, names that occur twice)."""
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise Error(413, "that zip holds more files than a proof kit can (%d)" % MAX_ZIP_ENTRIES)
    by_name, twice = {}, set()
    for zi in infos:
        if zi.is_dir():
            continue
        names = {zi.filename}
        if not zi.flag_bits & 0x800:                 # no UTF-8 flag: another tool zipped it again
            try:
                names.add(zi.filename.encode("cp437").decode("utf-8"))
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        for n in names:
            if n in by_name and by_name[n] is not zi:
                twice.add(n)
            by_name[n] = zi
    tops = [n for n in by_name
            if n == DOC or (n.count("/") == 1 and n.endswith("/" + DOC) and not n.startswith("__MACOSX/"))]
    if not tops:
        raise Error(415, "that zip is not a proof kit: there is no release.json at its top")
    if len(tops) > 1:
        raise Error(415, "that zip holds more than one release.json; a proof kit has one")
    prefix = tops[0][:-len(DOC)]
    return ({n[len(prefix):]: zi for n, zi in by_name.items() if n.startswith(prefix)},
            {n[len(prefix):] for n in twice if n.startswith(prefix)})


def _open(zf, zi):
    if zi.flag_bits & 0x1:
        raise Error(415, "that zip is password-protected; HOM3 does not open those")
    if zi.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise Error(415, "that zip uses a compression HOM3 does not open; a proof kit uses plain zip")
    return zf.open(zi)


_ZIP_ERRORS = (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, NotImplementedError, EOFError,
               OSError, zlib.error, ValueError)


def _extract(zf, zi, dest: Path, size: int) -> None:
    """Write one member to dest, reading at most size + 1 bytes of it (one
    more than the entry states is enough for the check to say it differs)."""
    left = size + 1
    with _open(zf, zi) as src, open(dest, "wb") as out:
        while left > 0:
            b = src.read(min(1024 * 1024, left))
            if not b:
                break
            out.write(b)
            left -= len(b)


def _sha(path) -> tuple:
    return cr.sha256_file(path), os.path.getsize(path)


def _move(src, dst) -> None:
    """os.replace, tried for two seconds: on Windows a virus scanner or the
    indexer can hold a file that was written a moment ago."""
    for attempt in range(8):
        try:
            os.replace(src, dst)
            return
        except OSError:
            if attempt == 7:
                raise
            time.sleep(0.25)


def _run_check(folder: Path) -> tuple:
    """HOM3's own checker on a kit's folder: (problems, notes, facts)."""
    try:
        return cc.check(str(folder), sha256_of=_sha)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        return (["the kit cannot be checked: %s" % cr._text(e, 200)], [], {})


class Intake:
    """A proof kit arriving from the browser: written to data/received/.in/
    as it comes, then opened and checked by finish()."""

    def __init__(self, name):
        self.kit = cr._text(os.path.basename(str(name or "").replace("\\", "/")), 120) or "kit.zip"
        if not self.kit.lower().endswith(".zip"):
            raise Error(415, "a proof kit is a .zip file: the one Studio's \"Download the proof kit\" gives")
        with _LOCK:
            _sweep()
            _inbox().mkdir(parents=True, exist_ok=True)
        self.token = secrets.token_hex(8)
        self.zip = _inbox() / (self.token + ".zip")
        self.f = open(self.zip, "wb")
        self.n = 0

    def write(self, chunk: bytes) -> None:
        self.n += len(chunk)
        if self.n > MAX_KIT_BYTES:
            self.abort()
            raise Error(413, "a proof kit can be up to 16 GB")
        self.f.write(chunk)

    def abort(self) -> None:
        try:
            self.f.close()
        finally:
            try:
                self.zip.unlink()
            except OSError:
                pass

    def finish(self) -> dict:
        self.f.close()
        try:
            if self.n == 0:
                raise Error(400, "that file is empty")
            return take(str(self.zip), self.kit, self.token)
        finally:
            try:
                self.zip.unlink()
            except OSError:
                pass


def take(zip_path: str, kit_name: str = "", token: str | None = None) -> dict:
    """Open a proof kit, check it, keep it when it checks out. Returns
    {"kept": True, "id", "again", "release"} or {"kept": False, "problems",
    "notes", "claims"}; Error for a zip that is not a kit HOM3 can open."""
    token = token or secrets.token_hex(8)
    work = _inbox() / token
    try:
        try:
            zf = zipfile.ZipFile(zip_path)
        except _ZIP_ERRORS:
            raise Error(415, "that file is not a zip HOM3 can open; a proof kit is the .zip Studio "
                             "makes") from None
        with zf:
            try:
                members, twice = _members(zf)
                top = members[DOC]
                if DOC in twice:
                    raise Error(415, "that zip holds release.json twice")
                if top.file_size > MAX_DOC_BYTES:
                    raise Error(413, "the kit's release.json is larger than 4 MB; a kit's is far smaller")
                with _open(zf, top) as src:
                    raw = src.read(MAX_DOC_BYTES + 1)
                if len(raw) > MAX_DOC_BYTES:
                    raise Error(413, "the kit's release.json is larger than 4 MB; a kit's is far smaller")
                doc, entry, files = _shape(raw)
                rid = _rid(entry)
                need = sum(f["size"] for f in files) + SPARE_BYTES
                _inbox().mkdir(parents=True, exist_ok=True)
                try:
                    free = shutil.disk_usage(str(_inbox())).free
                except OSError:
                    free = need
                if free < need:
                    raise Error(507, "not enough free disk space to open this kit: it needs %d MB, %d MB "
                                     "are free" % (need >> 20, free >> 20))
                with _LOCK:
                    if not (root() / rid).is_dir() and len(_dirs()) >= MAX_RECEIVED:
                        raise Error(409, "HOM3 keeps up to %d received releases; remove one first" % MAX_RECEIVED)
                (work / "files").mkdir(parents=True)
                (work / DOC).write_bytes(raw)
                for f in files:
                    zi = members.get("files/" + f["name"])
                    if zi is None:
                        continue                       # the check says "missing: files/<name>"
                    if "files/" + f["name"] in twice:
                        raise Error(415, "that zip holds files/%s twice" % cr._text(f["name"], 80))
                    _extract(zf, zi, work / "files" / f["name"], f["size"])
            except Error:
                raise
            except _ZIP_ERRORS as e:
                if isinstance(e, OSError):
                    raise Error(500, "the kit could not be read or its files written on this disk (%s); "
                                     "nothing was kept" % cr._text(e, 120)) from None
                raise Error(415, "that zip is damaged or not a proof kit (%s); nothing was kept"
                            % cr._text(e, 120)) from None
        problems, notes, facts = _run_check(work)
        p = entry["payload"]
        if problems:
            return {"kept": False, "id": None, "problems": [cr._text(x, 400) for x in problems],
                    "notes": [cr._text(x, 400) for x in notes],
                    "claims": {"title": cr._text(p.get("title"), cr.MAX_TITLE),
                               "artist": cr._text(p.get("artist"), cr.MAX_ARTIST),
                               "key": entry["signer_pubkey"], "files": len(files)}}
        dest = root() / rid
        now = int(time.time())
        with _LOCK:
            again = dest.is_dir()
            old_own = _own(rid) if again else {}
            own = {"version": 1, "id": rid, "got": old_own.get("got") or now, "updated": now,
                   "kit": cr._text(kit_name, 120), "blocks": old_own.get("blocks") or {}}
            cr._atomic_json(work / OWN, own)
            if again:
                aside = _inbox() / ("old-" + token)
                try:
                    _move(dest, aside)
                except OSError:
                    raise Error(409, "HOM3 already has this release and one of its files is in use "
                                     "(playing or showing?); stop it, then add the kit again") from None
                try:
                    _move(work, dest)
                except OSError:
                    _move(aside, dest)
                    raise Error(500, "the kit could not be moved into data\\received; the copy HOM3 had "
                                     "is unchanged") from None
                shutil.rmtree(aside, ignore_errors=True)
            else:
                try:
                    _move(work, dest)
                except OSError as e:
                    raise Error(500, "the kit checks out, but HOM3 could not move it into data\\received "
                                     "(%s); nothing was kept. Try again." % cr._text(e, 120)) from None
        for name, sha in facts.get("files_ok") or []:      # read a moment ago, moved unchanged
            cr.remember_hash(str(dest / "files" / name), sha)
        for f in files:
            if f["kind"] == "audio":
                cr._index(str(dest / "files" / f["name"]))
        cr._new_cover()
        return {"kept": True, "id": rid, "again": again, "release": get(rid, checked=(problems, notes, facts))}
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ----------------------------------------------------- what HOM3 keeps
def _own(rid) -> dict:
    try:
        with open(_dir(rid) / OWN, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    blocks = raw.get("blocks") if isinstance(raw.get("blocks"), dict) else {}
    return {"got": raw.get("got") if _int(raw.get("got"), 2 ** 62) else 0,
            "updated": raw.get("updated") if _int(raw.get("updated"), 2 ** 62) else 0,
            "kit": cr._text(raw.get("kit"), 120),
            "blocks": {str(k): v for k, v in blocks.items() if isinstance(v, dict)}}


def _load(rid) -> tuple:
    """(doc, entry, files) of a kept release; Error when it is gone or its
    release.json no longer reads (it is never rewritten)."""
    d = _dir(rid)
    try:
        if os.path.getsize(d / DOC) > MAX_DOC_BYTES:
            raise ValueError("too large")
        raw = (d / DOC).read_bytes()
    except FileNotFoundError:
        raise Error(404, "no such release") from None
    except (OSError, ValueError):
        raise Error(409, "this release's release.json cannot be read; HOM3 leaves it as it is") from None
    try:
        doc, entry, files = _shape(raw)
    except Error:
        raise Error(409, "this release's release.json no longer reads as a proof kit's; HOM3 leaves it "
                         "as it is") from None
    if _rid(entry) != d.name:
        raise Error(409, "this folder's release.json is not the entry it was kept under; HOM3 leaves it "
                         "as it is")
    return doc, entry, files


# ---------------------------------------------------------------- keys
def _keys_path() -> Path:
    return root() / KEYS


def keys() -> dict:
    """{public key hex: the name you gave it}."""
    try:
        with open(_keys_path(), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    src = raw.get("keys") if isinstance(raw, dict) else None
    out = {}
    for k, v in (src.items() if isinstance(src, dict) else []):
        name = cr._text(v.get("name") if isinstance(v, dict) else v, MAX_KEY_NAME)
        if isinstance(k, str) and _HEX64.fullmatch(k) and name:
            out[k] = name
    return out


def name_key(key, name) -> dict:
    """Give a signing key a name of your own (an empty name forgets it)."""
    key = str(key or "").strip().lower()
    if not _HEX64.fullmatch(key):
        raise Error(400, "a key is 64 hex digits")
    name = cr._text(name, MAX_KEY_NAME)
    with _LOCK:
        have = keys()
        if name:
            if key not in have and len(have) >= MAX_KEYS:
                raise Error(409, "up to %d named keys" % MAX_KEYS)
            have[key] = name
        else:
            have.pop(key, None)
        root().mkdir(parents=True, exist_ok=True)
        cr._atomic_json(_keys_path(), {"version": 1, "keys": {k: {"name": v} for k, v in sorted(have.items())}})
    return have


def _yours(key: str) -> bool:
    """Has this key signed entries in YOUR logbook (a key of this HOM3)?"""
    try:
        with cr._connect() as conn:
            return conn.execute("SELECT 1 FROM logbook.logbook_events WHERE signer = ? LIMIT 1",
                                (key,)).fetchone() is not None
    except Exception:
        return False


# --------------------------------------------------------------- views
def _files_view(rid, files, cover) -> list:
    d = _dir(rid) / "files"
    out = []
    for f in files:
        p = d / f["name"]
        x = dict(f, cover=(f["name"] == cover), present=p.is_file())
        if f["kind"] == "audio":
            x["track"] = cr._track_id(str(p))
        out.append(x)
    m = cr._music()
    ids = [x["track"] for x in out if x.get("track")]
    if m is not None and ids:
        try:
            meta = m.public_by_ids(ids)
        except Exception:
            meta = {}
        for x in out:
            if x.get("track"):
                x["meta"] = meta.get(x["track"])
    return out


def listing() -> dict:
    """Every release you were sent, newest arrival first (not checked again
    here; opening one checks it), and the keys you named."""
    names = keys()
    out, damaged = [], 0
    for d in _dirs():
        try:
            doc, e, files = _load(d.name)
        except Error:
            damaged += 1
            continue
        p, own = e["payload"], _own(d.name)
        fdir = d / "files"
        out.append({"id": d.name, "title": cr._text(p.get("title"), cr.MAX_TITLE),
                    "artist": cr._text(p.get("artist"), cr.MAX_ARTIST),
                    "signed": e["timestamp_unix_seconds"], "key": e["signer_pubkey"],
                    "key_label": names.get(e["signer_pubkey"]), "got": own["got"],
                    "files": len(files), "bytes": sum(f["size"] for f in files),
                    "cover": bool(p.get("cover")),
                    "tracks": [{"name": f["name"], "track": cr._track_id(str(fdir / f["name"]))}
                               for f in files if f["kind"] == "audio"]})
    out.sort(key=lambda r: (r["got"], r["id"]), reverse=True)
    return {"received": out, "damaged": damaged,
            "keys": [{"key": k, "name": v} for k, v in sorted(names.items(), key=lambda kv: kv[1].lower())]}


def _bitcoin_view(facts: dict, own: dict) -> list:
    """The Bitcoin blocks the kit's proofs end at, earliest first, each with
    what the kit carries and what HOM3 found when you had it look."""
    out = {}
    for b in facts.get("bitcoin") or []:
        cur = out.get(b["height"])
        if cur is None or (b.get("hash") and not cur.get("hash")):
            out[b["height"]] = b
    view = []
    for h in sorted(out):
        b = out[h]
        item = {"height": h, "merkle_root": b["merkle_root"], "sent_again": bool(b.get("sent_again")),
                "in_kit": bool(b.get("hash")), "hash": b.get("hash"), "time": b.get("time"),
                "time_utc": cr._utc(b.get("time")) if b.get("hash") else "", "looked": None}
        got = own["blocks"].get(str(h))
        if got and isinstance(got.get("hash"), str):
            match = got.get("merkle_root") == b["merkle_root"] and (not b.get("hash") or b["hash"] == got["hash"])
            item["looked"] = {"match": bool(match), "hash": got["hash"], "time": got.get("time"),
                              "time_utc": cr._utc(got.get("time")), "checked_utc": cr._text(got.get("checked_utc"), 40),
                              "sources": [cr._text(s, 80) for s in (got.get("sources") or [])][:4],
                              "confirmations": got.get("confirmations"),
                              "merkle_root": cr._text(got.get("merkle_root"), 64)}
        view.append(item)
    return view


def get(rid, check: bool = True, checked: tuple | None = None) -> dict:
    """One release you were sent: what its signed entry says, its files, and
    (check=True) the whole check, run now (checked: the check's answer when
    it was run a moment ago, at intake)."""
    doc, e, files = _load(rid)
    p, own = e["payload"], _own(rid)
    key = e["signer_pubkey"]
    out = {"id": str(rid), "received": True,
           "title": cr._text(p.get("title"), cr.MAX_TITLE), "artist": cr._text(p.get("artist"), cr.MAX_ARTIST),
           "notes": cr._text(p.get("notes"), cr.MAX_NOTES, lines=True), "cover": p.get("cover"),
           "signed": e["timestamp_unix_seconds"], "signed_utc": cr._utc(e["timestamp_unix_seconds"]),
           "key": key, "key_label": keys().get(key), "key_yours": _yours(key),
           "entry_sha256": hashlib.sha256(cc.canonical(e)).hexdigest(),
           "got": own["got"], "updated": own["updated"], "kit": own["kit"],
           "files": _files_view(rid, files, p.get("cover")), "bytes": sum(f["size"] for f in files)}
    if not check:
        return out
    problems, notes, facts = checked or _run_check(_dir(rid))
    a = facts.get("anchor")
    out["check"] = {"ok": not problems, "problems": [cr._text(x, 400) for x in problems],
                    "notes": [cr._text(x, 400) for x in notes],
                    "signature": bool(facts.get("signature")), "how": cr._text(facts.get("how"), 40),
                    # The kit's second signature (ML-DSA-87), when it carries one
                    "post_quantum": ({"alg": facts["pq"]["alg"], "fingerprint": facts["pq"]["fingerprint"],
                                      # The root whose certificate for this key is in the kit and checks
                                      "root": (facts.get("root") or {}).get("identity")}
                                     if facts.get("pq") else None),
                    "files_ok": len(facts.get("files_ok") or []), "files": len(files),
                    "anchor": {"batch": a[0], "merkle_root": a[1]} if a else None,
                    "in_kit_anchor": isinstance(doc.get("anchor"), dict),
                    "bitcoin": _bitcoin_view(facts, own)}
    return out


# ------------------------------------------------- the block, on a click
def block_wanted(rid, height) -> dict:
    """The block a proof in this kit ends at: {height, merkle_root, hash
    (when the kit carries the header)}. Error(404) when no proof in the kit
    ends at that height; Error(409) when the kit does not check out."""
    try:
        height = int(height)
    except (TypeError, ValueError):
        raise Error(400, "which block?") from None
    view = get(rid)
    if not view["check"]["ok"]:
        raise Error(409, "this release does not check out, so there is no block to look up for it")
    for b in view["check"]["bitcoin"]:
        if b["height"] == height:
            return {"height": height, "merkle_root": b["merkle_root"], "hash": b["hash"]}
    raise Error(404, "no proof in this kit ends at block %s" % height)


def record_block(rid, blk: dict) -> dict:
    """Keep what the block sources said about a block (the answer of
    app/anchor_proofs.fetch_block) with this release; returns the release,
    checked now."""
    d = _dir(rid)
    with _LOCK:
        _load(rid)
        own = _own(rid)
        own["blocks"][str(int(blk["height"]))] = {
            "hash": str(blk["hash"]), "header": str(blk.get("header", "")), "time": int(blk["time"]),
            "difficulty": int(blk.get("difficulty") or 0), "merkle_root": str(blk["merkle_root"]),
            "confirmations": int(blk.get("confirmations") or 0),
            "sources": [str(s) for s in (blk.get("sources") or [])][:4],
            "checked_utc": str(blk.get("checked_utc", ""))}
        cr._atomic_json(d / OWN, dict(own, version=1, id=d.name))
    return get(rid)


# ---------------------------------------------------------------- files
def file_path(rid, name) -> tuple:
    """(path, kind, content type) of one file of a received release, by its
    name in the signed entry (never a path from outside)."""
    doc, e, files = _load(rid)
    for f in files:
        if f["name"] == name:
            p = _dir(rid) / "files" / f["name"]
            if not p.is_file():
                raise Error(404, "that file is gone from the release's folder")
            return str(p), f["kind"], cr.MIME[os.path.splitext(f["name"])[1].lower()]
    raise Error(404, "that file is not in this release")


def cover_path(rid) -> tuple:
    doc, e, files = _load(rid)
    cover = e["payload"].get("cover")
    if not cover or os.path.splitext(cover)[1].lower() not in cr.IMAGE:
        raise Error(404, "no cover")
    return file_path(rid, cover)


def text_of(rid, name) -> dict:
    path, kind, ctype = file_path(rid, name)
    if kind != "text" or not str(name).lower().endswith((".txt", ".md")):
        raise Error(415, "only .txt and .md are shown as text")
    return cr.words_of(path)


def remove(rid) -> None:
    """Remove a received release and its files from HOM3."""
    d = _dir(rid)
    with _LOCK:
        if not d.is_dir():
            raise Error(404, "no such release")
        real = os.path.realpath(str(d))
        if os.path.dirname(real) != os.path.realpath(str(root())):
            raise Error(409, "that folder is not where HOM3 keeps received releases; left as it is")
        gone, busy = [], []
        fdir = d / "files"
        for p in (sorted(fdir.iterdir()) if fdir.is_dir() else []):
            try:
                if p.is_file() or p.is_symlink():
                    p.unlink()
                    gone.append(str(p))
            except FileNotFoundError:
                gone.append(str(p))
            except OSError:
                busy.append(p.name)
        if busy:
            cr._unindex(gone)
            raise Error(409, "in use, so the release stays (with the rest removed): %s. Stop what is "
                             "playing or showing it, then remove the release again." % ", ".join(busy[:5]))
        shutil.rmtree(real)
    cr._unindex(gone)
    cr._new_cover()
