"""Tests for api/digest.py, the weekly e-mail: no BigQuery, no network."""
import datetime as dt
import email
import email.policy

from api import digest
from api import watchlist as watch
from query_layer import queries

SECRET = "test-secret-that-is-at-least-32-bytes-long"
NOW = dt.datetime(2026, 12, 7, 13, 0, tzinfo=dt.timezone.utc)
URL = "https://vigil.example"


class FakeBackend:
    """Answers the digest's two queries from canned rows and records what was asked."""

    def __init__(self, recalls=(), reports=()):
        self.rows = {"new_recalls_many": list(recalls), "new_reports_many": list(reports)}
        self.queries = []

    def table(self, name):
        return f"`p.d.{name}`"

    def run(self, qs, budget):
        self.queries += qs
        self.budget = budget
        return [self.rows[q.name] for q in qs], []

    def data_as_of(self, tables):
        return {t: "2026-12-06T06:00:00+00:00" for t in tables}


def recall(eid, n, kind="device", total=None):
    return {"entity_type": kind, "entity_id": eid, "recall_number": f"Z-{n:04d}-2026",
            "recall_class": "Class II", "record_date": "2026-11-20", "recall_status": "Ongoing",
            "product": "Pump", "reason_text": "Battery may fail", "total": total or n + 1}


def report(eid, n, kind="device", total=None):
    return {"entity_type": kind, "entity_id": eid, "mdr_report_key": str(100000 + n),
            "event_type": "Malfunction", "record_date": "2026-10-01", "total": total}


def store_with(*records):
    store = watch.SqliteWatchlist()
    for uid, record in records:
        store.put(uid, record)
    return store


ALICE = ("u1", {"email": "alice@example.com", "confirmed": True,
                "devices": [{"entity_id": "dev:1", "title": "DreamStation"}],
                "companies": [{"entity_id": "acme", "title": "Acme"}]})


def run(store, backend, sent):
    return digest.run(store, backend, SECRET, URL, now=NOW, send=sent.append)


def test_one_query_per_table_for_every_subscriber_with_a_7_day_window():
    bob = ("u2", {"email": "bob@example.com", "confirmed": True,
                  "devices": [{"entity_id": "dev:1", "title": "DreamStation"},
                              {"entity_id": "dev:2", "title": "Other"}]})
    backend, sent = FakeBackend(), []
    run(store_with(ALICE, bob), backend, sent)
    assert [q.name for q in backend.queries] == ["new_recalls_many", "new_reports_many"]
    q = backend.queries[0]
    assert q.params["since"] == ("TIMESTAMP", "2026-11-30T13:00:00+00:00")
    assert q.params["keys"][1] == ["device|dev:1", "device|dev:2", "manufacturer|acme"]
    assert "first_loaded_at >= @since" in q.sql and "<= @per_entity" in q.sql
    assert backend.budget.max_gb == digest.MAX_GB


def test_only_confirmed_addresses_with_items_get_anything():
    pending = ("u2", {**ALICE[1], "confirmed": False})
    empty = ("u3", {"email": "c@example.com", "confirmed": True, "devices": [], "companies": []})
    no_address = ("u4", {**ALICE[1], "email": None})
    backend, sent = FakeBackend([recall("dev:1", 0)]), []
    counts = run(store_with(pending, empty, no_address), backend, sent)
    assert counts["subscribers"] == 0 and sent == [] and backend.queries == []


def test_nothing_new_means_no_email():
    sent = []
    counts = run(store_with(ALICE), FakeBackend(), sent)
    assert counts == {"subscribers": 1, "sent": 0, "nothing_new": 1, "failed": 0} and sent == []


def test_the_email_lists_new_records_links_to_the_site_and_can_unsubscribe():
    store, sent = store_with(ALICE), []
    backend = FakeBackend([recall("dev:1", 0)], [report("acme", 1, "manufacturer", total=7)])
    assert run(store, backend, sent)["sent"] == 1
    msg = email.message_from_bytes(bytes(sent[0]), policy=email.policy.default)
    assert msg["To"] == "alice@example.com" and "week to 2026-12-07" in msg["Subject"]
    text = msg.get_body(("plain",)).get_content()
    assert "DreamStation: 1 new recalls, 0 new adverse-event reports" in text
    assert "Acme: 0 new recalls, 7 new adverse-event reports" in text      # the full count
    assert f"{URL}/device/device/dev%3A1" in text
    stop = watch.unsubscribe_token(SECRET, "u1", "alice@example.com")
    assert f"{URL}/watchlist/unsubscribe?token={stop}" in text
    [pdf_part] = [p for p in msg.iter_attachments()]
    assert pdf_part.get_content_type() == "application/pdf"
    assert pdf_part.get_content().startswith(b"%PDF")
    assert store.get("u1")["sent_at"] == NOW.isoformat()


def test_html_in_the_data_is_escaped():
    bad = {**recall("dev:1", 0), "reason_text": "<script>alert(1)</script>"}
    sent = []
    run(store_with(ALICE), FakeBackend([bad]), sent)
    html = email.message_from_bytes(bytes(sent[0]), policy=email.policy.default) \
        .get_body(("html",)).get_content()
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_a_big_week_is_cut_to_20_pages_and_says_how_many_are_left_out():
    # 10 devices with the most rows the query returns (500 each, 900 new in all): 5,000 rows.
    items = [("device", f"dev:{i}", f"Device {i}") for i in range(10)]
    reports = {("device", f"dev:{i}"): [report(f"dev:{i}", n, total=900)
                                        for n in range(queries.NEW_PER_ENTITY)]
               for i in range(10)}
    data, pages = digest.capped_pdf(items, {}, reports, NOW, None)
    assert 1 <= pages <= digest.MAX_PAGES and data.startswith(b"%PDF")
    full = digest.document(items, {}, reports, NOW, None, None)
    assert "more new records" in full.notes[0]          # 400 a device never left BigQuery
    cut = digest.document(items, {}, reports, NOW, None, 10)
    assert cut.row_count == 100 and cut.notes[0].startswith("8,900 more new records")


def test_one_failure_does_not_stop_the_others():
    bob = ("u2", {**ALICE[1], "email": "bob@example.com"})
    sent = []

    def flaky(msg):
        if msg["To"] == "alice@example.com":
            raise OSError("smtp down")
        sent.append(msg)
    counts = digest.run(store_with(ALICE, bob), FakeBackend([recall("dev:1", 0)]), SECRET, URL,
                        now=NOW, send=flaky)
    assert counts["sent"] == 1 and counts["failed"] == 1 and sent[0]["To"] == "bob@example.com"


def _since(backend):
    return [q.params["since"][1] for q in backend.queries]


def test_a_failed_run_is_made_up_by_the_next_one():
    alice = ("u1", {**ALICE[1], "digest_through": (NOW - dt.timedelta(days=7)).isoformat()})
    store = store_with(alice)

    def down(msg):
        raise OSError("smtp down")
    counts = digest.run(store, FakeBackend([recall("dev:1", 0)]), SECRET, URL, now=NOW, send=down)
    assert counts["failed"] == 1
    assert store.get("u1")["digest_through"] == alice[1]["digest_through"]      # unchanged

    later, backend, sent = NOW + dt.timedelta(days=7), FakeBackend([recall("dev:1", 0)]), []
    digest.run(store, backend, SECRET, URL, now=later, send=sent.append)
    assert _since(backend) == [alice[1]["digest_through"]] * 2               # two weeks back
    assert len(sent) == 1 and store.get("u1")["digest_through"] == later.isoformat()


def test_nothing_new_still_moves_the_window_and_sends_nothing():
    store, sent = store_with(ALICE), []
    run(store, FakeBackend(), sent)
    saved = store.get("u1")
    assert sent == [] and saved["digest_through"] == NOW.isoformat() and "sent_at" not in saved


def test_a_window_never_starts_more_than_28_days_back():
    old = ("u1", {**ALICE[1], "digest_through": (NOW - dt.timedelta(days=90)).isoformat()})
    backend = FakeBackend()
    run(store_with(old), backend, [])
    assert _since(backend) == [(NOW - dt.timedelta(days=digest.MAX_DAYS)).isoformat()] * 2


def test_users_with_different_windows_get_their_own_queries():
    behind = ("u2", {"email": "bob@example.com", "confirmed": True,
                     "devices": [{"entity_id": "dev:2", "title": "Other"}],
                     "digest_through": (NOW - dt.timedelta(days=14)).isoformat()})
    backend = FakeBackend()
    run(store_with(ALICE, behind), backend, [])
    assert [q.name for q in backend.queries] == ["new_recalls_many", "new_reports_many"] * 2
    assert _since(backend) == [behind[1]["digest_through"]] * 2 + [
        (NOW - dt.timedelta(days=7)).isoformat()] * 2
    assert backend.queries[0].params["keys"][1] == ["device|dev:2"]          # bob's items only
    assert backend.queries[2].params["keys"][1] == ["device|dev:1", "manufacturer|acme"]


def test_changes_during_the_run_are_kept_and_deleted_watchlists_stay_deleted():
    bob = ("u2", {**ALICE[1], "email": "bob@example.com"})
    store = store_with(ALICE, bob)

    class Meanwhile(FakeBackend):
        def run(self, qs, budget):
            store.put("u1", {**ALICE[1], "devices": []})       # alice edits her list
            store.delete("u2")                                 # bob deletes his account
            return super().run(qs, budget)
    run(store, Meanwhile([recall("dev:1", 0)]), [])
    assert store.get("u1")["devices"] == [] and store.get("u1")["digest_through"] == NOW.isoformat()
    assert store.get("u2") is None


def test_main_needs_the_secret_and_a_way_to_send(monkeypatch):
    monkeypatch.delenv("VIGIL_JWT_SECRET", raising=False)
    assert digest.main() == 2
    monkeypatch.setenv("VIGIL_JWT_SECRET", SECRET)
    for name in ("VIGIL_MAIL_OUTBOX", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    assert digest.main() == 2
