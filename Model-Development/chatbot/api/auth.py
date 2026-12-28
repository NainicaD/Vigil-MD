"""User accounts: register, log in with a JWT, read your own profile, and get back in with a
recovery code after forgetting the password.

  POST /api/auth/register   JSON {"username", "password", "full_name"?}
                            -> 201 {"username", "full_name", "recovery_code"}
  POST /api/auth/login      form fields username, password -> {"access_token", "token_type": "bearer"}
  GET  /api/auth/me         header Authorization: Bearer <token>
                            -> {"username", "full_name", "has_recovery_code"}
  DELETE /api/auth/me       JSON {"password"} + token -> 204: deletes the account and its history
  POST /api/auth/reset      JSON {"username", "recovery_code", "new_password"} (no login)
                            -> {"recovery_code"}: a new code; every log-in of the account ends
  POST /api/auth/recovery-code  JSON {"password"} + token -> {"recovery_code"}: a new code, the
                            old one stops working
  POST /api/auth/password   JSON {"current_password", "new_password"} + token -> a new token
                            {"access_token", "token_type"}; every other log-in of the account ends

Recovery codes: accounts have no e-mail address, so a forgotten password cannot be reset by
e-mail. Instead each account gets a recovery code when it is made (and a new one after each use),
shown to the user once. Only a bcrypt hash of it is stored, like the password. 16 characters from
31 that cannot be mixed up (no 0/O, 1/I/L), shown in groups of 4: about 79 bits, far beyond
guessing at 5 tries per username in 15 minutes. Spaces, dashes and lower case are ignored when it
is typed in. Accounts made before codes existed have none until the user makes one (logged in).

Ending other log-ins: history and the watchlist are kept under the account's uid, so the uid
cannot change. Instead each account has a session number (sv) that every token carries; a reset or
a password change raises it, and tokens with an older number are refused. Tokens from before sv
existed count as 0, the number every existing account starts with.

Every account gets a random id (uid) when it is made, and the token carries it. A token is only
accepted while an account with that name and that uid exists, so after an account is deleted its
old tokens stop working, even if someone later registers the same name.

Follows the GeeksforGeeks "Login Registration System with JWT in FastAPI" pattern, with these
changes:
- PyJWT and bcrypt instead of python-jose and passlib, which are no longer maintained.
- The signing key comes from VIGIL_JWT_SECRET, never from the source code.
- An unknown username and a wrong password get the same reply and take the same time.
- Stricter limits than the rest of the API, because each attempt costs CPU (bcrypt) and a public
  site invites password guessing (AuthLimits; settings VIGIL_AUTH_*):
    log-ins       5 a minute per visitor address
    failed log-ins 5 per username in 15 minutes, then that username waits (an unknown username is
                  treated the same, so the reply says nothing about which accounts exist)
    sign-ups      5 an hour per visitor address
  The counters are kept in memory by each server instance: with 2 instances an address can get up
  to twice the limit, and a restart resets them. Good enough to slow guessing and protect the CPU;
  exact shared counters would need a shared store. On a shared network (an expo's Wi-Fi) everyone
  may share one address: raise the settings for such a day.
- Accounts are switched off (503) when they cannot work safely: online (accounts bucket set)
  without VIGIL_JWT_SECRET, see disabled_router().

Where accounts are kept:
- VIGIL_USER_BUCKET set (online): one private JSON file per user in that Cloud Storage bucket,
  users/<lower-case username>.json (GcsUserStore). Shared by every Cloud Run instance and kept
  across restarts and deploys.
- Otherwise (laptop, tests): SQLite (UserStore). VIGIL_USER_DB names the file; unset, accounts
  are kept in memory and lost on restart.
"""
from __future__ import annotations

import collections
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

import bcrypt
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, Field, field_validator

ALGORITHM = "HS256"
TOKEN_MINUTES = int(os.environ.get("VIGIL_TOKEN_MINUTES", "60"))
MAX_PASSWORD_BYTES = 72          # bcrypt only reads the first 72 bytes of a password
BCRYPT_ROUNDS = 12
USERNAME_PATTERN = r"^[A-Za-z0-9_.-]+$"
USERNAME_MIN, USERNAME_MAX = 3, 20
RECOVERY_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"    # 31 characters, no 0/O, 1/I/L
RECOVERY_LENGTH, RECOVERY_GROUP = 16, 4


@dataclass(frozen=True)
class AuthLimits:
    """How many log-ins, failed log-ins and sign-ups are allowed (see the module docstring)."""
    login_per_minute: int = int(os.environ.get("VIGIL_AUTH_LOGIN_PER_MINUTE", "5"))
    failed_logins: int = int(os.environ.get("VIGIL_AUTH_FAILED_LOGINS", "5"))
    failed_window_s: int = int(os.environ.get("VIGIL_AUTH_FAILED_WINDOW_MINUTES", "15")) * 60
    register_per_hour: int = int(os.environ.get("VIGIL_AUTH_REGISTER_PER_HOUR", "5"))


class WindowCounter:
    """At most `limit` events per key in any `window_s` seconds (in memory, per process).
    hit() counts an event and says whether it was allowed; full() only asks."""

    def __init__(self, limit: int, window_s: float, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window_s, self.clock = limit, window_s, clock
        self.events: dict[str, collections.deque] = {}
        self.lock = threading.Lock()

    def _live(self, key: str, now: float) -> collections.deque | None:
        """The key's events inside the window; None (and the key forgotten) when there are none,
        so idle visitors do not stay in memory."""
        q = self.events.get(key)
        if q is None:
            return None
        while q and now - q[0] >= self.window_s:
            q.popleft()
        if not q:
            del self.events[key]
            return None
        return q

    def full(self, key: str) -> bool:
        with self.lock:
            q = self._live(key, self.clock())
            return q is not None and len(q) >= self.limit

    def hit(self, key: str) -> bool:
        now = self.clock()
        with self.lock:
            q = self._live(key, now)
            if q is None:
                if self.limit < 1:
                    return False
                self.events[key] = collections.deque([now])
                return True
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


def client_address(request: Request) -> str:
    """The visitor's address, for every per-visitor limit in the API. Behind Cloud Run it is the
    last X-Forwarded-For entry: the visitor can write the earlier ones, Cloud Run adds the last."""
    # shortcut: Cloud Run (run.app) adds exactly one XFF entry, the client's; behind an external
    # load balancer (two entries) take the second-to-last instead.
    forwarded = request.headers.get("x-forwarded-for", "")
    last = forwarded.rsplit(",", 1)[-1].strip()
    if last:
        return last
    return request.client.host if request.client else "unknown"


def valid_username(name: str) -> bool:
    return USERNAME_MIN <= len(name) <= USERNAME_MAX and re.fullmatch(USERNAME_PATTERN, name) is not None


def new_recovery_code() -> str:
    """A new random recovery code, e.g. 7KQ2-M9XD-4TRP-WB6H."""
    raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_LENGTH))
    return "-".join(raw[i:i + RECOVERY_GROUP] for i in range(0, RECOVERY_LENGTH, RECOVERY_GROUP))


def normalize_code(code: str) -> str:
    """The code as it is hashed: upper case, without spaces and dashes."""
    return re.sub(r"[\s-]", "", code).upper()


def _fits_bcrypt(value: str) -> str:
    if len(value.encode()) > MAX_PASSWORD_BYTES:
        raise ValueError(f"must be at most {MAX_PASSWORD_BYTES} bytes")
    return value


class UserCreate(BaseModel):
    username: str = Field(min_length=USERNAME_MIN, max_length=USERNAME_MAX, pattern=USERNAME_PATTERN)
    password: str = Field(min_length=8)
    full_name: str | None = Field(default=None, max_length=100)

    @field_validator("password")
    @classmethod
    def fits_bcrypt(cls, value: str) -> str:
        return _fits_bcrypt(value)


class PasswordCheck(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class ResetRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    recovery_code: str = Field(min_length=1, max_length=100)
    new_password: str = Field(min_length=8)

    @field_validator("new_password")
    @classmethod
    def fits_bcrypt(cls, value: str) -> str:
        return _fits_bcrypt(value)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8)

    @field_validator("new_password")
    @classmethod
    def fits_bcrypt(cls, value: str) -> str:
        return _fits_bcrypt(value)


class RecoveryCode(BaseModel):
    recovery_code: str


class Identity(BaseModel):
    """Who sent a request with a valid token: the username, the account's uid and the token's
    session number."""
    username: str
    uid: str = ""
    sv: int = 0


class UserPublic(BaseModel):
    username: str
    full_name: str | None = None
    uid: str = Field(default="", exclude=True)    # history is kept under it; never sent out
    has_recovery_code: bool = Field(default=False, exclude=True)    # sent by /me only


class Registered(BaseModel):
    """The reply to a sign-up: the profile and the recovery code, shown to the user once."""
    username: str
    full_name: str | None = None
    recovery_code: str


class Me(BaseModel):
    username: str
    full_name: str | None = None
    has_recovery_code: bool = False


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
                " created_at TEXT NOT NULL,"
                " uid TEXT NOT NULL DEFAULT '',"
                " recovery_hash TEXT NOT NULL DEFAULT '',"
                " sv INTEGER NOT NULL DEFAULT 0)")
            columns = {r[1] for r in self.db.execute("PRAGMA table_info(users)")}
            # Files made before accounts had a uid, a recovery code or a session number.
            for column, kind in (("uid", "TEXT NOT NULL DEFAULT ''"),
                                 ("recovery_hash", "TEXT NOT NULL DEFAULT ''"),
                                 ("sv", "INTEGER NOT NULL DEFAULT 0")):
                if column not in columns:
                    self.db.execute(f"ALTER TABLE users ADD COLUMN {column} {kind}")

    def add(self, username: str, hashed_password: str, full_name: str | None,
            uid: str = "", recovery_hash: str = "") -> bool:
        """False when the username is already taken."""
        try:
            with self.lock, self.db:
                self.db.execute(
                    "INSERT INTO users (username, hashed_password, full_name, created_at, uid, "
                    "recovery_hash) VALUES (?, ?, ?, ?, ?, ?)",
                    (username, hashed_password, full_name,
                     datetime.now(timezone.utc).isoformat(), uid, recovery_hash))
            return True
        except sqlite3.IntegrityError:
            return False

    def get(self, username: str) -> dict | None:
        with self.lock:
            row = self.db.execute(
                "SELECT username, hashed_password, full_name, uid, recovery_hash, sv FROM users "
                "WHERE username = ?", (username,)).fetchone()
        if row is None:
            return None
        return {"username": row[0], "hashed_password": row[1], "full_name": row[2],
                "uid": row[3] or "", "recovery_hash": row[4] or "", "sv": row[5] or 0}

    def update(self, username: str, changes: dict) -> bool:
        """Changes some of hashed_password, recovery_hash and sv. False when there is no such
        account."""
        columns = [c for c in ("hashed_password", "recovery_hash", "sv") if c in changes]
        if not columns or len(columns) != len(changes):
            raise ValueError(f"cannot change {sorted(changes)}")
        with self.lock, self.db:
            return self.db.execute(
                f"UPDATE users SET {', '.join(f'{c} = ?' for c in columns)} WHERE username = ?",
                (*[changes[c] for c in columns], username)).rowcount > 0

    def delete(self, username: str) -> bool:
        """False when there is no such account."""
        with self.lock, self.db:
            return self.db.execute("DELETE FROM users WHERE username = ?",
                                   (username,)).rowcount > 0


class GcsUserStore:
    """Users as private JSON files in a Cloud Storage bucket: users/<lower-case username>.json.

    Usernames are unique regardless of case, as in UserStore. A new file is written with
    if_generation_match=0 ("only if no such file exists"), so of two sign-ups with the same name
    at the same moment exactly one succeeds, and an existing account is never overwritten.
    A change (new password, recovery code) is written with if_generation_match=<the generation
    just read>, so two changes at the same moment never silently undo each other (the second
    fails and the user is asked to try again), and an account deleted meanwhile is not made again.
    The app's service account needs Storage Object User on the bucket (create, read, overwrite and
    delete; Object Creator and Viewer cannot delete). Usernames are limited to letters, digits, ".", "_" and "-" (UserCreate), which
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

    def add(self, username: str, hashed_password: str, full_name: str | None,
            uid: str = "", recovery_hash: str = "") -> bool:
        """False when the username is already taken."""
        from google.api_core.exceptions import PreconditionFailed  # pylint: disable=import-outside-toplevel
        data = json.dumps({"username": username, "hashed_password": hashed_password,
                           "full_name": full_name, "uid": uid, "recovery_hash": recovery_hash,
                           "sv": 0, "created_at": datetime.now(timezone.utc).isoformat()})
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
                "full_name": record.get("full_name"), "uid": record.get("uid") or "",
                "recovery_hash": record.get("recovery_hash") or "", "sv": record.get("sv") or 0}

    def update(self, username: str, changes: dict) -> bool:
        """Changes some of hashed_password, recovery_hash and sv. False when there is no such
        account; raises PreconditionFailed when the file changed since it was read."""
        from google.api_core.exceptions import NotFound  # pylint: disable=import-outside-toplevel
        if not changes or set(changes) - {"hashed_password", "recovery_hash", "sv"}:
            raise ValueError(f"cannot change {sorted(changes)}")
        blob = self._blob(username)
        try:
            record = json.loads(blob.download_as_bytes())
        except NotFound:
            return False
        record.update(changes)
        blob.upload_from_string(json.dumps(record), content_type="application/json",
                                if_generation_match=blob.generation)
        return True

    def delete(self, username: str) -> bool:
        """False when there is no such account. Needs Storage Object User (or Admin) on the
        bucket: Object Creator and Viewer cannot delete."""
        from google.api_core.exceptions import NotFound  # pylint: disable=import-outside-toplevel
        try:
            self._blob(username).delete()
            return True
        except NotFound:
            return False


def _too_many(text: str) -> HTTPException:
    return HTTPException(status_code=429, detail={"status": "rate_limited", "text": text})


def _unauthorized(text: str) -> HTTPException:
    return HTTPException(status_code=401, detail={"status": "unauthorized", "text": text},
                         headers={"WWW-Authenticate": "Bearer"})


def create_router(store: UserStore, secret: str, *, minutes: int = TOKEN_MINUTES,
                  rounds: int = BCRYPT_ROUNDS, limits: AuthLimits | None = None,
                  clock: Callable[[], float] = time.monotonic,
                  on_delete: Callable[[str], None] | None = None,
                  ) -> tuple[APIRouter, Callable[..., UserPublic]]:
    """The /api/auth routes, and the dependency that protects other routes:
    `def route(user: UserPublic = Depends(current_user))`. on_delete(uid) runs before an
    account is deleted (the app deletes the user's history there)."""
    limits = limits or AuthLimits()
    router = APIRouter(prefix="/api/auth", tags=["auth"])
    oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/login")
    # Checked against when the username is unknown, so that case takes as long as a wrong password.
    dummy_hash = bcrypt.hashpw(b"no such user", bcrypt.gensalt(rounds))
    logins = WindowCounter(limits.login_per_minute, 60, clock)
    failures = WindowCounter(limits.failed_logins, limits.failed_window_s, clock)
    signups = WindowCounter(limits.register_per_hour, 3600, clock)
    wait_minutes = max(1, limits.failed_window_s // 60)

    def hashed(secret_text: str) -> str:
        return bcrypt.hashpw(secret_text.encode(), bcrypt.gensalt(rounds)).decode()

    def make_token(user: dict) -> Token:
        now = datetime.now(timezone.utc)
        return Token(access_token=jwt.encode(
            {"sub": user["username"], "uid": user.get("uid", ""), "sv": user.get("sv", 0),
             "iat": now, "exp": now + timedelta(minutes=minutes)}, secret, algorithm=ALGORITHM))

    def check_failures(name: str) -> None:
        if failures.full(name.lower()):
            raise _too_many(f"Too many failed log-ins for this username. Please try again in "
                            f"{wait_minutes} minutes.")

    def check_password(user: UserPublic, password: str) -> dict:
        """The account's record when `password` is its password (asked again before deleting
        the account or changing the password or code). Wrong passwords count as failed log-ins."""
        check_failures(user.username)
        record = store.get(user.username)
        if record is None:
            raise _unauthorized("Please log in again.")
        password_bytes = password.encode()
        if len(password_bytes) > MAX_PASSWORD_BYTES or not bcrypt.checkpw(
                password_bytes, record["hashed_password"].encode()):
            failures.hit(user.username.lower())
            raise _unauthorized("Wrong password.")
        return record

    def save(username: str, changes: dict) -> None:
        """Writes a change to an account; a storage failure (or a change at the same moment) is
        a 503 that asks to try again, and nothing is changed."""
        try:
            found = store.update(username, changes)
        except Exception:  # pylint: disable=broad-except
            logging.exception("account change failed")
            raise HTTPException(status_code=503, detail={
                "status": "error", "text": "Your account can't be changed right now. "
                                           "Please try again."}) from None
        if not found:
            raise _unauthorized("Please log in again.")

    @router.post("/register", status_code=201, response_model=Registered)
    def register(body: UserCreate, request: Request):
        if not signups.hit(client_address(request)):
            raise _too_many("Too many new accounts from this network in the last hour. "
                            "Please try again later.")
        code = new_recovery_code()
        if not store.add(body.username, hashed(body.password), body.full_name,
                         uid=secrets.token_hex(8), recovery_hash=hashed(normalize_code(code))):
            raise HTTPException(status_code=409, detail={"status": "conflict",
                                                         "text": "That username is taken."})
        return Registered(username=body.username, full_name=body.full_name, recovery_code=code)

    @router.post("/login", response_model=Token)
    def login(request: Request, form: OAuth2PasswordRequestForm = Depends()):
        if not logins.hit(client_address(request)):
            raise _too_many("Too many log-in attempts in a minute. Please wait a moment and try "
                            "again.")
        name = form.username.lower()
        # Checked before the password, and the same for unknown usernames: the reply never
        # says whether an account exists.
        check_failures(name)
        # A name that could never be registered (too long, odd characters) is not looked up:
        # it would only make a bad storage object name.
        user = store.get(form.username) if valid_username(form.username) else None
        password = form.password.encode()
        hashed = user["hashed_password"].encode() if user else dummy_hash
        # A password over 72 bytes could never have been registered; still run the check so
        # the reply takes the usual time.
        ok = bcrypt.checkpw(password[:MAX_PASSWORD_BYTES], hashed)
        if user is None or not ok or len(password) > MAX_PASSWORD_BYTES:
            failures.hit(name)
            raise _unauthorized("Wrong username or password.")
        return make_token(user)

    def current_user(token: str = Depends(oauth2)) -> UserPublic:
        try:
            claims = jwt.decode(token, secret, algorithms=[ALGORITHM],
                                options={"require": ["sub", "exp"]})
        except jwt.InvalidTokenError:
            raise _unauthorized("Please log in again.") from None
        user = store.get(claims["sub"])
        # Deleted, a newer account with the same name, or a log-in ended by a password change.
        if user is None or not _same_session(user, claims.get("uid", ""), claims.get("sv", 0)):
            raise _unauthorized("Please log in again.")
        return UserPublic(username=user["username"], full_name=user["full_name"],
                          uid=user.get("uid", ""),
                          has_recovery_code=bool(user.get("recovery_hash")))

    @router.get("/me", response_model=Me)
    def me(user: UserPublic = Depends(current_user)):
        return Me(username=user.username, full_name=user.full_name,
                  has_recovery_code=user.has_recovery_code)

    @router.delete("/me", status_code=204)
    def delete_me(body: PasswordCheck, user: UserPublic = Depends(current_user)):
        """Deletes the account and its history. Asks for the password again, so a token alone
        (a shared computer, a stolen token) cannot delete an account; wrong passwords count as
        failed log-ins."""
        record = check_password(user, body.password)
        try:
            if on_delete is not None:
                on_delete(record.get("uid", ""))   # history first: a failure keeps the account
            store.delete(record["username"])
        except Exception:  # pylint: disable=broad-except
            logging.exception("account delete failed")
            raise HTTPException(status_code=503, detail={
                "status": "error", "text": "Your account can't be deleted right now. "
                                           "Please try again."}) from None
        return Response(status_code=204)

    @router.post("/reset", response_model=RecoveryCode)
    def reset(body: ResetRequest, request: Request):
        """A new password with the recovery code (no login). Limited like log-ins, and wrong
        codes count as failed log-ins of that username. An unknown username, an account without
        a code and a wrong code get the same reply and take the same time. On success the code
        is used up: a new one is returned, and every log-in of the account ends."""
        if not logins.hit(client_address(request)):
            raise _too_many("Too many attempts in a minute. Please wait a moment and try again.")
        check_failures(body.username)
        user = store.get(body.username) if valid_username(body.username) else None
        stored = (user or {}).get("recovery_hash") or ""
        ok = bcrypt.checkpw(normalize_code(body.recovery_code).encode()[:MAX_PASSWORD_BYTES],
                            stored.encode() if stored else dummy_hash)
        if user is None or not stored or not ok:
            failures.hit(body.username.lower())
            raise _unauthorized("Wrong username or recovery code.")
        code = new_recovery_code()
        save(user["username"], {"hashed_password": hashed(body.new_password),
                                "recovery_hash": hashed(normalize_code(code)),
                                "sv": user.get("sv", 0) + 1})
        return RecoveryCode(recovery_code=code)

    @router.post("/recovery-code", response_model=RecoveryCode)
    def new_code(body: PasswordCheck, user: UserPublic = Depends(current_user)):
        """A new recovery code (asks for the password again); the old one stops working.
        Log-ins are not ended: the password did not change."""
        record = check_password(user, body.password)
        code = new_recovery_code()
        save(record["username"], {"recovery_hash": hashed(normalize_code(code))})
        return RecoveryCode(recovery_code=code)

    @router.post("/password", response_model=Token)
    def change_password(body: PasswordChange, user: UserPublic = Depends(current_user)):
        """A new password (asks for the current one). Every other log-in of the account ends;
        the reply is a new token, so this one goes on."""
        record = check_password(user, body.current_password)
        sv = record.get("sv", 0) + 1
        save(record["username"], {"hashed_password": hashed(body.new_password), "sv": sv})
        return make_token({**record, "sv": sv})

    return router, current_user


def _same_session(user: dict, uid, sv) -> bool:
    """True when a token's uid and session number match the account (see the module docstring)."""
    return user.get("uid", "") == uid and user.get("sv", 0) == sv


def optional_identity(secret: str) -> Callable[..., Identity | None]:
    """A dependency for routes anyone may use: who sent the request when it carries a validly
    signed token, else None. It never refuses a request (a missing, expired or forged token just
    means "not logged in") and reads no storage, so answers are not slowed down. Whether the
    account still exists is checked by account_matches() before anything is saved for it."""
    oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)

    def identity(token: str | None = Depends(oauth2)) -> Identity | None:
        if not token:
            return None
        try:
            claims = jwt.decode(token, secret, algorithms=[ALGORITHM],
                                options={"require": ["sub", "exp"]})
        except jwt.InvalidTokenError:
            return None
        sub, uid, sv = claims.get("sub"), claims.get("uid", ""), claims.get("sv", 0)
        if not (isinstance(sub, str) and sub and isinstance(uid, str)
                and isinstance(sv, int) and not isinstance(sv, bool)):
            return None
        return Identity(username=sub, uid=uid, sv=sv)

    return identity


def account_matches(store, who: Identity) -> bool:
    """True while the account the token was issued for still exists (same name, same uid) and
    the log-in was not ended by a password change (same session number)."""
    user = store.get(who.username)
    return user is not None and _same_session(user, who.uid, who.sv)


ACCOUNTS_OFF = "Accounts are not available right now. The rest of the site works as usual."


def disabled_router() -> tuple[APIRouter, Callable[..., UserPublic]]:
    """The same /api/auth paths, answering 503: used when accounts cannot work safely (online
    without VIGIL_JWT_SECRET, where each instance would sign with its own random key and users
    would be logged out at random). Search, device pages and questions are not affected."""
    router = APIRouter(prefix="/api/auth", tags=["auth"])

    def off() -> HTTPException:
        return HTTPException(status_code=503, detail={"status": "error", "text": ACCOUNTS_OFF})

    @router.post("/register")
    def register():
        raise off()

    @router.post("/login")
    def login():
        raise off()

    @router.get("/me")
    def me():
        raise off()

    @router.delete("/me")
    def delete_me():
        raise off()

    @router.post("/reset")
    def reset():
        raise off()

    @router.post("/recovery-code")
    def new_code():
        raise off()

    @router.post("/password")
    def change_password():
        raise off()

    def current_user() -> UserPublic:
        raise off()

    return router, current_user
