"""Tests for per-user history (api/history.py and its routes in api/app.py): no network."""
import json

import pytest
from fastapi.testclient import TestClient

from api import app as api
from api import auth
from api import history
from device_search import search
from tests import test_answer
from tests.test_api import FakeSearchIndex
from tests.test_auth import FakeGcsClient

SECRET = "test-secret-that-is-at-least-32-bytes-long"
DEV = test_answer.DEV


def make_client():
    bot, _, _ = test_answer.make_bot(["counts"])
    bot.index = FakeSearchIndex(search.Resolution("resolved", [test_answer.hit()], "dreamstation"))
    app = api.create_app(bot=bot, dataset="vigil_md_test", user_db=":memory:", jwt_secret=SECRET,
                         auth_rounds=4, rate_limit=1000,
                         auth_limits=auth.AuthLimits(login_per_minute=1000, failed_logins=1000,
                                                     register_per_hour=1000))
    return TestClient(app)


def log_in(c, name="alice"):
    c.post("/api/auth/register", json={"username": name, "password": "correct horse"})
    token = c.post("/api/auth/login", data={"username": name, "password": "correct horse"}).json()
    return {"Authorization": f"Bearer {token['access_token']}"}


def ask(c, headers=None, question="How many reports for the DreamStation?", about=None):
    body = {"question": question, "entity": {"entity_type": "device", "entity_id": DEV}}
    if about:
        body["about"] = about
    return c.post("/api/answer", json=body, headers=headers or {})


# --- what gets saved ------------------------------------------------------------------------

def test_a_logged_in_users_question_and_answer_are_saved():
    c = make_client()
    alice = log_in(c)
    r = ask(c, alice, about="DreamStation")
    assert r.status_code == 200
    chat = c.get("/api/history", headers=alice).json()["chat"]
    assert len(chat) == 1
    item = chat[0]
    assert item["question"] == "How many reports for the DreamStation?"
    assert item["entity"] == {"entity_type": "device", "entity_id": DEV}
    assert item["about"] == "DreamStation"
    assert item["answer"] == r.json()                       # the answer exactly as shown
    assert "sql" not in json.dumps(item).lower()            # sources stay trimmed
    assert item["created_at"].endswith("+00:00")


def test_nothing_is_saved_for_visitors_or_bad_tokens():
    c = make_client()
    alice = log_in(c)
    ask(c)                                                  # not logged in
    ask(c, {"Authorization": "Bearer not-a-token"})         # forged: answered, not saved
    assert ask(c, {"Authorization": "Bearer not-a-token"}).status_code == 200
    assert c.get("/api/history", headers=alice).json() == {"chat": [], "views": [], "searches": []}


def test_device_pages_are_saved_with_their_title():
    c = make_client()
    alice = log_in(c)
    assert c.get(f"/api/entity/device/{DEV}", headers=alice).status_code == 200
    views = c.get("/api/history", headers=alice).json()["views"]
    assert len(views) == 1
    assert views[0]["kind"] == "device" and views[0]["entity_id"] == DEV
    assert views[0]["title"]


def test_searches_are_saved_only_when_sent_by_a_logged_in_user():
    c = make_client()
    alice = log_in(c)
    assert c.post("/api/history/searches", json={"query": "dreamstation"}).status_code == 401
    r = c.post("/api/history/searches", json={"query": "  dreamstation "}, headers=alice)
    assert r.status_code == 204 and r.content == b""
    assert c.get("/api/history", headers=alice).json()["searches"][0]["query"] == "dreamstation"
    assert c.post("/api/history/searches", json={"query": "x"}, headers=alice).status_code == 422


# --- reading it -----------------------------------------------------------------------------

def test_history_needs_a_login():
    c = make_client()
    r = c.get("/api/history")
    assert r.status_code == 401 and r.json()["status"] == "unauthorized"


def test_users_only_see_their_own_history():
    c = make_client()
    alice, bob = log_in(c, "alice"), log_in(c, "bob")
    ask(c, alice, question="alice's question")
    ask(c, bob, question="bob's question")
    assert [i["question"] for i in c.get("/api/history", headers=alice).json()["chat"]] == [
        "alice's question"]
    assert [i["question"] for i in c.get("/api/history", headers=bob).json()["chat"]] == [
        "bob's question"]


def test_newest_first_and_limited():
    c = make_client()
    alice = log_in(c)
    for n in range(5):
        ask(c, alice, question=f"question {n}")
    chat = c.get("/api/history?limit=3", headers=alice).json()["chat"]
    assert [i["question"] for i in chat] == ["question 4", "question 3", "question 2"]
    assert c.get("/api/history?limit=51", headers=alice).status_code == 422


def test_a_broken_history_store_never_breaks_the_answer(monkeypatch):
    c = make_client()
    alice = log_in(c)
    monkeypatch.setattr(history.SqliteHistory, "add",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("bucket down")))
    assert ask(c, alice).status_code == 200
    assert c.get(f"/api/entity/device/{DEV}", headers=alice).status_code == 200


# --- the Cloud Storage store ----------------------------------------------------------------

class ListingGcsClient(FakeGcsClient):
    """FakeGcsClient plus list_blobs, sorted by name like Cloud Storage."""

    def list_blobs(self, bucket, prefix="", max_results=None):
        del bucket

        class B:  # pylint: disable=too-few-public-methods
            def __init__(self, name):
                self.name = name
        names = sorted(n for n in self.objects if n.startswith(prefix))
        return [B(n) for n in names[:max_results]]


def test_gcs_history_files_are_per_user_create_only_and_read_newest_first(monkeypatch):
    fake = ListingGcsClient()
    store = history.GcsHistory("vigil-md-test-users", client=fake)
    clock = iter([1000.0, 1001.0, 1002.0])
    monkeypatch.setattr(history.time, "time", lambda: next(clock))
    for n in range(3):
        store.add("a1b2c3", "chat", {"question": f"q{n}"})
    names = sorted(fake.objects)
    assert all(n.startswith("history/a1b2c3/chat/") and n.endswith(".json") for n in names)
    assert [i["question"] for i in store.recent("a1b2c3", "chat", 2)] == ["q2", "q1"]
    assert store.recent("d4e5f6", "chat", 10) == []
    assert store.recent("a1b2c3", "views", 10) == []


# --- deleting history -----------------------------------------------------------------------

def test_deleting_history_removes_everything_of_that_user_only():
    c = make_client()
    alice, bob = log_in(c), log_in(c, "bob")
    ask(c, alice)
    ask(c, bob)
    c.get(f"/api/entity/device/{DEV}", headers=alice)
    c.post("/api/history/searches", json={"query": "dreamstation"}, headers=alice)
    assert c.request("DELETE", "/api/history", headers=alice).status_code == 204
    assert c.get("/api/history", headers=alice).json() == {"chat": [], "views": [], "searches": []}
    assert len(c.get("/api/history", headers=bob).json()["chat"]) == 1
    assert c.request("DELETE", "/api/history").status_code == 401


def test_deleting_the_account_deletes_its_history_and_saves_nothing_later():
    c = make_client()
    alice = log_in(c)
    ask(c, alice)
    old_token = alice["Authorization"].split()[1]
    r = c.request("DELETE", "/api/auth/me", json={"password": "correct horse"}, headers=alice)
    assert r.status_code == 204
    ask(c, alice)                                  # the old token on a route anyone may use
    again = log_in(c)                              # the same name, a new account
    assert c.get("/api/history", headers=again).json()["chat"] == []
    assert again["Authorization"].split()[1] != old_token


def test_gcs_history_delete_all_removes_only_that_users_files(monkeypatch):
    fake = ListingGcsClient()
    store = history.GcsHistory("vigil-md-test-users", client=fake)
    store.add("a1", "chat", {"question": "q"})
    store.add("a1", "views", {"title": "t"})
    store.add("a12", "chat", {"question": "other user"})   # an id that starts the same
    assert store.delete_all("a1") == 2
    assert sorted(n.split("/")[1] for n in fake.objects) == ["a12"]
    assert store.delete_all("a1") == 0
    assert store.delete_all("") == 0 and len(fake.objects) == 1   # never the whole prefix


def test_gcs_history_deletes_in_chunks_and_skips_files_already_gone():
    fake = ListingGcsClient()
    store = history.GcsHistory("vigil-md-test-users", client=fake)
    for n in range(250):
        fake.objects[f"history/a1/chat/{n:04d}.json"] = "{}"
    real_list = fake.list_blobs

    def list_then_expire(*a, **k):
        listed = real_list(*a, **k)
        del fake.objects["history/a1/chat/0007.json"]   # the lifecycle rule got there first
        return listed
    fake.list_blobs = list_then_expire
    assert store.delete_all("a1") == 250
    assert fake.delete_calls == [100, 100, 50] and fake.objects == {}


def test_a_new_account_with_a_deleted_users_name_never_sees_its_history(tmp_path):
    # History is kept under the account id: whatever was left of the old account's history
    # (an entry written just after the delete) stays out of reach of the new account.
    db = str(tmp_path / "users.db")
    c = TestClient(api.create_app(dataset="vigil_md_test", user_db=db, jwt_secret=SECRET,
                                  auth_rounds=4, rate_limit=1000,
                                  auth_limits=auth.AuthLimits(login_per_minute=1000,
                                                              failed_logins=1000,
                                                              register_per_hour=1000)))
    alice = log_in(c)
    old_uid = auth.jwt.decode(alice["Authorization"].split()[1], SECRET,
                              algorithms=["HS256"])["uid"]
    c.request("DELETE", "/api/auth/me", json={"password": "correct horse"}, headers=alice)
    history.SqliteHistory(db).add(old_uid, "chat", {"question": "left behind"})   # late write
    again = log_in(c)
    assert c.get("/api/history", headers=again).json()["chat"] == []


def test_saving_searches_is_rate_limited():
    c = TestClient(api.create_app(dataset="vigil_md_test", user_db=":memory:", jwt_secret=SECRET,
                                  auth_rounds=4, rate_limit=3,
                                  auth_limits=auth.AuthLimits(login_per_minute=1000,
                                                              failed_logins=1000,
                                                              register_per_hour=1000)))
    alice = log_in(c)
    codes = [c.post("/api/history/searches", json={"query": "dreamstation"},
                    headers=alice).status_code for _ in range(4)]
    assert codes == [204] * 3 + [429]


def test_the_delete_buttons_work_from_another_origin(monkeypatch):
    monkeypatch.setenv("VIGIL_CORS_ORIGINS", "http://localhost:5173")
    c = make_client()
    r = c.options("/api/history", headers={"Origin": "http://localhost:5173",
                                           "Access-Control-Request-Method": "DELETE",
                                           "Access-Control-Request-Headers": "authorization"})
    assert r.status_code == 200 and "DELETE" in r.headers["access-control-allow-methods"]


# --- a late write never undoes a delete (WriteGuard) -------------------------------------------

def test_a_write_scheduled_before_a_delete_is_skipped():
    g, written = history.WriteGuard(), []
    ticket = g.ticket("u1")                                  # the answer is sent, the write is queued
    g.delete("u1", lambda: None)                             # the user deletes the history
    assert g.write("u1", ticket, lambda: written.append(1)) is False and written == []
    assert g.write("u1", g.ticket("u1"), lambda: written.append(2)) is True and written == [2]
    assert g.write("u2", g.ticket("u2"), lambda: written.append(3)) is True   # other users unaffected


def test_a_failed_delete_does_not_skip_writes():
    g, written = history.WriteGuard(), []
    ticket = g.ticket("u1")

    def broken():
        raise OSError("bucket unreachable")
    with pytest.raises(OSError):
        g.delete("u1", broken)
    assert g.write("u1", ticket, lambda: written.append(1)) is True and written == [1]


def test_a_write_already_running_finishes_before_the_delete_runs():
    import threading
    g, order = history.WriteGuard(), []
    started, release = threading.Event(), threading.Event()

    def slow_write():
        started.set()
        release.wait(5)
        order.append("write")
    w = threading.Thread(target=g.write, args=("u1", g.ticket("u1"), slow_write))
    w.start()
    started.wait(5)
    d = threading.Thread(target=g.delete, args=("u1", lambda: order.append("delete")))
    d.start()
    d.join(0.2)
    assert d.is_alive() and order == []                      # the delete waits for the write
    release.set()
    w.join(5)
    d.join(5)
    assert order == ["write", "delete"]                      # so the delete removes that entry too


def _deferred_writes(monkeypatch):
    """Holds history writes back, like a background task that has not run yet."""
    pending, real_write = [], history.WriteGuard.write
    monkeypatch.setattr(history.WriteGuard, "write",
                        lambda self, uid, ticket, do: pending.append((self, uid, ticket, do)))
    return pending, lambda: [real_write(*p) for p in pending]


def test_a_late_write_does_not_bring_an_entry_back_after_delete(monkeypatch):
    pending, run_pending = _deferred_writes(monkeypatch)
    c = make_client()
    alice = log_in(c)
    ask(c, alice)                                            # answered; its history write is pending
    assert len(pending) == 1
    assert c.request("DELETE", "/api/history", headers=alice).status_code == 204
    assert run_pending() == [False]                          # the late write is skipped
    assert c.get("/api/history", headers=alice).json() == {"chat": [], "views": [], "searches": []}


def test_a_late_write_does_not_bring_an_entry_back_after_account_delete(monkeypatch):
    pending, run_pending = _deferred_writes(monkeypatch)
    c = make_client()
    alice = log_in(c)
    ask(c, alice)
    assert c.request("DELETE", "/api/auth/me", json={"password": "correct horse"},
                     headers=alice).status_code == 204
    assert run_pending() == [False]
