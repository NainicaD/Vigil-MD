"""The website's API: device search, device pages and the chatbot, over HTTP.

  GET  /api/health                       service, dataset and fingerprints (no BigQuery)
  GET  /api/search?q=<text>&limit=10     search box hits (local index, no BigQuery)
  GET  /api/entity/<kind>/<entity_id>    a device page: device_summary() of one entity; a device's
                                         entity.company names its company page (index, no BigQuery)
  GET  /api/pma/<number>                 a PMA page: the approval, supplements, devices (index)
  POST /api/answer                       {"question": "...", "entity": null | {...},
                                          "context": null | {...}} -> an answer
  POST /api/auth/register, /api/auth/login, GET /api/auth/me   user accounts (api/auth.py)
  POST /api/auth/reset, /api/auth/recovery-code, /api/auth/password   recovery code, new password
  GET  /api/history?limit=20             the logged-in user's questions, device pages, searches
  POST /api/history/searches             {"query": "..."}: a search the user opened a result of
  DELETE /api/history                    deletes all of the logged-in user's history
  DELETE /api/auth/me                    {"password"}: deletes the account and its history

Contract: the front-end handover (draft API, section 2). Responses never carry SQL or query
parameters: "sources" are trimmed to the query name and tables. Errors are JSON with a status
(budget, error, bad request), never a traceback. Questions are not written to the logs: each answer
writes one monitoring event with numbers and labels only (api/events.py). For a logged-in user
only, each question with its answer, each device page and each search they opened a result of is
saved to their own history (api/history.py); nothing is kept for visitors who are not logged in.

Startup: the server loads the chatbot (router, search index, BigQuery client) and runs one
search and one routing before it accepts requests, so no visitor waits for that; Cloud Run's
default startup check waits for it. VIGIL_WARM_UP=0 skips it. BigQuery results are cached
until their tables change (VIGIL_RESULT_CACHE entries, default 2000; 0 turns it off).

When VIGIL_WEB_DIST names the front end's build folder (dist/), the site is served from "/"
too, so one container serves both. VIGIL_CORS_ORIGINS (comma-separated) allows a dev server
such as http://localhost:5173.

Run (from Model-Development/chatbot/):
  VIGIL_BQ_DATASET=vigil_md_dev uvicorn api.app:app --port 8000
"""
from __future__ import annotations

import collections
import contextlib
import datetime as dt
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from answer import intents
from device_search import search as search_mod
from answer import pipeline
from answer import suggestions
from api import events
from answer import templates
from api import export
from export import data as export_data
from api import auth
from api import history as hist
from api import watchlist as watch
from query_layer import backend as ql_backend
from query_layer import config
from query_layer import summary
from query_router import guardrails

MAX_QUESTION_CHARS = 1000
MAX_QUERY_CHARS = 200
MAX_PMA_HITS = 5            # PMAs shown with a search's results
HIT_FIELDS = ("id", "kind", "entity_id", "title", "subtitle", "reports", "deaths", "injuries",
              "product_codes", "recalls", "enforcement", "open_recalls")
# Per client: questions and device pages read BigQuery, so they are limited; search is local
# but still costs CPU against a small instance cap, so it has its own, looser limit.
RATE_LIMIT = int(os.environ.get("VIGIL_RATE_LIMIT_PER_MINUTE", "30"))
SEARCH_RATE_LIMIT = int(os.environ.get("VIGIL_SEARCH_RATE_LIMIT_PER_MINUTE", "60"))
RESULT_CACHE = int(os.environ.get("VIGIL_RESULT_CACHE", "2000"))
WARM_UP = os.environ.get("VIGIL_WARM_UP", "1") != "0"
# The docs page lists the export routes, so it stays off unless a deployment asks for it.
DOCS = os.environ.get("VIGIL_ENABLE_DOCS", "0") == "1"


def warm_up(open_bot, sink=events.stdout_sink) -> dict:
    """Loads the chatbot and touches each part once; returns (and logs) the step times in s.
    No BigQuery query runs (a search and a routing are local)."""
    times, t = {}, time.perf_counter()
    bot = open_bot()
    times["open"] = time.perf_counter() - t
    t = time.perf_counter()
    bot.index.search("dreamstation")
    times["search"] = time.perf_counter() - t
    t = time.perf_counter()
    bot.router.classify("How many deaths has the DreamStation had?")
    times["route"] = time.perf_counter() - t
    t = time.perf_counter()
    # built on first use otherwise: several seconds on the first "not found" answer
    suggestions.starters(bot.index, bot.router)
    times["starters"] = time.perf_counter() - t
    times = {k: round(v, 2) for k, v in times.items()}
    sink({"event": "startup", "seconds": times})
    return times


def page_company(index, entity_id: str) -> dict | None:
    """{"entity_id", "title"} of a device's company page, for the assistant's watchlist offer:
    the index's manufacturer entry of the device's company (manufacturer ids are the company's
    normalized name). None when the company has no page or the index can't say."""
    get = getattr(index, "get", None)
    if get is None:
        return None
    try:
        device = get(f"device|{entity_id}")
        company = get(f"manufacturer|{device.company_norm}") if device and device.company_norm else None
    except Exception:  # pylint: disable=broad-except
        logging.exception("company lookup failed")      # the page works without it
        return None
    return {"entity_id": company.entity_id, "title": company.title} if company else None


def public(obj):
    """Removes SQL and parameters: every "sources" list becomes [{query, tables}]."""
    if isinstance(obj, dict):
        return {k: ([{"query": s.get("query"), "tables": list(s.get("tables") or [])}
                     for s in v] if k == "sources" and isinstance(v, list) else public(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [public(x) for x in obj]
    return obj


class EntityKey(BaseModel):
    entity_type: str
    entity_id: str = Field(min_length=1, max_length=200)


class AnswerContext(BaseModel):
    """The previous turn, sent by the browser (short-term memory, one turn back). Never logged
    or stored: only answer() reads it, and the event records only which rule used it."""
    previous_question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    previous_status: str = Field(min_length=1, max_length=40)
    entity: EntityKey | None = None


STARTERS_CACHE_MAX = 2000      # /api/suggestions results kept (device pages); then cleared


class AnswerRequest(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    entity: EntityKey | None = None
    context: AnswerContext | None = None        # optional: omitted = answered on its own
    # The entity's title as the site showed it; only kept in the user's history.
    about: str | None = Field(default=None, max_length=300)
    # The question was one of the suggested ones (a click): counted in the monitoring event.
    suggested: bool = False


class SearchRecord(BaseModel):
    query: str = Field(min_length=2, max_length=MAX_QUERY_CHARS)


def published_version(model_dir: Path = pipeline.DEFAULT_MODEL_DIR,
                      field: str = "version") -> str | None:
    """The Artifact Registry version the router came from (manifest.json, written by
    query_router.publish), or None for a model trained at build time or on a laptop.
    field="approved_model_version": the MLflow version it was approved as."""
    try:
        value = json.loads((Path(model_dir) / "manifest.json").read_text())[field]
    except (OSError, ValueError, KeyError):
        return None
    return None if value is None else str(value)


class RateLimiter:
    """At most `per_minute` calls per client in any 60-second window (in memory, per process)."""

    def __init__(self, per_minute: int, clock=time.monotonic):
        self.per_minute, self.clock = per_minute, clock
        self.calls: dict[str, collections.deque] = collections.defaultdict(collections.deque)
        self.lock = threading.Lock()

    def allow(self, client: str) -> bool:
        now = self.clock()
        with self.lock:
            q = self.calls[client]
            while q and now - q[0] >= 60:
                q.popleft()
            if len(q) >= self.per_minute:
                return False
            q.append(now)
            return True


def create_app(bot: pipeline.Chatbot | None = None, dataset: str | None = None,
               web_dist: str | None = None, rate_limit: int = RATE_LIMIT,
               event_sink=events.stdout_sink,
               search_rate_limit: int = SEARCH_RATE_LIMIT,
               user_db: str | None = None, jwt_secret: str | None = None,
               auth_rounds: int = auth.BCRYPT_ROUNDS,
               auth_limits: auth.AuthLimits | None = None) -> FastAPI:
    """Builds the app. Tests pass a Chatbot with fakes (and a list's append as event_sink);
    the server opens the real one. Accounts: VIGIL_USER_BUCKET (Cloud Storage, online) unless
    user_db is given, else user_db or VIGIL_USER_DB (SQLite, default in memory); jwt_secret or
    VIGIL_JWT_SECRET; auth_limits or the VIGIL_AUTH_* settings (api/auth.py). Online without a
    secret, accounts are switched off (503) and the rest of the site works as usual."""
    dataset = dataset or config.DATASET
    state = {"bot": bot}
    limiter = RateLimiter(rate_limit)
    search_limiter = RateLimiter(search_rate_limit)
    model_version = published_version()
    approved_version = published_version(field="approved_model_version")

    def chatbot() -> pipeline.Chatbot:
        if state["bot"] is None:
            state["bot"] = pipeline.Chatbot.open(dataset, cache_size=RESULT_CACHE)
        return state["bot"]

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        if state["bot"] is None and WARM_UP:   # the server; tests pass their own bot
            warm_up(chatbot, event_sink)
        yield

    app = FastAPI(title="Vigil MD API", redoc_url=None, lifespan=lifespan,
                  docs_url="/api/docs" if DOCS else None,
                  openapi_url="/api/openapi.json" if DOCS else None)

    origins = [o.strip() for o in os.environ.get("VIGIL_CORS_ORIGINS", "").split(",") if o.strip()]
    if origins:
        from fastapi.middleware.cors import CORSMiddleware  # pylint: disable=import-outside-toplevel
        app.add_middleware(CORSMiddleware, allow_origins=origins,
                           allow_methods=["GET", "POST", "DELETE"],
                           allow_headers=["Content-Type", "Authorization"])

    def limited(request: Request) -> None:
        if not limiter.allow(auth.client_address(request)):
            raise HTTPException(status_code=429, detail={
                "status": "rate_limited", "text": "Too many questions in a minute. Please wait "
                                                  "a moment and try again."})

    def limited_search(request: Request) -> None:
        # Separate budget from limited(): a search box fires many requests while the visitor
        # types, and those must not use up the allowance for questions and device pages.
        if not search_limiter.allow(auth.client_address(request)):
            raise HTTPException(status_code=429, detail={
                "status": "rate_limited", "text": "Too many searches in a minute. Please wait "
                                                  "a moment and try again."})

    @app.exception_handler(HTTPException)
    async def http_error(_, exc: HTTPException):
        kind = "unauthorized" if exc.status_code == 401 else "bad_request"
        body = exc.detail if isinstance(exc.detail, dict) else {"status": kind,
                                                                "text": str(exc.detail)}
        return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)

    secret = jwt_secret or os.environ.get("VIGIL_JWT_SECRET")
    bucket = os.environ.get("VIGIL_USER_BUCKET", "").strip()
    online = user_db is None and bool(bucket)
    accounts = True
    if not secret and online:
        # Each instance would sign with its own random key, and every restart would make a new
        # one: users would be logged out at random. Switch accounts off and say so.
        logging.error("VIGIL_JWT_SECRET is not set although VIGIL_USER_BUCKET is: user accounts "
                      "are switched off (set the secret, e.g. --set-secrets "
                      "VIGIL_JWT_SECRET=vigil-jwt-secret:latest)")
        accounts = False
    elif not secret:
        # A laptop or a test: tokens stop working at every restart, which is fine there.
        logging.warning("VIGIL_JWT_SECRET is not set: using a random key for this process")
        secret = secrets.token_urlsafe(32)
    history = watchlists = None
    guard = hist.WriteGuard()     # a late history write never undoes a delete (api/history.py)
    if accounts:
        if online:
            store, history = auth.GcsUserStore(bucket), hist.GcsHistory(bucket)
            watchlists = watch.GcsWatchlist(bucket)
        else:
            path = user_db or os.environ.get("VIGIL_USER_DB", ":memory:")
            store, history = auth.UserStore(path), hist.SqliteHistory(path)
            watchlists = watch.SqliteWatchlist(path)

        def delete_user_data(uid: str) -> None:     # before the account itself is deleted
            guard.delete(uid, lambda: history.delete_all(uid))
            watchlists.delete(uid)
        auth_router, current_user = auth.create_router(store, secret, rounds=auth_rounds,
                                                       limits=auth_limits,
                                                       on_delete=delete_user_data)
        who = auth.optional_identity(secret)
    else:
        store = None
        auth_router, current_user = auth.disabled_router()

        def who() -> auth.Identity | None:   # nobody is logged in while accounts are off
            return None
    app.include_router(auth_router)

    def remember(background: BackgroundTasks, user: auth.Identity | auth.UserPublic | None,
                 kind: str, record: dict) -> None:
        """Adds a history entry, under the account's uid, after the reply is sent. A failure is
        logged, never shown: history must not break the page or the answer. An Identity (from a
        token on a route anyone may use) is checked first: nothing is saved for a deleted
        account. An account from before uids existed gets no history."""
        if user is None or not user.uid or history is None:
            return
        ticket = guard.ticket(user.uid)      # now, while the request runs: before any later delete

        def add():
            if isinstance(user, auth.Identity) and not auth.account_matches(store, user):
                return
            history.add(user.uid, kind, {**record, "created_at": hist.now_iso()})

        def write():
            try:
                guard.write(user.uid, ticket, add)
            except Exception:  # pylint: disable=broad-except
                logging.warning("could not save %s history", kind, exc_info=True)
        background.add_task(write)

    @app.get("/api/health")
    def health():
        bot_ = chatbot()
        meta = getattr(bot_.index, "meta", {})
        return {"status": "ok", "dataset": dataset,
                "rules_fingerprint": guardrails.rules_fingerprint(),
                "template_fingerprint": templates.templates_fingerprint(),
                "intents_fingerprint": intents.intents_fingerprint(),
                "index_built": meta.get("built_at"), "index_version": meta.get("index_version"),
                "pma_numbers": meta.get("pma_numbers"),
                "pma_source_modified": meta.get("pma_source_modified"),
                "model_version": model_version, "accounts": accounts}

    starters_cache: dict = {}

    @app.get("/api/suggestions")
    def suggested(request: Request,
                  entity_type: str | None = Query(None, max_length=20),
                  entity_id: str | None = Query(None, min_length=1, max_length=200)):
        """Starter questions: one per kind the assistant answers, or, for a device page's entry,
        questions about it. Built from the search index and checked by the router (no
        BigQuery); kept per entry for the life of the process (they change with the index)."""
        limited_search(request)
        bot_ = chatbot()
        if entity_type is not None and entity_type not in config.ENTITY_TYPES:
            raise HTTPException(status_code=404, detail={"status": "not_found", "text": "Unknown kind."})
        key = (entity_type, entity_id) if entity_type and entity_id else None
        cache_key = (key, dt.date.today())           # starters name last year: new each day
        cached = starters_cache.get(cache_key)
        if cached is None:
            title = None
            if key:
                hit = bot_.index.get(f"{key[0]}|{key[1]}") if hasattr(bot_.index, "get") else None
                if hit is None:
                    raise HTTPException(status_code=404, detail={"status": "not_found", "text": "Unknown entry."})
                title = hit.title if key[0] != "product_code" else f"product code {key[1]}"
            cached = suggestions.starters(bot_.index, bot_.router, entity=key, title=title)
            if len(starters_cache) >= STARTERS_CACHE_MAX:   # device pages: keep memory bounded
                starters_cache.clear()
            starters_cache[cache_key] = cached
        return {"suggestions": cached}

    @app.get("/api/search")
    def search(request: Request,
               q: str = Query(min_length=2, max_length=MAX_QUERY_CHARS),
               limit: int = Query(10, ge=1, le=25)):
        limited_search(request)
        index = chatbot().index
        # a PMA number is answered by the PMA list alone: the fuzzy search finds unrelated devices
        hits = [] if search_mod.DeviceIndex.pma_number(q) else index.search(q, limit=limit)
        if hasattr(index, "open_recalls"):          # the "Recall still going on" tag
            hits = index.open_recalls(hits)
        return {"query": q, "hits": [{k: getattr(h, k) for k in HIT_FIELDS} for h in hits],
                "summary": index.source_summary(hits),      # per FDA source, each record once
                # FDA premarket approvals (PMA) matching the words or the number; [] for an
                # index without PMA data
                "pma": index.search_pma(q, limit=MAX_PMA_HITS) if hasattr(index, "search_pma") else []}

    @app.get("/api/pma/{number}")
    def pma(number: str, request: Request):
        """One PMA from the search index (no BigQuery): the approval, its supplements and the
        site devices whose GUDID records cite it."""
        limited_search(request)
        index = chatbot().index
        record = (index.pma_record(number) if len(number) <= 20 and hasattr(index, "pma_record")
                  else None)
        if record is None:
            raise HTTPException(status_code=404, detail={
                "status": "not_found", "text": "This PMA number is not in the FDA PMA data we hold."})
        return record

    def source_summary(bot_, page, kind, entity_id):
        """The page's count per FDA source; None if the index cannot say (a test fake)."""
        if not hasattr(getattr(bot_.index, "con", None), "execute"):
            return None
        shown = page.get("recalls") or {}
        numbers = ([r.get("recall_number") for r in shown.get("shown", [])]
                   if shown.get("total", 0) <= len(shown.get("shown", [])) else None)
        return export_data.page_source_summary(page, bot_.index, kind, entity_id, numbers)

    @app.get("/api/entity/{kind}/{entity_id:path}")
    def entity(kind: str, entity_id: str, request: Request, background: BackgroundTasks,
               username: auth.Identity | None = Depends(who)):
        if kind not in config.ENTITY_TYPES:
            raise HTTPException(status_code=404, detail={
                "status": "not_found", "text": f"Unknown kind {kind!r}."})
        limited(request)
        bot_ = chatbot()
        budget = (ql_backend.Budget() if bot_.max_gb is None
                  else ql_backend.Budget(max_gb=bot_.max_gb))
        try:
            page = summary.device_summary(bot_.backend, kind, entity_id, budget,
                                          names=getattr(bot_.index, "titles", None),
                                          premarket=True)
        except ql_backend.QueryBudgetExceeded:
            raise HTTPException(status_code=413, detail={"status": "budget",
                                                         "text": templates.BUDGET}) from None
        except pipeline.DATA_ERRORS:
            logging.exception("device page failed")
            raise HTTPException(status_code=503, detail={"status": "error",
                                                         "text": templates.SERVICE_DOWN}) from None
        page["source_summary"] = source_summary(bot_, page, kind, entity_id)
        page = public(page)
        info = page.get("entity") or {}
        if kind == "device" and info and info.get("found", True):
            company = page_company(bot_.index, entity_id)
            if company:
                info["company"] = company
        if info.get("found", True):
            remember(background, username, "views", {
                "kind": kind, "entity_id": entity_id, "title": info.get("title"),
                "subtitle": info.get("subtitle")})
        return page

    def entity_key(key: EntityKey | None) -> tuple[str, str] | None:
        if key is None:
            return None
        if key.entity_type not in config.ENTITY_TYPES:
            raise HTTPException(status_code=422, detail={
                "status": "bad_request", "text": "Unknown entity_type."})
        return (key.entity_type, key.entity_id)

    @app.post("/api/answer")
    def answer(body: AnswerRequest, request: Request, background: BackgroundTasks,
               username: auth.Identity | None = Depends(who)):
        limited(request)
        entity = entity_key(body.entity)
        context = None
        if body.context:
            context = {"previous_question": body.context.previous_question,
                       "previous_status": body.context.previous_status,
                       "entity": entity_key(body.context.entity)}
        bot_ = chatbot()
        started, out = time.perf_counter(), None
        try:
            out = bot_.answer(body.question, entity=entity, context=context)
        finally:                             # also when answer() raised: status "exception"
            events.emit(event_sink, out=out, question=body.question,
                        latency_ms=(time.perf_counter() - started) * 1000,
                        model_version=model_version, approved_model_version=approved_version,
                        dataset=dataset,
                        entity_given=entity is not None, suggested=body.suggested,
                        trace=events.trace_id(request.headers),
                        status=None if out is not None else "exception")
        out.pop("question", None)            # the client sent it; nothing personal echoed back
        out.pop(pipeline.ROUTER_SIGNALS, None)   # monitoring only (in the event above)
        out = public(out)
        remember(background, username, "chat", {
            "question": body.question,
            "entity": body.entity.model_dump() if body.entity else None,
            "about": body.about, "answer": out})
        return out

    @app.get("/api/history")
    def my_history(request: Request, limit: int = Query(20, ge=1, le=hist.MAX_ITEMS),
                   user: auth.UserPublic = Depends(current_user)):
        limited(request)
        try:
            return {kind: history.recent(user.uid, kind, limit) for kind in hist.KINDS}
        except Exception:  # pylint: disable=broad-except
            logging.exception("history read failed")
            raise HTTPException(status_code=503, detail={
                "status": "error", "text": "Your history can't be loaded right now. "
                                           "Please try again."}) from None

    @app.post("/api/history/searches", status_code=204)
    def record_search(body: SearchRecord, request: Request, background: BackgroundTasks,
                      user: auth.UserPublic = Depends(current_user)):
        limited(request)
        remember(background, user, "searches", {"query": body.query.strip()})
        return Response(status_code=204)

    @app.delete("/api/history", status_code=204)
    def delete_history(request: Request, user: auth.UserPublic = Depends(current_user)):
        """Deletes all of the user's history (questions, device pages, searches)."""
        limited(request)
        try:
            guard.delete(user.uid, lambda: history.delete_all(user.uid))
        except Exception:  # pylint: disable=broad-except
            logging.exception("history delete failed")
            raise HTTPException(status_code=503, detail={
                "status": "error", "text": "Your history can't be deleted right now. "
                                           "Please try again."}) from None
        return Response(status_code=204)

    app.include_router(export.make_router(chatbot, RateLimiter))   # recall finder + exports
    if watchlists is not None:
        app.include_router(watch.make_router(
            watchlists, lambda: chatbot().index, current_user, limited, secret,
            os.environ.get("VIGIL_PUBLIC_URL", "http://localhost:5173").rstrip("/")))

    dist = web_dist or os.environ.get("VIGIL_WEB_DIST")
    if dist and Path(dist).is_dir():
        add_site(app, Path(dist))
    return app


def add_site(app: FastAPI, dist: Path) -> None:
    """Serves the front end's build from "/". The site is a single-page app: a path such as
    /device/device/dev:... is not a file, so any path that is not a file in dist/ gets
    index.html and the page's own router shows it (opening a shared link or reloading works).
    Unknown /api/... paths stay JSON 404s, and nothing outside dist/ can be read."""
    from fastapi.responses import FileResponse  # pylint: disable=import-outside-toplevel
    root = dist.resolve()
    index = root / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def site(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail={"status": "not_found",
                                                         "text": "Not found."})
        target = (root / path).resolve()
        if path and target.is_file() and target.is_relative_to(root):
            return FileResponse(target)
        return FileResponse(index)


app = create_app()
