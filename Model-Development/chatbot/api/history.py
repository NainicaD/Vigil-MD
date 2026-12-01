"""Per-user history: the questions a logged-in user asked (with the answers they got), the
device pages they opened, and the searches that led them somewhere.

Only logged-in users get history. Nothing is kept for visitors who are not logged in, as before.
Every record is append-only: one new entry per event, never changed afterwards. A user can
delete all of it (DELETE /api/history, or with the account).

Where it is kept (the same place as the accounts, see api/auth.py):
- VIGIL_USER_BUCKET set (online): one private JSON file per event,
  history/<account uid>/<kind>/<newest-first key>.json (GcsHistory). Kept under the account's
  random id, not its name, so someone who later registers a deleted user's name never sees what
  was left of the old account's history. The app's service
  account already has what this needs on the bucket: Storage Object Creator to add entries and
  Storage Object Viewer to list and read them. A bucket lifecycle rule on the prefix history/
  decides how long entries are kept.
- Otherwise (laptop, tests): SQLite (SqliteHistory), in memory unless VIGIL_USER_DB names a file.
  Its column is still called username but holds the uid.

Known limitation: an entry still being written when the user deletes their history (a few
milliseconds after the previous request) can land after the delete and show up again.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

KINDS = ("chat", "views", "searches")
MAX_ITEMS = 50
# Keys sort newest first: (MAX_MS - now in ms), zero-padded, then a random part.
_MAX_MS = 10 ** 14


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SqliteHistory:
    """History in SQLite. One connection, one lock."""

    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS history ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " username TEXT NOT NULL COLLATE NOCASE,"
                " kind TEXT NOT NULL,"
                " record TEXT NOT NULL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS history_user_kind "
                            "ON history (username, kind, id)")

    def add(self, uid: str, kind: str, record: dict) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT INTO history (username, kind, record) VALUES (?, ?, ?)",
                            (uid, kind, json.dumps(record)))

    def recent(self, uid: str, kind: str, limit: int) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT record FROM history WHERE username = ? AND kind = ? "
                "ORDER BY id DESC LIMIT ?", (uid, kind, limit)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def delete_all(self, uid: str) -> int:
        """Deletes every entry of the account; returns how many."""
        if not uid:
            return 0
        with self.lock, self.db:
            return self.db.execute("DELETE FROM history WHERE username = ?",
                                   (uid,)).rowcount


class GcsHistory:
    """History as private JSON files in the accounts bucket, newest first by name."""

    PREFIX = "history/"

    def __init__(self, bucket: str, client=None):
        if client is None:
            from google.cloud import storage  # pylint: disable=import-outside-toplevel
            client = storage.Client()
        self.client = client
        self.bucket = client.bucket(bucket)

    DELETE_CHUNK = 100

    def _prefix(self, uid: str, kind: str) -> str:
        return f"{self.PREFIX}{uid}/{kind}/"

    def add(self, uid: str, kind: str, record: dict) -> None:
        key = f"{_MAX_MS - int(time.time() * 1000):015d}-{uuid.uuid4().hex[:8]}"
        self.bucket.blob(f"{self._prefix(uid, kind)}{key}.json").upload_from_string(
            json.dumps(record), content_type="application/json", if_generation_match=0)

    def recent(self, uid: str, kind: str, limit: int) -> list[dict]:
        names = [b.name for b in self.client.list_blobs(
            self.bucket, prefix=self._prefix(uid, kind), max_results=limit)]
        if not names:
            return []
        # Files are small; read them in parallel so a page of 20 takes one round trip or two.
        with ThreadPoolExecutor(max_workers=min(8, len(names))) as pool:
            data = list(pool.map(lambda n: self.bucket.blob(n).download_as_bytes(), names))
        return [json.loads(d) for d in data]

    def delete_all(self, uid: str) -> int:
        """Deletes every entry of the account (all kinds); returns how many. Needs Storage Object
        User (or Admin) on the bucket: Object Creator and Viewer cannot delete. Files the
        lifecycle rule removed in the meantime are skipped, not an error."""
        if not uid:
            return 0
        blobs = list(self.client.list_blobs(self.bucket, prefix=f"{self.PREFIX}{uid}/"))
        for start in range(0, len(blobs), self.DELETE_CHUNK):
            self.bucket.delete_blobs(blobs[start:start + self.DELETE_CHUNK],
                                     on_error=lambda blob: None)
        return len(blobs)
