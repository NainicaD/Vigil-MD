"""Tests for api/watchlist.py: the watchlist, the confirmation e-mail and unsubscribe. No network:
mail goes to a temporary outbox folder."""
import datetime as dt
import email
import email.policy
import re

import pytest
from fastapi.testclient import TestClient

from api import app as api
from api import auth
from api import digest
from api import watchlist as watch
from device_search import search
from tests import test_answer
from tests.test_api import FakeSearchIndex
from tests.test_history import ListingGcsClient

SECRET = "test-secret-that-is-at-least-32-bytes-long"
OPEN = auth.AuthLimits(login_per_minute=1000, failed_logins=1000, register_per_hour=1000)


class WatchIndex(FakeSearchIndex):
    """Knows devices dev:0 … dev:29 and companies co0 … co14."""

    def get(self, entity_id):
        kind, eid = entity_id.split("|", 1)
        known = {"device": [f"dev:{i}" for i in range(30)],
                 "manufacturer": [f"co{i}" for i in range(15)]}
        if eid not in known.get(kind, []):
            return None
        return search.Hit(entity_id, kind, eid, f"Title {eid}", "Acme", 1, 0, 0, [], None, 1.0)


@pytest.fixture
def outbox(tmp_path, monkeypatch):
    monkeypatch.setenv("VIGIL_MAIL_OUTBOX", str(tmp_path / "outbox"))
    return tmp_path / "outbox"


def make_client(rate_limit=1000, user_db=":memory:"):
    bot, _, _ = test_answer.make_bot(["counts"])
    bot.index = WatchIndex(search.Resolution("resolved", [test_answer.hit()], "dreamstation"))
    return TestClient(api.create_app(bot=bot, dataset="vigil_md_test", user_db=user_db,
                                     jwt_secret=SECRET, auth_rounds=4, rate_limit=rate_limit,
                                     auth_limits=OPEN))


def log_in(c, name="alice"):
    c.post("/api/auth/register", json={"username": name, "password": "correct horse"})
    token = c.post("/api/auth/login", data={"username": name, "password": "correct horse"})
    return {"Authorization": f"Bearer {token.json()['access_token']}"}


def put(c, headers, devices=(), companies=()):
    return c.put("/api/watchlist", json={"devices": list(devices), "companies": list(companies)},
                 headers=headers)


def link_token(outbox) -> str:
    [path] = sorted(outbox.glob("*.eml"), key=lambda p: p.stat().st_mtime)[-1:]
    body = email.message_from_bytes(path.read_bytes(), policy=email.policy.default).get_body(("plain",)).get_content()
    return re.search(r"token=([\w.\-]+)", body).group(1)


# --- the watchlist --------------------------------------------------------------------------

def test_a_new_watchlist_is_empty_and_needs_a_login():
    c = make_client()
    assert c.get("/api/watchlist").status_code == 401
    r = c.get("/api/watchlist", headers=log_in(c))
    assert r.json() == {"devices": [], "companies": [], "email": None, "pending_email": None,
                        "status": "none", "limits": {"devices": 20, "companies": 10}}


def test_saving_takes_titles_from_the_index_and_drops_duplicates():
    c = make_client()
    alice = log_in(c)
    r = put(c, alice, ["dev:1", "dev:1", "dev:2"], ["co3"])
    assert r.status_code == 200
    assert [d["entity_id"] for d in r.json()["devices"]] == ["dev:1", "dev:2"]
    assert r.json()["companies"] == [{"entity_id": "co3", "title": "Title co3", "subtitle": "Acme"}]
    assert c.get("/api/watchlist", headers=alice).json()["devices"][1]["title"] == "Title dev:2"


def test_at_most_20_devices_and_10_companies():
    c = make_client()
    alice = log_in(c)
    assert put(c, alice, [f"dev:{i}" for i in range(20)], [f"co{i}" for i in range(10)]).status_code == 200
    assert put(c, alice, [f"dev:{i}" for i in range(21)]).status_code == 422
    assert put(c, alice, companies=[f"co{i}" for i in range(11)]).status_code == 422


def test_unknown_ids_and_wrong_kinds_are_refused():
    c = make_client()
    alice = log_in(c)
    assert put(c, alice, ["dev:999"]).status_code == 422
    assert put(c, alice, ["co1"]).status_code == 422            # a company is not a device
    assert put(c, alice, companies=["dev:1"]).status_code == 422


def test_users_only_see_their_own_watchlist():
    c = make_client()
    alice, bob = log_in(c), log_in(c, "bob")
    put(c, alice, ["dev:1"])
    assert c.get("/api/watchlist", headers=bob).json()["devices"] == []


# --- the address: confirmation and unsubscribe ----------------------------------------------

def test_no_digest_address_until_the_link_is_confirmed(outbox):
    c = make_client()
    alice = log_in(c)
    r = c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    assert r.status_code == 200 and r.json()["status"] == "pending"
    msg = email.message_from_bytes(next(outbox.glob("*.eml")).read_bytes(), policy=email.policy.default)
    assert msg["To"] == "alice@example.com" and "Confirm" in msg["Subject"]
    token = link_token(outbox)
    assert "/watchlist/confirm?token=" in msg.get_body(("plain",)).get_content()

    assert c.post("/api/watchlist/confirm", json={"token": token + "x"}).status_code == 400
    assert c.post("/api/watchlist/confirm", json={"token": token}).json() == {"status": "active"}
    assert c.get("/api/watchlist", headers=alice).json()["status"] == "active"
    assert c.post("/api/watchlist/confirm", json={"token": token}).status_code == 400   # used once


def test_a_confirmation_link_expires_after_48_hours(outbox, monkeypatch):
    c = make_client()
    alice = log_in(c)
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    real = watch.time.time
    monkeypatch.setattr(watch.time, "time", lambda: real() + 49 * 3600)
    r = c.post("/api/watchlist/confirm", json={"token": link_token(outbox)})
    assert r.status_code == 400 and "not valid" in r.json()["text"]


def db_client(tmp_path):
    db = str(tmp_path / "users.db")
    return db, make_client(user_db=db)


def test_a_new_address_waits_for_its_link_and_the_old_one_keeps_the_digest(outbox, tmp_path):
    db, c = db_client(tmp_path)
    alice = log_in(c)
    put(c, alice, ["dev:1"])
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    c.post("/api/watchlist/confirm", json={"token": link_token(outbox)})
    [(uid, _)] = watch.SqliteWatchlist(db).all()
    old_stop = watch.unsubscribe_token(SECRET, uid, "alice@example.com")

    r = c.post("/api/watchlist/email", json={"email": "alice@work.example"}, headers=alice)
    assert r.json() | {"devices": None} == {
        "devices": None, "companies": [], "email": "alice@example.com",
        "pending_email": "alice@work.example", "status": "active",
        "limits": {"devices": 20, "companies": 10}}
    [(_, record)] = digest.subscribers(watch.SqliteWatchlist(db))
    assert record["email"] == "alice@example.com"            # the digest still goes there

    assert c.post("/api/watchlist/confirm", json={"token": link_token(outbox)}).status_code == 200
    after = c.get("/api/watchlist", headers=alice).json()
    assert after["email"] == "alice@work.example" and after["pending_email"] is None
    assert after["status"] == "active"
    assert c.post("/api/watchlist/unsubscribe", json={"token": old_stop}).status_code == 400


def test_entering_the_confirmed_address_again_cancels_a_change_without_an_email(outbox):
    c = make_client()
    alice = log_in(c)
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    c.post("/api/watchlist/confirm", json={"token": link_token(outbox)})
    c.post("/api/watchlist/email", json={"email": "alice@work.example"}, headers=alice)
    change_link = link_token(outbox)
    sent = len(list(outbox.glob("*.eml")))

    r = c.post("/api/watchlist/email", json={"email": "Alice@Example.com"}, headers=alice)
    assert r.json()["email"] == "alice@example.com" and r.json()["pending_email"] is None
    assert len(list(outbox.glob("*.eml"))) == sent                       # nothing sent
    assert c.post("/api/watchlist/confirm", json={"token": change_link}).status_code == 400
    for _ in range(5):                                       # and no confirmation e-mail used up
        assert c.post("/api/watchlist/email", json={"email": "alice@example.com"},
                      headers=alice).status_code == 200


def test_stop_these_emails_clears_a_pending_address_too(outbox, tmp_path):
    db, c = db_client(tmp_path)
    alice = log_in(c)
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    c.post("/api/watchlist/confirm", json={"token": link_token(outbox)})
    c.post("/api/watchlist/email", json={"email": "alice@work.example"}, headers=alice)
    change_link = link_token(outbox)
    [(uid, _)] = watch.SqliteWatchlist(db).all()
    stop = watch.unsubscribe_token(SECRET, uid, "alice@example.com")
    assert c.post("/api/watchlist/unsubscribe", json={"token": stop}).json() == {"status": "none"}
    after = c.get("/api/watchlist", headers=alice).json()
    assert after["email"] is None and after["pending_email"] is None and after["status"] == "none"
    assert c.post("/api/watchlist/confirm", json={"token": change_link}).status_code == 400


def test_a_record_from_before_pending_email_still_confirms(outbox, tmp_path):
    db, c = db_client(tmp_path)
    alice = log_in(c)
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    store = watch.SqliteWatchlist(db)
    [(uid, record)] = store.all()
    old = {k: v for k, v in record.items() if k != "pending_email"}
    store.put(uid, {**old, "email": "alice@example.com", "confirmed": False})   # the old layout
    assert c.get("/api/watchlist", headers=alice).json()["status"] == "pending"
    assert c.post("/api/watchlist/confirm", json={"token": link_token(outbox)}).status_code == 200
    assert c.get("/api/watchlist", headers=alice).json()["email"] == "alice@example.com"


@pytest.mark.parametrize("bad", ["not-an-address", "a@b", "two words@example.com"])
def test_bad_addresses_are_refused(outbox, bad):
    c = make_client()
    r = c.post("/api/watchlist/email", json={"email": bad}, headers=log_in(c))
    assert r.status_code == 422
    assert not outbox.exists() or not list(outbox.glob("*.eml"))     # nothing sent


def test_at_most_3_confirmation_emails_an_hour(outbox):
    c = make_client()
    alice = log_in(c)
    codes = [c.post("/api/watchlist/email", json={"email": "alice@example.com"},
                    headers=alice).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert len(list(outbox.glob("*.eml"))) == 3


def test_a_mail_failure_is_a_503_and_saves_nothing(monkeypatch):
    monkeypatch.delenv("VIGIL_MAIL_OUTBOX", raising=False)
    monkeypatch.delenv("SMTP_USER", raising=False)
    c = make_client()
    alice = log_in(c)
    r = c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    assert r.status_code == 503 and r.json()["status"] == "error"
    assert c.get("/api/watchlist", headers=alice).json()["status"] == "none"


def test_a_failed_email_to_a_new_address_keeps_the_confirmed_one(outbox, monkeypatch):
    c = make_client()
    alice = log_in(c)
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    c.post("/api/watchlist/confirm", json={"token": link_token(outbox)})

    def down(msg):
        raise OSError("smtp down")
    monkeypatch.setattr(watch.mail, "send", down)
    r = c.post("/api/watchlist/email", json={"email": "alice@work.example"}, headers=alice)
    assert r.status_code == 503
    after = c.get("/api/watchlist", headers=alice).json()
    assert after["status"] == "active" and after["email"] == "alice@example.com"


def test_no_email_goes_out_when_the_address_cant_be_saved(outbox, monkeypatch):
    c = make_client()
    alice = log_in(c)

    def broken(self, uid, record):
        raise OSError("bucket down")
    monkeypatch.setattr(watch.SqliteWatchlist, "put", broken)
    r = c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    assert r.status_code == 503
    assert not outbox.exists() or not list(outbox.glob("*.eml"))      # no link that can't work


def test_confirming_starts_the_first_digest_a_week_back_and_unsubscribe_clears_it(outbox, tmp_path):
    db = str(tmp_path / "users.db")
    c = TestClient(api.create_app(dataset="vigil_md_test", user_db=db, jwt_secret=SECRET,
                                  auth_rounds=4, rate_limit=1000, auth_limits=OPEN))
    alice = log_in(c)
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    c.post("/api/watchlist/confirm", json={"token": link_token(outbox)})
    [(uid, record)] = watch.SqliteWatchlist(db).all()
    through = dt.datetime.fromisoformat(record["digest_through"])
    week_ago = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)
    assert abs((through - week_ago).total_seconds()) < 60

    # A new address keeps the window: no week skipped or sent twice.
    c.post("/api/watchlist/email", json={"email": "alice@work.example"}, headers=alice)
    c.post("/api/watchlist/confirm", json={"token": link_token(outbox)})
    assert watch.SqliteWatchlist(db).get(uid)["digest_through"] == record["digest_through"]

    stop = watch.unsubscribe_token(SECRET, uid, "alice@work.example")
    c.post("/api/watchlist/unsubscribe", json={"token": stop})
    assert watch.SqliteWatchlist(db).get(uid)["digest_through"] is None


def test_unsubscribe_with_the_digest_link_removes_the_address(outbox):
    c = make_client()
    alice = log_in(c)
    put(c, alice, ["dev:1"])
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    c.post("/api/watchlist/confirm", json={"token": link_token(outbox)})
    uid = link_token(outbox).split(".")[0]
    stop = watch.unsubscribe_token(SECRET, uid, "alice@example.com")
    tampered = stop[:-1] + ("1" if stop[-1] == "0" else "0")       # never the real token
    assert c.post("/api/watchlist/unsubscribe", json={"token": tampered}).status_code == 400
    assert c.post("/api/watchlist/unsubscribe", json={"token": stop}).json() == {"status": "none"}
    after = c.get("/api/watchlist", headers=alice).json()
    assert after["status"] == "none" and after["email"] is None
    assert [d["entity_id"] for d in after["devices"]] == ["dev:1"]     # the list itself stays


def test_an_old_unsubscribe_link_stops_working_after_the_address_changes():
    assert (watch.unsubscribe_token(SECRET, "u1", "a@example.com") !=
            watch.unsubscribe_token(SECRET, "u1", "b@example.com"))


def test_deleting_the_account_deletes_the_watchlist(outbox, tmp_path):
    db = str(tmp_path / "users.db")
    c = TestClient(api.create_app(dataset="vigil_md_test", user_db=db, jwt_secret=SECRET,
                                  auth_rounds=4, rate_limit=1000, auth_limits=OPEN))
    alice = log_in(c)
    c.post("/api/watchlist/email", json={"email": "alice@example.com"}, headers=alice)
    assert watch.SqliteWatchlist(db).all()
    r = c.request("DELETE", "/api/auth/me", json={"password": "correct horse"}, headers=alice)
    assert r.status_code == 204
    assert watch.SqliteWatchlist(db).all() == []


def test_delete_watchlist_route():
    c = make_client()
    alice = log_in(c)
    put(c, alice, ["dev:1"])
    assert c.request("DELETE", "/api/watchlist", headers=alice).status_code == 204
    assert c.get("/api/watchlist", headers=alice).json()["devices"] == []


# --- the Cloud Storage store ----------------------------------------------------------------

def test_gcs_watchlist_rewrites_one_file_per_account_and_lists_them():
    fake = ListingGcsClient()
    store = watch.GcsWatchlist("vigil-md-test-users", client=fake)
    assert store.get("u1") is None
    store.put("u1", {"devices": [{"entity_id": "dev:1"}]})
    store.put("u1", {"devices": []})                         # rewritten, not refused
    store.put("u2", {"email": "b@example.com"})
    assert sorted(fake.objects) == ["watchlists/u1.json", "watchlists/u2.json"]
    assert dict(store.all()) == {"u1": {"devices": []}, "u2": {"email": "b@example.com"}}
    store.delete("u1")
    store.delete("u1")                                       # already gone: no error
    assert store.get("u1") is None and list(fake.objects) == ["watchlists/u2.json"]
