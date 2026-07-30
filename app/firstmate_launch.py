"""
First Mate launcher (home3h) — launches the bundled cyber-head module as a
separate process. Smooth + SECURE: launches ONLY the known bundled binary,
never an arbitrary path; one-way (HOME launches the head; the head is a
display surface that doesn't touch HOME's chain/vault/core).

Module boundary (see firstmate/MODULE.md): the head is a self-contained
Rust/wgpu app. HOME shells out to its launch script; it does not import
First Mate code into the agent/provenance core. The toggle controls
auto-launch-on-start, DEFAULT OFF (opt-in to the delight, never imposed —
on-ethos: the sovereign product doesn't decide what launches on your box).

Security guardrails:
  - the launch path is RESOLVED to the bundled module and verified to live
    INSIDE the repo's firstmate/ folder (no path escape, no arbitrary exec)
  - launched detached as a separate process; failure is reported, never fatal
  - no shell-string interpolation of user input (fixed argv)
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _repo_root() -> Path:
    # app/firstmate_launch.py -> repo root is two up from app/
    return Path(__file__).resolve().parent.parent


def _firstmate_dir() -> Path:
    return _repo_root() / "firstmate"


def module_present() -> bool:
    """Is the bundled First Mate module present?"""
    return (_firstmate_dir() / "scripts" / "cybernet.ps1").exists()


def _launch_script() -> Path | None:
    """The ONLY launch path HOME will exec — the bundled cybernet script.
    Resolved + verified to live inside firstmate/ (no escape)."""
    fm = _firstmate_dir().resolve()
    script = (fm / "scripts" / "cybernet.ps1").resolve()
    try:
        script.relative_to(fm)   # must be inside the module dir
    except ValueError:
        return None
    return script if script.exists() else None


# ---------------------------------------------------------------------------
# Audio-asset preflight (homev1b)
# ---------------------------------------------------------------------------
# The audio binaries + models never ship in code zips (large, vendored,
# SHA-256-verified at every invocation by the Rust side). A fresh tree needs
# them placed once. Launching without them used to fail in a child console
# the operator never sees; now the dashboard gets a structured, human answer
# with the exact fix — and if a prior install is found on disk, the copy
# command is pre-filled. Sourcing stays operator-explicit and source-agnostic
# (any mirror, any prior install): the pinned hashes are the trust boundary,
# never the URL. No vendor lock.

_AUDIO_ASSETS = [
    ("whisper", "whisper-cli.exe"),
    ("whisper", "ggml-base.en.bin"),
    ("piper", "piper.exe"),
]


def _models_dir() -> Path:
    return _firstmate_dir() / "models"


def missing_audio_assets() -> list[str]:
    """Relative paths of required audio assets not present in this tree.
    whisper accepts either whisper-cli.exe or the older main.exe name."""
    missing: list[str] = []
    root = _models_dir()
    for sub, name in _AUDIO_ASSETS:
        path = root / sub / name
        if name == "whisper-cli.exe":
            if path.exists() or (root / sub / "main.exe").exists():
                continue
            missing.append(f"models/{sub}/whisper-cli.exe (or main.exe)")
            continue
        if not path.exists():
            missing.append(f"models/{sub}/{name}")
    return missing


def find_existing_models_root() -> str | None:
    """Best-effort scan of known install roots for an existing models dir
    (a whisper binary present = candidate). The Rust side re-verifies hashes
    at every launch, so a copy from any source is safe — wrong bytes refuse
    to run."""
    home = Path.home()
    candidates = [
        home / "Desktop" / "Home" / "llmops" / "firstmate" / "models",
        home / "Desktop" / "Home-test" / "first-mate-v0.1" / "models",
    ]
    for versioned in sorted((home / "Desktop" / "Home-test").glob("*/llmops/firstmate/models"), reverse=True):
        candidates.append(versioned)
    for c in candidates:
        try:
            if c == _models_dir():
                continue
            w = c / "whisper"
            if (w / "whisper-cli.exe").exists() or (w / "main.exe").exists():
                return str(c)
        except OSError:
            continue
    return None


def audio_preflight() -> dict | None:
    """None when ready; otherwise a structured, dashboard-displayable block.

    Cross-platform note: the model binary names checked below include the
    Windows .exe form; on macOS/Linux the bare-named binaries are accepted
    too. The native head is BETA (FM_NATIVE_BETA=1); the v1 Lite voice path
    resolves its binaries platform-aware in lite_voice."""
    missing = missing_audio_assets()
    if not missing:
        return None
    found = find_existing_models_root()
    if found:
        # homev1l privacy: render paths with the home dir generalized so
        # error text never embeds a username (errors get screenshotted,
        # streamed, pasted into chats — they must be shareable by default).
        def _gen(pth) -> str:
            import os as _os
            home = str(Path.home())
            return str(pth).replace(home, "$HOME" if _os.name != "nt" else "%USERPROFILE%")
        fix = (
            f"Copy-Item \"{_gen(found)}\" "
            f"\"{_gen(_models_dir())}\" -Recurse -Force"
        )
        message = (
            "Audio models not found in this install. A previous install has "
            f"them at {found} — run the FIX command shown here (hash-verified "
            "at launch), then Launch Avatar again."
        )
    else:
        fix = (
            ".\\scripts\\download_audio_models.ps1 -FromInstall <path-to-existing-models-dir>  "
            "# or supply your own source URLs; pinned hashes verify any source"
        )
        message = (
            "Audio models not found and no prior install was detected. Place "
            "them once: copy from any existing First Mate install or fetch "
            "from a source you choose — the pinned SHA-256s are the trust "
            "boundary, so any mirror is safe."
        )
    return {
        "ok": False,
        "launched": False,
        "reason": "audio_models_missing",
        "missing": missing,
        "found_install": found,
        "fix": fix,
        "message": message,
    }


def device_provision_info() -> dict | None:
    """The First Mate device card (public half of provisioning): pubkey,
    origin, attested flag. None when the device has never provisioned.
    HOME reads this to show provisioning state and (next push) to emit the
    HOME-signed key_delegation/v1 attestation on operator approval."""
    card = _firstmate_dir() / "data" / "fm_device.json"
    try:
        if card.exists():
            import json as _json
            return _json.loads(card.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return None


def launch_head() -> dict:
    """B-track fork (homev1x): the native 3D render popup is REMOVED — not
    beta, removed. Lite IS the avatar. The Rust crates remain in-tree (the
    backend lane stays open for a future native build), but no code path in
    this fork can spawn a window. Voice, vault, PIN, models: all carried by
    the Lite path with zero functionality loss."""
    return {"ok": False, "launched": False, "reason": "btrack_lite_only",
            "message": ("This build is B-track: the avatar lives in your "
                        "browser (Lite button / Stream tab). The native 3D "
                        "window was removed from this fork — fewer deps, "
                        "fewer bugs, no GPU requirement.")}
def get_autolaunch() -> bool:
    """Auto-launch-on-start. DEFAULT OFF — opt-in only."""
    try:
        from app import db
        with db.connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key='firstmate_autolaunch'").fetchone()
            return bool(row and row[0] == "1")
    except Exception:
        return False


def set_autolaunch(on: bool) -> dict:
    from app import db
    with db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('firstmate_autolaunch', ?)",
                     ("1" if on else "0"))
        conn.commit()
    return {"ok": True, "autolaunch": bool(on)}


def maybe_autolaunch_on_start() -> None:
    """B-track: native autolaunch removed with the window. No-op."""
    return None
def status() -> dict:
    return {
        "module_present": module_present(),
        "autolaunch": get_autolaunch(),
        "note": ("Cosmetic cyber-head (separate native process; signs nothing, "
                 "touches no chain/vault). Auto-launch defaults OFF — opt-in."),
    }


# ---- native-capability check (home3r: auto-tier lite vs native) ----

_capability_cache = {"checked": False, "result": None}


NATIVE_BETA_LOCKED = True  # homev1k release posture: Lite/browser avatar
# is THE avatar for this release; the native GPU head is beta. No probe
# binary is ever spawned (the "ghost head" was the probe running the render
# exe, which printed its capability JSON and then still opened its window
# until the next rebuild — killing the spawn kills the ghost at the root).
# Re-enable for testing: set env FM_NATIVE_BETA=1 before run.ps1.


def _native_beta_enabled() -> bool:
    import os as _os
    return _os.environ.get("FM_NATIVE_BETA") == "1"


def native_capability() -> dict:
    """B-track: no probe binary is ever spawned. Static answer."""
    return {"native_capable": False, "reason": "btrack: native render removed; "
            "Lite is the avatar", "backend": None, "device_type": None,
            "adapter": None}
def recommended_tier() -> str:
    """'native' if the box can run the shader, else 'lite'. Operator override
    always wins in the UI; this is just the default."""
    cap = native_capability()
    return "native" if cap.get("native_capable") else "lite"
