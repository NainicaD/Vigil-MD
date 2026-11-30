"""Load test for the Vigil MD website and API (Locust).

Follows Nainica's plan "Vigil MD: one-time load test (200 visitors)", v3 of 29 Nov 2026. The
visitor classes match the runs in the plan; README.md has the commands, rules and results.

  Smoke       S1: every endpoint, 1 visitor (locally first, then on the temporary service)
  VisitorA    run A: search 50 %, recall finder 35 %, small filtered exports 15 % (no BigQuery)
  VisitorB    run B: search 50 %, device pages 30 %, answers 20 % (BigQuery: 10 visitors only)
  ExcelBurst  run C: 1, 3, then 5 of the largest Excel files started together, then 3 again
              while 50 VisitorA run (set VIGIL_RUN=C for the shape below)
  ColdStart   run D: one largest Excel file after the service has been idle, then stops
  RateLimits  S5: the normal rate limits, locally only, then stops

Settings (environment variables, never written to a file):
  VIGIL_ID_TOKEN  Google identity token for the private Cloud Run service; not needed locally
  VIGIL_RUN       "A" or "C" selects that run's load shape; leave unset for every other run

Request names: the expected answers that are not errors get their own names, so the CSV
separates them: "... 413 expected" (a filter matched more rows than a PDF holds) and
"... 429 expected" (S5). Every other non-200 answer is a failure.
"""
from __future__ import annotations

import io
import os
import random
import re
import time
import zipfile

import gevent
from locust import HttpUser, LoadTestShape, between, constant, task

TOKEN = os.environ.get("VIGIL_ID_TOKEN", "").strip()
RUN = os.environ.get("VIGIL_RUN", "").strip().upper()

# Search phrases found in both vigil_md_dev and vigil_md_prod (devices, companies, product codes).
SEARCHES = ["dreamstation", "impella", "omnipod", "minimed", "natrelle", "mentor memorygel",
            "breast implant", "insulin pump", "bipap", "respironics", "medtronic", "abiomed",
            "LZG", "FTR", "OZD"]

# Made up for this test; checked against the router's test and training sets: none is in them.
QUESTIONS = ["how many reports were filed for this device last year",
             "were there recalls for this device and why",
             "which problems come up most in the reports for this device",
             "how many injury reports did this device get since 2022",
             "list the recalls for insulin pumps made by medtronic",
             "how many malfunction reports does the dreamstation have",
             "what did the fda say about impella recalls",
             "count the death reports for breast implants in 2024"]

# Recall finder filters (export/filters.py allow-lists). A PDF holds at most 1,000 recalls, so
# PDF files use class I or III and 1-2 years: on vigil_md_prod that stays under the limit.
CATEGORIES = ["software", "design", "manufacturing", "component", "labeling", "other"]
CLASSES = ["I", "II", "III"]
STATUSES = ["open", "completed", "terminated"]
LAST_YEAR = 2026

LARGE_TIMEOUT = 120          # s; Cloud Run stops a request at 60 s (504), so the 504 is seen
FILE_TYPES = {"pdf": "application/pdf", "xlsx": "application/vnd.openxmlformats"}
# Recall totals per filter, from /api/recalls (the index is read-only, so they stay valid). A
# recall Excel file must hold exactly that many rows: run C got a 6.7 KB file for 59,705 recalls
# with HTTP 200 (all threads sharing one SQLite connection). Sizes are no measure: files compress
# well when recalls share their texts.
TOTALS: dict[str, int] = {}


def xlsx_recall_rows(body: bytes) -> int | None:
    """Recall rows in a recall Excel file (its last sheet, without the header row); None if it
    cannot be read. Standard library only: an .xlsx file is a zip of XML sheets."""
    try:
        z = zipfile.ZipFile(io.BytesIO(body))
        sheets = sorted((n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                        key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[1]).group()))
        return len(re.findall(rb"<row ", z.read(sheets[-1]))) - 1 if sheets else None
    except (zipfile.BadZipFile, KeyError, ValueError):
        return None

# Device, company and product code pages seen in search results (kind, entity_id), for run B.
SEEN: list[tuple[str, str]] = []


def _years(span_max: int) -> dict:
    start = random.randint(2015, LAST_YEAR)
    return {"year_from": start, "year_to": min(LAST_YEAR, start + random.randint(0, span_max - 1))}


def finder_filters() -> dict:
    f = _years(3)
    if random.random() < 0.6:
        f["category"] = random.choice(CATEGORIES)
    if random.random() < 0.5:
        f["class"] = random.choice(CLASSES)
    if random.random() < 0.3:
        f["status"] = random.choice(STATUSES)
    return f


def pdf_filters() -> dict:
    return {"class": random.choice(["I", "III"]), **_years(2)}


def _status(r) -> str | None:
    """The API's error status ("too_many", "rate_limited", ...), or None if not JSON."""
    try:
        return r.json().get("status")
    except ValueError:
        return None


class VigilUser(HttpUser):
    """Shared requests and checks. Every response is checked, not only its status code."""
    abstract = True
    wait_time = between(2, 6)                    # a person reading a page (plan: about 4 s)

    def on_start(self):
        if TOKEN:
            self.client.headers["Authorization"] = f"Bearer {TOKEN}"

    # -- helpers -------------------------------------------------------------------------
    @staticmethod
    def _fail(r, why: str):
        r.failure(f"{why}: {r.status_code} {r.text[:120]!r}")

    def _json(self, method: str, path: str, name: str, check, **kw):
        with self.client.request(method, path, name=name, catch_response=True, **kw) as r:
            if r.status_code != 200:
                self._fail(r, "status")
                return None
            try:
                body = r.json()
            except ValueError:
                self._fail(r, "not JSON")
                return None
            problem = check(body)
            if problem:
                self._fail(r, problem)
                return None
            r.success()
            return body

    def _recall_total(self, filters: dict) -> int | None:
        """How many recalls these filters select (/api/recalls), once per filter set."""
        key = "&".join(f"{k}={v}" for k, v in sorted(filters.items()))
        if key not in TOTALS:
            body = self._json("GET", "/api/recalls", "/api/recalls (total for the file check)",
                              lambda b: None if "total" in b else "shape", params=filters)
            if body is None:
                return None
            TOTALS[key] = body["total"]
        return TOTALS[key]

    def _file(self, path: str, name: str, fmt: str, params: dict, timeout: float | None = None):
        # A recall Excel file must hold every recall its filters select: run C got an almost
        # empty file with HTTP 200 (README.md, "Run C"). The total is looked up after the file,
        # so a cold start (run D) still falls on the file itself.
        filters = params
        params = {**params, "format": fmt}
        with self.client.get(path, params=params, name=name, catch_response=True,
                             timeout=timeout) as r:
            if r.status_code == 413 and _status(r) == "too_many":
                r.request_meta["name"] = f"{name} 413 expected"   # over the PDF row limit
                r.success()
            elif r.status_code != 200:
                self._fail(r, "status")
            elif not r.headers.get("Content-Type", "").startswith(FILE_TYPES[fmt]):
                self._fail(r, f"type {r.headers.get('Content-Type')}")
            elif not r.content:
                self._fail(r, "empty file")
            elif path == "/api/export/recalls" and fmt == "xlsx" and self._rows_wrong(r, filters):
                pass                                              # _rows_wrong marked it failed
            else:
                r.success()

    def _rows_wrong(self, r, filters: dict) -> bool:
        want, got = self._recall_total(filters), xlsx_recall_rows(r.content)
        if want is not None and got != want:
            self._fail(r, f"wrong file: {got} recall rows, {want} expected")
            return True
        return False

    # -- the site's requests -------------------------------------------------------------
    def search(self):
        body = self._json("GET", "/api/search", "/api/search",
                          lambda b: None if b.get("hits") and "summary" in b else "no hits",
                          params={"q": random.choice(SEARCHES)})
        for h in (body or {}).get("hits", [])[:5]:
            key = (h["kind"], h["entity_id"])
            if key not in SEEN and len(SEEN) < 200:
                SEEN.append(key)

    def recall_finder(self):
        params = {**finder_filters(), "page": 1 if random.random() < 0.8 else 2}
        self._json("GET", "/api/recalls", "/api/recalls",
                   lambda b: None if isinstance(b.get("rows"), list) and "total" in b else "shape",
                   params=params)

    def small_export(self):
        kind = random.random()
        if kind < 0.35:
            self._file("/api/export/recalls", "/api/export/recalls [pdf]", "pdf", pdf_filters())
        elif kind < 0.7:
            self._file("/api/export/recalls", "/api/export/recalls [xlsx]", "xlsx", finder_filters())
        else:
            fmt = random.choice(["pdf", "xlsx"])
            self._file("/api/export/search", f"/api/export/search [{fmt}]", fmt,
                       {"q": random.choice(SEARCHES)})

    def largest_excel(self, name: str = "/api/export/recalls [xlsx, all]"):
        self._file("/api/export/recalls", name, "xlsx", {}, timeout=LARGE_TIMEOUT)

    def device_page(self):
        if not SEEN:
            self.search()
        if not SEEN:
            return
        kind, entity_id = random.choice(SEEN)
        self._json("GET", f"/api/entity/{kind}/{entity_id}", "/api/entity",
                   lambda b: None if "counts" in b else "shape")

    def answer(self):
        question = random.choice(QUESTIONS)
        entity = None
        if "this device" in question:
            if not SEEN:
                self.search()
            devices = [s for s in SEEN if s[0] == "device"] or SEEN
            if devices:
                kind, entity_id = random.choice(devices)
                entity = {"entity_type": kind, "entity_id": entity_id}
        self._json("POST", "/api/answer", "/api/answer",
                   lambda b: (f"status {b.get('status')}"
                              if b.get("status") in (None, "error", "budget") else None),
                   json={"question": question, "entity": entity})


# -- S1 -----------------------------------------------------------------------------------
class Smoke(VigilUser):
    """S1: every endpoint the runs use, in turn, so 1 visitor for 2 minutes covers them all."""
    wait_time = between(1, 2)

    @task
    def everything(self):
        self._json("GET", "/api/health", "/api/health",
                   lambda b: None if b.get("status") == "ok" else "not ok")
        self.search()
        self.recall_finder()
        self._file("/api/export/recalls", "/api/export/recalls [pdf]", "pdf", pdf_filters())
        self._file("/api/export/recalls", "/api/export/recalls [xlsx]", "xlsx", finder_filters())
        for fmt in ("pdf", "xlsx"):
            self._file("/api/export/search", f"/api/export/search [{fmt}]", fmt,
                       {"q": random.choice(SEARCHES)})
        self.device_page()
        self.answer()


# -- run A --------------------------------------------------------------------------------
class VisitorA(VigilUser):
    """Run A: only what reads the local index (no device pages, answers or all-records files)."""

    @task(50)
    def t_search(self):
        self.search()

    @task(35)
    def t_recall_finder(self):
        self.recall_finder()

    @task(15)
    def t_small_export(self):
        self.small_export()


# -- run B --------------------------------------------------------------------------------
class VisitorB(VigilUser):
    """Run B: the pages that read BigQuery. 10 visitors only (plan: about 10 GB)."""

    @task(50)
    def t_search(self):
        self.search()

    @task(30)
    def t_device_page(self):
        self.device_page()

    @task(20)
    def t_answer(self):
        self.answer()


# -- run C --------------------------------------------------------------------------------
class ExcelBurst(VigilUser):
    """Run C: largest Excel files (no filters) started together: 1 at 0 s, 3 at 120 s, 5 at
    240 s, then 3 at 420 s while 50 VisitorA run (they start at 360 s, see RunCShape)."""
    fixed_count = 1
    wait_time = constant(1)
    PLAN = [(0, 1), (120, 3), (240, 5), (420, 3)]

    def on_start(self):
        super().on_start()
        self.started = time.monotonic()
        self.done = 0

    @task
    def bursts(self):
        if self.done >= len(self.PLAN):
            return
        at, n = self.PLAN[self.done]
        if time.monotonic() - self.started < at:
            return
        self.done += 1
        name = f"/api/export/recalls [xlsx, all] x{n}" + (" + 50 visitors" if at >= 360 else "")
        gevent.joinall([gevent.spawn(self.largest_excel, name) for _ in range(n)])


# -- run D --------------------------------------------------------------------------------
class ColdStart(VigilUser):
    """Run D: one largest Excel file on an idle service (scaled to zero), then stop."""
    wait_time = constant(0)

    @task
    def once(self):
        self.largest_excel("/api/export/recalls [xlsx, all] cold start")
        gevent.sleep(5)              # let Locust write its CSV before it stops (run D's was empty)
        self.environment.runner.quit()


# -- S5 -----------------------------------------------------------------------------------
class RateLimits(VigilUser):
    """S5, locally against the app with its normal limits (files 5 a minute, device pages and
    questions 30 a minute, per visitor). Start it 60 s after any other traffic, then it stops."""
    wait_time = constant(0)

    def _expect(self, path: str, name: str, n: int, allowed: int, **params):
        for i in range(n):
            with self.client.get(path, params=params, catch_response=True,
                                 name=f"{name} ok") as r:
                if i < allowed:
                    if r.status_code == 200:
                        r.success()
                    else:
                        self._fail(r, "expected 200")
                else:
                    r.request_meta["name"] = f"{name} 429 expected"
                    if r.status_code == 429 and _status(r) == "rate_limited":
                        r.success()
                    else:
                        self._fail(r, "expected 429 rate_limited")

    @task
    def limits(self):
        self._expect("/api/export/recalls", "S5 files", 10, 5, format="xlsx", **{"class": "I"})
        body = self.client.get("/api/search", params={"q": "dreamstation"}, name="S5 search").json()
        hit = body["hits"][0]
        self._expect(f"/api/entity/{hit['kind']}/{hit['entity_id']}", "S5 device pages", 35, 30)
        self.environment.runner.quit()


# -- load shapes (only the selected run defines one) --------------------------------------
if RUN == "A":
    class RunAShape(LoadTestShape):
        """+20 visitors every minute up to 200 (10 min), then 200 for 5 min."""
        def tick(self):
            t = self.get_run_time()
            if t >= 900:
                return None
            return min(200, 20 * (int(t // 60) + 1)), 20, [VisitorA]

elif RUN == "C":
    class RunCShape(LoadTestShape):
        """The burst controller alone for 6 min, then with 50 VisitorA until 10 min."""
        def tick(self):
            t = self.get_run_time()
            if t >= 600:
                return None
            if t < 360:
                return 1, 1, [ExcelBurst]
            return 51, 10, [ExcelBurst, VisitorA]
