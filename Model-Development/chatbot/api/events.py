"""One structured event per chatbot question, for model monitoring (Tier 1: no text).

The API writes each event as one JSON line on stdout. Cloud Run sends stdout to Cloud
Logging, which stores a JSON line as structured fields (jsonPayload), so the events can be
filtered there and copied to BigQuery by a log sink. A monitoring job compares them with the
router's test-set baseline (label mix, out_of_scope share, top score, unknown-word share).

What an event never holds: the question text, the search phrase, entity ids, the answer text,
the client's address or any header that identifies the visitor. Only numbers, labels and
versions. The one header value an event does carry is the Cloud Trace id, which Cloud Run
generates for each request: it identifies a request, never a person. The question text is kept
only in a logged-in user's own history (api/history.py: a private bucket, deleted after 15 days,
deletable by the user, with a notice on the sign-up and History pages), never in an event.

Fields (SCHEMA_VERSION 1):
  event, schema_version, request_id, ts            "router_decision", 1, uuid4 hex, UTC ISO time
  model_version, rules_fingerprint,                which router / rules / templates answered;
  template_fingerprint, intents_fingerprint,       model_version is None for a router trained
  dataset
                                                   at build time (not from Artifact Registry)
  approved_model_version                           the MLflow version the published router was
                                                   approved as (manifest.json): the same for every
                                                   redeploy of one model, while model_version
                                                   changes with each commit; the drift check
                                                   tells routers apart by it (added later in
                                                   version 1, absent in older events)
  status                                           answer status ("answered", "refused", "help",
                                                   "unclear", "budget", "error", ...) or
                                                   "exception" if answer() raised
  reply_kind, labels, rule_hits                    router decision; rule_hits are pattern names
  intent_kind, intent_used                         answer/intents.py: glossary, ranking,
                                                   recall_list, compare or None, and whether the
                                                   answer used it (added later in version 1:
                                                   optional, absent in older events)
  scores, top_score, unclear                       router scores per label (one per query_router.labels.LABELS)
  unknown_word_share                               share of words not in the router's vocabulary
  question_chars, question_words                   size of the question, not its content
  entity_given                                     the question came with an entity (device page)
  suggested                                        the question was a suggested one (a click; added
                                                   later in version 1, absent in older events)
  context_used                                     short-term memory: None, "previous_question"
                                                   or "entity" (which rule; never the previous
                                                   question's text)
  entity_types_found, n_entities                   e.g. ["device"], 1 (types only, no ids)
  budget_gb_spent                                  BigQuery GB this answer used (None if no query)
  latency_ms                                       time inside answer(), in milliseconds
  trace                                            Cloud Trace id of the request, so the event
                                                   nests under its trace in Cloud Logging
                                                   (None off Cloud Run: local runs, tests)
"""
from __future__ import annotations

import json
import logging
import sys
import uuid
from datetime import datetime, timezone
from typing import Callable

EVENT = "router_decision"
SCHEMA_VERSION = 1
# out["context_used"] values (answer/pipeline.py CONTEXT_USED); anything else is recorded as None.
CONTEXT_USED = ("previous_question", "entity")

log = logging.getLogger(__name__)


def trace_id(headers) -> str | None:
    """The request's Cloud Trace id, or None when the request did not come through Cloud Run.

    Cloud Run sets the W3C `traceparent` (00-<32 hex trace>-<16 hex span>-<flags>) and the older
    `X-Cloud-Trace-Context` (<trace>/<span>;o=1). Takes a mapping so this module needs no web
    framework. Never raises: a missing or malformed header only means no link to the trace.
    """
    parts = (headers.get("traceparent") or "").split("-")
    if len(parts) >= 3 and len(parts[1]) == 32:
        return parts[1]
    legacy = (headers.get("x-cloud-trace-context") or "").split("/")[0].strip()
    return legacy or None


def build_event(out: dict | None, question: str, *, latency_ms: float, model_version: str | None,
                dataset: str, entity_given: bool, approved_model_version: str | None = None,
                status: str | None = None,
                request_id: str | None = None, now: datetime | None = None,
                trace: str | None = None, suggested: bool = False) -> dict:
    """The event for one answer. Pure function.

    Args:
      out: Chatbot.answer() output, or None if answer() raised.
      question: Only its length and word count are used; the text is never copied.
      status: Overrides out["status"] (e.g. "exception").
    """
    out = out or {}
    signals = out.get("router_signals") or {}
    scores = {k: float(v) for k, v in (signals.get("scores") or {}).items()}
    found = [e for e in out.get("entities") or [] if e.get("found")]
    budget = out.get("budget_gb") or {}
    return {
        "event": EVENT,
        "schema_version": SCHEMA_VERSION,
        "request_id": request_id or uuid.uuid4().hex,
        "ts": (now or datetime.now(timezone.utc)).isoformat(timespec="milliseconds"),
        "model_version": model_version,
        "approved_model_version": approved_model_version,
        "rules_fingerprint": out.get("rules_fingerprint"),
        "template_fingerprint": out.get("template_fingerprint"),
        "intents_fingerprint": out.get("intents_fingerprint"),
        "intent_kind": (out.get("intent") or {}).get("kind"),
        "intent_used": bool(out.get("intent_used")),
        "dataset": dataset,
        "status": status or out.get("status"),
        "reply_kind": out.get("reply_kind"),
        "labels": list(out.get("labels") or []),
        "rule_hits": list(out.get("rule_hits") or []),
        "scores": scores,
        "top_score": max(scores.values()) if scores else None,
        "unclear": signals.get("unclear"),
        "unknown_word_share": signals.get("unknown_word_share"),
        "question_chars": len(question),
        "question_words": len(question.split()),
        "entity_given": entity_given,
        "suggested": bool(suggested),
        "context_used": out.get("context_used") if out.get("context_used") in CONTEXT_USED else None,
        "entity_types_found": sorted({e.get("type") for e in found if e.get("type")}),
        "n_entities": len(found),
        "budget_gb_spent": budget.get("spent"),
        "latency_ms": round(latency_ms, 1),
        "trace": trace,
    }


def stdout_sink(event: dict) -> None:
    """One JSON line on stdout; "severity" and "message" are Cloud Logging's own fields.

    "logging.googleapis.com/trace" is one too: Cloud Logging lifts it onto the log entry, which
    nests this event under its request in Cloud Trace. The bare id is the documented form.
    """
    line = {"severity": "INFO", "message": EVENT, **event}
    if event.get("trace"):
        line["logging.googleapis.com/trace"] = event["trace"]
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()


def emit(sink: Callable[[dict], None], **kwargs) -> None:
    """Builds and writes one event. Never raises: monitoring must not break an answer."""
    try:
        sink(build_event(**kwargs))
    except Exception:       # pylint: disable=broad-except
        log.exception("could not write the monitoring event")
