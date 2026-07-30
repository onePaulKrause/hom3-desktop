"""
Runtime port management.

home0h: per operator request, the listen port rotates per launch by default.
A static port at 8888 is an attack vector against screen-share / screenshot
leak — a friend sees the port, the port stays the same next session, the
leaked attack surface persists.

Random ephemeral port per launch defeats this specific leak.

Mode selection:
  - HOME_PORT environment variable absent or "ephemeral" -> bind to 0, OS
    assigns an unused port in the ephemeral range
  - HOME_PORT set to an integer -> use that fixed port (testing/dev)

Resolved port is written to data/runtime-port for scripts that need to know
where the app is listening (lock.ps1, open_browser.ps1, future tooling).

Security note: port rotation is defense-in-depth, not a primary control.
It defends against the screenshot-leak attack surface; it does not defend
against port scanners (which find any port in <1s), local malware (which
reads netstat), or DNS rebinding (which works on any port). The same-origin
check and binding to 127.0.0.1 remain the primary controls.
"""
from __future__ import annotations

import os
import random
import socket
from pathlib import Path


PORT_FILE = "runtime-port"
EPHEMERAL_RANGE = (49152, 65535)  # IANA-recommended ephemeral range


def _data_dir() -> Path:
    p = os.environ.get("LLM_OPS_DATA_DIR")
    if p:
        return Path(p)
    return Path("data")


def _port_file_path() -> Path:
    return _data_dir() / PORT_FILE


def _is_port_free(port: int) -> bool:
    """Try to bind to the port briefly; if it succeeds, the port is free."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def resolve_listen_port() -> int:
    """Determine which port the app should bind to for this launch.

    Returns the port number.  Also writes the port to data/runtime-port
    so external scripts can discover it.
    """
    env_val = os.environ.get("HOME_PORT", "").strip().lower()

    if env_val and env_val != "ephemeral":
        # Fixed port mode (testing / dev / operator preference)
        try:
            port = int(env_val)
            if not (1 <= port <= 65535):
                raise ValueError("port out of range")
        except ValueError:
            raise RuntimeError(
                f"HOME_PORT must be an integer 1-65535 or 'ephemeral'; "
                f"got: {env_val!r}"
            )
    else:
        # Ephemeral: random port from the ephemeral range, retry on conflict
        port = _pick_random_ephemeral_port()

    write_port_file(port)
    return port


def _pick_random_ephemeral_port(max_attempts: int = 20) -> int:
    """Pick a random free port in the ephemeral range.

    We use a random pick instead of asking the OS via bind(0) because
    OS-assigned ports tend to cluster sequentially. Random picks make
    leaked screenshots maximally stale.
    """
    lo, hi = EPHEMERAL_RANGE
    for _ in range(max_attempts):
        candidate = random.randint(lo, hi)
        if _is_port_free(candidate):
            return candidate
    # Fallback: let the OS pick
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def write_port_file(port: int) -> None:
    """Write the current listen port to data/runtime-port."""
    path = _port_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(port))


def read_port_file() -> int | None:
    """Read the last-written listen port. Returns None if file missing."""
    path = _port_file_path()
    if not path.exists():
        return None
    try:
        return int(path.read_text().strip())
    except (ValueError, OSError):
        return None


def clear_port_file() -> None:
    """Remove the runtime-port file (on shutdown)."""
    path = _port_file_path()
    if path.exists():
        try:
            path.unlink()
        except OSError:
            pass
