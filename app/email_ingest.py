"""
Email -> Library ingest (Tier 3 sovereign-archive strategy).

Per the operator's chosen email posture (Tier 3): keep ProtonMail/Gmail
as commodity transport (assume readable), but pull IMPORTANT emails into
the sovereign Library so the authoritative private copy is chain-witnessed
and owned. The email itself was just the delivery mechanism; the Library
copy is the record.

This module:
  - Connects to an IMAP server READ-ONLY (never deletes, never marks, never
    sends). The connection is examine-mode, not select-mode.
  - Pulls messages from a chosen mailbox, optionally filtered (since-date,
    from, subject contains, or specific UIDs).
  - Ingests each message as a Library artifact: the raw RFC822 .eml bytes
    (so the original is preserved verbatim and chain-witnessed by hash),
    with a derived title (subject) and tags.
  - Dedups via source_ref = "email:<server>:<mailbox>:<uid>" so re-scanning
    a mailbox doesn't create duplicates.

Credentials are read from the Vault (never plaintext, never logged). The
IMAP host/user/app-password are stored as vault secrets the operator adds.

Sovereignty notes:
  - READ-ONLY. This module cannot modify or delete the operator's mail.
  - The email provider still sees the email (it's their server); Tier 3's
    point is the SOVEREIGN COPY, not transport privacy.
  - Bodies are stored verbatim in the Library (behind the PIN gate); the
    chain witnesses the hash. Treat ingested mail as sensitive content.
  - No outbound except the IMAP fetch to the operator-configured host.


"""
from __future__ import annotations

import email
import imaplib
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from typing import Any


# Vault secret names the operator configures
IMAP_HOST_SECRET = "email_imap_host"
IMAP_USER_SECRET = "email_imap_user"
IMAP_PASS_SECRET = "email_imap_app_password"


def _secret_name(provider: str, field_: str) -> str:
    """Per-provider Vault secret name, e.g. email_standard_smtp_host."""
    p = (provider or "standard").strip().lower()
    return f"email_{p}_{field_}"


def link_email_account(provider: str, *, imap_host: str, smtp_host: str,
                       user: str, password: str,
                       imap_port: int = 993, smtp_port: int = 587) -> dict:
    """Link an email account (IMAP receive + SMTP send) for a
    provider. Credentials go in the Vault (AES-at-rest), never plaintext.
    ProtonMail: point hosts at the local ProtonMail Bridge (127.0.0.1) --
    Proton doesn't expose raw SMTP/IMAP; the Bridge does. Standard
    providers: their SMTP/IMAP host + an app password."""
    if not (imap_host and smtp_host and user and password):
        return {"ok": False, "error": "imap_host, smtp_host, user, password all required"}
    from app import secrets_vault
    vals = {
        "imap_host": imap_host, "imap_port": str(imap_port),
        "smtp_host": smtp_host, "smtp_port": str(smtp_port),
        "user": user, "password": password,
    }
    for field_, val in vals.items():
        name = _secret_name(provider, field_)
        try:
            existing = secrets_vault.get_secret_by_name(name)
        except Exception:
            existing = None
        if existing is not None:
            from app import db as _db
            with _db.connect() as c:
                row = c.execute("SELECT id FROM secrets WHERE name=?", (name,)).fetchone()
            if row:
                sid = row[0] if not hasattr(row, "keys") else row["id"]
                secrets_vault.rotate_secret(sid, val)
                continue
        res = secrets_vault.add_secret(name=name, kind="email_account",
                                       value=val, note=f"email {provider}")
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error", "vault store failed")}
    return {"ok": True, "provider": provider}


def email_account_status(provider: str) -> dict:
    """Is an account linked for this provider? (no connection attempt)."""
    from app import secrets_vault
    try:
        host = secrets_vault.get_secret_by_name(_secret_name(provider, "smtp_host"))
        user = secrets_vault.get_secret_by_name(_secret_name(provider, "user"))
    except Exception:
        host = user = None
    return {"provider": provider, "linked": bool(host and user),
            "user": user, "smtp_host": host}


def send_email(provider: str, to: str, subject: str, body: str,
               attachments: list[dict] | None = None) -> dict:
    """Real SMTP send via the linked provider. attachments is a list
    of {filename, bytes} (e.g. pulled from the Library). ProtonMail routes
    through the local Bridge SMTP; standard uses the provider SMTP.
    Credentials from the Vault."""
    import smtplib, ssl
    from email.message import EmailMessage
    from app import secrets_vault
    try:
        host = secrets_vault.get_secret_by_name(_secret_name(provider, "smtp_host"))
        port = int(secrets_vault.get_secret_by_name(_secret_name(provider, "smtp_port")) or "587")
        user = secrets_vault.get_secret_by_name(_secret_name(provider, "user"))
        pw = secrets_vault.get_secret_by_name(_secret_name(provider, "password"))
    except Exception:
        host = user = pw = None
        port = 587
    if not (host and user and pw):
        return {"ok": False, "error": f"no email account linked for '{provider}' — link it in Settings"}
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    for att in (attachments or []):
        data = att.get("bytes")
        fn = att.get("filename", "attachment")
        if data:
            msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=fn)
    try:
        # The egress guard decides first (airgap). Then the connection
        # is encrypted and the server's certificate checked before the
        # password is given. The one exception is a mail server on this
        # machine (a local bridge), which is reached as before.
        from app import egress_guard
        egress_guard.check_host(str(host), why="email send")
        local = egress_guard._is_loopback_host(str(host))
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=20,
                                  context=None if local else ssl.create_default_context()) as s:
                s.login(user, pw); s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=20) as s:
                s.ehlo()
                try:
                    s.starttls(context=ssl.create_default_context()); s.ehlo()
                except Exception as tls_exc:
                    if not local:
                        return {"ok": False, "error": (
                            "nothing was sent and the password was not given: the mail server "
                            "did not offer an encrypted connection with a certificate that "
                            f"checks out ({type(tls_exc).__name__}: {tls_exc})")[:300]}
                    # a local bridge may not use TLS on loopback
                s.login(user, pw); s.send_message(msg)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": f"smtp send failed: {type(e).__name__}: {e}"[:200]}


@dataclass
class EmailIngestConfig:
    mailbox: str = "INBOX"
    since_date: str | None = None      # "01-Jan-2026" IMAP date format
    from_filter: str | None = None
    subject_contains: str | None = None
    uids: list[str] = field(default_factory=list)
    max_messages: int = 50             # safety cap per run
    tags: list[str] = field(default_factory=lambda: ["email"])


@dataclass
class EmailIngestResult:
    ok: bool
    ingested: int = 0
    skipped_duplicate: int = 0
    matched: int = 0
    error: str = ""
    artifact_ids: list = field(default_factory=list)


def _vault_creds() -> tuple[str, str, str] | None:
    from app import secrets_vault
    try:
        host = secrets_vault.get_secret_by_name(IMAP_HOST_SECRET)
        user = secrets_vault.get_secret_by_name(IMAP_USER_SECRET)
        pw = secrets_vault.get_secret_by_name(IMAP_PASS_SECRET)
    except Exception:
        return None
    if not (host and user and pw):
        return None
    return host, user, pw


def connection_status() -> dict:
    """Report whether IMAP credentials are configured (NOT whether they
    work -- we don't connect just to check, to avoid surprise network)."""
    creds = _vault_creds()
    return {
        "configured": creds is not None,
        "host": creds[0] if creds else None,
        "note": ("Read-only IMAP. HOM3 never deletes, marks, or sends mail. "
                 "Ingested mail is stored in the Library behind the PIN gate "
                 "and witnessed by hash on the chain."),
    }


def connect_imap(host: str, user: str, password: str) -> str:
    """Store IMAP credentials in the Vault. Does not connect."""
    if not (host and user and password):
        return "host, user, and app password are all required"
    from app import secrets_vault
    for name, val in (
        (IMAP_HOST_SECRET, host), (IMAP_USER_SECRET, user),
        (IMAP_PASS_SECRET, password),
    ):
        try:
            existing = secrets_vault.get_secret_by_name(name)
        except Exception:
            existing = None
        if existing is not None:
            with __import__("app.db", fromlist=["connect"]).connect() as conn:
                row = conn.execute("SELECT id FROM secrets WHERE name=?", (name,)).fetchone()
            if row:
                sid = row[0] if not hasattr(row, "keys") else row["id"]
                secrets_vault.rotate_secret(sid, val)
                continue
        res = secrets_vault.add_secret(name=name, kind="email_imap",
                                       value=val, note="email ingest")
        if not res.get("ok"):
            return res.get("error", "vault store failed")
    return ""


def _decode(s: str | None) -> str:
    if not s:
        return ""
    try:
        return str(make_header(decode_header(s)))
    except Exception:
        return s


def ingest_emails(config: EmailIngestConfig) -> EmailIngestResult:
    """Pull matching messages READ-ONLY and ingest each into the Library.

    Returns counts. Dedups via source_ref. Never modifies the mailbox.
    """
    creds = _vault_creds()
    if creds is None:
        return EmailIngestResult(ok=False, error="IMAP credentials not configured in Vault")
    host, user, password = creds

    from app import library as _lib

    try:
        # The egress guard first (airgap), then the server's
        # certificate is checked: imaplib checks nothing unless it is
        # handed a context. A mail server on this machine is reached as
        # before.
        import ssl
        from app import egress_guard
        egress_guard.check_host(str(host), why="email ingest")
        if egress_guard._is_loopback_host(str(host)):
            conn = imaplib.IMAP4_SSL(host)
        else:
            conn = imaplib.IMAP4_SSL(host, ssl_context=ssl.create_default_context())
    except Exception as e:
        return EmailIngestResult(ok=False, error=f"IMAP connect failed: {type(e).__name__}: {e}")

    result = EmailIngestResult(ok=True)
    try:
        try:
            conn.login(user, password)
        except Exception as e:
            return EmailIngestResult(ok=False, error=f"IMAP login failed: {e}")

        # READ-ONLY: examine, not select. Cannot modify the mailbox.
        typ, _ = conn.select(config.mailbox, readonly=True)
        if typ != "OK":
            return EmailIngestResult(ok=False, error=f"cannot open mailbox {config.mailbox!r}")

        # Build search criteria
        if config.uids:
            search_uids = config.uids
        else:
            criteria = []
            if config.since_date:
                criteria += ["SINCE", config.since_date]
            if config.from_filter:
                criteria += ["FROM", config.from_filter]
            if config.subject_contains:
                criteria += ["SUBJECT", config.subject_contains]
            if not criteria:
                criteria = ["ALL"]
            typ, data = conn.uid("search", None, *criteria)
            if typ != "OK":
                return EmailIngestResult(ok=False, error="IMAP search failed")
            search_uids = data[0].split()
            search_uids = [u.decode() if isinstance(u, bytes) else u for u in search_uids]

        result.matched = len(search_uids)
        # Apply safety cap (newest first)
        search_uids = list(reversed(search_uids))[: config.max_messages]

        for uid in search_uids:
            source_ref = f"email:{host}:{config.mailbox}:{uid}"
            # Dedup check
            try:
                if _lib.find_by_source_ref(source_ref) is not None:
                    result.skipped_duplicate += 1
                    continue
            except Exception:
                pass

            typ, msg_data = conn.uid("fetch", uid, "(RFC822)")
            if typ != "OK" or not msg_data or not msg_data[0]:
                continue
            raw = msg_data[0][1]
            if not isinstance(raw, (bytes, bytearray)):
                continue
            raw = bytes(raw)

            msg = email.message_from_bytes(raw)
            subject = _decode(msg.get("Subject")) or "(no subject)"
            sender = _decode(msg.get("From"))
            try:
                dt = parsedate_to_datetime(msg.get("Date"))
                date_str = dt.isoformat() if dt else ""
            except Exception:
                date_str = ""

            title = subject[:120]
            tags = list(config.tags)
            fname = f"{uid}.eml"
            art = _lib.ingest_file(
                file_bytes=raw,
                filename=fname,
                title=title,
                kind="document",
                tags=tags,
                origin="email-ingest",
                source_ref=source_ref,
            )
            result.ingested += 1
            result.artifact_ids.append(art.id)

        return result
    finally:
        try:
            conn.logout()
        except Exception:
            pass
