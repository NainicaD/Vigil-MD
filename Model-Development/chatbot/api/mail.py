"""Sends e-mail: the watchlist's confirmation link and the weekly digest (api/watchlist.py,
api/digest.py).

Gmail SMTP with an app password, as the pipeline's alerts do (Data-Pipeline/dags/vigil_helpers.py):
SMTP_USER and SMTP_PASSWORD (Secret Manager on Cloud Run). Gmail allows about 500 messages a day.

VIGIL_MAIL_OUTBOX=<folder> writes each message there as a .eml file instead of sending it: for a
laptop or a test, nothing leaves the machine. Open the file in any mail program.
"""
from __future__ import annotations

import os
import smtplib
import uuid
from email.message import EmailMessage
from pathlib import Path

SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 587


class MailNotConfigured(RuntimeError):
    """Neither SMTP credentials nor an outbox folder are set."""


def configured() -> bool:
    return bool(os.environ.get("VIGIL_MAIL_OUTBOX") or
                (os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASSWORD")))


def message(to: str, subject: str, html: str, text: str,
            attachment: tuple[str, bytes] | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"Vigil MD <{os.environ.get('SMTP_USER') or 'vigil-md@localhost'}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    if attachment:
        name, data = attachment
        msg.add_attachment(data, maintype="application", subtype="pdf", filename=name)
    return msg


def send(msg: EmailMessage) -> None:
    """Sends one message, or writes it to VIGIL_MAIL_OUTBOX. Raises on failure: the caller decides
    whether that is shown (confirmation e-mail) or logged (digest)."""
    outbox = os.environ.get("VIGIL_MAIL_OUTBOX")
    if outbox:
        folder = Path(outbox)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{uuid.uuid4().hex[:12]}.eml").write_bytes(bytes(msg))
        return
    user, password = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD")
    if not (user and password):
        raise MailNotConfigured("set SMTP_USER and SMTP_PASSWORD, or VIGIL_MAIL_OUTBOX")
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
        smtp.starttls()
        smtp.login(user, password)
        smtp.send_message(msg)
