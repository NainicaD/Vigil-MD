"""Tests for api/auth.py: register, log in and /me, through the real app (no network, no cost)."""
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
import pytest
from fastapi.testclient import TestClient

from api import app as api
from api import auth

SECRET = "test-secret-that-is-at-least-32-bytes-long"
ALICE = {"username": "alice", "password": "correct horse", "full_name": "Alice Example"}


@pytest.fixture
def client():
    # bot=None: the auth routes never open the chatbot. rounds=4 keeps bcrypt fast in tests.
    app = api.create_app(dataset="vigil_md_test", user_db=":memory:", jwt_secret=SECRET,
                         auth_rounds=4, rate_limit=1000)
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

def test_register_returns_profile_without_password(client):
    r = register(client)
    assert r.status_code == 201
    assert r.json() == {"username": "alice", "full_name": "Alice Example"}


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


def test_login_is_rate_limited():
    c = TestClient(api.create_app(dataset="vigil_md_test", jwt_secret=SECRET, auth_rounds=4,
                                  rate_limit=3))
    codes = [login(c).status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


# --- /me and tokens -------------------------------------------------------------------------

def test_me_with_a_valid_token(client):
    r = me(client, token_for(client))
    assert r.status_code == 200
    assert r.json() == {"username": "alice", "full_name": "Alice Example"}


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
