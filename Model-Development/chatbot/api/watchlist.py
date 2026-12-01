"""Watchlist: up to 20 devices and 10 companies a logged-in user follows, and the address the
weekly digest (api/digest.py) goes to.

  GET    /api/watchlist                the user's watchlist and e-mail status
  PUT    /api/watchlist                {"devices": [entity_id], "companies": [entity_id]}
  POST   /api/watchlist/email          {"email"}: sends a confirmation link (3 an hour per account)
  POST   /api/watchlist/confirm        {"token"}: no login; the link's page posts it
  POST   /api/watchlist/unsubscribe    {"token"}: no login; every digest carries the link
  DELETE /api/watchlist                removes the watchlist and the address

No digest goes to an address until its owner clicks the confirmation link, so nobody can sign a
stranger up. `email` is only ever the confirmed address; a new one waits in `pending_email` and
replaces it when confirmed, so the digest keeps going to the old address meanwhile (and goes on
if the link is never clicked). Entering the confirmed address again cancels a pending change.
Confirm and unsubscribe are POSTs from a page of the website, not links that act when
opened: mail scanners open links in e-mails on their own.

Kept per account uid (like history): watchlists/<uid>.json in the accounts bucket online, SQLite
otherwise. The record lasts until the user removes it, unsubscribes or deletes the account; the
15-day history rule does not apply to it. Only a hash of the confirmation token is stored. The
unsubscribe token is an HMAC of uid and address with the login signing key, so the digest job can
make it without storing it, and an old link stops working when the address changes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from api import auth
from api import mail

MAX_DEVICES = 20
MAX_COMPANIES = 10
CONFIRM_HOURS = 48
CONFIRM_EMAILS_PER_HOUR = 3
FIRST_DIGEST_DAYS = 7      # a first digest covers this many days before the address was confirmed
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
KINDS = {"devices": "device", "companies": "manufacturer"}


class SqliteWatchlist:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS watchlists "
                            "(uid TEXT PRIMARY KEY, data TEXT NOT NULL)")

    def get(self, uid: str) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT data FROM watchlists WHERE uid = ?", (uid,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, uid: str, record: dict) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO watchlists (uid, data) VALUES (?, ?)",
                            (uid, json.dumps(record)))

    def delete(self, uid: str) -> None:
        if uid:
            with self.lock, self.db:
                self.db.execute("DELETE FROM watchlists WHERE uid = ?", (uid,))

    def all(self) -> list[tuple[str, dict]]:
        with self.lock:
            rows = self.db.execute("SELECT uid, data FROM watchlists").fetchall()
        return [(uid, json.loads(data)) for uid, data in rows]


class GcsWatchlist:
    """One private JSON file per account in the accounts bucket, rewritten on each change."""

    PREFIX = "watchlists/"

    def __init__(self, bucket: str, client=None):
        if client is None:
            from google.cloud import storage  # pylint: disable=import-outside-toplevel
            client = storage.Client()
        self.client = client
        self.bucket = client.bucket(bucket)

    def get(self, uid: str) -> dict | None:
        from google.api_core.exceptions import NotFound  # pylint: disable=import-outside-toplevel
        try:
            return json.loads(self.bucket.blob(f"{self.PREFIX}{uid}.json").download_as_bytes())
        except NotFound:
            return None

    def put(self, uid: str, record: dict) -> None:
        self.bucket.blob(f"{self.PREFIX}{uid}.json").upload_from_string(
            json.dumps(record), content_type="application/json")

    def delete(self, uid: str) -> None:
        from google.api_core.exceptions import NotFound  # pylint: disable=import-outside-toplevel
        if not uid:
            return
        try:
            self.bucket.blob(f"{self.PREFIX}{uid}.json").delete()
        except NotFound:
            pass

    def all(self) -> list[tuple[str, dict]]:
        out = []
        for b in self.client.list_blobs(self.bucket, prefix=self.PREFIX):
            uid = b.name[len(self.PREFIX):].removesuffix(".json")
            out.append((uid, json.loads(self.bucket.blob(b.name).download_as_bytes())))
        return out


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def unsubscribe_token(secret: str, uid: str, email: str) -> str:
    mac = hmac.new(secret.encode(), f"unsubscribe|{uid}|{email}".encode(), hashlib.sha256)
    return f"{uid}.{mac.hexdigest()[:32]}"


def active_email(record: dict | None) -> str | None:
    """The confirmed address the digest goes to."""
    record = record or {}
    return record.get("email") if record.get("confirmed") else None


def pending_email(record: dict | None) -> str | None:
    """The address waiting for its confirmation link. Records saved before pending_email existed
    kept an unconfirmed address in `email`."""
    record = record or {}
    return record.get("pending_email") or (None if record.get("confirmed") else record.get("email"))


def status(record: dict | None) -> str:
    """active: a confirmed address (even with a change pending); pending: only an address waiting
    for confirmation; none: no address."""
    if active_email(record):
        return "active"
    return "pending" if pending_email(record) else "none"


def public(record: dict | None) -> dict:
    record = record or {}
    return {"devices": record.get("devices", []), "companies": record.get("companies", []),
            "email": active_email(record), "pending_email": pending_email(record),
            "status": status(record),
            "limits": {"devices": MAX_DEVICES, "companies": MAX_COMPANIES}}


class WatchlistUpdate(BaseModel):
    devices: list[str] = Field(default_factory=list, max_length=MAX_DEVICES)
    companies: list[str] = Field(default_factory=list, max_length=MAX_COMPANIES)


class EmailRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class TokenRequest(BaseModel):
    token: str = Field(min_length=10, max_length=200)


def _bad(text: str, code: int = 422) -> HTTPException:
    return HTTPException(status_code=code, detail={"status": "bad_request", "text": text})


def make_router(store, get_index: Callable, current_user: Callable, limited: Callable,
                secret: str, public_url: str,
                clock: Callable[[], float] | None = None) -> APIRouter:
    """The /api/watchlist routes. get_index() returns the search index (titles and checks that
    an id exists); limited(request) is the API's per-visitor limit."""
    clock = clock or (lambda: time.time())     # looked up per call, so tests can move it
    router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])
    confirm_mails = auth.WindowCounter(CONFIRM_EMAILS_PER_HOUR, 3600)

    def load(user) -> dict:
        if not user.uid:      # an account from before account ids existed
            raise _bad("Please create a new account to use the watchlist.", 409)
        return store.get(user.uid) or {}

    def stored_failure(what: str) -> HTTPException:
        logging.exception("watchlist %s failed", what)
        return HTTPException(status_code=503, detail={
            "status": "error", "text": "Your watchlist can't be saved right now. Please try again."})

    @router.get("")
    def get_watchlist(request: Request, user: auth.UserPublic = Depends(current_user)):
        limited(request)
        return public(load(user))

    @router.put("")
    def put_watchlist(body: WatchlistUpdate, request: Request,
                      user: auth.UserPublic = Depends(current_user)):
        limited(request)
        record = load(user)
        index = get_index()
        for field, kind in KINDS.items():
            items = []
            for entity_id in dict.fromkeys(e.strip() for e in getattr(body, field)):
                hit = index.get(f"{kind}|{entity_id}")
                if hit is None:
                    raise _bad(f"Unknown {'device' if kind == 'device' else 'company'}: {entity_id}")
                items.append({"entity_id": entity_id, "title": hit.title,
                              "subtitle": getattr(hit, "subtitle", None)})
            record[field] = items
        try:
            store.put(user.uid, record)
        except Exception:  # pylint: disable=broad-except
            raise stored_failure("save") from None
        return public(record)

    @router.post("/email")
    def set_email(body: EmailRequest, request: Request,
                  user: auth.UserPublic = Depends(current_user)):
        limited(request)
        email = body.email.strip()
        if not EMAIL.match(email):
            raise _bad("Please enter a valid e-mail address.")
        record = load(user)
        active = active_email(record)
        if active and active.lower() == email.lower():
            # The address already confirmed: cancel a pending change, nothing to send.
            if pending_email(record):
                record.update({"pending_email": None, "confirm_hash": None,
                               "confirm_expires": None})
                try:
                    store.put(user.uid, record)
                except Exception:  # pylint: disable=broad-except
                    raise stored_failure("save") from None
            return public(record)
        if not confirm_mails.hit(user.uid):
            raise HTTPException(status_code=429, detail={
                "status": "rate_limited",
                "text": "Too many confirmation e-mails. Please try again in an hour."})
        previous = dict(record)
        token = f"{user.uid}.{secrets.token_urlsafe(24)}"
        link = f"{public_url}/watchlist/confirm?token={token}"
        # Saved before the e-mail goes out, so a link that was sent always works. If the e-mail
        # then fails, the old record is put back. The confirmed address (if any) stays as it is.
        record.update({"pending_email": email, "confirm_hash": _hash(token),
                       "confirm_expires": clock() + CONFIRM_HOURS * 3600})
        try:
            store.put(user.uid, record)
        except Exception:  # pylint: disable=broad-except
            raise stored_failure("save") from None
        try:
            mail.send(mail.message(
                email, "Confirm your Vigil MD weekly e-mail",
                f"<p>Someone (we hope you) asked Vigil MD to send a weekly summary of new FDA "
                f"reports and recalls for their watchlist to this address.</p>"
                f'<p><a href="{link}">Confirm the weekly e-mail</a></p>'
                f"<p>The link works for {CONFIRM_HOURS} hours. If it wasn't you, ignore this "
                f"e-mail: nothing is sent without a confirmation.</p>",
                f"Confirm the Vigil MD weekly e-mail: {link}\n\nThe link works for "
                f"{CONFIRM_HOURS} hours. If it wasn't you, ignore this e-mail."))
        except Exception:  # pylint: disable=broad-except
            logging.exception("confirmation e-mail failed")
            try:
                if previous:
                    store.put(user.uid, previous)
                else:
                    store.delete(user.uid)
            except Exception:  # pylint: disable=broad-except
                logging.exception("watchlist restore after a failed e-mail failed")
            raise HTTPException(status_code=503, detail={
                "status": "error",
                "text": "The confirmation e-mail can't be sent right now. Please try again."}) from None
        return public(record)

    def by_token(token: str) -> tuple[str, dict]:
        uid = token.split(".", 1)[0]
        record = store.get(uid) if uid else None
        if record is None:
            raise _bad("This link is not valid any more.", 400)
        return uid, record

    @router.post("/confirm")
    def confirm(body: TokenRequest, request: Request):
        limited(request)
        uid, record = by_token(body.token)
        ok = (pending_email(record) and record.get("confirm_hash") and
              hmac.compare_digest(record["confirm_hash"], _hash(body.token)) and
              clock() < record.get("confirm_expires", 0))
        if not ok:
            raise _bad("This link is not valid any more. Ask for a new one on your "
                       "Watchlist page.", 400)
        record.update({"email": pending_email(record), "confirmed": True, "pending_email": None,
                       "confirm_hash": None, "confirm_expires": None})
        # Where the first digest's window starts (api/digest.py). Kept when only the address
        # changes, so no week is skipped or sent twice.
        if not record.get("digest_through"):
            record["digest_through"] = dt.datetime.fromtimestamp(
                clock() - FIRST_DIGEST_DAYS * 86400, tz=dt.timezone.utc).isoformat()
        store.put(uid, record)
        return {"status": "active"}

    @router.post("/unsubscribe")
    def unsubscribe(body: TokenRequest, request: Request):
        limited(request)
        uid, record = by_token(body.token)
        email = record.get("email")
        if not (email and hmac.compare_digest(body.token, unsubscribe_token(secret, uid, email))):
            raise _bad("This link is not valid any more.", 400)
        record.update({"email": None, "confirmed": False, "pending_email": None,
                       "confirm_hash": None, "confirm_expires": None,
                       "digest_through": None})     # a new address starts a fresh window
        store.put(uid, record)
        return {"status": "none"}

    @router.delete("", status_code=204)
    def delete_watchlist(request: Request, user: auth.UserPublic = Depends(current_user)):
        limited(request)
        try:
            store.delete(user.uid)
        except Exception:  # pylint: disable=broad-except
            raise stored_failure("delete") from None
        return Response(status_code=204)

    return router
