"""The weekly digest: e-mails each confirmed watchlist (api/watchlist.py) what is new for its
devices and companies, with a PDF of at most 20 pages.

    python -m api.digest            # the Cloud Run job vigil-md-digest; Cloud Scheduler runs it weekly

"New" = first reached our warehouse since the user's last digest (entity_reports / entity_recalls
first_loaded_at). openFDA publishes reports weeks after their FDA date, so a window on the FDA date
would usually be empty.

The window: each watchlist keeps `digest_through`, the time of the last run that handled it (sent,
or nothing new); confirming the address sets it to 7 days before the confirmation, so the first
digest covers a week. The next window starts there, never more than MAX_DAYS back. A run that
fails for a user leaves it unchanged, so the next run sends what this one missed. (If the e-mail
went out but saving `digest_through` failed, the next digest repeats it.)

Fewer records, in three steps: only rows first loaded in the window; at most NEW_PER_ENTITY rows per
watched item from BigQuery (the e-mail still shows each item's full count); and the PDF is cut to
MAX_PAGES by keeping the newest rows of every item evenly, with a line saying how many are left out.
Users with the same window start share one query per table: normally all of them, so two queries
per weekly run (10 MB minimum each), a few more after a failed run. Users with nothing new get no
e-mail. One user's failure is logged and the others still get theirs.

Before saving `digest_through` the watchlist is read again: a change the user made during the run is
kept, and a watchlist deleted during the run (or its account) is not written back.

Settings: VIGIL_USER_BUCKET (or VIGIL_USER_DB), VIGIL_JWT_SECRET (unsubscribe links), VIGIL_PUBLIC_URL,
SMTP_USER / SMTP_PASSWORD (or VIGIL_MAIL_OUTBOX), VIGIL_BQ_DATASET, VIGIL_DIGEST_MAX_GB (default 1).
"""
from __future__ import annotations

import collections
import datetime as dt
import html
import logging
import os
import sys
from urllib.parse import quote

from api import mail
from api import watchlist as watch
from export import pdf
from export.document import NOT_ADVICE, SOURCES, COUNTS_MEANING, Column, Document, Table
from query_layer import backend as ql_backend
from query_layer import config
from query_layer import queries

MAX_PAGES = 20
DAYS = watch.FIRST_DIGEST_DAYS   # without a digest_through (older records), look back this far
MAX_DAYS = 28               # and no window starts further back, whatever was missed
SHOWN_IN_EMAIL = 5          # newest rows per item listed in the e-mail body
MAX_GB = float(os.environ.get("VIGIL_DIGEST_MAX_GB", "1"))
KIND = {"devices": "device", "companies": "manufacturer"}

ITEM = Column("item", "Watched item", width=30, pdf_mm=40)
RECALL_COLUMNS = [ITEM,
                  Column("recall_number", "Recall number", width=14, pdf_mm=22),
                  Column("record_date", "Date", "date", 11, 18),
                  Column("recall_class", "Class", width=9, pdf_mm=13),
                  Column("recall_status", "Status", width=16, pdf_mm=20),
                  Column("product", "Product", width=40, pdf_mm=60, cut=300),
                  Column("reason_text", "Reason", width=60, pdf_mm=96, cut=300)]
REPORT_COLUMNS = [ITEM,
                  Column("event_type", "Event type", width=14, pdf_mm=40),
                  Column("record_date", "Date received", "date", 13, 34),
                  Column("mdr_report_key", "MDR report key", width=16, pdf_mm=40)]


def subscribers(store) -> list[tuple[str, dict]]:
    """Confirmed addresses with at least one watched item."""
    return [(uid, r) for uid, r in store.all()
            if r.get("email") and r.get("confirmed") and (r.get("devices") or r.get("companies"))]


def items_of(record: dict) -> list[tuple[str, str, str]]:
    """(entity_type, entity_id, title) of every watched item, devices first."""
    return [(KIND[field], i["entity_id"], i.get("title") or i["entity_id"])
            for field in ("devices", "companies") for i in record.get(field, [])]


def fetch(backend, entities: list[tuple[str, str]], since: str) -> tuple[dict, dict]:
    """New recalls and reports per (entity_type, entity_id), newest first."""
    (recalls, reports), _ = backend.run(
        [queries.new_recalls_many(backend.table, entities, since),
         queries.new_reports_many(backend.table, entities, since)],
        ql_backend.Budget(max_gb=MAX_GB))
    by_recall, by_report = collections.defaultdict(list), collections.defaultdict(list)
    for r in recalls:
        by_recall[(r["entity_type"], r["entity_id"])].append(r)
    for r in reports:
        by_report[(r["entity_type"], r["entity_id"])].append(r)
    return by_recall, by_report


def _total(rows: list[dict]) -> int:
    return int(rows[0].get("total") or len(rows)) if rows else 0


def _since(made_at: dt.datetime, since: dt.datetime | None) -> dt.datetime:
    return since or made_at - dt.timedelta(days=DAYS)


def document(items, recalls, reports, made_at: dt.datetime, data_as_of: str | None,
             per_item: int | None, since: dt.datetime | None = None) -> Document:
    """The PDF's content, keeping the newest `per_item` recalls and reports of each item."""
    since = _since(made_at, since)
    recall_rows, report_rows, left_out = [], [], 0
    for kind, eid, title in items:
        rec, rep = recalls.get((kind, eid), []), reports.get((kind, eid), [])
        keep_rec, keep_rep = (rec, rep) if per_item is None else (rec[:per_item], rep[:per_item])
        left_out += _total(rec) - len(keep_rec) + _total(rep) - len(keep_rep)
        recall_rows += [{**r, "item": title} for r in keep_rec]
        report_rows += [{**r, "item": title} for r in keep_rep]
    notes = [f"New in Vigil MD's data from {since:%Y-%m-%d %H:%M} to {made_at:%Y-%m-%d %H:%M} UTC: "
             "records first loaded in that time, whatever their FDA date.",
             COUNTS_MEANING, SOURCES, NOT_ADVICE]
    if left_out:
        notes.insert(0, f"{left_out:,} more new records are not shown, to keep this file to "
                        f"{MAX_PAGES} pages. Each item's page on the site has all of them.")
    return Document(
        title=f"Vigil MD weekly digest, week to {made_at:%Y-%m-%d}", made_at=made_at,
        data_as_of=data_as_of, filters=[("Watched items", str(len(items)))],
        row_count=len(recall_rows) + len(report_rows), row_label="new records", notes=notes,
        tables=[Table("Recalls", "New recalls", RECALL_COLUMNS, recall_rows),
                Table("MAUDE", "New MAUDE adverse-event reports", REPORT_COLUMNS, report_rows)])


def capped_pdf(items, recalls, reports, made_at, data_as_of,
               max_pages: int = MAX_PAGES, since: dt.datetime | None = None) -> tuple[bytes, int]:
    """The PDF, at most max_pages long: rows are cut evenly per item until it fits."""
    longest = max([len(v) for v in list(recalls.values()) + list(reports.values())] or [0])
    per_item = None
    for _ in range(8):
        data, pages = pdf.build_counted(document(items, recalls, reports, made_at, data_as_of,
                                                 per_item, since))
        if pages <= max_pages:
            return data, pages
        current = longest if per_item is None else per_item
        per_item = max(0, min(current - 1, int(current * max_pages / pages * 0.9)))
    raise RuntimeError("the digest PDF did not fit in the page limit")


def email_body(items, recalls, reports, public_url: str, unsubscribe: str,
               made_at: dt.datetime, since: dt.datetime | None = None) -> tuple[str, str]:
    """HTML and plain text: each item's new counts and its newest few records."""
    since = _since(made_at, since)
    parts, text = [f"<h2>Vigil MD weekly digest, week to {made_at:%Y-%m-%d}</h2>",
                   "<p>New in our data for your watchlist (records first loaded since "
                   f"{since:%Y-%m-%d %H:%M} UTC). The attached PDF lists them.</p>"], []
    for kind, eid, title in items:
        rec, rep = recalls.get((kind, eid), []), reports.get((kind, eid), [])
        if not rec and not rep:
            continue
        link = f"{public_url}/device/{quote(kind, safe='')}/{quote(eid, safe='')}"
        line = f"{_total(rec)} new recalls, {_total(rep)} new adverse-event reports"
        parts.append(f'<h3><a href="{html.escape(link)}">{html.escape(title)}</a></h3>'
                     f"<p>{line}</p><ul>")
        text.append(f"{title}: {line}\n  {link}")
        for r in rec[:SHOWN_IN_EMAIL]:
            parts.append(f"<li>Recall {html.escape(str(r.get('recall_number')))} "
                         f"({html.escape(str(r.get('recall_class') or 'class not given'))}): "
                         f"{html.escape(str(r.get('reason_text') or '')[:200])}</li>")
        for r in rep[:SHOWN_IN_EMAIL]:
            parts.append(f"<li>{html.escape(str(r.get('event_type') or 'Report'))} report "
                         f"{html.escape(str(r.get('mdr_report_key')))}, received "
                         f"{html.escape(str(r.get('record_date')))}</li>")
        parts.append("</ul>")
    stop = f"{public_url}/watchlist/unsubscribe?token={unsubscribe}"
    parts.append(f"<p><small>{html.escape(NOT_ADVICE)} You get this because you asked for it on "
                 f'your Watchlist page. <a href="{stop}">Stop these e-mails</a>.</small></p>')
    text.append(f"\n{NOT_ADVICE}\nStop these e-mails: {stop}")
    return "".join(parts), "\n\n".join(text)


def window_start(record: dict, now: dt.datetime) -> dt.datetime:
    """Where this user's window starts: their `digest_through`, or DAYS back for a first digest
    (or an unreadable value), and never more than MAX_DAYS back."""
    try:
        through = dt.datetime.fromisoformat(record["digest_through"])
    except (KeyError, TypeError, ValueError):
        return now - dt.timedelta(days=DAYS)
    if through.tzinfo is None:
        through = through.replace(tzinfo=dt.timezone.utc)
    return max(through, now - dt.timedelta(days=MAX_DAYS))


def mark_done(store, uid: str, now: dt.datetime, sent: bool) -> None:
    """Saves `digest_through` (and `sent_at` when an e-mail went out) on the watchlist as it is
    now, not as it was when the run started; nothing if it was deleted meanwhile."""
    latest = store.get(uid)
    if latest is None:
        return
    done = {"digest_through": now.isoformat(), **({"sent_at": now.isoformat()} if sent else {})}
    store.put(uid, {**latest, **done})


def run(store, backend, secret: str, public_url: str, now: dt.datetime | None = None,
        send=mail.send) -> dict:
    """Sends this week's digests; returns counts (sent, nothing_new, failed)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    subs = subscribers(store)
    counts = {"subscribers": len(subs), "sent": 0, "nothing_new": 0, "failed": 0}
    if not subs:
        return counts
    groups: dict[dt.datetime, list[tuple[str, dict]]] = collections.defaultdict(list)
    for uid, record in subs:
        groups[window_start(record, now)].append((uid, record))
    as_of = backend.data_as_of(["entity_recalls", "entity_reports"])
    data_as_of = min((v for v in as_of.values() if v), default=None)
    for since in sorted(groups):
        group = groups[since]
        entities = sorted({(k, e) for _, r in group for k, e, _ in items_of(r)})
        recalls, reports = fetch(backend, entities, since.isoformat())
        for uid, record in group:
            items = items_of(record)
            new = any(recalls.get((k, e)) or reports.get((k, e)) for k, e, _ in items)
            try:
                if new:
                    data, pages = capped_pdf(items, recalls, reports, now, data_as_of, since=since)
                    body, text = email_body(items, recalls, reports, public_url,
                                            watch.unsubscribe_token(secret, uid, record["email"]),
                                            now, since)
                    send(mail.message(record["email"],
                                      f"Vigil MD weekly digest, week to {now:%Y-%m-%d}", body, text,
                                      (f"vigil-md-digest-{now:%Y-%m-%d}.pdf", data)))
                mark_done(store, uid, now, sent=new)
                if new:
                    counts["sent"] += 1
                    logging.info("digest sent: %d items, %d pages", len(items), pages)  # no address
                else:
                    counts["nothing_new"] += 1
            except Exception:  # pylint: disable=broad-except
                counts["failed"] += 1
                logging.exception("digest failed for one subscriber")
    return counts


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    secret = os.environ.get("VIGIL_JWT_SECRET")
    if not secret:
        logging.error("VIGIL_JWT_SECRET is not set: unsubscribe links can't be made")
        return 2
    if not mail.configured():
        logging.error("set SMTP_USER and SMTP_PASSWORD, or VIGIL_MAIL_OUTBOX")
        return 2
    bucket = os.environ.get("VIGIL_USER_BUCKET", "").strip()
    store = (watch.GcsWatchlist(bucket) if bucket
             else watch.SqliteWatchlist(os.environ.get("VIGIL_USER_DB", ":memory:")))
    counts = run(store, ql_backend.BigQueryBackend(dataset=config.DATASET), secret,
                 os.environ.get("VIGIL_PUBLIC_URL", "http://localhost:5173").rstrip("/"))
    logging.info("digest done: %s", counts)
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
