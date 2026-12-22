"""A small syslog-over-TLS collector (RFC 5425) for HOM3's outside witness.

HOM3 sends each logbook entry's head to a collector it does not control.
This one is for trying that out and for the tests. The witness that counts
is a collector someone else runs (a partner's, a SIEM, rsyslog on another
machine): any RFC 5425 collector takes HOM3's lines, and what it keeps is
its operator's business, not HOM3's.

  python scripts/witness_collector.py --make-cert FOLDER [--name HOST]...
      Makes FOLDER (it must not exist yet) with collector-cert.pem and
      collector-key.pem: a self-signed certificate for localhost,
      127.0.0.1 and each --name. Prints its SHA-256 pin; paste that into
      HOM3 (Security, OUTSIDE WITNESS).

  python scripts/witness_collector.py --serve FOLDER [--port 6514] [--bind 127.0.0.1]
      Serves TLS 1.2 or later with FOLDER's certificate. Each head that
      arrives goes to FOLDER/received.log as one line:
          <receive time, unix seconds> <sender ip> <syslog line>
      flushed to the disk before the connection is closed (HOM3 counts a
      head as taken only when the collector has closed). Frames over 8192
      octets are refused. Ctrl+C stops it. --bind 0.0.0.0 takes other
      machines too (your firewall decides who reaches it).

Then: python scripts/verify_witness.py --logbook <a copy of logbook.db>
--witness FOLDER/received.log

--serve uses the standard library only; --make-cert uses `cryptography`
(a HOM3 dependency). Reads and writes nothing in HOM3's data folder.
ASCII-only.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import ipaddress
import os
import socket
import ssl
import sys
import threading
import time

MAX_FRAME = 8192
CERT = "collector-cert.pem"
KEY = "collector-key.pem"
LOG = "received.log"


class Frames:
    """RFC 5425 octet-counted frames out of a byte stream."""

    def __init__(self, max_len: int = MAX_FRAME):
        self.max_len = max_len
        self.buf = b""

    def feed(self, data: bytes) -> list:
        self.buf += data
        out = []
        while self.buf:
            sp = self.buf.find(b" ", 0, 8)
            if sp < 0:
                if len(self.buf) >= 8 or not self.buf.isdigit():
                    raise ValueError("bad frame: no octet count")
                break
            digits = self.buf[:sp]
            if not digits.isdigit() or digits[:1] == b"0":
                raise ValueError("bad frame: octet count %r" % digits[:12])
            n = int(digits)
            if n > self.max_len:
                raise ValueError("oversized frame: %d octets (limit %d)" % (n, self.max_len))
            if len(self.buf) < sp + 1 + n:
                break
            out.append(self.buf[sp + 1: sp + 1 + n])
            self.buf = self.buf[sp + 1 + n:]
        return out


def pin_of(cert_pem_path: str) -> str:
    with open(cert_pem_path, encoding="ascii") as f:
        der = ssl.PEM_cert_to_DER_cert(f.read())
    return hashlib.sha256(der).hexdigest()


def make_cert(folder: str, names: list) -> str:
    """A self-signed certificate for the collector. Returns its pin."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    if os.path.exists(folder):
        raise SystemExit("%s exists already; give a new folder" % folder)
    os.makedirs(folder)
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hom3 witness collector")])
    alt = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    for n in names:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            alt.append(x509.DNSName(n))
    now = datetime.datetime.now(datetime.timezone.utc)
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, key_cert_sign=True, crl_sign=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(ski, critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
                           critical=False)
            .sign(key, hashes.SHA256()))
    with open(os.path.join(folder, KEY), "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    with open(os.path.join(folder, CERT), "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    return pin_of(os.path.join(folder, CERT))


class Collector:
    """Serves RFC 5425 over TLS and writes what arrives to a log file."""

    def __init__(self, folder: str, port: int = 6514, bind: str = "127.0.0.1",
                 max_frame: int = MAX_FRAME, log_path: str | None = None,
                 tls_max: ssl.TLSVersion | None = None):
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if tls_max is not None:
            self.ctx.maximum_version = tls_max
        self.ctx.load_cert_chain(os.path.join(folder, CERT), os.path.join(folder, KEY))
        self.max_frame = max_frame
        self.log_path = log_path or os.path.join(folder, LOG)
        self.sock = socket.create_server((bind, int(port)))
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.events: list = []          # (peer, heads, note) per connection, for tests and the console
        self.threads: list = []

    def serve_forever(self) -> None:
        while not self.stopping.is_set():
            try:
                conn, addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                if self.stopping.is_set():
                    return
                raise
            t = threading.Thread(target=self.handle, args=(conn, addr), daemon=True)
            t.start()
            self.threads.append(t)

    def start(self) -> "Collector":
        t = threading.Thread(target=self.serve_forever, daemon=True)
        t.start()
        self.threads.append(t)
        return self

    def stop(self) -> None:
        self.stopping.set()
        try:
            self.sock.close()
        except OSError:
            pass
        for t in list(self.threads):
            t.join(5)

    def handle(self, conn: socket.socket, addr: tuple) -> None:
        conn.settimeout(30)
        peer = addr[0]
        got, note = [], ""
        try:
            tls = self.ctx.wrap_socket(conn, server_side=True)
        except (OSError, ssl.SSLError) as exc:
            conn.close()
            self.events.append((peer, 0, "handshake refused: %s" % exc.__class__.__name__))
            return
        frames = Frames(self.max_frame)
        clean = False
        try:
            while True:
                try:
                    data = tls.recv(65536)
                except ssl.SSLZeroReturnError:
                    clean = True
                    break
                if not data:
                    clean = True
                    break
                for f in frames.feed(data):
                    got.append(("%.3f" % time.time(), f))
        except ValueError as exc:
            note = str(exc)
        except (OSError, ssl.SSLError) as exc:
            note = "connection ended: %s" % exc.__class__.__name__
        self._write(peer, got)
        sock = tls
        if clean and not note:
            try:
                sock = tls.unwrap()     # our close_notify: everything was read and kept
                sock.settimeout(5)
                while sock.recv(1024):  # the sender closes first, so the port this
                    pass                # listens on is free again at once
            except (OSError, ssl.SSLError):
                pass
        try:
            sock.close()
        except OSError:
            pass
        self.events.append((peer, len(got), note))

    def _write(self, peer: str, got: list) -> None:
        if not got:
            return
        with self.lock:
            with open(self.log_path, "ab") as f:
                for t, line in got:
                    f.write(t.encode("ascii") + b" " + peer.encode("ascii", "replace") + b" "
                            + line.replace(b"\n", b" ") + b"\n")
                f.flush()
                os.fsync(f.fileno())


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(description="RFC 5425 collector for HOM3's outside witness")
    ap.add_argument("--make-cert", metavar="FOLDER")
    ap.add_argument("--name", action="append", default=[], help="another host name or IP for the certificate")
    ap.add_argument("--serve", metavar="FOLDER")
    ap.add_argument("--port", type=int, default=6514)
    ap.add_argument("--bind", default="127.0.0.1")
    a = ap.parse_args(argv)
    if a.make_cert:
        pin = make_cert(a.make_cert, a.name)
        print("certificate: %s" % os.path.join(a.make_cert, CERT))
        print("pin (SHA-256, paste into HOM3): %s" % pin)
        return 0
    if a.serve:
        c = Collector(a.serve, a.port, a.bind)
        print("collector: TLS 1.2+ on %s:%d, pin %s" % (a.bind, c.port, pin_of(os.path.join(a.serve, CERT))))
        print("writing to %s (Ctrl+C stops)" % c.log_path)
        seen = 0
        c.start()
        try:
            while True:
                time.sleep(0.5)
                while seen < len(c.events):
                    peer, n, note = c.events[seen]
                    seen += 1
                    print("%s  %s: %d head(s)%s" % (time.strftime("%H:%M:%S"), peer, n,
                                                   (" -- " + note) if note else ""))
        except KeyboardInterrupt:
            pass
        finally:
            c.stop()
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
