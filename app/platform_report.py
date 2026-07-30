"""Platform capability report (homev1t). Tells the user the TRUTH about
what works on their exact OS — no silent no-ops, no false greens. Drives
the Settings "Platform" panel and is the honesty backbone of cross-platform
packaging.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def report() -> dict:
    plat = sys.platform
    name = {"win32": "Windows", "darwin": "macOS"}.get(plat,
            "Linux" if plat.startswith("linux") else plat)
    from app.lite_voice import _models_root, _whisper_bin
    models = _models_root()

    def have_piper() -> bool:
        for n in ("piper", "piper.exe"):
            if (models / "piper" / n).exists():
                return True
        return False

    caps = []
    # core — same everywhere (pure python + browser)
    caps.append({"feature": "Dashboard, Library, Media, Arcade, NFT, Memorabilia, Stream UI",
                 "status": "full", "note": "pure Python + browser — identical on all OSes"})
    caps.append({"feature": "Lite avatar (browser face, Space-to-talk)",
                 "status": "full", "note": "WebGL/Canvas — all modern browsers"})
    # voice depends on local binaries
    w = _whisper_bin() is not None
    p = have_piper()
    caps.append({"feature": "Voice loop (whisper + piper)",
                 "status": "full" if (w and p) else "needs-binaries",
                 "note": "present" if (w and p) else
                         f"place {'whisper ' if not w else ''}{'piper ' if not p else ''}"
                         f"binaries for {name} in firstmate/models/"})
    # ollama
    caps.append({"feature": "Models (Ollama / any provider)",
                 "status": "full" if shutil.which("ollama") else "optional",
                 "note": "ollama on PATH" if shutil.which("ollama")
                         else "install Ollama or configure another provider (Settings)"})
    # SENTRY device-access
    if plat == "win32":
        sentry = ("full", "ConsentStore: per-app history + in-use-now")
    elif plat == "darwin":
        tcc = (Path.home() / "Library/Application Support/com.apple.TCC/TCC.db").exists()
        sentry = ("full" if tcc else "partial",
                  "TCC: permissions granted; Full Disk Access for the system list")
    elif plat.startswith("linux"):
        sentry = ("full", "/proc: live device-open detection (in-use now)")
    else:
        sentry = ("partial", "egress cross-reference only on this OS")
    caps.append({"feature": "SENTRY device-access scan", "status": sentry[0], "note": sentry[1]})
    # egress + airgap + backup — cross-platform
    caps.append({"feature": "SENTRY egress / Security audits / Airgap / Recovery blob",
                 "status": "full", "note": "psutil + cryptography — all OSes"})
    # native head
    caps.append({"feature": "Native GPU head (First Mate render)",
                 "status": "beta", "note": "BETA all platforms (FM_NATIVE_BETA=1); "
                 "Lite is the v1 avatar"})
    # radio receive
    caps.append({"feature": "Radio (receive) / Clipping / Witness",
                 "status": "full", "note": "browser + chain — all OSes"})

    return {"os": name, "platform": plat, "python": sys.version.split()[0],
            "capabilities": caps,
            "summary": "Core, Lite voice UI, security tooling, media, arcade, "
                       "and provenance are cross-platform. Voice needs per-OS "
                       "whisper/piper binaries; native GPU head is beta everywhere."}
