"""HOM3 Music: playlists and liked songs. ASCII-only.

Kept on this machine, in data/music_playlists.json:
  liked       the songs you hearted, newest first
  playlists   each one a name and an ordered list of songs

A song in a list is remembered by its library id AND by what it is (title,
artist, album, file name, length). A library id comes from where the file
lives, so moving or renaming a file gives it a new id. When an id is no
longer in the library, HOM3 looks for the same song by its tags (title,
artist and album, then title and artist), then by its file name and
length, and takes a match only when exactly one song fits. A song it
cannot find stays in the list, shown as missing and skipped when the list
plays: nothing is ever dropped from a list behind your back. A song found
again is written back under its new id the next time you change any list.

Import reads an M3U / M3U8 playlist from another player (Winamp,
foobar2000, VLC, MusicBee ...): each entry is matched to your library by
its full path, then its file name, then the "Artist - Title" on its
#EXTINF line. Entries that are not in your library are kept as missing
songs, and are found later if you add their folder. Export writes an M3U8
with each song's full path on this machine.

Nothing here reads, writes or moves a music file, and nothing leaves this
machine. A damaged playlists file is never overwritten: HOM3 refuses to
change your lists until it is moved aside.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from app import music

FILE_NAME = "music_playlists.json"
LIKED = "liked"
LIKED_NAME = "Liked songs"
MAX_LISTS = 500
MAX_ITEMS = 10000            # songs in one playlist
MAX_LIKED = 20000
MAX_IMPORT_CHARS = 1024 * 1024
MAX_IDS = 10000              # ids in one request
_TID = re.compile(r"[0-9a-f]{16}")
_LID = re.compile(r"pl-[0-9a-f]{10}")
_STREAM = re.compile(r"^(https?|rtmp|rtsp|mms|icy)://", re.I)
DAMAGED = ("data\\music_playlists.json is damaged, so HOM3 will not change your "
           "playlists (it would overwrite them). Move that file aside to start "
           "fresh, or repair it.")


class _Damaged(Exception):
    pass


# ------------------------------------------------------------------ store
def _path() -> Path:
    return music._data_dir() / FILE_NAME


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime())


def _secs(v) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return round(f, 3) if 0 < f < 1e7 else 0.0


def _key(s) -> str:
    return music._text(s, 200).lower()


def _item(raw):
    """One stored song, cleaned; None when it is not one."""
    if not isinstance(raw, dict) or not _TID.fullmatch(str(raw.get("id", ""))):
        return None
    out = {"id": raw["id"], "title": music._text(raw.get("title"), 200),
           "artist": music._text(raw.get("artist"), 200),
           "album": music._text(raw.get("album"), 200),
           "file": music._text(raw.get("file"), 260),
           "duration": _secs(raw.get("duration"))}
    if raw.get("at"):
        out["at"] = music._text(raw.get("at"), 20)
    return out


def _items(raw, cap: int) -> list:
    out, seen = [], set()
    for x in raw if isinstance(raw, list) else []:
        it = _item(x)
        if it and it["id"] not in seen:
            seen.add(it["id"])
            out.append(it)
    return out[:cap]


def _load() -> dict:
    """The lists as stored. Raises _Damaged when the file exists but is
    not a playlists file (never treated as empty: the next save would
    overwrite it)."""
    data = {"liked": [], "playlists": []}
    try:
        with open(_path(), encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return data
    except (OSError, ValueError):
        raise _Damaged()
    if not isinstance(raw, dict):
        raise _Damaged()
    data["liked"] = _items(raw.get("liked"), MAX_LIKED)
    seen = set()
    for p in raw.get("playlists") if isinstance(raw.get("playlists"), list) else []:
        if not isinstance(p, dict) or not _LID.fullmatch(str(p.get("id", ""))) or p["id"] in seen:
            continue
        name = music._text(p.get("name"), 80)
        if not name:
            continue
        seen.add(p["id"])
        data["playlists"].append({"id": p["id"], "name": name,
                                  "created": music._text(p.get("created"), 20),
                                  "updated": music._text(p.get("updated"), 20),
                                  "items": _items(p.get("items"), MAX_ITEMS)})
    data["playlists"] = data["playlists"][:MAX_LISTS]
    return data


def _save(data: dict) -> None:
    music._atomic_write(_path(), {"version": 1, "liked": data["liked"],
                                  "playlists": data["playlists"]})


# ---------------------------------------------------------------- library
def _snap(t: dict) -> dict:
    return {"id": t["id"], "title": music._text(t.get("title"), 200),
            "artist": music._text(t.get("artist"), 200),
            "album": music._text(t.get("album"), 200),
            "file": music._text(t.get("file"), 260), "duration": _secs(t.get("duration"))}


def _close(a, b) -> bool:
    a, b = _secs(a), _secs(b)
    return not (a and b) or abs(a - b) <= 2.0


class _Lib:
    """The library as it is now, with the lookups a lost song is found by."""

    def __init__(self, tracks: list):
        self.by_id, self.tag3, self.tag2, self.name = {}, {}, {}, {}
        for t in tracks:
            self.by_id[t["id"]] = t
            ti, ar = _key(t.get("title")), _key(t.get("artist"))
            if ti and ar:
                self.tag3.setdefault((ti, ar, _key(t.get("album"))), []).append(t)
                self.tag2.setdefault((ti, ar), []).append(t)
            fn = _key(t.get("file"))
            if fn:
                self.name.setdefault(fn, []).append(t)

    def find(self, it: dict):
        t = self.by_id.get(it["id"])
        if t:
            return t
        ti, ar = _key(it.get("title")), _key(it.get("artist"))
        if ti and ar:
            for c in (self.tag3.get((ti, ar, _key(it.get("album"))), []),
                      self.tag2.get((ti, ar), [])):
                if len(c) == 1:
                    return c[0]
        c = [t for t in self.name.get(_key(it.get("file")), [])
             if _close(t.get("duration"), it.get("duration"))]
        return c[0] if len(c) == 1 else None


def _lib() -> _Lib:
    return _Lib(music.tracks())


def _refresh(items: list, lib: _Lib) -> None:
    """Songs found again take their id and tags as the library has them now
    (written back with the change being made). Missing songs stay as they
    are; nothing is removed here."""
    for it in items:
        t = lib.find(it)
        if t:
            new = _snap(t)
            if it.get("at"):
                new["at"] = it["at"]
            it.clear()
            it.update(new)


# ------------------------------------------------------------------ views
def _view(it: dict, t) -> dict:
    """What the page gets for one song in a list: the library's own public
    view of it (no file system paths), or what it was, marked missing."""
    if t:
        v = dict(t)
        v["missing"] = False
    else:
        v = {k: it.get(k) for k in ("id", "title", "artist", "album", "file", "duration")}
        v.update(missing=True, cover=False, uploaded=False)
    if it.get("at"):
        v["at"] = it["at"]
    return v


def _summary(pl: dict, lib: _Lib) -> dict:
    found = [lib.find(it) for it in pl["items"]]
    return {"id": pl["id"], "name": pl["name"], "count": len(found),
            "missing": sum(1 for t in found if not t),
            "duration": int(round(sum(_secs(t.get("duration")) for t in found if t))),
            "updated": pl.get("updated", "")}


def overview() -> dict:
    """Every list in brief, and the ids of the liked songs (for the hearts)."""
    try:
        data = _load()
        damaged = False
    except _Damaged:
        data, damaged = {"liked": [], "playlists": []}, True
    lib = _lib()
    found = [lib.find(it) for it in data["liked"]]
    out = {"liked": [t["id"] for t in found if t], "liked_count": len(found),
           "liked_missing": sum(1 for t in found if not t),
           "playlists": [_summary(p, lib) for p in data["playlists"]]}
    if damaged:
        out["damaged"] = DAMAGED
    return out


def _find(data: dict, lid: str) -> dict:
    lid = str(lid or "")
    for p in data["playlists"]:
        if p["id"] == lid:
            return p
    raise music.MusicError(404, "no such playlist (deleted on another page?)")


def get_list(lid) -> dict:
    try:
        data = _load()
    except _Damaged:
        raise music.MusicError(409, DAMAGED)
    lib = _lib()
    if lid == LIKED:
        name, items, kind = LIKED_NAME, data["liked"], "liked"
    else:
        p = _find(data, lid)
        name, items, kind = p["name"], p["items"], "playlist"
    return {"id": lid, "name": name, "kind": kind,
            "items": [_view(it, lib.find(it)) for it in items]}


# ---------------------------------------------------------------- changes
def _change(fn):
    """Load, change, save -- under the music lock, refusing a damaged file.
    Songs found again are written back with every change."""
    with music._LOCK:
        try:
            data = _load()
        except _Damaged:
            raise music.MusicError(409, DAMAGED)
        lib = _lib()
        _refresh(data["liked"], lib)
        for p in data["playlists"]:
            _refresh(p["items"], lib)
        res = fn(data, lib)
        _save(data)
        return res


def _ids(ids) -> list:
    if not isinstance(ids, list):
        raise music.MusicError(400, "ids: a list of song ids")
    out, seen = [], set()
    for x in ids[:MAX_IDS]:
        x = str(x)
        if _TID.fullmatch(x) and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _name(name) -> str:
    n = music._text(name, 80)
    if not n:
        raise music.MusicError(400, "give the playlist a name")
    return n


def _name_free(data: dict, name: str, skip: str = "") -> None:
    for p in data["playlists"]:
        if p["id"] != skip and p["name"].lower() == name.lower():
            raise music.MusicError(409, "you already have a playlist called \"%s\"" % p["name"])


def _free_name(data: dict, base: str) -> str:
    names = {p["name"].lower() for p in data["playlists"]}
    if base.lower() not in names:
        return base
    k = 2
    while ("%s (%d)" % (base, k)).lower() in names:
        k += 1
    return music._text("%s (%d)" % (base, k), 80)


def _new_id(data: dict) -> str:
    have = {p["id"] for p in data["playlists"]}
    while True:
        lid = "pl-" + os.urandom(5).hex()
        if lid not in have:
            return lid


def _room(data: dict) -> None:
    if len(data["playlists"]) >= MAX_LISTS:
        raise music.MusicError(409, "you have %d playlists; delete some first" % MAX_LISTS)


def _songs(ids: list, lib: _Lib):
    """Library songs for ids, in order; ids not in the library are counted."""
    got, gone = [], 0
    for tid in ids:
        t = lib.by_id.get(tid)
        if t:
            got.append(t)
        else:
            gone += 1
    return got, gone


def like(ids, on: bool = True) -> dict:
    ids = _ids(ids)
    if not ids:
        raise music.MusicError(400, "no song to like")

    def go(data, lib):
        if not on:
            drop = set(ids)
            data["liked"] = [it for it in data["liked"] if it["id"] not in drop]
            return
        have = {it["id"] for it in data["liked"]}
        new = []
        for tid in ids:
            if tid in have:
                continue
            t = lib.by_id.get(tid)
            if not t:
                raise music.MusicError(404, "that song is not in your library now "
                                            "(rescan in Folders if you just added it)")
            it = _snap(t)
            it["at"] = _now()
            new.append(it)
            have.add(tid)
        if len(data["liked"]) + len(new) > MAX_LIKED:
            raise music.MusicError(409, "you have %d liked songs, the most HOM3 keeps" % MAX_LIKED)
        data["liked"] = new[::-1] + data["liked"]
    _change(go)
    return {}


def create(name, ids=None) -> dict:
    name = _name(name)
    ids = _ids(ids if ids is not None else [])

    def go(data, lib):
        _room(data)
        _name_free(data, name)
        got, gone = _songs(ids, lib)
        stamp = _now()
        p = {"id": _new_id(data), "name": name, "created": stamp, "updated": stamp,
             "items": [_snap(t) for t in got][:MAX_ITEMS]}
        data["playlists"].append(p)
        return {"made": _summary(p, lib), "added": len(p["items"]), "skipped": gone}
    return _change(go)


def rename(lid, name) -> dict:
    name = _name(name)

    def go(data, lib):
        p = _find(data, lid)
        _name_free(data, name, skip=p["id"])
        p["name"], p["updated"] = name, _now()
    _change(go)
    return {}


def delete(lid) -> dict:
    def go(data, lib):
        p = _find(data, lid)
        data["playlists"] = [x for x in data["playlists"] if x is not p]
    _change(go)
    return {}


def add(lid, ids) -> dict:
    ids = _ids(ids)
    if not ids:
        raise music.MusicError(400, "no songs to add")

    def go(data, lib):
        p = _find(data, lid)
        have = {it["id"] for it in p["items"]}
        got, gone = _songs(ids, lib)
        new = [t for t in got if t["id"] not in have]
        if len(p["items"]) + len(new) > MAX_ITEMS:
            raise music.MusicError(409, "a playlist holds up to %d songs" % MAX_ITEMS)
        p["items"].extend(_snap(t) for t in new)
        p["updated"] = _now()
        return {"name": p["name"], "added": len(new), "already": len(got) - len(new), "skipped": gone}
    return _change(go)


def _items_of(data: dict, lid) -> list:
    return data["liked"] if lid == LIKED else _find(data, lid)["items"]


def _at(items: list, index, expect) -> int:
    try:
        i = int(index)
    except (TypeError, ValueError):
        raise music.MusicError(400, "index: a number")
    if not (0 <= i < len(items)) or items[i]["id"] != str(expect or ""):
        raise music.MusicError(409, "this list changed on another page; it has been reloaded")
    return i


def remove(lid, index, expect) -> dict:
    def go(data, lib):
        items = _items_of(data, lid)
        del items[_at(items, index, expect)]
        if lid != LIKED:
            _find(data, lid)["updated"] = _now()
    _change(go)
    return {}


def move(lid, index, to, expect) -> dict:
    if lid == LIKED:
        raise music.MusicError(400, "liked songs stay in the order you liked them")
    try:
        to = int(to)
    except (TypeError, ValueError):
        raise music.MusicError(400, "to: a number")

    def go(data, lib):
        p = _find(data, lid)
        it = p["items"].pop(_at(p["items"], index, expect))
        p["items"].insert(max(0, min(to, len(p["items"]))), it)
        p["updated"] = _now()
    _change(go)
    return {}


# ------------------------------------------------------- import / export
def _plain_id(p: str) -> str:
    """The library id a path would have, worked out without touching the
    disk (a playlist can name network paths); a relative or foreign path
    just gets a stable id of its own."""
    if os.path.isabs(p) or re.match(r"^[A-Za-z]:[\\/]", p) or p.startswith("\\\\"):
        key = os.path.normcase(os.path.abspath(p))
    else:
        key = "m3u:" + p
    return hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:16]


def decode_m3u(raw: bytes) -> str:
    """An .m3u8 is UTF-8; an older .m3u is often in the Windows code page."""
    raw = bytes(raw or b"")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def parse_m3u(text: str) -> list:
    """M3U / M3U8 -> [(location, "Artist - Title" from #EXTINF, seconds)]."""
    text = (text or "")[:MAX_IMPORT_CHARS]
    if "#EXT-X-" in text:
        raise music.MusicError(400, "this file is a live stream's own playlist (HLS), not a "
                                    "list of songs")
    out, info = [], ("", 0.0)
    for line in text.splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue
        if line.upper().startswith("#EXTINF"):
            m = re.match(r'#EXTINF\s*:\s*(-?[0-9.]+)(?:"[^"]*"|[^",])*,(.*)$', line, re.I)
            info = (music._text(m.group(2), 300), _secs(m.group(1))) if m else ("", 0.0)
            continue
        if line.startswith("#"):
            continue
        out.append((line, info[0], info[1]))
        info = ("", 0.0)
    return out


def _location(loc: str) -> str:
    if loc.lower().startswith("file:"):
        u = urlparse(loc)
        p = unquote(u.path)
        if re.match(r"^/[A-Za-z]:[/\\]", p):
            p = p[1:]                                   # file:///C:/x -> C:/x
        if u.netloc and u.netloc.lower() != "localhost":
            p = "//" + u.netloc + p                     # file://server/share -> UNC
        return p
    return loc


def import_m3u(name, text) -> dict:
    entries = parse_m3u(text)
    base = music._text(name, 80) or "Imported playlist"

    def go(data, lib):
        _room(data)
        items, seen, found, streams = [], set(), 0, 0
        for loc, extinf, secs in entries:
            if _STREAM.match(loc):
                streams += 1
                continue
            path = _location(loc)
            fname = re.split(r"[\\/]", path)[-1]
            artist, title = ("", extinf)
            if " - " in extinf:
                artist, title = extinf.split(" - ", 1)
            if not title.strip():
                title = os.path.splitext(fname)[0]
            t = lib.by_id.get(_plain_id(path))
            if not t:
                c = [x for x in lib.name.get(_key(fname), []) if _close(x.get("duration"), secs)]
                t = c[0] if len(c) == 1 else None
            if not t and artist.strip():
                c = lib.tag2.get((_key(title), _key(artist)), [])
                t = c[0] if len(c) == 1 else None
            if t:
                it = _snap(t)
                found += 1
            else:
                it = {"id": _plain_id(path), "title": music._text(title, 200),
                      "artist": music._text(artist, 200), "album": "",
                      "file": music._text(fname, 260), "duration": _secs(secs)}
            if it["id"] in seen:
                continue
            seen.add(it["id"])
            items.append(it)
            if len(items) >= MAX_ITEMS:
                break
        if not items:
            raise music.MusicError(400, "no songs in that file (an M3U or M3U8 playlist of "
                                        "music files)" + (": it lists only streams" if streams else ""))
        stamp = _now()
        p = {"id": _new_id(data), "name": _free_name(data, base), "created": stamp,
             "updated": stamp, "items": items}
        data["playlists"].append(p)
        return {"made": _summary(p, lib), "found": found, "missing": len(items) - found,
                "streams": streams}
    return _change(go)


def export_m3u(lid) -> dict:
    """{name, text}: an M3U8 of the list, each song's full path on this
    machine; a missing song is written as a comment line."""
    lst = get_list(lid)
    lines = ["#EXTM3U", "#PLAYLIST:" + lst["name"]]
    for v in lst["items"]:
        label = " - ".join(x for x in (v.get("artist"), v.get("title")) if x) or v.get("file") or "?"
        path = None
        if not v.get("missing"):
            try:
                path = music.track_path(v["id"])
            except music.MusicError:
                path = None
        if path:
            secs = int(round(_secs(v.get("duration")))) or -1
            lines.append("#EXTINF:%d,%s" % (secs, label))
            lines.append(path)
        else:
            lines.append("# missing: %s" % label)
    fname = re.sub(r"[^A-Za-z0-9 ._-]+", "_", lst["name"]).strip(" ._") or "playlist"
    return {"name": fname[:60] + ".m3u8", "text": "\n".join(lines) + "\n"}
