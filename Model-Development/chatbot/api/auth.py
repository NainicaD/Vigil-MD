"""User accounts: register, log in with a JWT, and read your own profile.

  POST /api/auth/register   JSON {"username", "password", "full_name"?} -> 201 {"username", "full_name"}
  POST /api/auth/login      form fields username, password -> {"access_token", "token_type": "bearer"}
  GET  /api/auth/me         header Authorization: Bearer <token> -> {"username", "full_name"}

Follows the GeeksforGeeks "Login Registration System with JWT in FastAPI" pattern, with these
changes:
- PyJWT and bcrypt instead of python-jose and passlib, which are no longer maintained.
- The signing key comes from VIGIL_JWT_SECRET, never from the source code.
- An unknown username and a wrong password get the same reply and take the same time.
- Login and registration use the API's rate limiter.

Where accounts are kept:
- VIGIL_USER_BUCKET set (online): one private JSON file per user in that Cloud Storage bucket,
  users/<lower-case username>.json (GcsUserStore). Shared by every Cloud Run instance and kept
  across restarts and deploys.
- Otherwise (laptop, tests): SQLite (UserStore). VIGIL_USER_DB names the file; unset, accounts
  are kept in memory and lost on restart.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable

import bcrypt
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, Field, field_validator

ALGORITHM = "HS256"
TOKEN_MINUTES = int(os.environ.get("VIGIL_TOKEN_MINUTES", "60"))
MAX_PASSWORD_BYTES = 72          # bcrypt only reads the first 72 bytes of a password
BCRYPT_ROUNDS = 12


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8)
    full_name: str | None = Field(default=None, max_length=100)

    @field_validator("password")
    @classmethod
    def fits_bcrypt(cls, value: str) -> str:
        if len(value.encode()) > MAX_PASSWORD_BYTES:
            raise ValueError(f"must be at most {MAX_PASSWORD_BYTES} bytes")
        return value


class UserPublic(BaseModel):
    username: str
    full_name: str | None = None


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserStore:
    """Users in SQLite. Usernames are unique regardless of case. One connection, one lock."""

    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS users ("
                " username TEXT PRIMARY KEY COLLATE NOCASE,"
                " hashed_password TEXT NOT NULL,"
                " full_name TEXT,"
                " created_at TEXT NOT NULL)")

    def add(self, username: str, hashed_password: str, full_name: str | None) -> bool:
        """False when the username is already taken."""
        try:
            with self.lock, self.db:
                self.db.execute("INSERT INTO users VALUES (?, ?, ?, ?)",
                                (username, hashed_password, full_name,
                                 datetime.now(timezone.utc).isoformat()))
            return True
        except sqlite3.IntegrityError:
            return False

    def get(self, username: str) -> dict | None:
        with self.lock:
            row = self.db.execute(
                "SELECT username, hashed_password, full_name FROM users WHERE username = ?",
                (username,)).fetchone()
        if row is None:
            return None
        return {"username": row[0], "hashed_password": row[1], "full_name": row[2]}


class GcsUserStore:
    """Users as private JSON files in a Cloud Storage bucket: users/<lower-case username>.json.

    Usernames are unique regardless of case, as in UserStore. A new file is written with
    if_generation_match=0 ("only if no such file exists"), so of two sign-ups with the same name
    at the same moment exactly one succeeds, and an existing account is never overwritten.
    The app's service account needs only Storage Object Creator and Storage Object Viewer on
    the bucket. Usernames are limited to letters, digits, ".", "_" and "-" (UserCreate), which
    are safe in object names.
    """

    PREFIX = "users/"

    def __init__(self, bucket: str, client=None):
        if client is None:
            from google.cloud import storage  # pylint: disable=import-outside-toplevel
            client = storage.Client()
        self.bucket = client.bucket(bucket)

    def _blob(self, username: str):
        return self.bucket.blob(f"{self.PREFIX}{username.lower()}.json")

    def add(self, username: str, hashed_password: str, full_name: str | None) -> bool:
        """False when the username is already taken."""
        from google.api_core.exceptions import PreconditionFailed  # pylint: disable=import-outside-toplevel
        data = json.dumps({"username": username, "hashed_password": hashed_password,
                           "full_name": full_name,
                           "created_at": datetime.now(timezone.utc).isoformat()})
        try:
            self._blob(username).upload_from_string(data, content_type="application/json",
                                                    if_generation_match=0)
            return True
        except PreconditionFailed:
            return False

    def get(self, username: str) -> dict | None:
        from google.api_core.exceptions import NotFound  # pylint: disable=import-outside-toplevel
        try:
            record = json.loads(self._blob(username).download_as_bytes())
        except NotFound:
            return None
        return {"username": record["username"], "hashed_password": record["hashed_password"],
                "full_name": record.get("full_name")}


def _unauthorized(text: str) -> HTTPException:
    return HTTPException(status_code=401, detail={"status": "unauthorized", "text": text},
                         headers={"WWW-Authenticate": "Bearer"})


def create_router(store: UserStore, secret: str, *, minutes: int = TOKEN_MINUTES,
                  rounds: int = BCRYPT_ROUNDS,
                  limited: Callable[[Request], None] | None = None,
                  ) -> tuple[APIRouter, Callable[..., UserPublic]]:
    """The /api/auth routes, and the dependency that protects other routes:
    `def route(user: UserPublic = Depends(current_user))`."""
    router = APIRouter(prefix="/api/auth", tags=["auth"])
    oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/login")
    # Checked against when the username is unknown, so that case takes as long as a wrong password.
    dummy_hash = bcrypt.hashpw(b"no such user", bcrypt.gensalt(rounds))

    def check_rate(request: Request) -> None:
        if limited is not None:
            limited(request)

    @router.post("/register", status_code=201, response_model=UserPublic)
    def register(body: UserCreate, request: Request):
        check_rate(request)
        hashed = bcrypt.hashpw(body.password.encode(), bcrypt.gensalt(rounds)).decode()
        if not store.add(body.username, hashed, body.full_name):
            raise HTTPException(status_code=409, detail={"status": "conflict",
                                                         "text": "That username is taken."})
        return UserPublic(username=body.username, full_name=body.full_name)

    @router.post("/login", response_model=Token)
    def login(request: Request, form: OAuth2PasswordRequestForm = Depends()):
        check_rate(request)
        user = store.get(form.username)
        password = form.password.encode()
        hashed = user["hashed_password"].encode() if user else dummy_hash
        # A password over 72 bytes could never have been registered; still run the check so
        # the reply takes the usual time.
        ok = bcrypt.checkpw(password[:MAX_PASSWORD_BYTES], hashed)
        if user is None or not ok or len(password) > MAX_PASSWORD_BYTES:
            raise _unauthorized("Wrong username or password.")
        now = datetime.now(timezone.utc)
        token = jwt.encode({"sub": user["username"], "iat": now,
                            "exp": now + timedelta(minutes=minutes)},
                           secret, algorithm=ALGORITHM)
        return Token(access_token=token)

    def current_user(token: str = Depends(oauth2)) -> UserPublic:
        try:
            claims = jwt.decode(token, secret, algorithms=[ALGORITHM],
                                options={"require": ["sub", "exp"]})
        except jwt.InvalidTokenError:
            raise _unauthorized("Please log in again.") from None
        user = store.get(claims["sub"])
        if user is None:
            raise _unauthorized("Please log in again.")
        return UserPublic(username=user["username"], full_name=user["full_name"])

    @router.get("/me", response_model=UserPublic)
    def me(user: UserPublic = Depends(current_user)):
        return user

    return router, current_user


def optional_username(secret: str) -> Callable[..., str | None]:
    """A dependency for routes anyone may use: the logged-in user's name when the request
    carries a valid token, else None. It never refuses a request (a missing, expired or
    forged token just means "not logged in") and reads no storage: a token signed with our
    key is enough, and accounts are never deleted."""
    oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)

    def username(token: str | None = Depends(oauth2)) -> str | None:
        if not token:
            return None
        try:
            claims = jwt.decode(token, secret, algorithms=[ALGORITHM],
                                options={"require": ["sub", "exp"]})
        except jwt.InvalidTokenError:
            return None
        sub = claims.get("sub")
        return sub if isinstance(sub, str) and sub else None

    return username
