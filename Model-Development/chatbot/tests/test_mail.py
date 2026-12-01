"""Tests for api/mail.py: no network (smtplib is replaced)."""
import pytest

from api import mail


def msg():
    return mail.message("a@example.com", "Hi", "<p>Hi</p>", "Hi", ("f.pdf", b"%PDF-1.4"))


def test_sends_over_gmail_with_starttls_and_the_app_password(monkeypatch):
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            calls.append(("quit",))

        def starttls(self):
            calls.append(("starttls",))

        def login(self, user, password):
            calls.append(("login", user, password))

        def send_message(self, m):
            calls.append(("send", m["To"]))
    monkeypatch.delenv("VIGIL_MAIL_OUTBOX", raising=False)
    monkeypatch.setenv("SMTP_USER", "vigil@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password")
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    mail.send(msg())
    assert calls == [("connect", "smtp.gmail.com", 587), ("starttls",),
                     ("login", "vigil@example.com", "app-password"),
                     ("send", "a@example.com"), ("quit",)]


def test_the_outbox_folder_keeps_mail_on_the_machine(tmp_path, monkeypatch):
    monkeypatch.setenv("VIGIL_MAIL_OUTBOX", str(tmp_path / "out"))
    monkeypatch.setattr(mail.smtplib, "SMTP", lambda *a, **k: pytest.fail("network used"))
    mail.send(msg())
    [eml] = list((tmp_path / "out").glob("*.eml"))
    assert b"To: a@example.com" in eml.read_bytes()


def test_without_settings_sending_raises(monkeypatch):
    for name in ("VIGIL_MAIL_OUTBOX", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    assert not mail.configured()
    with pytest.raises(mail.MailNotConfigured):
        mail.send(msg())
