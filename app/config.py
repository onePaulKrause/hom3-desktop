"""
Configuration for the HOM3 orchestrator.

Values are read from environment variables with sensible defaults so you can
just run the app after the setup script. Override anything by editing .env
or exporting vars in your PowerShell session.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent

# Data directory is overrideable via LLM_OPS_DATA_DIR env var.
# Production behavior (env var unset): defaults to ROOT/data, same as before.
# Tests/CI set the env var to isolate state. Path is resolved at import time;
# changing the env var after import has no effect (callers must re-import or
# pass paths explicitly).
_env_data_dir = os.environ.get("LLM_OPS_DATA_DIR", "").strip()
if _env_data_dir:
    DATA_DIR = Path(_env_data_dir).resolve()
else:
    DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ.get(key, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # --- Ollama endpoints ---------------------------------------------------
    # Local Ollama serves on 11434 by default. Ollama Cloud models are also
    # accessed through the local ollama daemon once you've run `ollama signin`
    # and pulled a -cloud tagged model, so the base URL is the same.
    ollama_base_url: str = _env("OLLAMA_BASE_URL", "http://localhost:11434")

    # Home base model - small, fast, always on. HOM3 names none: it is empty
    # until its owner puts LOCAL_MODEL in .env
    local_model: str = _env("LOCAL_MODEL", "")

    # Cloud model - big brain, used in bounded sessions only. Empty until
    # its owner puts CLOUD_MODEL in .env
    cloud_model: str = _env("CLOUD_MODEL", "")

    # --- Budget guardrails --------------------------------------------------
    # Hard ceilings. The session manager refuses to start or continue work
    # that would breach these. Tune to taste.
    session_max_tokens: int = int(_env("SESSION_MAX_TOKENS", "40000"))
    session_max_seconds: int = int(_env("SESSION_MAX_SECONDS", "600"))
    session_max_cost_usd: float = _env_float("SESSION_MAX_COST_USD", 0.50)

    daily_cost_ceiling_usd: float = _env_float("DAILY_COST_CEILING_USD", 5.00)
    monthly_cost_ceiling_usd: float = _env_float("MONTHLY_COST_CEILING_USD", 50.00)

    # Rough per-million-token prices for cost estimation. Cloud models are
    # priced by the provider; these are estimates you should update from the
    # Ollama Cloud pricing page when it firms up. Local model cost is 0.
    cloud_input_price_per_mtok: float = _env_float("CLOUD_INPUT_PRICE", 0.60)
    cloud_output_price_per_mtok: float = _env_float("CLOUD_OUTPUT_PRICE", 2.50)

    # --- Dashboard ----------------------------------------------------------
    dashboard_host: str = _env("DASHBOARD_HOST", "127.0.0.1")
    dashboard_port: int = int(_env("DASHBOARD_PORT", "8888"))

    # --- Storage ------------------------------------------------------------
    db_path: Path = DATA_DIR / "ops.db"


settings = Settings()
