"""Tests for api/app.py: the website's HTTP API, with the chatbot's fakes (no network, no cost)."""
import json

import pytest
from fastapi.testclient import TestClient

from answer import templates
from api import app as api
from device_search import search
from query_router import guardrails
from tests import test_answer
from tests import test_query_layer

DEV = test_answer.DEV


class FakeSearchIndex(test_answer.FakeIndex):
    """FakeIndex plus search() and meta, as DeviceIndex has."""
    meta = {"built_at": "2026-11-09T06:00:00", "index_version": "6", "pma_numbers": "1755",
            "pma_source_modified": "2026-12-13T05:00:00+00:00"}

    def search(self, text, limit=10):
        del text
        return [test_answer.hit()][:limit]

    def source_summary(self, hits):
        return {"results": len(hits), "maude": [], "recalls": None, "enforcement": None}


def client(labels=("counts",), rows=None, fake=None, rate_limit=30, resolution=None,
           event_sink=lambda event: None, search_rate_limit=60):
    bot, fake_bq, _ = test_answer.make_bot(list(labels), resolution=resolution, rows=rows,
                                           client=fake)
    bot.index = FakeSearchIndex(
        resolution or search.Resolution("resolved", [test_answer.hit()], "dreamstation"))
    return TestClient(api.create_app(bot=bot, dataset="vigil_md_test", rate_limit=rate_limit,
                                     event_sink=event_sink,
                                     search_rate_limit=search_rate_limit)), fake_bq


def test_health_reports_fingerprints_and_runs_no_query():
    c, bq = client()
    r = c.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["dataset"] == "vigil_md_test"
    assert body["rules_fingerprint"] == guardrails.rules_fingerprint()
    assert body["template_fingerprint"] == templates.templates_fingerprint()
    from answer import intents
    assert body["intents_fingerprint"] == intents.intents_fingerprint()
    assert "model_version" in body
    assert body["index_version"] == "6" and body["pma_numbers"] == "1755"
    assert body["pma_source_modified"].startswith("2026-12-13")
    assert not bq.calls


def test_published_version_comes_from_the_manifest(tmp_path):
    assert api.published_version(tmp_path) is None                 # trained, not published
    (tmp_path / "manifest.json").write_text('{"version": "5d1584bb53b3-e9e70c5"}')
    assert api.published_version(tmp_path) == "5d1584bb53b3-e9e70c5"
    (tmp_path / "manifest.json").write_text("not json")
    assert api.published_version(tmp_path) is None


def test_the_approved_model_version_comes_from_the_manifest(tmp_path):
    (tmp_path / "manifest.json").write_text('{"version": "x-1", "approved_model_version": 15}')
    assert api.published_version(tmp_path, field="approved_model_version") == "15"
    (tmp_path / "manifest.json").write_text('{"version": "x-1"}')           # older manifest
    assert api.published_version(tmp_path, field="approved_model_version") is None


def test_search_returns_the_contract_fields_only():
    c, bq = client()
    r = c.get("/api/search", params={"q": "dreamstation"})
    assert r.status_code == 200
    hit = r.json()["hits"][0]
    assert set(hit) == set(api.HIT_FIELDS) and hit["entity_id"] == DEV
    assert set(r.json()) == {"query", "hits", "summary", "pma"}
    assert not bq.calls                       # local index, no BigQuery


@pytest.mark.parametrize("q", ["d", "x" * 201])
def test_search_rejects_too_short_or_too_long_queries(q):
    c, _ = client()
    assert c.get("/api/search", params={"q": q}).status_code == 422


def test_entity_page_has_no_sql_in_its_sources():
    c, _ = client()
    r = c.get(f"/api/entity/device/{DEV}")
    assert r.status_code == 200
    body = r.json()
    assert body["entity"]["id"] == DEV and body["counts"]["total_reports"] == 2146
    assert body["sources"] and all(set(s) == {"query", "tables"} for s in body["sources"])
    assert "SELECT" not in r.text and "@entity_id" not in r.text


def test_entity_page_has_its_premarket_section():
    c, bq = client(fake=test_query_layer.FakeClient(
        rows={**test_answer.ROWS, "premarket": test_query_layer.PREMARKET_ROWS}))
    body = c.get(f"/api/entity/device/{DEV}").json()
    assert body["premarket"]["total"] == 2 and body["premarket"]["shown"][0]["submission_number"] == "P970003"
    assert body["premarket"]["shown"][0]["decision_date"] == "1997-06-01"


class IndexWithEntries(FakeSearchIndex):
    """FakeSearchIndex plus get() over fixed entries (DeviceIndex.get: key "kind|entity_id")."""

    def __init__(self, resolution, entries):
        super().__init__(resolution)
        self.entries = entries

    def get(self, key):
        if isinstance(self.entries, Exception):
            raise self.entries
        return self.entries.get(key)


def page_with_index(entries):
    bot, _, _ = test_answer.make_bot(["counts"])
    bot.index = IndexWithEntries(search.Resolution("resolved", [test_answer.hit()], "dreamstation"),
                                 entries)
    c = TestClient(api.create_app(bot=bot, dataset="vigil_md_test", event_sink=lambda e: None))
    return c.get(f"/api/entity/device/{DEV}")


def company_hit():
    return search.Hit("manufacturer|respironics", "manufacturer", "respironics",
                      "Respironics, Inc.", "BZD", 50000, 0, 0, ["BZD"], "respironics", 1.0)


def device_hit(company_norm="respironics"):
    h = test_answer.hit()
    h.company_norm = company_norm
    return h


def test_device_page_names_its_company_page():
    r = page_with_index({f"device|{DEV}": device_hit(), "manufacturer|respironics": company_hit()})
    assert r.status_code == 200
    assert r.json()["entity"]["company"] == {"entity_id": "respironics", "title": "Respironics, Inc."}


def test_device_page_without_a_company_page_has_no_company():
    r = page_with_index({f"device|{DEV}": device_hit("unknown co")})
    assert r.status_code == 200 and "company" not in r.json()["entity"]
    r = page_with_index({f"device|{DEV}": device_hit(None)})
    assert r.status_code == 200 and "company" not in r.json()["entity"]
    r = page_with_index({})                       # the device is not in the index
    assert r.status_code == 200 and "company" not in r.json()["entity"]


def test_device_page_works_when_the_company_lookup_fails():
    r = page_with_index(RuntimeError("index broken"))
    assert r.status_code == 200 and "company" not in r.json()["entity"]


def test_only_device_pages_get_a_company():
    bot, _, _ = test_answer.make_bot(["counts"])
    entries = {"manufacturer|respironics": company_hit()}
    bot.index = IndexWithEntries(search.Resolution("resolved", [test_answer.hit()], "x"), entries)
    c = TestClient(api.create_app(bot=bot, dataset="vigil_md_test", event_sink=lambda e: None))
    assert api.page_company(bot.index, "respironics") is None   # no device entry of that id
    r = c.get("/api/entity/manufacturer/respironics")
    assert r.status_code == 200 and "company" not in (r.json().get("entity") or {})


def test_unknown_entity_kind_is_404_json():
    c, bq = client()
    r = c.get(f"/api/entity/gadget/{DEV}")
    assert r.status_code == 404 and r.json()["status"] == "not_found"
    assert not bq.calls


def test_entity_page_over_budget_is_a_budget_reply():
    fake = test_query_layer.FakeClient(rows=test_answer.ROWS, estimates={"counts": 0.6e9})
    c, _ = client(fake=fake)
    r = c.get(f"/api/entity/device/{DEV}")
    assert r.status_code == 413 and r.json() == {"status": "budget", "text": templates.BUDGET}


def test_answer_follows_the_chatbot_and_trims_sources():
    c, _ = client(labels=("counts",))
    r = c.post("/api/answer", json={"question": "How many deaths has the DreamStation had?"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "answered" and "question" not in body
    assert [s["kind"] for s in body["sections"]] == ["headline", "counts", "footer"]
    assert all(set(s) == {"query", "tables"} for s in body["sources"])
    assert "SELECT" not in r.text


def test_answer_with_an_entity_skips_the_search():
    c, _ = client(labels=("recalls",))
    r = c.post("/api/answer", json={"question": "Was it recalled?",
                                    "entity": {"entity_type": "device", "entity_id": DEV}})
    assert r.status_code == 200 and r.json()["search"] is None


def test_advice_is_refused_first():
    c, _ = client(labels=())
    r = c.post("/api/answer", json={"question": "Should I stop using my DreamStation?"})
    assert r.json()["status"] == "refused" and r.json()["text"] == guardrails.REFUSAL


@pytest.mark.parametrize("body", [
    {"question": ""},
    {"question": "x" * 1001},
    {"question": "ok", "entity": {"entity_type": "gadget", "entity_id": DEV}},
    {},
])
def test_bad_answer_requests_are_rejected(body):
    c, bq = client()
    assert c.post("/api/answer", json=body).status_code == 422
    assert not bq.calls


def test_answer_without_context_says_no_context_was_used():
    c, _ = client(labels=("counts",))
    body = c.post("/api/answer", json={"question": "How many deaths has the DreamStation had?"}).json()
    assert body["status"] == "answered" and body["context_used"] is None


def test_a_device_named_after_which_device_answers_the_previous_question():
    # The browser sends the previous turn; the server keeps nothing between requests.
    c, _ = client(labels=())
    r = c.post("/api/answer", json={
        "question": "DreamStation", "entity": None,
        "context": {"previous_question": "are there any deaths associated to this",
                    "previous_status": "need_device", "entity": None}})
    assert r.status_code == 200
    body = r.json()
    assert body["context_used"] == "previous_question" and body["status"] == "answered"
    assert [s["kind"] for s in body["sections"]] == ["headline", "counts", "footer"]
    assert "question" not in body and "associated to this" not in r.text   # not echoed back


def test_a_question_without_a_device_uses_the_context_entity():
    c, _ = client(labels=("recalls",), resolution=search.Resolution("none", [], ""))
    body = c.post("/api/answer", json={
        "question": "what about recalls?",
        "context": {"previous_question": "DreamStation deaths", "previous_status": "answered",
                    "entity": {"entity_type": "device", "entity_id": DEV}}}).json()
    assert body["context_used"] == "entity" and body["entities"][0]["id"] == DEV


CONTEXT = {"previous_question": "any deaths?", "previous_status": "need_device"}


@pytest.mark.parametrize("context", [
    {**CONTEXT, "previous_question": "x" * 1001},          # longer than a question may be
    {**CONTEXT, "previous_question": ""},
    {**CONTEXT, "previous_status": "x" * 41},
    {**CONTEXT, "entity": {"entity_type": "device", "entity_id": "x" * 201}},
    {**CONTEXT, "entity": {"entity_type": "gadget", "entity_id": DEV}},
    {"previous_status": "need_device"},                     # no previous question
])
def test_bad_context_is_rejected(context):
    c, bq = client()
    assert c.post("/api/answer", json={"question": "DreamStation", "context": context}).status_code == 422
    assert not bq.calls


def test_questions_are_rate_limited_per_client():
    c, _ = client(rate_limit=2)
    codes = [c.post("/api/answer", json={"question": "What can you do?"}).status_code
             for _ in range(3)]
    assert codes == [200, 200, 429]
    assert c.get("/api/search", params={"q": "dreamstation"}).status_code == 200   # own budget


def test_search_is_rate_limited_on_its_own_budget():
    c, _ = client(search_rate_limit=2)
    codes = [c.get("/api/search", params={"q": "dreamstation"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    # The question budget is untouched: a search box must not spend a visitor's answers.
    assert c.post("/api/answer", json={"question": "What can you do?"}).status_code == 200


def test_docs_are_off_unless_enabled(monkeypatch):
    c, _ = client()
    assert c.get("/api/docs").status_code == 404
    assert c.get("/api/openapi.json").status_code == 404
    monkeypatch.setattr(api, "DOCS", True)
    on, _ = client()
    assert on.get("/api/docs").status_code == 200
    assert on.get("/api/openapi.json").status_code == 200


def test_rate_limiter_window_slides():
    now = [0.0]
    lim = api.RateLimiter(2, clock=lambda: now[0])
    assert lim.allow("a") and lim.allow("a") and not lim.allow("a")
    assert lim.allow("b")                     # per client
    now[0] = 60.0
    assert lim.allow("a")


def test_public_removes_sql_everywhere():
    out = api.public({"sources": [{"query": "counts", "tables": ["t"], "sql": "SELECT 1",
                                   "params": {"x": 1}}],
                      "nested": [{"sources": [{"query": "q", "sql": "SELECT 2"}]}]})
    assert out == {"sources": [{"query": "counts", "tables": ["t"]}],
                   "nested": [{"sources": [{"query": "q", "tables": []}]}]}


@pytest.fixture
def site(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>Vigil MD</title>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("not public")
    bot, _, _ = test_answer.make_bot(["counts"])
    bot.index = FakeSearchIndex(search.Resolution("resolved", [test_answer.hit()], "x"))
    return TestClient(api.create_app(bot=bot, web_dist=str(dist)))


def test_the_built_site_is_served_from_root(site):
    assert "Vigil MD" in site.get("/").text
    assert site.get("/api/health").json()["status"] == "ok"   # the API still wins under /api


def test_a_device_link_opened_or_reloaded_gets_the_page(site):
    # a single-page-app path is not a file: index.html, and the page's router shows it
    r = site.get(f"/device/device/{DEV}")
    assert r.status_code == 200 and "Vigil MD" in r.text


def test_real_files_are_served_as_files(site):
    assert site.get("/assets/app.js").text == "console.log(1)"
    assert site.get("/favicon.svg").text == "<svg/>"


def test_unknown_api_paths_stay_json_404s(site):
    r = site.get("/api/nothing-here")
    assert r.status_code == 404 and r.json()["status"] == "not_found"


def test_nothing_outside_the_build_can_be_read(site):
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt"):
        assert "not public" not in site.get(path).text, path


# ── the container (Dockerfile, ../../.dockerignore) ───────────────────────────

from pathlib import Path  # noqa: E402

CHATBOT = Path(__file__).resolve().parents[1]
REPO = CHATBOT.parents[1]


def test_the_image_copies_every_package_the_api_imports():
    dockerfile = (CHATBOT / "Dockerfile").read_text()
    for package in ("answer", "api", "device_search", "export", "query_layer", "query_router"):
        assert f"COPY Model-Development/chatbot/{package} {package}" in dockerfile, package
    # the router: retrained by default, or the published one with its checksums checked
    assert "ARG MODEL=train" in dockerfile and "FROM model-${MODEL} AS model" in dockerfile
    assert "COPY --from=model /model models/baseline" in dockerfile
    published = dockerfile.split("AS model-published", 1)[1].split("FROM model-", 1)[0]
    assert "manifest.json" in published and "sha256" in published
    assert "COPY --from=web /web/dist web" in dockerfile    # the website, built in the image
    assert "VITE_USE_MOCKS=false" in dockerfile
    # uvicorn would take the first X-Forwarded-For entry, which the visitor writes
    cmd = next(l for l in dockerfile.splitlines() if l.startswith("CMD"))
    assert "--forwarded-allow-ips" not in cmd
    assert "USER app" in dockerfile                       # not root


def test_the_build_context_lets_in_only_what_the_image_needs():
    lines = [l.strip() for l in (REPO / ".dockerignore").read_text().splitlines()
             if l.strip() and not l.startswith("#")]
    assert lines[0] == "*"                                # deny by default
    allowed = [l[1:] for l in lines if l.startswith("!")]
    assert not any((".env" in a and not a.endswith(".env.example")) or "credential" in a
                   or a.startswith("Data-Pipeline") for a in allowed)
    for kept_out in ("Web-App/frontend/node_modules", "Web-App/frontend/dist",
                     "Web-App/frontend/.env*"):
        assert kept_out in lines, kept_out


def test_serving_versions_match_training_versions():
    def pins(path):
        return {l.split("==")[0]: l.split("==")[1].strip() for l in path.read_text().splitlines()
                if "==" in l and not l.startswith("#")}
    train, serve = pins(CHATBOT / "requirements.txt"), pins(CHATBOT / "requirements-serve.txt")
    for lib in ("scikit-learn", "google-cloud-bigquery", "fastapi", "uvicorn"):
        assert serve[lib] == train[lib], lib
    # Router B is exported to ONNX where it is trained (requirements-tf.txt) and run by the image
    tf = pins(CHATBOT / "requirements-tf.txt")
    for lib in ("onnxruntime", "tokenizers"):
        assert serve[lib] == tf[lib], lib


# ── monitoring events (api/events.py) ────────────────────────────────────────

SECRET_QUESTION = "My name is Jane Roe, my DreamStation shocked me, how many deaths has it had?"


def test_each_answer_writes_one_event_without_the_question_text():
    events = []
    c, _ = client(labels=("counts",), event_sink=events.append)
    r = c.post("/api/answer", json={"question": SECRET_QUESTION})
    assert r.status_code == 200
    (event,) = events
    assert event["event"] == "router_decision" and event["schema_version"] == 1
    assert "intent_kind" in event and len(event["intents_fingerprint"]) == 12
    assert event["status"] == "answered" and event["dataset"] == "vigil_md_test"
    assert event["labels"] == ["counts"] and event["entity_types_found"] == ["device"]
    assert event["question_chars"] == len(SECRET_QUESTION)
    assert event["question_words"] == len(SECRET_QUESTION.split())
    assert event["entity_given"] is False and event["latency_ms"] >= 0
    text = json.dumps(event)
    for part in ("Jane", "Roe", "shocked", "DreamStation", "dreamstation", DEV):
        assert part not in text, part           # no question words, search phrase or entity id


def test_the_response_is_unchanged_by_monitoring():
    c, _ = client(labels=("counts",))
    body = c.post("/api/answer", json={"question": SECRET_QUESTION}).json()
    assert "router_signals" not in body and "question" not in body


def test_refusals_and_device_page_questions_are_events_too():
    events = []
    c, _ = client(labels=(), event_sink=events.append)
    c.post("/api/answer", json={"question": "Should I stop using my DreamStation?"})
    c.post("/api/answer", json={"question": "Was it recalled?",
                                "entity": {"entity_type": "device", "entity_id": DEV}})
    assert events[0]["status"] == "refused" and events[0]["reply_kind"] == "medical_refusal"
    assert events[0]["rule_hits"]                      # pattern names only
    assert events[1]["entity_given"] is True


def test_context_is_an_event_field_but_never_its_text():
    events = []
    c, _ = client(labels=(), event_sink=events.append)
    previous = "Jane Roe asks: are there any deaths associated to this"
    c.post("/api/answer", json={"question": "DreamStation",
                                "context": {"previous_question": previous,
                                            "previous_status": "need_device"}})
    c.post("/api/answer", json={"question": "What can you do?"})
    assert [e["context_used"] for e in events] == ["previous_question", None]
    text = json.dumps(events)
    for part in ("Jane", "Roe", "associated", "DreamStation", "dreamstation", DEV):
        assert part not in text, part


def test_rejected_requests_write_no_event():
    events = []
    c, _ = client(event_sink=events.append, rate_limit=1)
    c.post("/api/answer", json={"question": ""})                  # 422
    c.post("/api/answer", json={"question": "What can you do?"})  # 200
    c.post("/api/answer", json={"question": "What can you do?"})  # 429
    assert [e["status"] for e in events] == ["help"]


def test_a_broken_event_sink_does_not_break_the_answer():
    def broken(event):
        raise OSError("stdout closed")
    c, _ = client(event_sink=broken)
    r = c.post("/api/answer", json={"question": "How many deaths has the DreamStation had?"})
    assert r.status_code == 200 and r.json()["status"] == "answered"


def test_an_exception_in_the_chatbot_is_an_event_and_still_an_error():
    events = []
    bot = test_answer.make_bot(["counts"])[0]

    def boom(*args, **kwargs):
        raise RuntimeError("bug")
    bot.answer = boom
    app = api.create_app(bot=bot, dataset="vigil_md_test", event_sink=events.append)
    r = TestClient(app, raise_server_exceptions=False).post(
        "/api/answer", json={"question": "How many deaths?"})
    assert r.status_code == 500
    (event,) = events
    assert event["status"] == "exception" and event["labels"] == [] and event["scores"] == {}


# ── suggested questions ───────────────────────────────────────────────────────

class SuggestIndex(FakeSearchIndex):
    """FakeSearchIndex plus get() for a device page's entry."""

    def get(self, entry):
        return test_answer.hit() if entry == f"device|{test_answer.DEV}" else None


def test_starters_are_served_without_a_query_and_kept():
    c, bq = client()
    r = c.get("/api/suggestions")
    assert r.status_code == 200
    got = r.json()["suggestions"]
    texts = [s["text"] for s in got]
    assert "What is a Class I recall?" in texts and all(set(s) == {"text", "entity"} for s in got)
    assert c.get("/api/suggestions").json()["suggestions"] == got
    assert bq.calls == []


def test_a_device_pages_starters_name_it_and_carry_its_entry():
    bot, _, _ = test_answer.make_bot(["counts"])
    bot.index = SuggestIndex(search.Resolution("resolved", [test_answer.hit()], "dreamstation"))
    c = TestClient(api.create_app(bot=bot, dataset="vigil_md_test"))
    got = c.get("/api/suggestions", params={"entity_type": "device", "entity_id": test_answer.DEV}).json()["suggestions"]
    assert got and got[0]["text"] == "How many reports does DreamStation have?"
    assert all(s["entity"] == {"entity_type": "device", "entity_id": test_answer.DEV} for s in got)
    assert c.get("/api/suggestions", params={"entity_type": "device", "entity_id": "dev:nope"}).status_code == 404
    assert c.get("/api/suggestions", params={"entity_type": "planet", "entity_id": "x"}).status_code == 404


def test_a_suggested_question_is_counted_in_the_event():
    events = []
    c, _ = client(event_sink=events.append)
    c.post("/api/answer", json={"question": "How many deaths for the DreamStation?", "suggested": True})
    c.post("/api/answer", json={"question": "How many deaths for the DreamStation?"})
    assert [e["suggested"] for e in events] == [True, False]


def test_answers_carry_follow_up_suggestions():
    c, _ = client()
    body = c.post("/api/answer", json={"question": "How many deaths for the DreamStation?"}).json()
    assert isinstance(body["suggestions"], list) and body["suggestions"]
    assert all(s["entity"] in (None,) or set(s["entity"]) == {"entity_type", "entity_id"} for s in body["suggestions"])


def test_the_starters_cache_never_loses_the_answer_it_just_built(monkeypatch):
    # the review's case: storing, then clearing at the limit, then reading the key raised KeyError
    monkeypatch.setattr(api, "STARTERS_CACHE_MAX", 2)
    bot, _, _ = test_answer.make_bot(["counts"])
    bot.index = SuggestIndex(search.Resolution("resolved", [test_answer.hit()], "dreamstation"))
    c = TestClient(api.create_app(bot=bot, dataset="vigil_md_test"))
    for _ in range(3):
        assert c.get("/api/suggestions").status_code == 200
        assert c.get("/api/suggestions", params={"entity_type": "device", "entity_id": test_answer.DEV}).status_code == 200
