"""Local-first media. Files live in data/media/ — plain files on
YOUR disk, plus a JSON sidecar (sha256, transcript when made). No database
dependency, no platform: copy files in by hand or upload through the UI,
they play either way. Transcription = the same pinned whisper binary the
parlor uses (WAV guaranteed; other formats best-effort — whisper reports
honestly if it can't read one; ffmpeg transcode is the queued Phase-2 fix).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

MEDIA_DIR = Path(__file__).resolve().parent.parent / "data" / "media"
VOICENOTES = MEDIA_DIR / "voicenotes"
ALLOWED = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".mp4", ".webm", ".mov", ".mkv",
           # Arcade: the operator's OWN dumps of physically-owned
           # games (format-shifting your own cartridges/discs). HOME stores,
           # hashes, witnesses, organizes — and NEVER ships ROMs or BIOS.
           ".gb", ".gbc", ".gba", ".nes", ".sfc", ".smc", ".z64", ".n64", ".v64",
           ".gcm", ".iso", ".rvz", ".wbfs", ".xiso", ".bin", ".cue", ".chd",
           # Memorabilia: card scans / collection photos
           ".jpg", ".jpeg", ".png", ".webp", ".gif"}
_NAME = re.compile(r"^[\w][\w .()-]{0,120}$")


def _safe(name: str) -> Path | None:
    if not _NAME.fullmatch(name or "") or "/" in name or "\\" in name or ".." in name:
        return None
    for base in (MEDIA_DIR, VOICENOTES):
        p = (base / name)
        try:
            p.resolve().relative_to(base.resolve())
        except ValueError:
            continue
        if p.exists():
            return p
    return None


def list_media() -> list[dict]:
    out = []
    for base, kind in ((MEDIA_DIR, "media"), (VOICENOTES, "voicenote")):
        if not base.exists():
            continue
        for f in sorted(base.iterdir()):
            if not f.is_file() or f.suffix.lower() not in ALLOWED:
                continue
            side = f.with_suffix(f.suffix + ".json")
            meta = {}
            try:
                if side.exists():
                    meta = json.loads(side.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            out.append({"name": f.name, "kind": kind, "bytes": f.stat().st_size,
                        "transcript": bool(meta.get("transcript")),
                        "sha256": meta.get("sha256")})
    return out


def save_upload(name: str, data: bytes) -> dict:
    p = MEDIA_DIR / Path(name).name
    if Path(name).suffix.lower() not in ALLOWED:
        return {"ok": False, "error": "unsupported extension"}
    if not _NAME.fullmatch(Path(name).name):
        return {"ok": False, "error": "bad filename"}
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    _sidecar(p, {})
    return {"ok": True, "name": p.name}


def _sidecar(p: Path, extra: dict) -> dict:
    meta = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "bytes": p.stat().st_size, "updated_unix": int(time.time())}
    side = p.with_suffix(p.suffix + ".json")
    try:
        if side.exists():
            old = json.loads(side.read_text(encoding="utf-8"))
            old.update(meta)
            meta = old
    except (OSError, ValueError):
        pass
    meta.update(extra)
    side.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def transcribe(name: str) -> dict:
    from app import lite_voice
    p = _safe(name)
    if p is None:
        return {"ok": False, "error": "not found"}
    try:
        text = lite_voice.transcribe_wav(p.read_bytes()) if p.suffix.lower() == ".wav" \
            else _transcribe_path(p)
    except Exception as e:
        return {"ok": False, "error": f"whisper could not read this file: {e} "
                                      "(only WAV files are sure to work)"}
    meta = _sidecar(p, {"transcript": text})
    return {"ok": True, "name": p.name, "transcript": text, "sha256": meta["sha256"]}


def _transcribe_path(p: Path) -> str:
    """Best-effort: hand the file straight to whisper-cli (newer builds read
    more than WAV); its own error surfaces if not."""
    import subprocess
    from app.lite_voice import _whisper_bin, _models_root
    binp = _whisper_bin()
    model = _models_root() / "whisper" / "ggml-base.en.bin"
    if binp is None or not model.exists():
        raise RuntimeError("whisper assets missing")
    # Started through app/child_procs.py (HOM3 stops it when it stops)
    from app import child_procs
    out = child_procs.run([str(binp), "-m", str(model), "-f", str(p), "-l", "en",
                           "-t", "4", "-nt"], what="whisper (a media file)",
                          capture_output=True, text=True, timeout=600)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or "unsupported format").strip()[:200])
    text = re.sub(r"\[[0-9:.\s>-]+\]", " ", out.stdout or "")
    return " ".join(text.split())


def save_voicenote(wav: bytes, you: str, fm: str) -> dict:
    VOICENOTES.mkdir(parents=True, exist_ok=True)
    name = time.strftime("voicenote-%Y%m%d-%H%M%S") + ".wav"
    p = VOICENOTES / name
    p.write_bytes(wav)
    _sidecar(p, {"transcript": f"you: {you}\nfm: {fm}"})
    return {"ok": True, "name": name}
