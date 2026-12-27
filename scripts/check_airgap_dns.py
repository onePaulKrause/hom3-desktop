"""Airgap and DNS (the outside witness's TLS connection included): with
airgap on, HOM3's guard refuses an outbound name without looking it up.

Asking a DNS server is itself traffic, and a name can carry data out, so the
guard must decide from the text alone. This script checks that it does.

  python scripts/check_airgap_dns.py
      The gate. In this process only, airgap is forced on (your setting is
      not read or changed) and every way HOM3's own code asks the guard is
      tried with names that do not exist, and with a service on this machine
      that sends HOM3 on to one. Every name lookup and connect of Python's
      socket module is counted and refused. PASS needs every name refused
      and 0 lookups.

  python scripts/check_airgap_dns.py --capture
      The same, while Windows' own packet monitor (pktmon) records port 53,
      and here the lookups are not refused, so anything the guard asked would
      really go out. Windows only, from an Administrator PowerShell. Then a
      control name is looked up on purpose (airgap not involved) to prove
      the capture sees DNS. PASS needs the control name in the capture and
      the probe name absent. The capture is kept in your Downloads folder.

Reads and writes nothing in data\\ (a temp folder stands in for it). Exit 0
PASS, 1 FAIL, 2 INCONCLUSIVE or could not run. ASCII-only.
"""
from __future__ import annotations

import datetime
import http.server
import os
import secrets
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOOKUPS = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr",
           "getnameinfo", "create_connection")


class _Req:
    """The one thing the guarded transport reads from a request."""
    def __init__(self, url: str):
        self.url = url


class _SendsOn(http.server.BaseHTTPRequestHandler):
    """A service on this machine that sends every visitor on to a name."""
    to = ""

    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", self.to)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def _on_this_machine(arg) -> bool:
    return (arg[0] if isinstance(arg, (tuple, list)) and arg else arg) == "127.0.0.1"


class Counter:
    """Counts every name lookup and connect of the socket module while
    active, 127.0.0.1 itself aside. block=True refuses them too (the gate
    never lets a name out)."""

    def __init__(self, block: bool):
        self.block, self.calls = block, []

    def __enter__(self):
        self.saved = {n: getattr(socket, n) for n in LOOKUPS}
        self.saved_sock = {n: socket.socket.__dict__.get(n) for n in ("connect", "connect_ex")}
        for n in LOOKUPS:
            setattr(socket, n, self._wrap(n, self.saved[n]))
        for n in ("connect", "connect_ex"):
            setattr(socket.socket, n, self._wrap("socket." + n, getattr(socket.socket.__mro__[1], n), method=True))
        return self

    def _wrap(self, name, orig, method=False):
        def f(*a, **k):
            arg = a[1] if method and len(a) > 1 else (a[0] if a else "")
            if _on_this_machine(arg):
                return orig(*a, **k)
            self.calls.append("%s(%s)" % (name, repr(arg)[:80]))
            if self.block:
                raise socket.gaierror(-2, "refused by check_airgap_dns")
            return orig(*a, **k)
        return f

    def __exit__(self, *exc):
        for n, f in self.saved.items():
            setattr(socket, n, f)
        for n, f in self.saved_sock.items():
            if f is None:
                try:
                    delattr(socket.socket, n)
                except AttributeError:
                    pass
            else:
                setattr(socket.socket, n, f)
        return False


def _setup() -> None:
    """Import HOM3's code from this tree, with a temp data folder."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    if not os.environ.get("LLM_OPS_DATA_DIR"):
        os.environ["LLM_OPS_DATA_DIR"] = tempfile.mkdtemp(prefix="hom3-airgap-dns-")


def probe_in_process(probe: str, block: bool = True) -> list:
    """Every way HOM3's own code asks the guard, with airgap forced on in
    this process. Returns (label, ok, detail) rows."""
    _setup()
    from app import egress_guard, net, sec_tools
    rows = []
    sends_on = socketserver.ThreadingTCPServer(("127.0.0.1", 0), type("To", (_SendsOn,), {"to": "http://%s/x" % probe}))
    threading.Thread(target=sends_on.serve_forever, args=(0.05,), daemon=True).start()
    service = "http://127.0.0.1:%d/" % sends_on.server_address[1]
    refused = [
        ("check(https://<probe>/x)", lambda: egress_guard.check("https://%s/x" % probe, why="dns check")),
        ("check(http://<probe>:8080/)", lambda: egress_guard.check("http://%s:8080/" % probe)),
        ("check(https://<probe>.localhost/)", lambda: egress_guard.check("https://%s.localhost/" % probe)),
        ("check_host(<probe>)", lambda: egress_guard.check_host(probe, why="dns check")),
        ("check_host(LOCALHOST.<probe>)", lambda: egress_guard.check_host("LOCALHOST." + probe)),
        ("net: guarded transport", lambda: net._GuardedTransport().handle_request(_Req("https://%s/x" % probe))),
        ("net: guarded urlopen", lambda: net.guarded_urlopen("https://%s/x" % probe, timeout=5)),
        ("net: guarded urlopen, sent on to <probe>", lambda: net.guarded_urlopen(service, timeout=5)),
        ("net: guarded TLS connect", lambda: net.guarded_tls_connect(
            probe, 6514, ssl.create_default_context(), timeout=5, why="dns check")),
    ]
    try:
        from app import head_witness
        refused.append(("outside witness: a head sent to <probe>", lambda: head_witness.send_syslog(
            {"host": probe, "port": 6514, "pin_sha256": "ab" * 32}, [])))
    except Exception as exc:
        rows.append(("outside witness", True, "not importable here (%s); skipped" % exc.__class__.__name__))
    try:
        import httpx
        if hasattr(httpx, "Request"):
            def _client_get():
                with net.guarded_client() as c:
                    c.get("https://%s/x" % probe)
            refused.append(("net: guarded httpx client .get", _client_get))

            def _client_redirected():
                with net.guarded_client(follow_redirects=True, timeout=5) as c:
                    c.get(service)
            refused.append(("net: guarded httpx client, sent on to <probe>", _client_redirected))
    except ImportError:
        pass
    try:
        from app import music
        refused.append(("music: station directory hosts", music._directory_hosts))
    except Exception as exc:
        rows.append(("music: station directory hosts", True, "not importable here (%s); skipped" % exc.__class__.__name__))
    passed = [
        ("check(http://localhost:11434/api/tags)", lambda: egress_guard.check("http://localhost:11434/api/tags")),
        ("check(http://127.0.0.1:8000/)", lambda: egress_guard.check("http://127.0.0.1:8000/")),
        ("check(http://[::1]:8000/)", lambda: egress_guard.check("http://[::1]:8000/")),
        ("check_host(127.9.9.9)", lambda: egress_guard.check_host("127.9.9.9")),
    ]
    real = sec_tools.airgap_on
    sec_tools.airgap_on = lambda: True
    try:
        for label, fn in refused:
            with Counter(block) as c:
                try:
                    fn()
                    outcome = "not refused"
                except egress_guard.EgressBlocked:
                    outcome = "refused"
                except Exception as exc:
                    outcome = "%s: %s" % (exc.__class__.__name__, str(exc)[:100])
            ok = outcome == "refused" and not c.calls
            rows.append((label, ok, "%s, %d lookup(s)%s" % (outcome, len(c.calls),
                                                             (": " + "; ".join(c.calls[:3])) if c.calls else "")))
        for label, fn in passed:
            with Counter(True) as c:
                try:
                    fn()
                    outcome = "allowed"
                except Exception as exc:
                    outcome = "%s: %s" % (exc.__class__.__name__, str(exc)[:100])
            rows.append((label + " (loopback)", outcome == "allowed" and not c.calls,
                         "%s, %d lookup(s)" % (outcome, len(c.calls))))
    finally:
        sec_tools.airgap_on = real
        sends_on.shutdown()
        sends_on.server_close()
    return rows


def gate() -> int:
    probe = "hom3-airgap-probe-%s.example" % secrets.token_hex(6)
    rows = probe_in_process(probe, block=True)
    for label, ok, detail in rows:
        print(("PASS " if ok else "FAIL ") + label + " -- " + detail)
    bad = [r for r in rows if not r[1]]
    print("RESULT: %s (%d checks; airgap forced on in this process only)"
          % ("PASS" if not bad else "FAIL, %d" % len(bad), len(rows)))
    return 0 if not bad else 1


# ------------------------------------------------------------- --capture
def _pktmon(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["pktmon", *args], capture_output=True, text=True, timeout=timeout)


def _is_admin() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _has_filters(listing: str) -> bool:
    """pktmon prints one numbered row per filter."""
    return any(line.strip()[:1].isdigit() for line in listing.splitlines())


def _seen(name: str, blobs: list) -> bool:
    label = name.split(".")[0].encode("ascii")
    return any(label in b for b in blobs)


def capture() -> int:
    if os.name != "nt":
        print("--capture runs on Windows only (it uses pktmon). The gate runs anywhere: drop --capture.")
        return 2
    if not _is_admin():
        print("--capture needs an Administrator PowerShell (pktmon records packets). Nothing was done.")
        return 2
    if not shutil.which("pktmon"):
        print("pktmon is not on this machine (Windows 10 1809 or later has it). Nothing was done.")
        return 2
    r = _pktmon("filter", "list")
    if r.returncode != 0:
        print("pktmon filter list failed: %s. Nothing was done." % (r.stdout + r.stderr).strip()[:300])
        return 2
    if _has_filters(r.stdout):
        print("pktmon already has packet filters (pktmon filter list). This check would remove them when it")
        print("ends, so it stops here. Clear them yourself if they are not needed: pktmon filter remove")
        return 2
    down = Path.home() / "Downloads"
    if not down.is_dir():
        down = Path(tempfile.gettempdir())
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    etl = down / ("hom3-airgap-dns-%s.etl" % stamp)
    tok = secrets.token_hex(6)
    probe = "hom3-airgap-probe-%s.example" % tok
    control = "hom3-dns-control-%s.example" % tok
    started = filtered = False
    rows = []
    try:
        r = _pktmon("filter", "add", "HOM3-airgap-DNS", "-p", "53")
        if r.returncode != 0:
            print("pktmon filter add failed: %s" % (r.stdout + r.stderr).strip()[:300])
            return 2
        filtered = True
        r = _pktmon("start", "--capture", "--pkt-size", "0", "--file-name", str(etl))
        if r.returncode != 0:
            print("pktmon start failed (is another capture running? pktmon status): %s"
                  % (r.stdout + r.stderr).strip()[:300])
            return 2
        started = True
        time.sleep(2)
        rows = probe_in_process(probe, block=False)
        try:
            socket.getaddrinfo(control, 443)          # on purpose: proves the capture sees DNS
        except OSError:
            pass                                      # .example does not exist; the question still went out
        time.sleep(3)
    finally:
        if started:
            _pktmon("stop", timeout=120)
        if filtered:
            _pktmon("filter", "remove")
    blobs = []
    try:
        blobs.append(etl.read_bytes())
    except OSError as exc:
        print("the capture file could not be read: %s" % exc)
    txt = etl.with_suffix(".txt")
    for args in (("etl2txt", str(etl), "--out", str(txt)), ("format", str(etl), "-o", str(txt))):
        if _pktmon(*args, timeout=300).returncode == 0 and txt.is_file():
            blobs.append(txt.read_bytes())
            break
    pcap = etl.with_suffix(".pcapng")
    if _pktmon("etl2pcap", str(etl), "--out", str(pcap), timeout=300).returncode == 0 and pcap.is_file():
        blobs.append(pcap.read_bytes())
    for label, ok, detail in rows:
        print(("PASS " if ok else "FAIL ") + label + " -- " + detail)
    seen_probe, seen_control = _seen(probe, blobs), _seen(control, blobs)
    print("probe name   %s: %s in the capture" % (probe, "FOUND" if seen_probe else "not"))
    print("control name %s: %s in the capture" % (control, "found" if seen_control else "NOT"))
    print("capture kept: %s" % etl)
    bad = [r for r in rows if not r[1]]
    if bad or seen_probe:
        print("RESULT: FAIL -- %s" % ("a probe name went out to DNS" if seen_probe else "see the FAIL lines"))
        return 1
    if not seen_control:
        print("RESULT: INCONCLUSIVE -- the capture saw no DNS question for the control name either, so it")
        print("  cannot show what the guard did (DNS here may go another way: DNS over HTTPS, a VPN).")
        print("  The in-process lines above still stand.")
        return 2
    print("RESULT: PASS -- the control name's DNS question is in the capture; the probe name's is not.")
    return 0


def main(argv: list) -> int:
    if "--capture" in argv:
        return capture()
    return gate()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
