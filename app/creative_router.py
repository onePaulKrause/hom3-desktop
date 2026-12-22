"""creative_router — generation siblings of model_router.

Same house rules, no exceptions: providers are CONFIG (swappable, zero
code change); keys by ENV-VAR NAME only; every outbound passes the
egress_guard chokepoint, through app/net.py's clients; every output lands in the
media library and is witnessed into the chain. Cloud generation is a
disclosed choice — these adapters never run unless configured.

Providers:
  runway        — video (official dev API; RUNWAY_API_KEY)
  openai_images — image (official Images API; OPENAI_API_KEY)
  gemini_images — image ("nano banana" family; GEMINI_API_KEY)
Midjourney is deliberately ABSENT: no official public API; unofficial
wrappers violate their ToS. HOM3 does not ship ToS-violating automation.
"""
from __future__ import annotations

import base64
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

_SETTINGS = Path(__file__).resolve().parent.parent / "data" / "creative_settings.json"

_DEFAULTS: dict[str, Any] = {
    "providers": {
        "openai_images": {"kind": "openai_images", "key_env": "OPENAI_API_KEY",
                          "model": "gpt-image-1", "base": "https://api.openai.com/v1"},
        "gemini_images": {"kind": "gemini_images", "key_env": "GEMINI_API_KEY",
                          "model": "gemini-2.5-flash-image",
                          "base": "https://generativelanguage.googleapis.com/v1beta"},
        "runway": {"kind": "runway", "key_env": "RUNWAY_API_KEY",
                   "model": "gen4_turbo", "base": "https://api.dev.runwayml.com/v1",
                   "version_header": "2024-11-06"},
    },
}


def settings() -> dict:
    try:
        cfg = json.loads(_SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    merged = json.loads(json.dumps(_DEFAULTS))
    merged.update({k: v for k, v in cfg.items() if k != "providers"})
    merged["providers"].update((cfg.get("providers") or {}))
    return merged


def provider_status() -> list[dict]:
    """Honest per-provider readiness: configured = key env var present."""
    out = []
    for name, p in settings()["providers"].items():
        env = p.get("key_env", "")
        out.append({"name": name, "kind": p.get("kind"), "model": p.get("model"),
                    "key_env": env, "configured": bool(os.environ.get(env, "").strip())})
    return out


def _key(p: dict) -> str:
    k = os.environ.get(p.get("key_env", ""), "").strip()
    if not k:
        raise RuntimeError(
            f"no key for this provider: add {p.get('key_env')} to the .env file in "
            f"HOM3's folder and start HOM3 again")
    return k


def _post(url: str, headers: dict, body: dict, timeout: int = 120) -> dict:
    from app import egress_guard, net
    egress_guard.check(url, why="creative generation")
    with net.guarded_client(timeout=timeout) as client:
        r = client.post(url, headers=headers, json=body)
    if r.status_code >= 400:
        raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
    return r.json()


def _get(url: str, headers: dict, timeout: int = 60) -> dict:
    from app import egress_guard, net
    egress_guard.check(url, why="creative generation poll")
    with net.guarded_client(timeout=timeout) as client:
        r = client.get(url, headers=headers)
    if r.status_code >= 400:
        raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
    return r.json()


def _save_media(data: bytes, ext: str, meta: dict) -> dict:
    """Write output into the media library + witness it into the chain."""
    from app import media_files, ops_chain
    media_files.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    name = f"gen-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.{ext}"
    dest = media_files.MEDIA_DIR / name
    dest.write_bytes(data)
    import hashlib
    sha = hashlib.sha256(data).hexdigest()
    ops_chain.emit("media_witness/v1", {
        "file": name, "sha256": sha, "bytes": len(data),
        "origin": "creative_router", **meta})
    return {"file": name, "sha256": sha, "bytes": len(data)}


def generate_image(provider_name: str, prompt: str) -> dict:
    p = settings()["providers"].get(provider_name)
    if not p:
        raise RuntimeError(f"unknown provider {provider_name}")
    kind = p.get("kind")
    if kind == "openai_images":
        d = _post(f"{p['base']}/images/generations",
                  {"Authorization": f"Bearer {_key(p)}"},
                  {"model": p.get("model"), "prompt": prompt[:3000], "n": 1})
        b64 = (d.get("data") or [{}])[0].get("b64_json", "")
        if not b64:
            raise RuntimeError("provider returned no image data")
        return _save_media(base64.b64decode(b64), "png",
                           {"provider": provider_name, "prompt": prompt[:500]})
    if kind == "gemini_images":
        d = _post(f"{p['base']}/models/{p.get('model')}:generateContent",
                  {"x-goog-api-key": _key(p)},
                  {"contents": [{"parts": [{"text": prompt[:3000]}]}]})
        for cand in d.get("candidates", []):
            for part in (cand.get("content") or {}).get("parts", []):
                inline = part.get("inlineData") or part.get("inline_data") or {}
                if inline.get("data"):
                    return _save_media(base64.b64decode(inline["data"]), "png",
                                       {"provider": provider_name, "prompt": prompt[:500]})
        raise RuntimeError("provider returned no image data")
    raise RuntimeError(f"provider kind {kind} is not an image generator")


def start_video(prompt: str, image_url: str | None = None) -> dict:
    """Kick a Runway generation task; poll with video_status()."""
    p = settings()["providers"]["runway"]
    body: dict[str, Any] = {"model": p.get("model"), "promptText": prompt[:1500],
                            "ratio": "1280:720", "duration": 5}
    if image_url:
        body["promptImage"] = image_url
    d = _post(f"{p['base']}/image_to_video" if image_url else f"{p['base']}/text_to_video",
              {"Authorization": f"Bearer {_key(p)}",
               "X-Runway-Version": p.get("version_header", "2024-11-06")},
              body)
    return {"task_id": d.get("id"), "status": d.get("status", "PENDING")}


def video_status(task_id: str) -> dict:
    p = settings()["providers"]["runway"]
    d = _get(f"{p['base']}/tasks/{task_id}",
             {"Authorization": f"Bearer {_key(p)}",
              "X-Runway-Version": p.get("version_header", "2024-11-06")})
    out = {"task_id": task_id, "status": d.get("status")}
    if d.get("status") == "SUCCEEDED":
        urls = d.get("output") or []
        if urls:
            from app import egress_guard, net
            egress_guard.check(urls[0], why="fetch generated video")
            with net.guarded_client(timeout=300) as client:
                r = client.get(urls[0])
            saved = _save_media(r.content, "mp4", {"provider": "runway",
                                                   "task_id": task_id})
            out.update(saved)
    if d.get("status") == "FAILED":
        out["error"] = str(d.get("failure", d.get("failureCode", "failed")))[:300]
    return out
