#!/usr/bin/env python3
"""Open HOM3 in the default browser once it answers.

Started by the double-click launchers through run.ps1 -Open and run.sh --open:
    python scripts/open_when_ready.py PORT
It waits up to two minutes for HOM3 on this machine, opens the page and ends.
On Linux without a desktop session it does nothing.
"""
import os
import socket
import sys
import time
import webbrowser


def main(argv):
    port = int(argv[1])
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return 0
    end = time.time() + 120
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
        except OSError:
            time.sleep(0.5)
            continue
        webbrowser.open("http://127.0.0.1:%d/" % port)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
