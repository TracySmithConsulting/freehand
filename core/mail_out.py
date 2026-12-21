"""FreeHand's own outgoing email: sign-in codes (core/sessions.py).

Not the person's own mailbox (core/tools/own_email.py, which FreeHand
reads and writes for them). This is a mailbox FreeHand itself sends from,
set up by whoever runs it, so that someone with no chat app can still be
sent a code. On a hosted FreeHand that's the host's mailbox, the same one
for every client, so it's set in the environment and never kept in the
vault, where a client's FreeHand could read it:

    FREEHAND_MAIL_HOST      the mail server, for example smtp.example.com
    FREEHAND_MAIL_PORT      465 (the default) or 587
    FREEHAND_MAIL_USER      the name to log in with
    FREEHAND_MAIL_PASSWORD  its password (often an "app password")
    FREEHAND_MAIL_FROM      the address it sends from (default: the user)
    FREEHAND_MAIL_TLS       "off" only for a mail relay on the same machine

Without a host and a from address, FreeHand sends no email and codes go
to chat apps only, as before. The connection is always encrypted (port
465 from the start, any other port with STARTTLS) unless
FREEHAND_MAIL_TLS=off, and then FreeHand refuses to log in: a password is
never sent in the clear.
"""
from __future__ import annotations

import email.utils
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

log = logging.getLogger(__name__)

TIMEOUT = 20


def is_address(address: str) -> bool:
    """One @ with something before it, and a dot inside what follows. Not a
    pattern: that took seconds on a long one. 254 is the longest allowed."""
    address = str(address or "")
    name, _, domain = address.partition("@")
    return (len(address) <= 254 and bool(name) and "@" not in domain and "." in domain[1:-1]
            and not any(c.isspace() or ord(c) < 32 for c in address) and not any(c in address for c in "<>,;\"()"))


def _settings() -> dict:
    env = os.environ.get
    user = (env("FREEHAND_MAIL_USER") or "").strip()
    try:
        port = int(env("FREEHAND_MAIL_PORT") or 465)
    except ValueError:
        port = 465
    return {
        "host": (env("FREEHAND_MAIL_HOST") or "").strip(),
        "port": port,
        "user": user,
        "password": env("FREEHAND_MAIL_PASSWORD") or "",
        "from": (env("FREEHAND_MAIL_FROM") or "").strip() or user,
        "tls": (env("FREEHAND_MAIL_TLS") or "").strip().lower() not in ("off", "0", "no", "false"),
    }


def configured() -> bool:
    """Whether this FreeHand has a mailbox to send from."""
    s = _settings()
    return bool(s["host"]) and is_address(s["from"]) and (s["tls"] or not s["user"])


def _connect(s: dict):
    if not s["tls"]:
        return smtplib.SMTP(s["host"], s["port"], timeout=TIMEOUT)
    if s["port"] == 465:
        server = smtplib.SMTP_SSL(s["host"], s["port"], timeout=TIMEOUT, context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(s["host"], s["port"], timeout=TIMEOUT)
        server.starttls(context=ssl.create_default_context())
    if s["user"]:
        server.login(s["user"], s["password"])
    return server


def send(to: str, subject: str, body: str) -> bool:
    """Send one plain email from FreeHand's mailbox. True if the mail
    server took it. Never raises: why it failed goes in the log, for
    whoever runs this FreeHand (never the address or what was in it)."""
    s = _settings()
    if not configured() or not is_address(to):
        return False
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr(("FreeHand", s["from"]))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=s["from"].rsplit("@", 1)[-1])
    msg["Auto-Submitted"] = "auto-generated"  # so out-of-office replies aren't sent back
    msg.set_content(body)
    try:
        server = _connect(s)
    except Exception as e:
        log.warning("FreeHand couldn't reach its mail server to send an email: %s: %s", type(e).__name__, str(e)[:200])
        return False
    try:
        server.send_message(msg)
        return True
    except smtplib.SMTPRecipientsRefused:
        log.warning("FreeHand's mail server refused the address an email was for.")
        return False
    except Exception as e:
        log.warning("FreeHand's mail server didn't take an email: %s: %s", type(e).__name__, str(e)[:200])
        return False
    finally:
        try:
            server.quit()
        except Exception:
            pass
