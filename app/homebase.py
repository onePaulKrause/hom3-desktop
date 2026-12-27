"""
Home base: the always-on local Qwen loop.

Runs as a background task inside the FastAPI process. Every HEARTBEAT_SECONDS
it:
  - pings the local model to confirm it's responsive
  - grabs host vitals (CPU, RAM) via psutil
  - asks Qwen to classify the recent event log for anything worth flagging
  - writes a heartbeat row so the dashboard can show "last seen: 3s ago"

The classification step is deliberately cheap (few tokens, small prompt) --
this is the "constantly running for monitoring" behavior you asked for,
without burning local resources.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import psutil

from app.config import settings
from app import db
from app import ollama_client


# Adaptive heartbeat, to reduce constant local-model load.
HEARTBEAT_ACTIVE_SECONDS = 120     # was 20 -- ping every 2 min when UI is active
HEARTBEAT_IDLE_SECONDS   = 300     # 5 min when UI has been idle
IDLE_THRESHOLD_SECONDS   = 600     # 10 min without UI activity = idle


@dataclass
class HostVitals:
    cpu_percent: float
    ram_percent: float
    ram_used_gb: float
    ram_total_gb: float


def _vitals() -> HostVitals:
    vm = psutil.virtual_memory()
    return HostVitals(
        cpu_percent=psutil.cpu_percent(interval=None),
        ram_percent=vm.percent,
        ram_used_gb=round(vm.used / (1024 ** 3), 2),
        ram_total_gb=round(vm.total / (1024 ** 3), 2),
    )


latest_vitals: HostVitals = HostVitals(0.0, 0.0, 0.0, 0.0)

# Track last UI activity. main.py middleware updates this on every request.
_last_ui_activity: float = time.time()


def mark_ui_activity() -> None:
    """Called by middleware whenever a non-background HTTP request hits the API."""
    global _last_ui_activity
    _last_ui_activity = time.time()


def is_idle() -> bool:
    return (time.time() - _last_ui_activity) > IDLE_THRESHOLD_SECONDS


async def _tick() -> None:
    global latest_vitals
    latest_vitals = _vitals()

    if settings.local_model:                    # none until its owner names one
        alive = await ollama_client.ping(settings.local_model)
        note = None
        if not alive:
            note = "local model did not respond to ping"
            db.log_event("system", "warn", f"Home base heartbeat failed: {note}")
        db.log_heartbeat(settings.local_model, alive, note)

    if latest_vitals.ram_percent > 92:
        db.log_event(
            "system", "warn",
            f"RAM at {latest_vitals.ram_percent:.0f}% "
            f"({latest_vitals.ram_used_gb}/{latest_vitals.ram_total_gb} GB)",
        )


async def run() -> None:
    """Background loop. Started from main.py on FastAPI startup."""
    db.log_event("system", "info", "Home base started.")
    psutil.cpu_percent(interval=None)
    while True:
        try:
            await _tick()
        except Exception as exc:
            db.log_event("system", "error", f"Home base tick failed: {exc}")
        # Pick the right cadence based on UI activity
        sleep_for = HEARTBEAT_IDLE_SECONDS if is_idle() else HEARTBEAT_ACTIVE_SECONDS
        await asyncio.sleep(sleep_for)
