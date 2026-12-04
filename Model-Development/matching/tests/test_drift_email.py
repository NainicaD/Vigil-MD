"""Tests for ci/drift_email.py, the e-mail of matching-monitoring.yml on input drift. No e-mail is
ever sent: the tests run without the SMTP secrets, or with smtplib replaced by a fake."""
import pytest

from ci import drift_email as de

SECRETS = ("SMTP_USER", "SMTP_PASSWORD", "ALERT_EMAIL_TO")


@pytest.mark.parametrize("outcome, words", [
    ("started", "matching retraining started"),
    ("cooldown", "retraining not started (7-day cooldown)"),
    ("simulated", "simulated drift, nothing started"),
    ("", "retraining step did not run"),          # the trigger step failed before writing an outcome
])
def test_subject_names_the_decision(outcome, words):
    subject, body = de.message(outcome, "  DRIFT in udi_rate  \n", "https://x/runs/1")
    assert subject == f"[Vigil-MD] Input drift: {words}"
    assert body == "DRIFT in udi_rate\n\nRun: https://x/runs/1\n"


def test_without_the_secrets_it_skips_and_succeeds(tmp_path, monkeypatch, capsys):
    for k in SECRETS:
        monkeypatch.delenv(k, raising=False)
    (tmp_path / "summary.md").write_text("drift")
    assert de.main(["--summary", str(tmp_path / "summary.md")]) == 0
    assert "e-mail skipped" in capsys.readouterr().out


def test_a_missing_summary_still_gives_a_message(tmp_path, monkeypatch, capsys):
    for k in SECRETS:
        monkeypatch.delenv(k, raising=False)
    assert de.main(["--summary", str(tmp_path / "nope.md")]) == 0


class _FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        if password == "wrong":
            raise OSError("auth")

    def send_message(self, msg):
        _FakeSMTP.sent.append(msg)


def _secrets(monkeypatch, password="pw"):
    monkeypatch.setenv("SMTP_USER", "bot@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", password)
    monkeypatch.setenv("ALERT_EMAIL_TO", "team@example.com")
    monkeypatch.setenv("OUTCOME", "cooldown")
    monkeypatch.setenv("RUN_URL", "https://x/runs/2")
    monkeypatch.setattr(de.smtplib, "SMTP", _FakeSMTP)


def test_with_the_secrets_it_sends_one_message(tmp_path, monkeypatch, capsys):
    _FakeSMTP.sent.clear()
    _secrets(monkeypatch)
    (tmp_path / "s.md").write_text("drift")
    assert de.main(["--summary", str(tmp_path / "s.md")]) == 0
    (msg,) = _FakeSMTP.sent
    assert msg["To"] == "team@example.com" and "7-day cooldown" in msg["Subject"]
    assert msg["From"] == "Vigil MD Alerts <bot@example.com>"
    assert "pw" not in capsys.readouterr().out                 # the password never reaches the log


def test_an_e_mail_problem_never_fails_the_run(tmp_path, monkeypatch, capsys):
    _FakeSMTP.sent.clear()
    _secrets(monkeypatch, password="wrong")
    assert de.main(["--summary", str(tmp_path / "s.md")]) == 0
    out = capsys.readouterr().out
    assert "e-mail not sent: OSError" in out and "wrong" not in out
    assert _FakeSMTP.sent == []
