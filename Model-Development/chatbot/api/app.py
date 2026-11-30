"""The website's API: device search, device pages and the chatbot, over HTTP.

  GET  /api/health                       service, dataset and fingerprints (no BigQuery)
  GET  /api/search?q=<text>&limit=10     search box hits (local index, no BigQuery)
  GET  /api/entity/<kind>/<entity_id>    a device page: device_summary() of one entity
  POST /api/answer                       {"question": "...", "entity": null | {...}} -> an answer
  POST /api/auth/register, /api/auth/login, GET /api/auth/me   user accounts (api/auth.py)
  GET  /api/history?limit=20             the logged-in user's questions, device pages, searches
  POST /api/history/searches             {"query": "..."}: a search the user opened a result of

Contract: the front-end handover (draft API, section 2). Responses never carry SQL or query
parameters: "sources" are trimmed to the query name and tables. Errors are JSON with a status
(budget, error, bad request), never a traceback. Questions are not written to the logs. For a
logged-in user only, each question with its answer, each device page and each search they
opened a result of is saved to their own history (api/history.py); nothing is kept for
visitors who are not logged in.

When VIGIL_WEB_DIST names the front end's build folder (dist/), the site is served from "/"
too, so one container serves both. VIGIL_CORS_ORIGINS (comma-separated) allows a dev server
such as http://localhost:5173.

Run (from Model-Development/chatbot/):
  VIGIL_BQ_DATASET=vigil_md_dev uvicorn api.app:app --port 8000
"""
from __future__ import annotations

import collections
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

from answer import pipeline
from answer import templates
from api import auth
from api import history as hist
from query_layer import backend as ql_backend
from query_layer import config
from query_layer import summary
from query_router import guardrails

MAX_QUESTION_CHARS = 1000
MAX_QUERY_CHARS = 200
HIT_FIELDS = ("id", "kind", "entity_id", "title", "subtitle", "reports", "deaths", "injuries",
              "product_codes")
# Per client: questions and device pages read BigQuery, so they are limited; search is local.
RATE_LIMIT = int(os.environ.get("VIGIL_RATE_LIMIT_PER_MINUTE", "30"))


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


class AnswerRequest(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    entity: EntityKey | None = None
    # The entity's title as the site showed it; only kept in the user's history.
    about: str | None = Field(default=None, max_length=300)


class SearchRecord(BaseModel):
    query: str = Field(min_length=2, max_length=MAX_QUERY_CHARS)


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
               user_db: str | None = None, jwt_secret: str | None = None,
               auth_rounds: int = auth.BCRYPT_ROUNDS) -> FastAPI:
    """Builds the app. Tests pass a Chatbot with fakes; the server opens the real one.
    Accounts: VIGIL_USER_BUCKET (Cloud Storage, online) unless user_db is given, else
    user_db or VIGIL_USER_DB (SQLite, default in memory); jwt_secret or VIGIL_JWT_SECRET."""
    dataset = dataset or config.DATASET
    state = {"bot": bot}
    limiter = RateLimiter(rate_limit)
    model_version = published_version()
    app = FastAPI(title="Vigil MD API", docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json")

    origins = [o.strip() for o in os.environ.get("VIGIL_CORS_ORIGINS", "").split(",") if o.strip()]
    if origins:
        from fastapi.middleware.cors import CORSMiddleware  # pylint: disable=import-outside-toplevel
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                           allow_headers=["Content-Type", "Authorization"])

    def chatbot() -> pipeline.Chatbot:
        if state["bot"] is None:
            state["bot"] = pipeline.Chatbot.open(dataset)
        return state["bot"]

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

    @app.exception_handler(HTTPException)
    async def http_error(_, exc: HTTPException):
        kind = "unauthorized" if exc.status_code == 401 else "bad_request"
        body = exc.detail if isinstance(exc.detail, dict) else {"status": kind,
                                                                "text": str(exc.detail)}
        return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)

    secret = jwt_secret or os.environ.get("VIGIL_JWT_SECRET")
    if not secret:
        # Tokens then stop working at every restart and differ between instances.
        logging.warning("VIGIL_JWT_SECRET is not set: using a random key for this process")
        secret = secrets.token_urlsafe(32)
    bucket = os.environ.get("VIGIL_USER_BUCKET", "").strip()
    if user_db is None and bucket:
        store, history = auth.GcsUserStore(bucket), hist.GcsHistory(bucket)
    else:
        path = user_db or os.environ.get("VIGIL_USER_DB", ":memory:")
        store, history = auth.UserStore(path), hist.SqliteHistory(path)
    auth_router, current_user = auth.create_router(store, secret, rounds=auth_rounds,
                                                   limited=limited)
    app.include_router(auth_router)
    who = auth.optional_username(secret)

    def remember(background: BackgroundTasks, username: str | None, kind: str,
                 record: dict) -> None:
        """Adds a history entry after the reply is sent. A failure is logged, never shown:
        history must not break the page or the answer."""
        if not username:
            return

        def write():
            try:
                history.add(username, kind, {**record, "created_at": hist.now_iso()})
            except Exception:  # pylint: disable=broad-except
                logging.warning("could not save %s history", kind, exc_info=True)
        background.add_task(write)

    @app.get("/api/health")
    def health():
        bot_ = chatbot()
        return {"status": "ok", "dataset": dataset,
                "rules_fingerprint": guardrails.rules_fingerprint(),
                "template_fingerprint": templates.templates_fingerprint(),
                "index_built": getattr(bot_.index, "meta", {}).get("built_at"),
                "model_version": model_version}

    @app.get("/api/search")
    def search(q: str = Query(min_length=2, max_length=MAX_QUERY_CHARS),
               limit: int = Query(10, ge=1, le=25)):
        hits = chatbot().index.search(q, limit=limit)
        return {"query": q, "hits": [{k: getattr(h, k) for k in HIT_FIELDS} for h in hits]}

    @app.get("/api/entity/{kind}/{entity_id:path}")
    def entity(kind: str, entity_id: str, request: Request, background: BackgroundTasks,
               username: str | None = Depends(who)):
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
        page = public(page)
        info = page.get("entity") or {}
        if info.get("found", True):
            remember(background, username, "views", {
                "kind": kind, "entity_id": entity_id, "title": info.get("title"),
                "subtitle": info.get("subtitle")})
        return page

    @app.post("/api/answer")
    def answer(body: AnswerRequest, request: Request, background: BackgroundTasks,
               username: str | None = Depends(who)):
        limited(request)
        entity = None
        if body.entity:
            if body.entity.entity_type not in config.ENTITY_TYPES:
                raise HTTPException(status_code=422, detail={
                    "status": "bad_request", "text": "Unknown entity_type."})
            entity = (body.entity.entity_type, body.entity.entity_id)
        out = chatbot().answer(body.question, entity=entity)
        out.pop("question", None)            # the client sent it; nothing personal echoed back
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
            return {kind: history.recent(user.username, kind, limit) for kind in hist.KINDS}
        except Exception:  # pylint: disable=broad-except
            logging.exception("history read failed")
            raise HTTPException(status_code=503, detail={
                "status": "error", "text": "Your history can't be loaded right now. "
                                           "Please try again."}) from None

    @app.post("/api/history/searches", status_code=204)
    def record_search(body: SearchRecord, background: BackgroundTasks,
                      user: auth.UserPublic = Depends(current_user)):
        remember(background, user.username, "searches", {"query": body.query.strip()})
        return Response(status_code=204)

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
