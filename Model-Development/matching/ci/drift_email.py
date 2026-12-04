"""The e-mail of matching-monitoring.yml when input drift is found (guidelines 5.5)."""
import argparse
import os
import smtplib
import sys
from email.mime.text import MIMEText
from email.utils import formataddr
from pathlib import Path

WHAT = {"started": "matching retraining started", "cooldown": "retraining not started (7-day cooldown)",
        "simulated": "simulated drift, nothing started"}


def message(outcome: str, summary: str, run_url: str) -> tuple[str, str]:
    """(subject, plain-text body). Pure function."""
    subject = f"[Vigil-MD] Input drift: {WHAT.get(outcome, 'retraining step did not run')}"
    return subject, f"{summary.strip()}\n\nRun: {run_url}\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--summary", type=Path, required=True)
    a = ap.parse_args(argv)
    env = os.environ.get
    summary = a.summary.read_text() if a.summary.exists() else "(no summary written)"
    subject, body = message(env("OUTCOME", ""), summary, env("RUN_URL", ""))
    user, password, to = env("SMTP_USER"), env("SMTP_PASSWORD"), env("ALERT_EMAIL_TO")
    if not (user and password and to):
        print("e-mail skipped: SMTP_USER, SMTP_PASSWORD or ALERT_EMAIL_TO is not set")
        return 0
    msg = MIMEText(body)
    msg["Subject"], msg["From"], msg["To"] = subject, formataddr(("Vigil MD Alerts", user)), to   # the sender shows as "Vigil MD Alerts <address>", easy to tell apart from the weekly digest ("Vigil MD")
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as s:
            s.starttls()
            s.login(user, password)
            s.send_message(msg)
        print(f"e-mail sent: {subject}")
    except Exception as e:  # an e-mail problem never fails the run
        print(f"e-mail not sent: {type(e).__name__}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
