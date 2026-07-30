"""System-wide model/provider router (homev1f).

NO VENDOR LOCK, by construction:
- Providers are CONFIG, not code: data/models_settings.json declares any
  number of providers; each has a kind, a base_url, and (for cloud) the NAME
  of an env var holding its key (keys never live in the settings file).
- Three adapter shapes cover effectively everything:
    "ollama"         -> POST {base}/api/generate           (Ollama)
    "openai-compat"  -> POST {base}/v1/chat/completions    (LM Studio,
                        llama.cpp server, vLLM, KoboldCpp, OpenRouter, most
                        local engines AND most clouds speak this)
    "anthropic"      -> POST {base}/v1/messages            (Claude)
  A new shape is one small function here, never a rewrite.
- ROLES bind a use-site to a provider+model: "parlor" (the avatar's voice),
  "office" (agent/task work), and any future role. Swapping kimi in for one
  targeted task and back to a free local model is editing a role, not code.

Sovereignty rule, expressed as disclosed choice rather than silent refusal:
the PARLOR role requires a loopback provider unless the operator explicitly
sets allow_offdevice_parlor=true in the settings file (a deliberate,
hand-edited opt-in — no UI sets it).
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from app import net
from pathlib import Path

_SETTINGS = Path(__file__).resolve().parent.parent / "data" / "models_settings.json"

_DEFAULTS = {
    "providers": {
        "local-ollama": {"kind": "ollama", "base_url": "http://127.0.0.1:11434"},
        # examples, inert until selected / keyed:
        "local-openai-compat": {"kind": "openai-compat",
                                 "base_url": "http://127.0.0.1:1234"},
        "anthropic": {"kind": "anthropic",
                       "base_url": "https://api.anthropic.com",
                       "api_key_env": "ANTHROPIC_API_KEY"},
    },
    "roles": {
        "parlor": {"provider": "local-ollama", "model": "qwen3:4b"},
        "office": {"provider": "local-ollama", "model": "qwen3:4b"},
    },
    "allow_offdevice_parlor": False,
}


def load() -> dict:
    cfg = json.loads(json.dumps(_DEFAULTS))  # deep copy
    try:
        if _SETTINGS.exists():
            user = json.loads(_SETTINGS.read_text())
            for k in ("providers", "roles"):
                if isinstance(user.get(k), dict):
                    cfg[k].update(user[k])
            if isinstance(user.get("allow_offdevice_parlor"), bool):
                cfg["allow_offdevice_parlor"] = user["allow_offdevice_parlor"]
    except (OSError, ValueError):
        pass
    return cfg


def save_role(role: str, provider: str, model: str) -> dict:
    if not re.fullmatch(r"[\w-]{1,40}", role or ""):
        return {"ok": False, "error": "invalid role"}
    if not re.fullmatch(r"[\w.:/-]{1,160}", model or ""):
        return {"ok": False, "error": "invalid model name"}
    cfg = load()
    if provider not in cfg["providers"]:
        return {"ok": False, "error": f"unknown provider '{provider}'"}
    cur = {}
    try:
        if _SETTINGS.exists():
            cur = json.loads(_SETTINGS.read_text())
    except (OSError, ValueError):
        cur = {}
    cur.setdefault("roles", {})[role] = {"provider": provider, "model": model}
    _SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    _SETTINGS.write_text(json.dumps(cur, indent=2))
    note = None
    try:
        from app import sec_tools
        if sec_tools.airgap_on() and not _is_loopback(p.get("base_url", "")):
            raise RuntimeError("airgap is ON: HOME refuses all off-device model "
                               "calls until you switch it off (Security tab)")
    except ImportError:
        pass
    if role == "parlor" and not _is_loopback(cfg["providers"][provider].get("base_url", "")):
        note = ("saved — but the parlor requires a local provider unless "
                "allow_offdevice_parlor is hand-set true in "
                "data/models_settings.json; voice turns will refuse until then")
    return {"ok": True, "role": role, "provider": provider, "model": model, "note": note}


def _is_loopback(base_url: str) -> bool:
    return "127.0.0.1" in base_url or "localhost" in base_url or "[::1]" in base_url


def _api_key(p: dict) -> str | None:
    env = p.get("api_key_env")
    return os.environ.get(env) if env else None


def generate(role: str, prompt: str, max_tokens: int = 160, timeout: int = 180) -> str:
    """One text turn for `role`. Raises RuntimeError with a human message."""
    cfg = load()
    r = cfg["roles"].get(role)
    if not r:
        raise RuntimeError(f"no model configured for role '{role}'")
    p = cfg["providers"].get(r["provider"])
    if not p:
        raise RuntimeError(f"role '{role}' points at unknown provider '{r['provider']}'")
    try:
        from app import sec_tools
        if sec_tools.airgap_on() and not _is_loopback(p.get("base_url", "")):
            raise RuntimeError("airgap is ON: HOME refuses all off-device model "
                               "calls until you switch it off (Security tab)")
    except ImportError:
        pass
    if role == "parlor" and not cfg["allow_offdevice_parlor"] and not _is_loopback(p.get("base_url", "")):
        raise RuntimeError("the parlor stays on-device: pick a local provider "
                           "for the voice, or hand-set allow_offdevice_parlor")
    kind, base, model = p.get("kind"), p.get("base_url", "").rstrip("/"), r["model"]
    if kind == "ollama":
        body = {"model": model, "prompt": prompt, "stream": False,
                "options": {"num_predict": max_tokens}}
        data = _post_json(base + "/api/generate", body, None, timeout)
        text = (data.get("response") or "").strip()
    elif kind == "openai-compat":
        body = {"model": model, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}]}
        hdr = {}
        key = _api_key(p)
        if key:
            hdr["Authorization"] = f"Bearer {key}"
        data = _post_json(base + "/v1/chat/completions", body, hdr, timeout)
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
    elif kind == "anthropic":
        key = _api_key(p)
        if not key:
            raise RuntimeError(f"provider '{r['provider']}' needs {p.get('api_key_env')} set")
        body = {"model": model, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}]}
        hdr = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        data = _post_json(base + "/v1/messages", body, hdr, timeout)
        text = "".join(b.get("text", "") for b in data.get("content", [])
                       if b.get("type") == "text").strip()
    else:
        raise RuntimeError(f"unknown provider kind '{kind}'")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if not text:
        raise RuntimeError("model returned nothing")
    return text


def _post_json(url: str, body: dict, headers: dict | None, timeout: int) -> dict:
    from app import egress_guard
    egress_guard.check(url, why="model provider")  # chokepoint: airgap-complete
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})})
    with net.guarded_urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def list_local_ollama_models() -> list[dict]:
    cfg = load()
    out: list[dict] = []
    for name, p in cfg["providers"].items():
        if p.get("kind") == "ollama" and _is_loopback(p.get("base_url", "")):
            try:
                with net.guarded_urlopen(p["base_url"].rstrip("/") + "/api/tags",
                                            timeout=5) as r:
                    data = json.loads(r.read().decode("utf-8"))
                for m in data.get("models", []):
                    out.append({"provider": name, "name": m.get("name", "")})
            except Exception:
                continue
    return out
