"""Tests for api/auth.py: register, log in and /me, through the real app (no network, no cost)."""
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
import pytest
from fastapi.testclient import TestClient

from api import app as api
from api import auth
from api import history
from api import watchlist

SECRET = "test-secret-that-is-at-least-32-bytes-long"
ALICE = {"username": "alice", "password": "correct horse", "full_name": "Alice Example"}
ME = {"username": "alice", "full_name": "Alice Example", "has_recovery_code": True}
OPEN = auth.AuthLimits(login_per_minute=1000, failed_logins=1000, register_per_hour=1000)       # no limits: most tests are not about them


@pytest.fixture
def client():
    # bot=None: the auth routes never open the chatbot. rounds=4 keeps bcrypt fast in tests.
    app = api.create_app(dataset="vigil_md_test", user_db=":memory:", jwt_secret=SECRET,
                         auth_rounds=4, rate_limit=1000, auth_limits=OPEN)
    return TestClient(app)


def register(c, **overrides):
    return c.post("/api/auth/register", json={**ALICE, **overrides})


def login(c, username="alice", password="correct horse"):
    return c.post("/api/auth/login", data={"username": username, "password": password})


def token_for(c):
    register(c)
    return login(c).json()["access_token"]


def me(c, token):
    return c.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})


# --- register -------------------------------------------------------------------------------

def test_register_returns_profile_and_recovery_code_without_password(client):
    r = register(client)
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"username", "full_name", "recovery_code"}
    assert body["username"] == "alice" and body["full_name"] == "Alice Example"
    assert auth.re.fullmatch(r"[2-9A-HJKMNP-Z]{4}(-[2-9A-HJKMNP-Z]{4}){3}", body["recovery_code"])


def test_register_stores_a_bcrypt_hash_not_the_password():
    store = auth.UserStore()
    router, _ = auth.create_router(store, SECRET, rounds=4)
    app = api.FastAPI()
    app.include_router(router)
    TestClient(app).post("/api/auth/register", json=ALICE)
    stored = store.get("alice")["hashed_password"]
    assert stored != ALICE["password"] and stored.startswith("$2b$")
    assert bcrypt.checkpw(ALICE["password"].encode(), stored.encode())


def test_full_name_is_optional(client):
    r = client.post("/api/auth/register", json={"username": "bob", "password": "password123"})
    assert r.status_code == 201 and r.json()["full_name"] is None


@pytest.mark.parametrize("username", ["alice", "ALICE", "Alice"])
def test_duplicate_username_is_409_regardless_of_case(client, username):
    register(client)
    r = register(client, username=username)
    assert r.status_code == 409
    assert r.json()["status"] == "conflict"


@pytest.mark.parametrize("field,value", [
    ("username", "ab"),                  # too short
    ("username", "a" * 21),              # too long
    ("username", "bad name"),            # space
    ("username", "x'; DROP TABLE--"),    # not in the allowed characters
    ("password", "short"),               # under 8 characters
    ("password", "é" * 37),              # 74 bytes: over bcrypt's 72
    ("full_name", "n" * 101),
])
def test_register_rejects_bad_input(client, field, value):
    assert register(client, **{field: value}).status_code == 422


def test_register_requires_username_and_password(client):
    assert client.post("/api/auth/register", json={"username": "carol"}).status_code == 422
    assert client.post("/api/auth/register", json={"password": "password123"}).status_code == 422


# --- login ----------------------------------------------------------------------------------

def test_login_returns_a_bearer_token_for_the_user(client):
    register(client)
    r = login(client)
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    claims = jwt.decode(body["access_token"], SECRET, algorithms=["HS256"])
    assert claims["sub"] == "alice" and claims["exp"] > claims["iat"]


def test_wrong_password_and_unknown_user_get_the_same_401(client):
    register(client)
    wrong, unknown = login(client, password="wrong password"), login(client, username="nobody")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert wrong.headers["www-authenticate"] == "Bearer"


def test_login_rejects_a_password_that_only_matches_in_its_first_72_bytes(client):
    pw = "p" * 72
    register(client, password=pw)
    assert login(client, password=pw).status_code == 200
    assert login(client, password=pw + "extra").status_code == 401


def limited_client(**limits):
    """An app with the given auth limits (the rest open) and the question limit wide open."""
    base = dict(login_per_minute=1000, failed_logins=1000, register_per_hour=1000)
    return TestClient(api.create_app(dataset="vigil_md_test", user_db=":memory:",
                                     jwt_secret=SECRET, auth_rounds=4, rate_limit=1000,
                                     auth_limits=auth.AuthLimits(**{**base, **limits})))


def test_log_ins_are_limited_per_address_separately_from_questions():
    c = limited_client(login_per_minute=5)
    register(c)
    codes = [login(c).status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]
    assert "log-in attempts" in login(c).json()["text"]


def test_failed_log_ins_slow_down_that_username_only():
    c = limited_client(failed_logins=5)
    register(c)
    register(c, username="bob")
    assert [login(c, password="wrong").status_code for _ in range(5)] == [401] * 5
    r = login(c)                                   # even the right password now waits
    assert r.status_code == 429 and "this username" in r.json()["text"]
    assert login(c, username="ALICE").status_code == 429    # any case
    assert login(c, username="bob").status_code == 200      # other accounts unaffected


def test_unknown_usernames_get_the_same_slowdown():
    # Otherwise the 429 would tell which usernames exist.
    c = limited_client(failed_logins=3)
    assert [login(c, username="nobody").status_code for _ in range(4)] == [401, 401, 401, 429]


def test_successful_log_ins_do_not_count_as_failures():
    c = limited_client(failed_logins=2)
    register(c)
    assert [login(c).status_code for _ in range(5)] == [200] * 5


def test_sign_ups_are_limited_per_address():
    c = limited_client(register_per_hour=5)
    codes = [register(c, username=f"user{i}").status_code for i in range(6)]
    assert codes == [201] * 5 + [429]
    assert "new accounts" in register(c, username="user9").json()["text"]


def test_the_window_counter_forgets_old_events():
    now = [0.0]
    w = auth.WindowCounter(2, 60, clock=lambda: now[0])
    assert w.hit("a") and w.hit("a") and not w.hit("a") and w.full("a")
    assert w.hit("b")                              # keys are separate
    now[0] = 60.0
    assert not w.full("a") and w.hit("a")          # the window has passed
    now[0] = 500.0
    w.full("b")
    assert "b" not in w.events                     # idle keys are dropped (bounded memory)


def test_default_limits():
    d = auth.AuthLimits()
    assert (d.login_per_minute, d.failed_logins, d.failed_window_s, d.register_per_hour) == \
        (5, 5, 900, 5)


# --- accounts switched off when they cannot work safely ------------------------------------

def test_online_without_a_secret_switches_accounts_off_and_the_site_keeps_working(monkeypatch, caplog):
    monkeypatch.setattr(auth, "GcsUserStore", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setattr(history, "GcsHistory", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setattr(watchlist, "GcsWatchlist", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setenv("VIGIL_USER_BUCKET", "vigil-md-1792696816-users")
    monkeypatch.delenv("VIGIL_JWT_SECRET", raising=False)
    c = TestClient(api.create_app(dataset="vigil_md_test", auth_rounds=4))
    assert any("switched off" in r.message for r in caplog.records if r.levelname == "ERROR")
    for r in (register(c), login(c), c.get("/api/auth/me"), c.get("/api/history"),
              c.request("DELETE", "/api/auth/me", json={"password": "x"})):
        assert r.status_code == 503 and r.json()["text"] == auth.ACCOUNTS_OFF
    forged = jwt.encode({"sub": "alice", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                        "any-key", algorithm="HS256")
    r = c.get("/api/history", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 503


def test_a_laptop_without_a_secret_still_has_accounts(monkeypatch):
    monkeypatch.delenv("VIGIL_USER_BUCKET", raising=False)
    monkeypatch.delenv("VIGIL_JWT_SECRET", raising=False)
    c = TestClient(api.create_app(dataset="vigil_md_test", user_db=":memory:", auth_rounds=4,
                                  auth_limits=OPEN))
    assert register(c).status_code == 201 and login(c).status_code == 200


# --- /me and tokens -------------------------------------------------------------------------

def test_me_with_a_valid_token(client):
    r = me(client, token_for(client))
    assert r.status_code == 200
    assert r.json() == ME


def test_me_without_a_token_is_401(client):
    r = client.get("/api/auth/me")
    assert r.status_code == 401
    assert r.json()["status"] == "unauthorized"
    assert r.headers["www-authenticate"] == "Bearer"


def forged(claims, key=SECRET, alg="HS256"):
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": "alice", "iat": now, "exp": now + timedelta(minutes=5), **claims},
                      key, algorithm=alg)


@pytest.mark.parametrize("make_token", [
    lambda: "not-a-jwt",
    lambda: forged({}, key="a-different-secret-that-is-32-bytes-long!"),             # wrong key
    lambda: forged({"exp": datetime.now(timezone.utc) - timedelta(seconds=1)}),       # expired
    lambda: forged({"sub": "nobody"}),                                                # no such user
    lambda: jwt.encode({"sub": "alice"}, SECRET, algorithm="HS256"),                  # no expiry
    lambda: jwt.encode({"sub": "alice", "exp": 9999999999}, None, algorithm="none"),  # unsigned
])
def test_me_rejects_bad_tokens(client, make_token):
    register(client)
    r = me(client, make_token())
    assert r.status_code == 401
    assert r.json()["status"] == "unauthorized"


def test_tampered_token_is_rejected(client):
    head, body, sig = token_for(client).split(".")
    flipped = sig[:-2] + ("AA" if sig[-2:] != "AA" else "BB")
    assert me(client, f"{head}.{body}.{flipped}").status_code == 401


def test_existing_routes_still_work(client):
    assert client.get("/api/nope").status_code == 404


# --- Cloud Storage store (online) -------------------------------------------------------------

class FakeBlob:
    """The Blob calls GcsUserStore makes, with Cloud Storage's precondition semantics: every
    write makes a new generation, and download_as_bytes sets .generation like the real one."""

    _generations: dict[int, dict[str, int]] = {}     # per fake bucket: object name -> generation

    def __init__(self, objects, name):
        self.objects, self.name = objects, name
        self.generations = self._generations.setdefault(id(objects), {})
        self.generation = None

    def upload_from_string(self, data, content_type=None, if_generation_match=None):
        from google.api_core.exceptions import PreconditionFailed
        assert content_type == "application/json"
        if self.name.startswith("watchlists/") and if_generation_match is None:
            self.objects[self.name] = data           # a watchlist is rewritten on each change
            return
        assert if_generation_match is not None, "accounts are only written with a precondition"
        current = self.generations.get(self.name, 0) if self.name in self.objects else 0
        if if_generation_match != current or (if_generation_match == 0 and self.name in self.objects):
            raise PreconditionFailed("generation does not match")
        self.objects[self.name] = data
        self.generations[self.name] = current + 1

    def download_as_bytes(self):
        from google.api_core.exceptions import NotFound
        if self.name not in self.objects:
            raise NotFound("no such object")
        self.generation = self.generations.get(self.name, 1)
        return self.objects[self.name].encode()

    def delete(self):
        from google.api_core.exceptions import NotFound
        if self.name not in self.objects:
            raise NotFound("no such object")
        del self.objects[self.name]


class FakeGcsClient:
    def __init__(self):
        self.objects: dict[str, str] = {}
        self.bucket_name = None
        self.delete_calls: list[int] = []        # how many blobs each delete_blobs call got

    def bucket(self, name):
        self.bucket_name = name
        objects, calls = self.objects, self.delete_calls

        class Bucket:
            def blob(self, blob_name):
                return FakeBlob(objects, blob_name)

            def delete_blobs(self, blobs, on_error=None):
                # As Cloud Storage: a missing object raises NotFound unless on_error is given.
                from google.api_core.exceptions import NotFound
                calls.append(len(blobs))
                for b in blobs:
                    if b.name in objects:
                        del objects[b.name]
                    elif on_error is None:
                        raise NotFound("no such object")
                    else:
                        on_error(b)
        return Bucket()


def gcs_client():
    fake = FakeGcsClient()
    store = auth.GcsUserStore("vigil-md-test-users", client=fake)
    router, _ = auth.create_router(store, SECRET, rounds=4)
    app = api.FastAPI()
    app.include_router(router)
    return TestClient(app), fake


def test_gcs_store_saves_one_private_file_per_user_with_only_a_hash():
    c, fake = gcs_client()
    assert register(c).status_code == 201
    assert fake.bucket_name == "vigil-md-test-users"
    assert list(fake.objects) == ["users/alice.json"]
    import json
    record = json.loads(fake.objects["users/alice.json"])
    assert record["username"] == "alice" and record["full_name"] == "Alice Example"
    assert ALICE["password"] not in fake.objects["users/alice.json"]
    assert bcrypt.checkpw(ALICE["password"].encode(), record["hashed_password"].encode())


def test_gcs_store_full_flow_register_login_me():
    c, _ = gcs_client()
    register(c)
    token = login(c).json()["access_token"]
    assert me(c, token).json() == ME


def test_gcs_store_taken_name_any_case_is_409_and_never_overwrites():
    c, fake = gcs_client()
    register(c)
    before = fake.objects["users/alice.json"]
    assert register(c, username="ALICE", password="another password").status_code == 409
    assert fake.objects["users/alice.json"] == before
    assert login(c, username="Alice").status_code == 200           # login ignores case too


def test_gcs_store_unknown_user_and_wrong_password_are_the_same_401():
    c, _ = gcs_client()
    register(c)
    assert login(c, username="nobody").json() == login(c, password="wrong pass").json()


def test_app_uses_the_bucket_when_vigil_user_bucket_is_set(monkeypatch):
    made = []

    class Recorder(auth.UserStore):
        def __init__(self, bucket):
            made.append(bucket)
            super().__init__()
    monkeypatch.setattr(auth, "GcsUserStore", Recorder)
    monkeypatch.setattr(history, "GcsHistory", lambda bucket: history.SqliteHistory())
    monkeypatch.setattr(watchlist, "GcsWatchlist", lambda bucket: watchlist.SqliteWatchlist())
    monkeypatch.setenv("VIGIL_USER_BUCKET", "vigil-md-1792696816-users")
    api.create_app(dataset="vigil_md_test", jwt_secret=SECRET, auth_rounds=4)
    assert made == ["vigil-md-1792696816-users"]


def test_tests_and_laptops_keep_sqlite_even_with_a_bucket_set(monkeypatch):
    monkeypatch.setattr(auth, "GcsUserStore", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setattr(history, "GcsHistory", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setattr(watchlist, "GcsWatchlist", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setenv("VIGIL_USER_BUCKET", "vigil-md-1792696816-users")
    c = TestClient(api.create_app(dataset="vigil_md_test", user_db=":memory:", jwt_secret=SECRET,
                                  auth_rounds=4))
    assert register(c).status_code == 201


# --- deleting an account --------------------------------------------------------------------

def delete_me(c, token, password="correct horse"):
    return c.request("DELETE", "/api/auth/me", json={"password": password},
                     headers={"Authorization": f"Bearer {token}"})


def test_deleting_an_account_needs_the_password_and_ends_its_tokens(client):
    token = token_for(client)
    r = delete_me(client, token, password="wrong pass")
    assert r.status_code == 401 and r.json()["text"] == "Wrong password."
    assert me(client, token).status_code == 200                 # nothing deleted
    assert delete_me(client, token).status_code == 204
    assert me(client, token).status_code == 401                 # the old token no longer works
    assert login(client).status_code == 401
    assert client.request("DELETE", "/api/auth/me", json={"password": "x"}).status_code == 401


def test_an_old_token_does_not_open_a_new_account_with_the_same_name(client):
    old = token_for(client)
    assert delete_me(client, old).status_code == 204
    assert register(client, password="a new password").status_code == 201   # someone else
    assert me(client, old).status_code == 401                  # different account id
    new = login(client, password="a new password").json()["access_token"]
    assert me(client, new).json()["username"] == "alice"


def test_wrong_passwords_on_delete_count_as_failed_log_ins():
    c = limited_client(failed_logins=3)
    register(c)
    token = login(c).json()["access_token"]
    assert [delete_me(c, token, "wrong").status_code for _ in range(3)] == [401] * 3
    assert delete_me(c, token).status_code == 429               # even with the right one
    assert login(c).status_code == 429


def test_every_account_gets_its_own_id_and_tokens_carry_it(client):
    register(client)
    register(client, username="bob")
    store_ids = set()
    for name in ("alice", "bob"):
        claims = jwt.decode(login(client, username=name).json()["access_token"], SECRET,
                            algorithms=["HS256"])
        assert len(claims["uid"]) == 16
        store_ids.add(claims["uid"])
    assert len(store_ids) == 2


def test_gcs_store_deletes_the_users_file():
    fake = FakeGcsClient()
    store = auth.GcsUserStore("vigil-md-test-users", client=fake)
    assert store.add("Alice", "hash", None, uid="u1")
    assert store.get("alice")["uid"] == "u1"
    assert store.delete("ALICE") and "users/alice.json" not in fake.objects
    assert not store.delete("alice")


def test_an_sqlite_file_from_before_account_ids_still_opens(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE users (username TEXT PRIMARY KEY COLLATE NOCASE, "
               "hashed_password TEXT NOT NULL, full_name TEXT, created_at TEXT NOT NULL)")
    db.execute("INSERT INTO users VALUES ('old', 'h', NULL, '2026-11-29')")
    db.commit(); db.close()
    store = auth.UserStore(str(path))
    assert store.get("old")["uid"] == ""
    assert store.add("new", "h", None, uid="abc") and store.get("new")["uid"] == "abc"


# --- review fixes: visitor address, odd usernames, delete failures --------------------------

def fake_login(c, real, fake):
    """A log-in whose X-Forwarded-For starts with a visitor-written address; Cloud Run appends
    the real one at the end."""
    return c.post("/api/auth/login", data={"username": "alice", "password": "correct horse"},
                  headers={"X-Forwarded-For": f"{fake}, {real}"})


def test_a_faked_forwarded_address_does_not_get_a_fresh_log_in_limit():
    c = limited_client(login_per_minute=5)
    register(c)
    codes = [fake_login(c, "198.51.100.7", f"203.0.113.{i}").status_code for i in range(6)]
    assert codes == [200] * 5 + [429]
    assert fake_login(c, "198.51.100.8", "203.0.113.1").status_code == 200   # another visitor


def test_client_address_takes_the_last_forwarded_entry_else_the_socket():
    from starlette.requests import Request

    def req(headers):
        return Request({"type": "http", "headers": [(k.encode(), v.encode()) for k, v in headers],
                        "client": ("10.0.0.1", 1234)})
    assert auth.client_address(req([("x-forwarded-for", "1.1.1.1, 2.2.2.2")])) == "2.2.2.2"
    assert auth.client_address(req([("x-forwarded-for", " 3.3.3.3 ")])) == "3.3.3.3"
    assert auth.client_address(req([])) == "10.0.0.1"


@pytest.mark.parametrize("username", ["a" * 2000, "../users/bob", "al", "alice bob"])
def test_a_username_that_could_never_exist_gets_the_usual_401_and_no_lookup(client, monkeypatch,
                                                                           username):
    looked_up = []
    monkeypatch.setattr(auth.UserStore, "get", lambda self, name: looked_up.append(name))
    r = login(client, username=username)
    assert r.status_code == 401 and r.json()["text"] == "Wrong username or password."
    assert looked_up == []


def test_me_never_sends_the_account_id(client):
    token = token_for(client)
    assert me(client, token).json() == ME


def test_a_storage_failure_on_account_delete_is_a_503_and_keeps_the_account(monkeypatch):
    def broken(*_):
        raise OSError("403 Forbidden")
    monkeypatch.setattr(history.SqliteHistory, "delete_all", broken)   # before the app binds it
    c = limited_client()
    token = token_for(c)
    r = delete_me(c, token)
    assert r.status_code == 503 and r.json()["status"] == "error"
    assert me(c, token).status_code == 200                      # account still there


# --- recovery codes, reset, password change -------------------------------------------------

def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def reset(c, code, username="alice", new_password="a brand new password"):
    return c.post("/api/auth/reset", json={"username": username, "recovery_code": code,
                                           "new_password": new_password})


def change_password(c, token, current="correct horse", new="a brand new password"):
    return c.post("/api/auth/password", json={"current_password": current, "new_password": new},
                  headers=bearer(token))


def new_code(c, token, password="correct horse"):
    return c.post("/api/auth/recovery-code", json={"password": password}, headers=bearer(token))


def test_recovery_codes_are_random_and_use_no_look_alike_characters():
    codes = {auth.new_recovery_code() for _ in range(200)}
    assert len(codes) == 200
    for code in codes:
        assert len(code) == 19 and code.count("-") == 3
        assert not set(code.replace("-", "")) & set("01ILO")


def test_only_a_hash_of_the_code_is_stored():
    store = auth.UserStore()
    router, _ = auth.create_router(store, SECRET, rounds=4)
    app = api.FastAPI()
    app.include_router(router)
    code = TestClient(app).post("/api/auth/register", json=ALICE).json()["recovery_code"]
    stored = store.get("alice")["recovery_hash"]
    assert code not in stored and code.replace("-", "") not in stored
    assert bcrypt.checkpw(code.replace("-", "").encode(), stored.encode())


def test_reset_with_the_code_sets_the_new_password_and_gives_a_new_code(client):
    code = register(client).json()["recovery_code"]
    r = reset(client, code)
    assert r.status_code == 200
    new = r.json()["recovery_code"]
    assert new != code
    assert login(client).status_code == 401                              # old password gone
    assert login(client, password="a brand new password").status_code == 200


def test_the_code_works_once(client):
    code = register(client).json()["recovery_code"]
    assert reset(client, code).status_code == 200
    assert reset(client, code, new_password="yet another one").status_code == 401


@pytest.mark.parametrize("typed", [lambda c: c.lower(), lambda c: c.replace("-", " "),
                                   lambda c: c.replace("-", ""), lambda c: f"  {c}  "])
def test_the_code_may_be_typed_in_lower_case_or_with_spaces(client, typed):
    code = register(client).json()["recovery_code"]
    assert reset(client, typed(code)).status_code == 200


def test_unknown_user_no_code_and_wrong_code_get_the_same_reply(client):
    register(client)
    store_less = auth.UserStore()                  # an account from before codes existed
    store_less.add("old", bcrypt.hashpw(b"password123", bcrypt.gensalt(4)).decode(), None,
                   uid="u0")
    router, _ = auth.create_router(store_less, SECRET, rounds=4, limits=OPEN)
    app = api.FastAPI()
    app.include_router(router)
    old = TestClient(app)
    replies = [reset(client, "AAAA-BBBB-CCCC-DDDD"), reset(client, "AAAA-BBBB-CCCC-DDDD", "nobody"),
               reset(client, "x", "no such name!"), reset(old, "", "old")]
    assert [r.status_code for r in replies[:3]] == [401] * 3
    assert replies[3].status_code == 422                                 # empty code: a form error
    assert replies[0].json() == replies[1].json() == replies[2].json()
    assert replies[0].json()["text"] == "Wrong username or recovery code."
    # (a bare app: FastAPI's own error shape, {"detail": ...})
    assert reset(old, "AAAA-BBBB-CCCC-DDDD", "old").json()["detail"] == replies[0].json()


def test_a_reset_ends_every_log_in_of_the_account(client):
    code = register(client).json()["recovery_code"]
    token = login(client).json()["access_token"]
    assert reset(client, code).status_code == 200
    assert me(client, token).status_code == 401
    fresh = login(client, password="a brand new password").json()["access_token"]
    assert me(client, fresh).status_code == 200


def test_reset_rejects_a_short_or_too_long_new_password(client):
    code = register(client).json()["recovery_code"]
    assert reset(client, code, new_password="short").status_code == 422
    assert reset(client, code, new_password="é" * 40).status_code == 422          # 80 bytes
    assert login(client).status_code == 200                                     # unchanged


def test_wrong_codes_count_as_failed_log_ins():
    c = limited_client(failed_logins=3)
    code = register(c).json()["recovery_code"]
    assert [reset(c, "AAAA-BBBB-CCCC-DDDD").status_code for _ in range(3)] == [401] * 3
    assert reset(c, code).status_code == 429                    # even with the right code
    assert login(c).status_code == 429


def test_resets_are_limited_per_address():
    c = limited_client(login_per_minute=2)
    register(c)
    assert [reset(c, "AAAA-BBBB-CCCC-DDDD", "nobody").status_code for _ in range(3)] == [401, 401, 429]


def test_a_new_code_needs_the_password_and_replaces_the_old_one(client):
    first = register(client).json()["recovery_code"]
    token = login(client).json()["access_token"]
    assert new_code(client, token, password="wrong pass").status_code == 401
    r = new_code(client, token)
    assert r.status_code == 200
    second = r.json()["recovery_code"]
    assert me(client, token).status_code == 200                 # log-ins go on
    assert reset(client, first).status_code == 401
    assert reset(client, second).status_code == 200


def test_an_account_from_before_codes_can_make_one():
    store = auth.UserStore()
    store.add("old", bcrypt.hashpw(b"password123", bcrypt.gensalt(4)).decode(), None, uid="u0")
    router, _ = auth.create_router(store, SECRET, rounds=4, limits=OPEN)
    app = api.FastAPI()
    app.include_router(router)
    c = TestClient(app)
    token = login(c, "old", "password123").json()["access_token"]
    assert me(c, token).json()["has_recovery_code"] is False
    code = new_code(c, token, "password123").json()["recovery_code"]
    assert me(c, token).json()["has_recovery_code"] is True
    assert reset(c, code, "old").status_code == 200


def test_changing_the_password_keeps_this_log_in_and_ends_the_others(client):
    register(client)
    this_tab, other_tab = (login(client).json()["access_token"] for _ in range(2))
    assert change_password(client, this_tab, current="wrong pass").status_code == 401
    r = change_password(client, this_tab)
    assert r.status_code == 200 and r.json()["token_type"] == "bearer"
    assert me(client, r.json()["access_token"]).status_code == 200
    assert me(client, this_tab).status_code == 401
    assert me(client, other_tab).status_code == 401
    assert login(client, password="a brand new password").status_code == 200


def test_wrong_passwords_on_change_count_as_failed_log_ins():
    c = limited_client(failed_logins=2)
    register(c)
    token = login(c).json()["access_token"]
    assert [change_password(c, token, current="wrong").status_code for _ in range(2)] == [401] * 2
    assert change_password(c, token).status_code == 429


def test_tokens_from_before_session_numbers_still_work(client):
    register(client)
    claims = jwt.decode(login(client).json()["access_token"], SECRET, algorithms=["HS256"])
    del claims["sv"]
    old = jwt.encode(claims, SECRET, algorithm="HS256")
    assert me(client, old).status_code == 200


def test_account_matches_checks_the_session_number():
    store = auth.UserStore()
    store.add("alice", "h", None, uid="u1")
    assert auth.account_matches(store, auth.Identity(username="alice", uid="u1"))
    store.update("alice", {"sv": 1})
    assert not auth.account_matches(store, auth.Identity(username="alice", uid="u1", sv=0))
    assert auth.account_matches(store, auth.Identity(username="alice", uid="u1", sv=1))


def test_the_stores_change_only_password_code_and_session_number():
    store = auth.UserStore()
    store.add("alice", "h", None, uid="u1")
    with pytest.raises(ValueError):
        store.update("alice", {"uid": "someone else"})
    gcs = auth.GcsUserStore("b", client=FakeGcsClient())
    gcs.add("alice", "h", None, uid="u1")
    with pytest.raises(ValueError):
        gcs.update("alice", {"username": "bob"})
    assert not store.update("nobody", {"sv": 1}) and not gcs.update("nobody", {"sv": 1})


def test_gcs_store_reset_and_password_change():
    c, fake = gcs_client()
    code = register(c).json()["recovery_code"]
    import json
    assert json.loads(fake.objects["users/alice.json"])["sv"] == 0
    assert reset(c, code).status_code == 200
    record = json.loads(fake.objects["users/alice.json"])
    assert record["sv"] == 1 and record["uid"] and record["created_at"]     # the rest kept
    token = login(c, password="a brand new password").json()["access_token"]
    r = change_password(c, token, current="a brand new password", new="third password!")
    assert r.status_code == 200 and json.loads(fake.objects["users/alice.json"])["sv"] == 2


def test_gcs_store_a_change_at_the_same_moment_is_a_503_and_changes_nothing(monkeypatch):
    c, fake = gcs_client()
    code = register(c).json()["recovery_code"]
    real_download = FakeBlob.download_as_bytes

    def raced(self):
        data = real_download(self)
        self.generation -= 1                 # someone else wrote the file after we read it
        return data
    monkeypatch.setattr(FakeBlob, "download_as_bytes", raced)
    before = fake.objects["users/alice.json"]
    r = reset(c, code)
    assert r.status_code == 503 and r.json()["detail"]["status"] == "error"   # a bare app
    assert fake.objects["users/alice.json"] == before


def test_gcs_store_reads_old_files_without_code_or_session_number():
    fake = FakeGcsClient()
    import json
    fake.objects["users/old.json"] = json.dumps({"username": "old", "hashed_password": "h",
                                                 "full_name": None, "uid": "u0"})
    user = auth.GcsUserStore("b", client=fake).get("old")
    assert user["recovery_hash"] == "" and user["sv"] == 0


def test_an_old_sqlite_file_gets_the_new_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE users (username TEXT PRIMARY KEY COLLATE NOCASE, "
               "hashed_password TEXT NOT NULL, full_name TEXT, created_at TEXT NOT NULL, "
               "uid TEXT NOT NULL DEFAULT '')")
    db.execute("INSERT INTO users VALUES ('old', 'h', NULL, '2026-11-29', 'u0')")
    db.commit(); db.close()
    store = auth.UserStore(str(path))
    assert store.get("old")["recovery_hash"] == "" and store.get("old")["sv"] == 0
    assert store.update("old", {"recovery_hash": "x", "sv": 2})
    assert store.get("old")["sv"] == 2


def test_accounts_off_answers_503_on_the_new_paths_too(monkeypatch):
    monkeypatch.setattr(auth, "GcsUserStore", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setattr(history, "GcsHistory", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setattr(watchlist, "GcsWatchlist", lambda bucket: pytest.fail("bucket used"))
    monkeypatch.setenv("VIGIL_USER_BUCKET", "some-bucket")
    monkeypatch.delenv("VIGIL_JWT_SECRET", raising=False)
    c = TestClient(api.create_app(dataset="vigil_md_test", auth_rounds=4))
    for path in ("/api/auth/reset", "/api/auth/recovery-code", "/api/auth/password"):
        r = c.post(path, json={})
        assert r.status_code == 503 and r.json()["text"] == auth.ACCOUNTS_OFF
