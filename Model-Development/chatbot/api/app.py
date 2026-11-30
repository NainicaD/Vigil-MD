"""The website's API: device search, device pages and the chatbot, over HTTP.

  GET  /api/health                       service, dataset and fingerprints (no BigQuery)
  GET  /api/search?q=<text>&limit=10     search box hits (local index, no BigQuery)
  GET  /api/entity/<kind>/<entity_id>    a device page: device_summary() of one entity
  POST /api/answer                       {"question": "...", "entity": null | {...},
                                          "context": null | {...}} -> an answer

Contract: the front-end handover (draft API, section 2). Responses never carry SQL or query
parameters: "sources" are trimmed to the query name and tables. Errors are JSON with a status
(budget, error, bad request), never a traceback. Questions are not logged: each answer writes
one monitoring event with numbers and labels only (api/events.py).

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
import json
import logging
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from answer import pipeline
from api import events
from answer import templates
from api import export
from export import data as export_data
from query_layer import backend as ql_backend
from query_layer import config
from query_layer import summary
from query_router import guardrails

MAX_QUESTION_CHARS = 1000
MAX_QUERY_CHARS = 200
HIT_FIELDS = ("id", "kind", "entity_id", "title", "subtitle", "reports", "deaths", "injuries",
              "product_codes", "recalls", "enforcement")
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
    times = {k: round(v, 2) for k, v in times.items()}
    sink({"event": "startup", "seconds": times})
    return times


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


class AnswerRequest(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    entity: EntityKey | None = None
    context: AnswerContext | None = None        # optional: omitted = answered on its own


def published_version(model_dir: Path = pipeline.DEFAULT_MODEL_DIR) -> str | None:
    """The Artifact Registry version the router came from (manifest.json, written by
    query_router.publish), or None for a model trained at build time or on a laptop."""
    try:
        return json.loads((Path(model_dir) / "manifest.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        return None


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
               search_rate_limit: int = SEARCH_RATE_LIMIT) -> FastAPI:
    """Builds the app. Tests pass a Chatbot with fakes (and a list's append as event_sink);
    the server opens the real one."""
    dataset = dataset or config.DATASET
    state = {"bot": bot}
    limiter = RateLimiter(rate_limit)
    search_limiter = RateLimiter(search_rate_limit)
    model_version = published_version()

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
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                           allow_headers=["Content-Type"])

    def limited(request: Request) -> None:
        # Behind Cloud Run's proxy this is the visitor's address only because uvicorn trusts
        # the proxy's X-Forwarded-For (--forwarded-allow-ips in the Dockerfile). A visitor can
        # send a false header to get a fresh limit; the per-question cost cap and the daily
        # BigQuery quota still bound the cost.
        client = request.client.host if request.client else "unknown"
        if not limiter.allow(client):
            raise HTTPException(status_code=429, detail={
                "status": "rate_limited", "text": "Too many questions in a minute. Please wait "
                                                  "a moment and try again."})

    def limited_search(request: Request) -> None:
        # Separate budget from limited(): a search box fires many requests while the visitor
        # types, and those must not use up the allowance for questions and device pages.
        client = request.client.host if request.client else "unknown"
        if not search_limiter.allow(client):
            raise HTTPException(status_code=429, detail={
                "status": "rate_limited", "text": "Too many searches in a minute. Please wait "
                                                  "a moment and try again."})

    @app.exception_handler(HTTPException)
    async def http_error(_, exc: HTTPException):
        body = exc.detail if isinstance(exc.detail, dict) else {"status": "bad_request",
                                                                "text": str(exc.detail)}
        return JSONResponse(status_code=exc.status_code, content=body)

    @app.get("/api/health")
    def health():
        bot_ = chatbot()
        return {"status": "ok", "dataset": dataset,
                "rules_fingerprint": guardrails.rules_fingerprint(),
                "template_fingerprint": templates.templates_fingerprint(),
                "index_built": getattr(bot_.index, "meta", {}).get("built_at"),
                "model_version": model_version}

    @app.get("/api/search")
    def search(request: Request,
               q: str = Query(min_length=2, max_length=MAX_QUERY_CHARS),
               limit: int = Query(10, ge=1, le=25)):
        limited_search(request)
        index = chatbot().index
        hits = index.search(q, limit=limit)
        return {"query": q, "hits": [{k: getattr(h, k) for k in HIT_FIELDS} for h in hits],
                "summary": index.source_summary(hits)}      # per FDA source, each record once

    def source_summary(bot_, page, kind, entity_id):
        """The page's count per FDA source; None if the index cannot say (a test fake)."""
        if not hasattr(getattr(bot_.index, "con", None), "execute"):
            return None
        shown = page.get("recalls") or {}
        numbers = ([r.get("recall_number") for r in shown.get("shown", [])]
                   if shown.get("total", 0) <= len(shown.get("shown", [])) else None)
        return export_data.page_source_summary(page, bot_.index, kind, entity_id, numbers)

    @app.get("/api/entity/{kind}/{entity_id:path}")
    def entity(kind: str, entity_id: str, request: Request):
        if kind not in config.ENTITY_TYPES:
            raise HTTPException(status_code=404, detail={
                "status": "not_found", "text": f"Unknown kind {kind!r}."})
        limited(request)
        bot_ = chatbot()
        budget = (ql_backend.Budget() if bot_.max_gb is None
                  else ql_backend.Budget(max_gb=bot_.max_gb))
        try:
            page = summary.device_summary(bot_.backend, kind, entity_id, budget)
        except ql_backend.QueryBudgetExceeded:
            raise HTTPException(status_code=413, detail={"status": "budget",
                                                         "text": templates.BUDGET}) from None
        except pipeline.DATA_ERRORS:
            logging.exception("device page failed")
            raise HTTPException(status_code=503, detail={"status": "error",
                                                         "text": templates.SERVICE_DOWN}) from None
        page["source_summary"] = source_summary(bot_, page, kind, entity_id)
        return public(page)

    def entity_key(key: EntityKey | None) -> tuple[str, str] | None:
        if key is None:
            return None
        if key.entity_type not in config.ENTITY_TYPES:
            raise HTTPException(status_code=422, detail={
                "status": "bad_request", "text": "Unknown entity_type."})
        return (key.entity_type, key.entity_id)

    @app.post("/api/answer")
    def answer(body: AnswerRequest, request: Request):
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
                        model_version=model_version, dataset=dataset,
                        entity_given=entity is not None,
                        trace=events.trace_id(request.headers),
                        status=None if out is not None else "exception")
        out.pop("question", None)            # the client sent it; nothing personal echoed back
        out.pop(pipeline.ROUTER_SIGNALS, None)   # monitoring only (in the event above)
        return public(out)

    app.include_router(export.make_router(chatbot, RateLimiter))   # recall finder + exports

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
