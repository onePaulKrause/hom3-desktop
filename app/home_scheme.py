"""
home:// scheme handler (R4) — the entry point the OS invokes when a user
clicks a `home://...` link.

Authority-root, NOT execution-root: this registers a custom URI scheme so
`home://` links open in HOME. It is the ONE minor OS-touch (a URL handler),
not a filesystem driver, not boot-order, not "owns every file." All it does
is: take the clicked home:// URL, find the running HOME instance (via the
runtime-port file), and open the browser at /home/open?addr=<url> — which
resolves the address and routes to its room/content.

Usage (invoked by the OS scheme registration):
    python -m app.home_scheme "home://you/library/bookcase/abc"

If HOME isn't running, it prints guidance (launching HOME is the operator's
run.ps1, not something a link click should silently boot — execution-root
discipline: a link opens a view, it doesn't start the system).
"""
from __future__ import annotations

import sys
import webbrowser
from urllib.parse import quote


def open_home_url(home_url: str) -> int:
    """Open a home:// URL in the running HOME. Returns an exit code."""
    # validate it's a home:// address before doing anything
    try:
        from app import home_address
        addr = home_address.parse(home_url)
    except Exception as e:
        print(f"Not a valid home:// address: {e}", file=sys.stderr)
        return 2

    # find the running HOME's port
    try:
        from app import runtime_port
        port = runtime_port.read_port_file()
    except Exception:
        port = None

    if not port:
        print("HOM3 does not appear to be running.")
        print("Start it first (scripts\\run.ps1), then click the link again.")
        print(f"(Address was: {addr.canonical})")
        return 1

    # open the resolve-and-route landing page (loopback only)
    url = f"http://127.0.0.1:{port}/home/open?addr={quote(addr.canonical, safe='')}"
    try:
        webbrowser.open(url)
        print(f"Opening {addr.canonical} in HOM3 (port {port})")
        return 0
    except Exception as e:
        print(f"Could not open browser: {e}", file=sys.stderr)
        print(f"Open this manually: {url}")
        return 1


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print("usage: python -m app.home_scheme 'home://<authority>/<path>'")
        return 2
    return open_home_url(argv[0])


if __name__ == "__main__":
    raise SystemExit(main())
