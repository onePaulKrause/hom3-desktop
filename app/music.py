"""HOM3 Music: radio stations and your own music. ASCII-only.

Everything here runs on this machine and stays in data/:
  data/music/                 your HOM3 music folder (always in the library)
  data/music/uploads/         songs added from a browser ("Add music")
  data/creator/               your releases (Studio, app/creator.py): always
                              in the library too; a track with no tags of its
                              own takes its release's title and artist
  data/received/              releases you were sent and HOM3 checked
                              (app/creator_received.py): in the library the
                              same way, once there is one
  data/music_config.json      extra folders, your stations, favorites,
                              hidden built-in stations, songs you noted
  data/music_index.json       what the last scan found (rebuilt any time)

Your folders are only ever READ: nothing here moves, renames, tags or
deletes a file in them. The one exception is a song you uploaded here,
which you can delete here.

Two things reach the network, and only when you ask, through the app's one
egress door (app/net.py guarded_urlopen), so airgap refuses them before any
socket opens:
  now_playing()       the song title a station sends inside its stream
                      (ICY metadata), only for a station you are playing
  directory_search()  the open Radio Browser station directory
  directory_browse()  (radio-browser.info), only when you search it or
                      browse it by style, by country or by most played
: your search words, or the style or country
                      you picked, go there and nothing else
Lyrics (lyrics()) never reach the network: they are read from the
song's own tags or from a text file next to it.
Playing a station itself is your browser connecting to that station.
No accounts, no play counts, no listening history leave this machine.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import socket
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode, urlparse

from app import music_tags

CONFIG_NAME = "music_config.json"
INDEX_NAME = "music_index.json"
SCAN_EXT = {e for e in music_tags.AUDIO_TYPES if e != ".mp4"}   # .mp4 is mostly video
MAX_FOLDERS = 16
MAX_TRACKS = 50000
MAX_WALK = 400000
MAX_DEPTH = 14
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
MAX_STATIONS = 500
MAX_HEARD = 200
SKIP_DIRS = {"$recycle.bin", "system volume information", "node_modules",
             "__pycache__", "windows", "program files", "program files (x86)",
             "programdata", "appdata", "proc", "sys", "dev"}
COVER_NAMES = ("cover", "folder", "front", "album", "albumart", "albumartsmall")
COVER_EXT = (".jpg", ".jpeg", ".png", ".webp")
UA = "HOM3-Music/1.0"          # a plain, speaking name (Radio Browser asks for one)
NOW_PLAYING_TTL = 20.0
DIRECTORY_FALLBACK = ("de2.api.radio-browser.info", "fi1.api.radio-browser.info")

# The six stations the Comms radio has carried; you can hide any of them.
PRESETS = (
    {"id": "klove", "name": "K-LOVE",
     "url": "https://maestro.emfcdn.com/stream_for/k-love/web/aac",
     "tags": ["christian", "contemporary"]},
    {"id": "npr", "name": "NPR Live",
     "url": "https://npr-ice.streamguys1.com/live.mp3", "tags": ["news", "talk"]},
    {"id": "bbc-world", "name": "BBC World Service",
     "url": "https://stream.live.vc.bbcmedia.co.uk/bbc_world_service",
     "tags": ["news", "world"]},
    {"id": "kexp", "name": "KEXP Seattle",
     "url": "https://kexp.streamguys1.com/kexp160.aac", "tags": ["indie", "eclectic"]},
    {"id": "soma-groovesalad", "name": "SomaFM Groove Salad",
     "url": "https://ice1.somafm.com/groovesalad-128-mp3",
     "tags": ["ambient", "downtempo"]},
    {"id": "soma-dronezone", "name": "SomaFM Drone Zone",
     "url": "https://ice1.somafm.com/dronezone-128-mp3", "tags": ["ambient", "drone"]},
)
_PRESET_IDS = {p["id"] for p in PRESETS}


class MusicError(Exception):
    """A refusal with an HTTP-ish code and a plain-English reason."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


_LOCK = threading.RLock()


# ------------------------------------------------------------------ paths
def _data_dir() -> Path:
    from app import config
    return Path(config.DATA_DIR)


def music_dir() -> Path:
    return _data_dir() / "music"


def uploads_dir() -> Path:
    return music_dir() / "uploads"


def creator_dir() -> Path:
    """Your releases (app/creator.py): read like the music folder."""
    return _data_dir() / "creator"


def received_dir() -> Path:
    """Releases you were sent (app/creator_received.py): read like the
    music folder once there is one."""
    return _data_dir() / "received"


def _config_path() -> Path:
    return _data_dir() / CONFIG_NAME


def _index_path() -> Path:
    return _data_dir() / INDEX_NAME


def _norm(p) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def _inside(path: str, folder: str) -> bool:
    path, folder = _norm(path), _norm(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="ascii", newline="\n") as f:
        json.dump(data, f, ensure_ascii=True, indent=1, sort_keys=True)
    os.replace(tmp, path)


# ----------------------------------------------------------------- config
def load_config() -> dict:
    cfg = {"folders": [], "stations": [], "hidden": [], "favorites": [], "heard": []}
    try:
        with open(_config_path(), encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k in cfg:
                if isinstance(raw.get(k), list):
                    cfg[k] = raw[k]
    except (OSError, ValueError):
        pass
    cfg["folders"] = [str(x) for x in cfg["folders"] if isinstance(x, str)][:MAX_FOLDERS]
    cfg["stations"] = [s for s in cfg["stations"] if isinstance(s, dict)
                       and isinstance(s.get("url"), str) and isinstance(s.get("id"), str)][:MAX_STATIONS]
    cfg["hidden"] = [x for x in cfg["hidden"] if x in _PRESET_IDS]
    cfg["favorites"] = [x for x in cfg["favorites"] if isinstance(x, str)][:MAX_STATIONS]
    cfg["heard"] = [h for h in cfg["heard"] if isinstance(h, dict)][:MAX_HEARD]
    return cfg


def save_config(cfg: dict) -> None:
    out = {"version": 1}
    out.update({k: cfg.get(k, []) for k in ("folders", "stations", "hidden", "favorites", "heard")})
    _atomic_write(_config_path(), out)


def airgap_on() -> bool:
    try:
        from app import sec_tools
        return bool(sec_tools.airgap_on())
    except Exception:
        return False


# ---------------------------------------------------------------- text/url
def _text(s, n: int) -> str:
    s = "" if s is None else str(s)
    s = "".join(ch for ch in s if ch >= " " and ch != "\x7f")
    return re.sub(r"\s+", " ", s).strip()[:n]


def clean_url(url) -> str:
    u = str(url or "").strip()
    if not u:
        raise MusicError(400, "enter the station's stream address (http:// or https://)")
    if len(u) > 2048 or any(ch <= " " or ch == "\x7f" for ch in u):
        raise MusicError(400, "that address has spaces or hidden characters in it")
    p = urlparse(u)
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        raise MusicError(400, "a stream address starts with http:// or https://")
    if "@" in p.netloc:
        raise MusicError(400, "an address with a user name or password in it is not accepted")
    return u


def is_local_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.startswith("127.")


def station_id(url: str) -> str:
    return "u-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]


def _tags(tags) -> list:
    if isinstance(tags, str):
        tags = re.split(r"[,;/]", tags)
    out = []
    for t in tags or []:
        t = _text(t, 24).lower()
        if t and t not in out:
            out.append(t)
    return out[:6]


# --------------------------------------------------------------- stations
def stations(cfg: dict | None = None) -> list:
    cfg = cfg or load_config()
    fav = set(cfg["favorites"])
    out = []
    for p in PRESETS:
        if p["id"] in cfg["hidden"]:
            continue
        out.append(dict(p, kind="preset", favorite=p["id"] in fav, local=is_local_url(p["url"])))
    for s in cfg["stations"]:
        out.append({"id": s["id"], "name": _text(s.get("name"), 80) or urlparse(s["url"]).hostname,
                    "url": s["url"], "tags": _tags(s.get("tags")), "kind": "added",
                    "favorite": s["id"] in fav, "local": is_local_url(s["url"])})
    return out


def _known_station_url(url: str, cfg: dict) -> bool:
    return any(s["url"] == url for s in PRESETS) or any(s.get("url") == url for s in cfg["stations"])


def add_station(name, url, tags=None) -> dict:
    url = clean_url(url)
    name = _text(name, 80) or (urlparse(url).hostname or "station")
    with _LOCK:
        cfg = load_config()
        for p in PRESETS:
            if p["url"] == url:
                if p["id"] in cfg["hidden"]:
                    cfg["hidden"].remove(p["id"])
                    save_config(cfg)
                return dict(p, kind="preset")
        for s in cfg["stations"]:
            if s["url"] == url:
                s["name"] = name
                if tags is not None:
                    s["tags"] = _tags(tags)
                save_config(cfg)
                return dict(s, kind="added")
        if len(cfg["stations"]) >= MAX_STATIONS:
            raise MusicError(409, "you have %d stations; remove some first" % MAX_STATIONS)
        s = {"id": station_id(url), "name": name, "url": url, "tags": _tags(tags)}
        cfg["stations"].append(s)
        save_config(cfg)
        return dict(s, kind="added")


def remove_station(sid: str) -> None:
    with _LOCK:
        cfg = load_config()
        if sid in _PRESET_IDS:
            if sid not in cfg["hidden"]:
                cfg["hidden"].append(sid)
        else:
            before = len(cfg["stations"])
            cfg["stations"] = [s for s in cfg["stations"] if s["id"] != sid]
            if len(cfg["stations"]) == before:
                raise MusicError(404, "no such station")
        cfg["favorites"] = [x for x in cfg["favorites"] if x != sid]
        save_config(cfg)


def restore_presets() -> None:
    with _LOCK:
        cfg = load_config()
        cfg["hidden"] = []
        save_config(cfg)


def set_favorite(sid: str, on: bool) -> None:
    with _LOCK:
        cfg = load_config()
        if not any(s["id"] == sid for s in stations(cfg)):
            raise MusicError(404, "no such station")
        cfg["favorites"] = [x for x in cfg["favorites"] if x != sid]
        if on:
            cfg["favorites"].append(sid)
        save_config(cfg)


def parse_playlist(text: str) -> list:
    """M3U / M3U8 station lists and PLS files -> [(name, url)]."""
    text = (text or "")[:1024 * 1024]
    if "#EXT-X-" in text:
        raise MusicError(400, "this file is a live stream's own playlist (HLS), not a "
                              "list of stations: add the address you downloaded it from "
                              "as a station instead")
    out = []
    if re.search(r"^\s*\[playlist\]", text, re.I | re.M):
        files, titles = {}, {}
        for line in text.splitlines():
            m = re.match(r"\s*(File|Title)(\d+)\s*=\s*(.*)$", line, re.I)
            if m:
                (files if m.group(1).lower() == "file" else titles)[int(m.group(2))] = m.group(3).strip()
        for n in sorted(files):
            out.append((titles.get(n, ""), files[n]))
    else:
        name = ""
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.upper().startswith("#EXTINF"):
                name = line.split(",", 1)[1].strip() if "," in line else ""
            elif line.startswith("#"):
                continue
            else:
                out.append((name, line))
                name = ""
    return out[:MAX_STATIONS]


def import_playlist(text: str) -> dict:
    added, skipped = [], 0
    for name, url in parse_playlist(text):
        try:
            added.append(add_station(name, url))
        except MusicError:
            skipped += 1
    if not added:
        raise MusicError(400, "no usable station addresses in that file (an M3U or PLS "
                              "list of http:// or https:// streams)")
    return {"added": len(added), "skipped": skipped, "stations": added}


# ------------------------------------------------------------------ heard
def note_heard(title, station="") -> dict:
    title = _text(title, 200)
    if not title:
        raise MusicError(400, "nothing to note")
    with _LOCK:
        cfg = load_config()
        item = {"title": title, "station": _text(station, 80),
                "at": time.strftime("%Y-%m-%d %H:%M", time.localtime())}
        cfg["heard"] = [h for h in cfg["heard"] if h.get("title") != title]
        cfg["heard"].insert(0, item)
        cfg["heard"] = cfg["heard"][:MAX_HEARD]
        save_config(cfg)
        return item


def forget_heard(title=None) -> None:
    with _LOCK:
        cfg = load_config()
        cfg["heard"] = [] if title is None else [h for h in cfg["heard"] if h.get("title") != title]
        save_config(cfg)


# ---------------------------------------------------------------- folders
def _system_path(p: Path) -> bool:
    s = _norm(p)
    if Path(s).anchor and _norm(Path(s).anchor) == s:
        return True                                   # a drive or filesystem root
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    for bad in ([windir] if windir else []) + ["/proc", "/sys", "/dev", "/etc", "/bin", "/usr"]:
        if bad and _inside(s, bad):
            return True
    return False


def folders(cfg: dict | None = None) -> list:
    cfg = cfg or load_config()
    out = [{"path": str(music_dir()), "label": "HOM3 music folder", "default": True},
           {"path": str(creator_dir()), "label": "Your releases (Studio)", "default": True}]
    if os.path.isdir(received_dir()):
        out.append({"path": str(received_dir()), "label": "Releases you received", "default": True})
    for p in cfg["folders"]:
        out.append({"path": p, "label": p, "default": False})
    for f in out:
        f["exists"] = os.path.isdir(f["path"])
    return out


def suggested_folders(cfg: dict | None = None) -> list:
    cfg = cfg or load_config()
    have = {_norm(f["path"]) for f in folders(cfg)}
    out = []
    try:
        home = Path.home()
    except Exception:
        return out
    for name in ("Music", "Downloads"):
        p = home / name
        if p.is_dir() and _norm(p) not in have:
            out.append({"path": str(p), "label": name})
    return out


def add_folder(path) -> list:
    raw = _text(path, 1024).strip().strip('"')
    if not raw:
        raise MusicError(400, "type the folder's full path, for example C:\\Users\\you\\Music")
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        raise MusicError(400, "use the folder's full path, for example C:\\Users\\you\\Music")
    if not p.is_dir():
        raise MusicError(404, "no folder at that path on this machine")
    if _system_path(p):
        raise MusicError(400, "pick a music folder, not a whole drive or a system folder")
    with _LOCK:
        cfg = load_config()
        have = {_norm(f["path"]) for f in folders(cfg)}
        if _norm(p) in have:
            raise MusicError(409, "that folder is already in your library")
        if len(cfg["folders"]) >= MAX_FOLDERS - 1:
            raise MusicError(409, "up to %d folders" % MAX_FOLDERS)
        cfg["folders"].append(str(p))
        save_config(cfg)
        return folders(cfg)


def remove_folder(path) -> list:
    with _LOCK:
        cfg = load_config()
        keep = [p for p in cfg["folders"] if _norm(p) != _norm(path) and p != path]
        if len(keep) == len(cfg["folders"]):
            raise MusicError(404, "that folder is not in your library (the HOM3 music folder, your "
                                  "releases and the releases you received always are)")
        cfg["folders"] = keep
        save_config(cfg)
        return folders(cfg)


# ------------------------------------------------------------------ index
_INDEX = {"stamp": None, "data": None, "by_id": {}}
_SCAN = {"running": False, "found": 0, "folder": "", "started": None,
         "finished": None, "error": None}
_SCAN_LOCK = threading.Lock()


def track_id(path) -> str:
    return hashlib.sha1(_norm(path).encode("utf-8")).hexdigest()[:16]


def _load_index() -> dict:
    p = _index_path()
    try:
        stamp = (p.stat().st_mtime_ns, p.stat().st_size)
    except OSError:
        stamp = None
    with _LOCK:
        if _INDEX["data"] is not None and _INDEX["stamp"] == stamp:
            return _INDEX["data"]
        data = {"scanned_at": None, "tracks": []}
        if stamp is not None:
            try:
                with open(p, encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and isinstance(raw.get("tracks"), list):
                    data = {"scanned_at": raw.get("scanned_at"),
                            "tracks": [t for t in raw["tracks"] if isinstance(t, dict) and "id" in t and "path" in t]}
            except (OSError, ValueError):
                pass
        _INDEX.update(stamp=stamp, data=data, by_id={t["id"]: t for t in data["tracks"]})
        return data


def _save_index(data: dict) -> None:
    with _LOCK:
        _atomic_write(_index_path(), {"version": 1, "scanned_at": data.get("scanned_at"),
                                      "tracks": data["tracks"]})
        _INDEX["stamp"] = None        # reload on next read


def _release_parents(parents) -> tuple:
    """In data/creator/<release id>/ the folder name says nothing; the
    release's artist and title stand in for the Artist/Album folders."""
    if not parents:
        return ()
    try:
        with open(creator_dir() / parents[0] / "release.json", encoding="utf-8") as f:
            raw = json.load(f)
        title = _text(raw.get("title"), 120)
        artist = _text(raw.get("artist"), 120)
    except (OSError, ValueError, AttributeError):
        return ()
    return tuple(x for x in (artist, title) if x) if title else ()


def _received_doc(rid) -> tuple:
    """(Title, artist, cover file name) of a release you received, from
    the signed entry in data/received/<id>/release.json; ("", "", None) when
    it cannot be read."""
    try:
        with open(received_dir() / str(rid) / "release.json", encoding="utf-8") as f:
            p = json.load(f)["entry"]["payload"]
        cover = p.get("cover")
        return (_text(p.get("title"), 120), _text(p.get("artist"), 120),
                cover if isinstance(cover, str) and cover == os.path.basename(cover) else None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ("", "", None)


def _received_parents(parents) -> tuple:
    """data/received/<id>/files/: the release's artist and title stand
    in for the Artist/Album folders, as for your own releases."""
    if not parents:
        return ()
    title, artist, _cover = _received_doc(parents[0])
    return tuple(x for x in (artist, title) if x) if title else ()


def _entry(path: str, root: str, parents, old: dict | None) -> dict:
    st = os.stat(path)
    if old and old.get("size") == st.st_size and old.get("mtime") == int(st.st_mtime):
        return old
    if _norm(root) == _norm(creator_dir()):
        parents = _release_parents(parents)
    elif _norm(root) == _norm(received_dir()):
        parents = _received_parents(parents)
    info = music_tags.describe(path, parents)
    e = {"id": track_id(path), "path": path, "root": root,
         "rel": os.path.relpath(path, root).replace(os.sep, "/"),
         "size": st.st_size, "mtime": int(st.st_mtime),
         "ext": os.path.splitext(path)[1].lower()}
    e.update(info)
    e["uploaded"] = _inside(path, str(uploads_dir()))
    return e


def _walk(root: str, budget: dict):
    root_depth = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        depth = dirpath.rstrip(os.sep).count(os.sep) - root_depth
        if depth >= MAX_DEPTH:
            dirnames[:] = []
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and d.lower() not in SKIP_DIRS)
        rel = os.path.relpath(dirpath, root)
        parents = () if rel == "." else tuple(rel.split(os.sep))
        for fn in sorted(filenames):
            budget["walked"] += 1
            if budget["walked"] > MAX_WALK or budget["found"] >= MAX_TRACKS:
                return
            if os.path.splitext(fn)[1].lower() in SCAN_EXT:
                p = os.path.join(dirpath, fn)
                if os.path.isfile(p) and not os.path.islink(p):
                    budget["found"] += 1
                    yield p, parents


def scan_now() -> dict:
    """Walk every folder, reuse unchanged entries, write the index."""
    music_dir().mkdir(parents=True, exist_ok=True)
    old = {t["path"]: t for t in _load_index()["tracks"]}
    tracks, seen = [], set()
    budget = {"walked": 0, "found": 0}
    for f in folders():
        if not f["exists"]:
            continue
        root = os.path.realpath(f["path"])
        _SCAN["folder"] = f["label"]
        for path, parents in _walk(root, budget):
            tid = track_id(path)
            if tid in seen:
                continue
            seen.add(tid)
            try:
                tracks.append(_entry(path, root, parents, old.get(path)))
            except OSError:
                continue
            _SCAN["found"] = len(tracks)
    data = {"scanned_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()), "tracks": tracks}
    _save_index(data)
    return data


def start_scan() -> bool:
    """Background scan; False if one is already running."""
    if not _SCAN_LOCK.acquire(blocking=False):
        return False
    _SCAN.update(running=True, found=0, folder="", error=None,
                 started=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()))

    def run():
        try:
            scan_now()
        except Exception as e:      # reported, never raised into a request
            _SCAN["error"] = _text(e, 200)
        finally:
            _SCAN.update(running=False, finished=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()))
            _SCAN_LOCK.release()

    threading.Thread(target=run, name="hom3-music-scan", daemon=True).start()
    return True


def scan_status() -> dict:
    data = _load_index()
    return dict(_SCAN, scanned_at=data.get("scanned_at"), tracks=len(data["tracks"]))


_PUBLIC = ("id", "rel", "ext", "size", "title", "artist", "album", "albumartist",
           "track", "disc", "year", "genre", "duration", "cover", "uploaded")


def public(t: dict, folder_labels: dict | None = None) -> dict:
    out = {k: t.get(k) for k in _PUBLIC}
    out["file"] = os.path.basename(t.get("path", ""))
    if folder_labels is not None:
        out["folder"] = folder_labels.get(_norm(t.get("root", "")), "")
    return out


def tracks() -> list:
    labels = {_norm(f["path"]): f["label"] for f in folders()}
    live = set(labels)
    out = []
    for t in _load_index()["tracks"]:
        if _norm(t.get("root", "")) in live:
            out.append(public(t, labels))
    return out


def public_by_ids(ids) -> dict:
    """{track id: what the library shows for it} for these ids (the
    ones it has; for Studio's release page and the Releases shelf)."""
    _load_index()
    labels = {_norm(f["path"]): f["label"] for f in folders()}
    out = {}
    for tid in ids:
        t = _INDEX["by_id"].get(tid)
        if t is not None:
            out[tid] = public(t, labels)
    return out


def track_path(tid: str) -> str:
    """The file behind a track id, re-checked on every request: still in
    the index, still inside a folder that is in your library now, still an
    audio file that exists."""
    if not re.fullmatch(r"[0-9a-f]{16}", str(tid or "")):
        raise MusicError(404, "no such song")
    _load_index()
    t = _INDEX["by_id"].get(tid)
    if not t:
        raise MusicError(404, "no such song (rescan in Folders if you just added it)")
    path = t["path"]
    if not any(_inside(path, f["path"]) for f in folders() if f["exists"]):
        raise MusicError(404, "that song's folder is no longer in your library")
    if os.path.splitext(path)[1].lower() not in SCAN_EXT or not os.path.isfile(path):
        raise MusicError(404, "that file is gone (moved or deleted); rescan in Folders")
    return path


_COVERS: dict = {}


def forget_covers() -> None:
    """Forget the covers read so far. Studio calls this when a
    release's cover is set, replaced or removed: its tracks show the
    release's cover, and this cache is keyed by the song, not the picture."""
    _COVERS.clear()


def cover_for(tid: str) -> tuple:
    path = track_path(tid)
    key = (tid, os.path.getmtime(path))
    if key in _COVERS:
        return _COVERS[key]
    found = music_tags.read_cover(path)
    if not found:
        d = os.path.dirname(path)
        try:
            names = {n.lower(): n for n in os.listdir(d)}
        except OSError:
            names = {}
        if _inside(path, str(received_dir())):
            # A release you received: the cover its signed entry names
            rel = os.path.relpath(path, os.path.realpath(str(received_dir()))).split(os.sep)
            want = _received_doc(rel[0])[2] if len(rel) == 3 else None
            n = names.get(want.lower()) if want and want.lower().endswith(COVER_EXT) else None
            if n and os.path.getsize(os.path.join(d, n)) <= music_tags.MAX_COVER_BYTES:
                with open(os.path.join(d, n), "rb") as f:
                    found = music_tags._pic(f.read())
        for stem in (COVER_NAMES if not found else ()):
            for ext in COVER_EXT:
                n = names.get(stem + ext)
                if n:
                    p = os.path.join(d, n)
                    if os.path.getsize(p) <= music_tags.MAX_COVER_BYTES:
                        with open(p, "rb") as f:
                            found = music_tags._pic(f.read())
                    if found:
                        break
            if found:
                break
    if not found:
        raise MusicError(404, "no cover for this song")
    if len(_COVERS) > 64:
        _COVERS.clear()
    _COVERS[key] = found
    return found


def parse_range(header, size: int):
    """'bytes=a-b' / 'bytes=a-' / 'bytes=-n' -> (start, end) inclusive;
    None = serve the whole file; 'bad' = not satisfiable (416)."""
    if not header:
        return None
    m = re.fullmatch(r"\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*", str(header))
    if not m or (not m.group(1) and not m.group(2)):
        return None                    # unknown or multi-range: whole file
    if not m.group(1):
        n = int(m.group(2))
        if n == 0:
            return "bad"
        return (max(size - n, 0), size - 1)
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else size - 1
    end = min(end, size - 1)
    if start >= size or start > end:
        return "bad"
    return (start, end)


def read_chunks(path: str, start: int, end: int, chunk: int = 65536):
    with open(path, "rb") as f:
        f.seek(start)
        left = end - start + 1
        while left > 0:
            b = f.read(min(chunk, left))
            if not b:
                return
            left -= len(b)
            yield b


# ---------------------------------------------------------------- uploads
_SNIFF = (b"ID3", b"fLaC", b"OggS", b"RIFF", b"\x1aE\xdf\xa3")


def safe_name(name) -> str:
    base = os.path.basename(str(name or "").replace("\\", "/"))
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "", base)
    base = re.sub(r"\s+", " ", base).strip(" .")
    stem, ext = os.path.splitext(base)
    if ext.lower() not in SCAN_EXT:
        raise MusicError(415, "add music files: %s" % ", ".join(sorted(SCAN_EXT)))
    stem = stem[:120].strip(" .") or "song"
    return stem + ext.lower()


def _looks_like_audio(head: bytes) -> bool:
    if head.startswith(_SNIFF):
        return True
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return True
    return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


class Upload:
    """One file arriving from a browser, written straight to disk."""

    def __init__(self, name):
        self.name = safe_name(name)
        self.dir = uploads_dir()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.tmp = self.dir / (".%s.part" % os.urandom(6).hex())
        self.f = open(self.tmp, "wb")
        self.n = 0
        self.head = b""

    def write(self, chunk: bytes) -> None:
        self.n += len(chunk)
        if self.n > MAX_UPLOAD_BYTES:
            self.abort()
            raise MusicError(413, "a single song can be up to 1 GB")
        if len(self.head) < 16:
            self.head += chunk[:16]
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
        if self.n == 0 or not _looks_like_audio(self.head):
            self.abort()
            raise MusicError(415, "that file does not look like a song (nothing was kept)")
        stem, ext = os.path.splitext(self.name)
        dest, k = self.dir / self.name, 2
        while dest.exists():
            dest, k = self.dir / ("%s (%d)%s" % (stem, k, ext)), k + 1
        os.replace(self.tmp, dest)
        return add_to_index(str(dest))


def add_to_index(path: str) -> dict:
    root = os.path.realpath(str(music_dir()))
    rel = os.path.relpath(os.path.dirname(os.path.realpath(path)), root)
    parents = () if rel == "." else tuple(p for p in rel.split(os.sep) if p != "uploads")
    e = _entry(os.path.realpath(path), root, parents, None)
    with _LOCK:
        data = _load_index()
        data = {"scanned_at": data.get("scanned_at"),
                "tracks": [t for t in data["tracks"] if t["id"] != e["id"]] + [e]}
        _save_index(data)
    labels = {_norm(f["path"]): f["label"] for f in folders()}
    return public(e, labels)


def add_release_track(path: str) -> dict:
    """Index one track of a Studio release now (as an upload is), with
    the release's title and artist for whatever its tags leave empty; so
    is a track of a release you received."""
    real = os.path.realpath(str(path))
    root = os.path.realpath(str(creator_dir()))
    if not _inside(real, root):
        root = os.path.realpath(str(received_dir()))
    if not _inside(real, root) or os.path.splitext(real)[1].lower() not in SCAN_EXT:
        raise MusicError(400, "not a track of a release")
    rel = os.path.relpath(os.path.dirname(real), root)
    parents = () if rel == "." else tuple(rel.split(os.sep))
    e = _entry(real, root, parents, None)
    with _LOCK:
        data = _load_index()
        data = {"scanned_at": data.get("scanned_at"),
                "tracks": [t for t in data["tracks"] if t["id"] != e["id"]] + [e]}
        _save_index(data)
    labels = {_norm(f["path"]): f["label"] for f in folders()}
    return public(e, labels)


def drop_from_index(paths) -> None:
    """Forget these files (a release's track removed or deleted)."""
    ids = {track_id(p) for p in paths}
    with _LOCK:
        data = _load_index()
        keep = [t for t in data["tracks"] if t["id"] not in ids]
        if len(keep) != len(data["tracks"]):
            _save_index({"scanned_at": data.get("scanned_at"), "tracks": keep})


def delete_upload(tid: str) -> None:
    path = track_path(tid)
    if _inside(path, str(creator_dir())):
        raise MusicError(403, "this song belongs to a release: remove it in Studio")
    if _inside(path, str(received_dir())):
        raise MusicError(403, "this song belongs to a release you received: remove the release in Studio")
    if not _inside(path, str(uploads_dir())):
        raise MusicError(403, "only songs added here can be deleted here; HOM3 never "
                              "changes the files in your own folders")
    os.remove(path)
    with _LOCK:
        data = _load_index()
        _save_index({"scanned_at": data.get("scanned_at"),
                     "tracks": [t for t in data["tracks"] if t["id"] != tid]})


# ------------------------------------------------------ now playing (ICY)
_NP: dict = {}
_DIR_SEEN: dict = {}


def parse_stream_title(meta: bytes):
    s = meta.rstrip(b"\x00")
    try:
        s = s.decode("utf-8")
    except UnicodeDecodeError:
        s = s.decode("latin-1")
    m = re.search(r"StreamTitle='(.*?)';", s, re.S) or re.search(r"StreamTitle='(.*)'", s, re.S)
    if not m:
        return None
    t = _text(m.group(1), 200)
    return t if t and t not in ("-", "Unknown", "unknown") else None


def _read_exact(resp, n: int) -> bytes:
    out = b""
    while len(out) < n:
        b = resp.read(n - len(out))
        if not b:
            break
        out += b
    return out


def now_playing(url, opener=None, timeout: float = 6.0) -> dict:
    url = clean_url(url)
    cfg = load_config()
    if not (_known_station_url(url, cfg) or url in _DIR_SEEN):
        raise MusicError(404, "song titles are read only for your stations")
    hit = _NP.get(url)
    if hit and time.time() - hit[0] < NOW_PLAYING_TTL:
        return hit[1]
    if airgap_on():
        return {"ok": False, "reason": "airgap", "title": None}
    if urlparse(url).path.lower().endswith(".m3u8"):
        res = {"ok": True, "title": None, "note": "this station does not send song titles"}
        _NP[url] = (time.time(), res)
        return res
    if opener is None:
        from app import net
        opener = net.guarded_urlopen
    req = urllib.request.Request(url, headers={"Icy-MetaData": "1", "User-Agent": UA})
    try:
        resp = opener(req, timeout=timeout)
    except Exception as e:
        if type(e).__name__ == "EgressBlocked":
            return {"ok": False, "reason": "airgap", "title": None}
        return {"ok": False, "reason": "unreachable", "title": None, "detail": _text(e, 120)}
    title, name = None, None
    try:
        name = _text(resp.headers.get("icy-name"), 80) or None
        try:
            metaint = int(resp.headers.get("icy-metaint") or 0)
        except ValueError:
            metaint = 0
        if 0 < metaint <= 256 * 1024:
            for _ in range(3):
                if len(_read_exact(resp, metaint)) < metaint:
                    break
                lb = resp.read(1)
                if not lb:
                    break
                n = lb[0] * 16
                if n:
                    title = parse_stream_title(_read_exact(resp, n))
                    if title:
                        break
    except Exception:
        pass
    finally:
        try:
            resp.close()
        except Exception:
            pass
    res = {"ok": True, "title": title, "name": name}
    if not title:
        res["note"] = "this station does not send song titles"
    _NP[url] = (time.time(), res)
    if len(_NP) > 200:
        _NP.clear()
    return res


# ------------------------------------------------- station directory search
def _directory_hosts() -> list:
    from app import egress_guard
    egress_guard.check("https://all.api.radio-browser.info/", why="music station search")
    hosts = []
    try:
        infos = socket.getaddrinfo("all.api.radio-browser.info", 443, proto=socket.IPPROTO_TCP)
        for ip in sorted({i[4][0] for i in infos})[:8]:
            try:
                name = socket.gethostbyaddr(ip)[0].lower()
            except OSError:
                continue
            if name.endswith(".api.radio-browser.info") and name not in hosts:
                hosts.append(name)
    except OSError:
        pass
    random.shuffle(hosts)
    for h in DIRECTORY_FALLBACK:
        if h not in hosts:
            hosts.append(h)
    return hosts


def _clean_result(r: dict):
    try:
        url = clean_url(r.get("url_resolved") or r.get("url"))
    except MusicError:
        return None
    try:
        br = int(r.get("bitrate") or 0)
    except (TypeError, ValueError):
        br = 0
    return {"name": _text(r.get("name"), 80) or urlparse(url).hostname,
            "url": url, "tags": _tags(r.get("tags"))[:5],
            "country": _text(r.get("countrycode"), 2).upper(),
            "codec": _text(r.get("codec"), 12), "bitrate": br,
            "hls": bool(r.get("hls") in (1, True, "1")), "kind": "directory"}


def _directory_get(opener, scheme: str, host: str, params: dict) -> list:
    """One question to the station directory: /json/stations/search."""
    req = urllib.request.Request("%s://%s/json/stations/search?%s" % (scheme, host, urlencode(params)),
                                 headers={"User-Agent": UA, "Accept": "application/json"})
    resp = opener(req, timeout=8)
    try:
        body = resp.read(2 * 1024 * 1024 + 1)
    finally:
        resp.close()
    if len(body) > 2 * 1024 * 1024:
        raise ValueError("directory answer too large")
    data = json.loads(body.decode("utf-8", "replace"))
    return data if isinstance(data, list) else []


def _directory_stations(raw: list) -> list:
    """The directory's answer as stations HOM3 can play, each address once."""
    out, urls = [], set()
    for r in raw:
        if not isinstance(r, dict) or r.get("lastcheckok") in (0, False, "0"):
            continue
        c = _clean_result(r)
        if c and c["url"] not in urls:
            urls.add(c["url"])
            out.append(c)
            _DIR_SEEN[c["url"]] = time.time()
    if len(_DIR_SEEN) > 2000:
        cut = time.time() - 3600
        for k in [k for k, t in _DIR_SEEN.items() if t < cut]:
            _DIR_SEEN.pop(k, None)
    return out


def _directory_door(opener, hosts, what: str) -> tuple:
    if airgap_on():
        raise MusicError(409, "airgap is on: %s is sealed (nothing leaves this machine)" % what)
    if opener is None:
        from app import net
        opener = net.guarded_urlopen
    try:
        hosts = list(hosts) if hosts else _directory_hosts()
    except Exception as e:
        if type(e).__name__ == "EgressBlocked":
            raise MusicError(409, "airgap is on: %s is sealed" % what)
        hosts = list(DIRECTORY_FALLBACK)
    return opener, hosts


def directory_search(q, opener=None, hosts=None, limit: int = 40, scheme: str = "https") -> list:
    q = _text(q, 60)
    if not q:
        return []
    opener, hosts = _directory_door(opener, hosts, "station search")
    last = None
    for host in hosts[:4]:
        try:
            ask = {"limit": limit, "hidebroken": "true", "order": "votes", "reverse": "true"}
            raw = _directory_get(opener, scheme, host, dict({"name": q}, **ask))
            if len(raw) < 10:
                raw += _directory_get(opener, scheme, host, dict({"tag": q}, **ask))
        except Exception as e:
            if type(e).__name__ == "EgressBlocked":
                raise MusicError(409, "airgap is on: station search is sealed")
            last = e
            continue
        return _directory_stations(raw)[:limit]
    raise MusicError(502, "the station directory did not answer; try again in a minute"
                     + (" (%s)" % _text(last, 80) if last else ""))


BROWSE_PAGE = 60
BROWSE_PAGES = 20


def directory_browse(by, value="", page=0, opener=None, hosts=None, scheme: str = "https") -> dict:
    """Stations from the open directory without a search word: by
    style (by="tag", a word such as jazz), by country (by="country", a
    two-letter code) or the most played everywhere (by="top"; value "votes"
    for the most voted). One page of BROWSE_PAGE; "more" says there is a
    next one. Only the style or the country you picked goes out."""
    try:
        page = max(0, min(int(page or 0), BROWSE_PAGES - 1))
    except (TypeError, ValueError):
        page = 0
    ask = {"limit": BROWSE_PAGE + 1, "offset": page * BROWSE_PAGE, "hidebroken": "true",
           "order": "clickcount", "reverse": "true"}
    by = str(by or "")
    if by == "tag":
        tag = _text(value, 40).lower()
        if not tag:
            raise MusicError(400, "pick a style")
        ask.update(tag=tag, tagExact="true")
    elif by == "country":
        code = _text(value, 8).upper()
        if not re.fullmatch(r"[A-Z]{2}", code):
            raise MusicError(400, "a country is its two-letter code, for example DE")
        ask["countrycode"] = code
    elif by == "top":
        if str(value or "") == "votes":
            ask["order"] = "votes"
    else:
        raise MusicError(400, "by: tag, country or top")
    opener, hosts = _directory_door(opener, hosts, "the station directory")
    last = None
    for host in hosts[:4]:
        try:
            raw = _directory_get(opener, scheme, host, ask)
        except Exception as e:
            if type(e).__name__ == "EgressBlocked":
                raise MusicError(409, "airgap is on: the station directory is sealed")
            last = e
            continue
        return {"results": _directory_stations(raw[:BROWSE_PAGE]), "page": page,
                "more": len(raw) > BROWSE_PAGE and page < BROWSE_PAGES - 1}
    raise MusicError(502, "the station directory did not answer; try again in a minute"
                     + (" (%s)" % _text(last, 80) if last else ""))


# ----------------------------------------------------------------- lyrics
LYRICS_BYTES = 256 * 1024
_LRC_STAMPS = re.compile(r"^((?:\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\])+)(.*)$")
_LRC_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_HEAD = re.compile(r"^\[[A-Za-z#][A-Za-z_]*:.*\]$")


def parse_lrc(text: str):
    """[(seconds, line)] when the words carry times (LRC: lines that start
    with [mm:ss.xx]), in time order; None when they are plain text."""
    lines, plain = [], 0
    for raw in str(text or "").split("\n"):
        s = raw.strip()
        if not s:
            continue
        m = _LRC_STAMPS.match(s)
        if not m:
            if not _LRC_HEAD.match(s):                # [ar:...], [ti:...], [offset:...] say nothing sung
                plain += 1
            continue
        words = m.group(2).strip()
        for t in _LRC_STAMP.finditer(m.group(1)):
            frac = t.group(3) or ""
            sec = int(t.group(1)) * 60 + int(t.group(2)) + (int(frac) / float(10 ** len(frac)) if frac else 0.0)
            lines.append((round(sec, 2), words))
    if len(lines) < 2 or plain > len(lines):
        return None
    lines.sort(key=lambda x: x[0])
    return lines[:5000]


def _lyrics_file(path: str):
    """(path, name, "song" | "folder") of the text file that holds a song's
    words, looked for only in the song's own folder: the same name with
    .lrc or .txt, else a .txt or .md whose name has "lyric" in it (a whole
    album's or release's words); None when there is none."""
    d, stem = os.path.dirname(path), os.path.splitext(os.path.basename(path))[0].lower()
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return None
    by_low = {n.lower(): n for n in names}
    picks = [(by_low.get(stem + ".lrc"), "song"), (by_low.get(stem + ".txt"), "song")]
    picks += [(n, "folder") for n in names if "lyric" in n.lower() and n.lower().endswith((".txt", ".md"))]
    for n, kind in picks:
        if not n:
            continue
        p = os.path.join(d, n)
        try:
            if os.path.isfile(p) and not os.path.islink(p) and 0 < os.path.getsize(p) <= LYRICS_BYTES:
                return p, n, kind
        except OSError:
            continue
    return None


def lyrics(tid: str) -> dict:
    """The words of a song in your library, from this machine only: the
    song's own tags first, then a text file next to it. {"found": False}
    when it has none here."""
    path = track_path(tid)
    words, source = music_tags.read_lyrics(path), "the song's own tags"
    if not words:
        hit = _lyrics_file(path)
        if hit:
            p, name, kind = hit
            try:
                with open(p, "rb") as f:
                    raw = f.read(LYRICS_BYTES)
            except OSError:
                raw = b""
            if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                text = raw[:len(raw) - (len(raw) % 2)].decode("utf-16", "replace")
            else:
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = raw.decode("cp1252", "replace")
            words = music_tags.lyrics_text(text)
            source = name if kind == "song" else name + ", for every song in its folder"
    if not words:
        return {"found": False}
    timed = parse_lrc(words)
    if timed:
        return {"found": True, "source": _text(source, 160), "timed": True,
                "lines": [{"t": t, "text": w} for t, w in timed]}
    return {"found": True, "source": _text(source, 160), "timed": False, "text": words}


# ------------------------------------------------------------------ state
def state() -> dict:
    cfg = load_config()
    return {"airgap": airgap_on(), "stations": stations(cfg), "hidden": len(cfg["hidden"]),
            "heard": cfg["heard"], "folders": folders(cfg),
            "suggested": suggested_folders(cfg), "scan": scan_status()}
