"""
Unified Ollama client.

Local and cloud models are accessed through the same local ollama
daemon (`localhost:11434`). The daemon transparently proxies cloud-tagged
models to Ollama Cloud once you've run `ollama signin`. This means our code
doesn't need two separate client paths -- just different model names.

We still track costs differently: local = free, cloud = metered per token
based on config prices.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx
from app.net import guarded_async_client

from app.config import settings
from app import db


NO_MODEL = ("no model is chosen yet. Give this bot one in Settings > BOT MODELS, "
            "or put LOCAL_MODEL=<name> or CLOUD_MODEL=<name> in the .env file and start HOM3 again")


@dataclass
class ChatResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    cost_usd: float
    model: str
    ok: bool
    error: str | None = None


def _is_cloud(model: str) -> bool:
    return "cloud" in model.lower()


def _estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    if not _is_cloud(model):
        return 0.0
    inp = (prompt_tokens / 1_000_000) * settings.cloud_input_price_per_mtok
    out = (completion_tokens / 1_000_000) * settings.cloud_output_price_per_mtok
    return round(inp + out, 6)


async def chat(
    *,
    model: str,
    messages: list[dict[str, str]],
    role: str = "adhoc",
    session_id: str | None = None,
    options: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> ChatResult:
    """
    Call the Ollama /api/chat endpoint and log the result.

    `role` tags the call for the dashboard:
      - 'homebase' = the background check of the local model
      - 'session'  = inside a bounded run
      - 'adhoc'    = manual call from the dashboard chat box
    """
    if not (model or "").strip():
        return ChatResult(
            text="", prompt_tokens=0, completion_tokens=0,
            latency_ms=0, cost_usd=0.0, model="", ok=False, error=NO_MODEL,
        )
    # Use 127.0.0.1 explicitly. Ollama's origin check seems to be picky about
    # name resolution in some versions; IPv4 literal sidesteps it.
    base = settings.ollama_base_url.replace("localhost", "127.0.0.1")
    url = f"{base}/api/chat"
    # Under airgap a cloud model is refused here: the connection is only to
    # this machine, but Ollama would pass the prompt on to its cloud
    from app import model_router, sec_tools
    if sec_tools.airgap_on() and await asyncio.to_thread(model_router.leaves_device, base, model):
        err = (f"airgap is ON: {model} runs off this device, so HOM3 did not send it anything. "
               "Pick a local model, or turn airgap off in the Security tab.")
        db.log_request(
            model=model, role=role, session_id=session_id,
            prompt_tokens=0, completion_tokens=0,
            latency_ms=0, cost_usd=0.0, ok=False, error=err,
        )
        return ChatResult(
            text="", prompt_tokens=0, completion_tokens=0,
            latency_ms=0, cost_usd=0.0, model=model, ok=False, error=err,
        )
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
    }
    if options:
        payload["options"] = options

    # ABSOLUTE MINIMUM headers. Anything extra has been shown to trigger
    # 403 on some Ollama versions. We do NOT set User-Agent, Origin, Host,
    # Accept, or Accept-Encoding. Let httpx use its defaults except for
    # Content-Type which we need for JSON.
    #
    # CRITICAL: httpx splits timeout into connect/read/write/pool. A single
    # `timeout=120` value SHOULD apply to all four, but in some versions of
    # httpx the read timeout still defaults to 5s. Use the explicit Timeout
    # object so we know read gets a generous window. First-call model loads
    # on Ollama can take 60-90s for warm-up before the first byte returns.
    timeout_cfg = httpx.Timeout(
        connect=10.0,
        read=max(300.0, timeout),    # 5 min, or whatever caller asked for
        write=30.0,
        pool=10.0,
    )
    t0 = time.perf_counter()
    try:
        async with guarded_async_client(timeout=timeout_cfg) as client:
            resp = await client.post(
                url,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    # Send the same Origin curl proved Ollama accepts. We know
                    # from manual testing this exact value works for both local
                    # and cloud models when the user has run `ollama signin`.
                    "Origin": "http://localhost:8808",
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # pragma: no cover - defensive
        latency_ms = int((time.perf_counter() - t0) * 1000)
        err = f"{type(exc).__name__}: {exc}"
        db.log_request(
            model=model, role=role, session_id=session_id,
            prompt_tokens=0, completion_tokens=0,
            latency_ms=latency_ms, cost_usd=0.0, ok=False, error=err,
        )
        return ChatResult(
            text="", prompt_tokens=0, completion_tokens=0,
            latency_ms=latency_ms, cost_usd=0.0, model=model, ok=False, error=err,
        )

    latency_ms = int((time.perf_counter() - t0) * 1000)
    text = (data.get("message") or {}).get("content", "")
    prompt_tokens = int(data.get("prompt_eval_count", 0) or 0)
    completion_tokens = int(data.get("eval_count", 0) or 0)
    cost = _estimate_cost(model, prompt_tokens, completion_tokens)

    db.log_request(
        model=model, role=role, session_id=session_id,
        prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
        latency_ms=latency_ms, cost_usd=cost, ok=True,
    )
    return ChatResult(
        text=text, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
        latency_ms=latency_ms, cost_usd=cost, model=model, ok=True,
    )


async def list_models() -> list[str]:
    """Return names of models the local ollama daemon knows about."""
    base = settings.ollama_base_url.replace("localhost", "127.0.0.1")
    url = f"{base}/api/tags"
    try:
        async with guarded_async_client(timeout=5.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
            return [m["name"] for m in data.get("models", [])]
    except Exception:
        return []


async def ping(model: str) -> bool:
    """Quick liveness check -- send one token and see if it returns.
    Generous timeout so cold-start model loads don't fail the heartbeat."""
    try:
        result = await chat(
            model=model,
            messages=[{"role": "user", "content": "ping"}],
            role="homebase",
            options={"num_predict": 1},
            timeout=180.0,
        )
        return result.ok
    except Exception:
        return False
