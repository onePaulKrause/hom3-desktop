"""Lite avatar voice bridge.

The in-browser avatar gets FULL voice parity by routing through HOME:
browser mic (PCM WAV) -> whisper-cli (same binary, same args as the native
parlor) -> local Ollama (127.0.0.1:11434, parlor stays on-device) -> piper
(same voice) -> WAV back to the browser. No new dependencies: the audio
binaries already live in firstmate/models and are SHA-256-pinned there.

Model choice lives in data/lite_settings.json and is shared with the native
launcher (injected as FM_MODEL into spawned processes), so switching models
is one dropdown for both tiers. Cloud-tagged models (":cloud", "-cloud") are
listed but REFUSED for the parlor route — same sovereignty rule as fm-llm —
pending the operator's explicit decision to lift it. No vendor lock: any
local model Ollama reports is selectable.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import urllib.request
from app import net
from pathlib import Path

from app.firstmate_launch import _firstmate_dir

OLLAMA = "http://127.0.0.1:11434"
_SETTINGS = Path(__file__).resolve().parent.parent / "data" / "lite_settings.json"


def _selected_voice() -> str:
    """The speaking voice is a SETTING. data/voice.json holds the
    choice; Amy ships as the default placeholder; Settings swaps it."""
    import json as _json
    from pathlib import Path as _P
    try:
        v = _json.loads((_P(__file__).resolve().parent.parent / "data" /
                         "voice.json").read_text())["voice"]
        return str(v) if v else "en_US-amy-medium"
    except Exception:
        return "en_US-amy-medium"


def _models_root() -> Path:
    return _firstmate_dir() / "models"


def is_cloud_model(model: str) -> bool:
    tag = model.rsplit(":", 1)[-1].lower()
    return "cloud" in tag


def get_model() -> str:
    from app import model_router
    return model_router.load()["roles"].get("parlor", {}).get("model", "")


def set_model(model: str) -> dict:
    """Back-compat shim: sets the PARLOR role on the current local provider.
    Full provider+role control: /api/models endpoints."""
    from app import model_router
    cfg = model_router.load()
    provider = cfg["roles"].get("parlor", {}).get("provider", "local-ollama")
    return model_router.save_role("parlor", provider, model)


def list_models() -> dict:
    try:
        with net.guarded_urlopen(OLLAMA + "/api/tags", timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
        models = [{"name": m.get("name", ""), "cloud": is_cloud_model(m.get("name", ""))}
                  for m in data.get("models", [])]
        return {"ok": True, "models": models, "selected": get_model()}
    except Exception as e:
        return {"ok": False, "error": f"could not reach local Ollama: {e}",
                "models": [], "selected": get_model()}


def _whisper_bin() -> Path | None:
    w = _models_root() / "whisper"
    for name in ("whisper-cli.exe", "main.exe", "whisper-cli", "main"):
        if (w / name).exists():
            return w / name
    return None


def transcribe_wav(wav_bytes: bytes) -> str:
    """Mirror the native parlor invocation: -m <model> -f <wav> -l en -t 4."""
    binp = _whisper_bin()
    model = _models_root() / "whisper" / "ggml-base.en.bin"
    if binp is None or not model.exists():
        raise RuntimeError("whisper assets missing under firstmate/models")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(wav_bytes)
        tmp = Path(f.name)
    try:
        # Started through app/child_procs.py (HOM3 stops it when it stops)
        from app import child_procs
        out = child_procs.run(
            [str(binp), "-m", str(model), "-f", str(tmp), "-l", "en",
             "-t", "4", "-nt"],
            what="whisper (voice)", capture_output=True, text=True, timeout=120,
        )
        text = (out.stdout or "").strip()
        # strip any [00:00:00.000 --> ...] stamps if -nt was ignored
        text = re.sub(r"\[[0-9:.\s>-]+\]", " ", text)
        return " ".join(text.split())
    finally:
        tmp.unlink(missing_ok=True)


def generate_reply(prompt: str) -> str:
    """One parlor turn via the system-wide router (app.model_router): the
    avatar is just another ROLE, swappable across providers in settings —
    Ollama today, any openai-compatible local engine or keyed cloud tomorrow,
    no code changes. The parlor's on-device rule lives in the router as a
    disclosed choice, not here as a hard-coded refusal."""
    from app import model_router
    try:
        return model_router.generate("parlor", prompt, max_tokens=160)
    except RuntimeError as e:
        return f"Sorry — {e}"


def synthesize(text: str) -> bytes:
    import sys
    _names = ("piper.exe", "piper") if sys.platform == "win32" else ("piper", "piper.exe")
    piper = None
    for _n in _names:
        cand = _models_root() / "piper" / _n
        if cand.exists():
            piper = cand
            break
    if piper is None:
        piper = _models_root() / "piper" / "piper"  # report-friendly default for the error
    voice = _models_root() / "piper" / "voices" / (_selected_voice() + ".onnx")
    cfg = Path(str(voice) + ".json")
    if not piper.exists() or not voice.exists():
        raise RuntimeError("piper assets missing under firstmate/models")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        tmp = Path(f.name)
    try:
        # Started through app/child_procs.py (HOM3 stops it when it stops)
        from app import child_procs
        child_procs.run(
            [str(piper), "--model", str(voice), "--config", str(cfg),
             "--output_file", str(tmp)],
            what="piper (voice)", input=text.encode("utf-8"), capture_output=True, timeout=120,
        )
        data = tmp.read_bytes()
        if len(data) < 64:
            raise RuntimeError("piper produced no audio")
        return data
    finally:
        tmp.unlink(missing_ok=True)


# ---------- PIN on the avatar ----------
# The avatar is a front door too, so it has the PIN gate. Unlock
# verifies the house room:office PIN (same Argon2id path the rooms use) and
# mints a token; /api/lite/turn and /api/lite/say require it. Tokens are
# stored as sha256 hashes in data/lite_tokens.json so an OBS stage survives
# a server restart without retyping a PIN mid-stream.
import hashlib as _hl
import secrets as _secrets

_TOKENS_FILE = Path(__file__).resolve().parent.parent / "data" / "lite_tokens.json"
# Regular unlock tokens are
# SESSION-SCOPED — in memory, dead on restart — so the PIN ceremony returns
# at every launch, as a front door should. Long-lived tokens exist ONLY for
# the OBS stage and only by explicit "mint stage key" choice (persisted
# hashed), so a stream survives a restart without retyping a PIN mid-show.
_SESSION_TOKENS: set = set()


def _token_hashes() -> set:
    try:
        return set(json.loads(_TOKENS_FILE.read_text()).get("sha256", []))
    except (OSError, ValueError):
        return set()


def unlock_with_pin(pin: str) -> dict:
    from app import pin as _pin, db as _db
    with _db.connect() as conn:
        if not _pin.is_set(conn, "room:office"):
            # No PIN configured yet: honest state, not a silent bypass.
            return {"ok": False, "error": "no room:office PIN set yet — set one "
                                           "in the office first, then unlock Lite"}
        try:
            _pin.verify_pin(conn, "room:office", pin)
        except Exception:
            return {"ok": False, "error": "wrong PIN"}
    tok = _secrets.token_hex(16)
    _SESSION_TOKENS.add(_hl.sha256(tok.encode()).hexdigest())
    # The office PIN also unlocks the secrets vault (PIN-wrapped key);
    # best-effort -- a vault problem must never block the room unlock, but
    # its honest status rides back to the caller.
    try:
        from app import secrets_vault as _sv
        _vault = _sv.on_pin_unlock(pin)
    except Exception:
        _vault = {"ok": False, "error": "vault hook failed"}
    return {"ok": True, "token": tok, "vault": _vault}


def unlock_with_room_session() -> dict:
    """The room:office PIN was already entered at the office door this
    boot (main.py checks that room session before calling this). Mints a
    session token exactly like a PIN unlock; the door already woke the
    vault. Session tokens die on restart, as before."""
    tok = _secrets.token_hex(16)
    _SESSION_TOKENS.add(_hl.sha256(tok.encode()).hexdigest())
    return {"ok": True, "token": tok, "via": "office door"}


def mint_stage_token() -> dict:
    """Explicit long-lived key for the OBS stage (persisted hashed)."""
    tok = _secrets.token_hex(16)
    hashes = _token_hashes()
    hashes.add(_hl.sha256(tok.encode()).hexdigest())
    _TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _TOKENS_FILE.write_text(json.dumps({"sha256": sorted(hashes)[-10:]}, indent=1))
    return {"ok": True, "token": tok, "kind": "stage"}


def token_valid(token: str) -> bool:
    if not token:
        return False
    h = _hl.sha256(token.encode()).hexdigest()
    return h in _SESSION_TOKENS or h in _token_hashes()


def revoke_all_tokens() -> dict:
    _SESSION_TOKENS.clear()
    _TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _TOKENS_FILE.write_text(json.dumps({"sha256": []}))
    return {"ok": True}
