"""What the chatbot fetches for an entity, as plain dicts (JSON-friendly).

  device_summary  always: the entity (title, company, totals), report counts by event type
                  and year, top problems, recalls; with premarket=True (the website's pages)
                  also the premarket submissions (PMA, 510(k), HDE, De Novo)
  narratives      when asked: a few report excerpts, newest first, one per event type in turn
  identity        when asked: who makes it, model numbers, product codes

An entity is (entity_type, entity_id): device ("dev:…", from device_search), product_code,
or manufacturer. Every result has "sources": the queries run (SQL, parameters, bytes), so an
answer can cite them and the gate can check its numbers against them. One Budget per user
question. Device report counts are exact UDI links ("reports linked by UDI") and, where the
summary tables include them, reports matched by the matching model; possible matches (a report
whose details also match another device) are counted apart and never in a total.
"""
from __future__ import annotations

from collections import defaultdict

from . import config, queries
from .backend import BigQueryBackend, Budget, QueryBudgetExceeded, QueryRecord

LINK_NOTE = {
    "device": "Reports linked to this device by UDI. Reports without a UDI are not counted.",
    "product_code": None,
    "manufacturer": "Reports where this manufacturer name appears, as normalized in MAUDE.",
}
# A device whose total includes reports that the matching model linked (no UDI on the report).
# The reader-facing text says "matched by device details": what matters is that there is no UDI.
MODEL_LINK_NOTE = ("{udi:,} reports carry this device's UDI and {model:,} were matched to it by "
                   "device details (manufacturer, model and catalog number, product code), and a "
                   "match can be wrong. Reports without a UDI that could not be matched are not "
                   "counted.")
MODEL_LINK_NOTE_ALL = ("None of these reports has a UDI: they were matched to this device by its "
                       "details (manufacturer, model and catalog number, product code), and a "
                       "match can be wrong. Reports that could not be matched are not counted.")
# Possible matches (entity_counts.possible_reports): the details of a reported device also match
# another device, so the report may be about either. Shown apart, never in the total.
POSSIBLE_NOTE = ("Possible matches: {n:,} more {reports} may be about this device, but {their} "
                 "details also match {others}. {they} not counted above.")
ANOTHER_DEVICE = "another device"


def device_label(other: dict) -> str | None:
    """"PENTAX (HOYA CORPORATION)" for a possible_others entry; None without a title. Pure."""
    title = (other.get("title") or "").strip()
    if not title:
        return None
    company = (other.get("subtitle") or "").strip()
    return f"{title} ({company})" if company and company.lower() != title.lower() else title


def other_devices_text(others: list[dict] | None, total: int | None = None,
                       default: str = ANOTHER_DEVICE) -> str:
    """The other devices a device's possible matches also match, in words: "A", "A or B",
    "A, B or C", "A, B, C or 2 other devices"; `default` when none has a name. Pure."""
    others = others or []
    names = [n for n in (device_label(o) for o in others) if n]
    if not names:
        return default
    rest = max(int(total or 0), len(others)) - len(names)
    if rest > 0:
        names.append(f"{rest:,} other {'device' if rest == 1 else 'devices'}")
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def possible_note(n: int, others: list[dict] | None = None, total: int | None = None) -> str | None:
    """The sentence about a device's possible matches, naming the other devices when known;
    None without any. Pure."""
    if not n:
        return None
    one = n == 1
    return POSSIBLE_NOTE.format(n=n, reports="report" if one else "reports",
                                their="its" if one else "their", they="It is" if one else "They are",
                                others=other_devices_text(others, total))


def _sources(records: list[QueryRecord]) -> list[dict]:
    return [{"query": r.name, "params": r.params, "tables": list(r.tables),
             "estimated_bytes": r.estimated_bytes, "billed_bytes": r.billed_bytes,
             "rows": r.rows, "sql": r.sql} for r in records]


def _budget(budget: Budget) -> dict:
    return {"max": budget.max_gb, "spent": round(budget.spent_gb, 4)}


def summarize_counts(rows: list[dict]) -> dict:
    """Rows of (year, event_type, reports[, model_reports][, possible_reports]) → totals by event
    type and by year, how many of the reports the matching model linked, in total and by event
    type, and the possible matches (not in the totals), in total and by event type (0 / {} on
    tables without the columns). A row with 0 reports (only possible matches) adds no event type
    or year to the totals. Pure."""
    by_type: dict[str, int] = defaultdict(int)
    model_by_type: dict[str, int] = defaultdict(int)
    possible_by_type: dict[str, int] = defaultdict(int)
    by_year: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        possible_by_type[r["event_type"]] += r.get("possible_reports") or 0
        if not r["reports"]:
            continue
        by_type[r["event_type"]] += r["reports"]
        model_by_type[r["event_type"]] += r.get("model_reports") or 0
        if r["year"] is not None:
            by_year[int(r["year"])][r["event_type"]] += r["reports"]
    return {"total_reports": sum(by_type.values()), "model_reports": sum(model_by_type.values()),
            "by_event_type": dict(sorted(by_type.items(), key=lambda kv: -kv[1])),
            "model_by_event_type": {et: n for et, n in model_by_type.items() if n},
            "possible_reports": sum(possible_by_type.values()),
            "possible_by_event_type": {et: n for et, n in possible_by_type.items() if n},
            "by_year": {y: dict(v) for y, v in sorted(by_year.items())}}


def counts_note(entity_type: str, counts: dict, others: list[dict] | None = None,
                total_others: int | None = None) -> str | None:
    """The note next to a report total (the website shows it beside the number), with the
    possible matches last (others: possible_others(), naming the other devices). Pure."""
    model = counts.get("model_reports") or 0
    if entity_type == "device" and model:
        udi = counts["total_reports"] - model
        note = MODEL_LINK_NOTE.format(udi=udi, model=model) if udi else MODEL_LINK_NOTE_ALL
    else:
        note = LINK_NOTE[entity_type]
    possible = (possible_note(counts.get("possible_reports") or 0, others, total_others)
                if entity_type == "device" else None)
    return " ".join(n for n in (note, possible) if n) or None


def summarize_problems(rows: list[dict]) -> dict:
    """Rows of (problem_type, problem_term, reports) → ranked lists + the no-harm count. Pure."""
    out = {"device": [], "patient": [], "no_harm_reports": 0}
    for r in rows:
        if r["problem_type"] == "no_harm":
            out["no_harm_reports"] = r["reports"]
        elif r["problem_type"] in ("device", "patient"):
            out[r["problem_type"]].append({"term": r["problem_term"], "reports": r["reports"]})
    for kind in ("device", "patient"):
        out[kind].sort(key=lambda t: (-t["reports"], t["term"]))
    return out


def possible_others(rows: list[dict], names=None) -> tuple[list[dict], int]:
    """possible_devices() rows → [{id, title, subtitle, reports}], most shared reports first, and
    the number of other devices in all. names(ids) -> {id: (title, subtitle)} (the search index,
    DeviceIndex.titles); a device it does not know keeps title None. Pure but for names()."""
    known = names([r["device_id"] for r in rows]) if names and rows else {}
    out = [{"id": r["device_id"], "title": (known.get(r["device_id"]) or (None, None))[0],
            "subtitle": (known.get(r["device_id"]) or (None, None))[1], "reports": r["reports"]}
           for r in rows]
    return out, (rows[0]["total_devices"] if rows else 0)


def _day(value) -> str | None:
    """A date as "YYYY-MM-DD" (BigQuery returns date objects, fakes strings)."""
    return None if value is None else str(value)[:10]


def recall_status(rows: list[dict]) -> dict | None:
    """Where the entity's recalls stand, over all of them (the page's status box; filters do not
    apply): how many are open, completed and terminated (FDA's recall status), the most serious
    class and the first and latest date of the open ones and of the past ones (completed or
    terminated). From the recalls() window columns; None for rows without them (an older
    query). Pure."""
    if not rows:
        return {"total": 0, "open": 0, "completed": 0, "terminated": 0,
                "open_class": None, "open_first": None, "open_latest": None,
                "past_class": None, "past_first": None, "past_latest": None}
    r = rows[0]
    if "status_open" not in r:
        return None
    return {"total": r["total_recalls"], "open": r["status_open"],
            "completed": r["status_completed"], "terminated": r["status_terminated"],
            "open_class": r["status_open_class"], "open_first": _day(r["status_open_first"]),
            "open_latest": _day(r["status_open_latest"]), "past_class": r["status_past_class"],
            "past_first": _day(r["status_past_first"]), "past_latest": _day(r["status_past_latest"])}


def report_status(counts: dict) -> dict:
    """The entity's MAUDE reports for the status box, before any filter: the total, deaths,
    injuries and malfunctions, and the first and latest year with a report. Pure."""
    by_type, years = counts.get("by_event_type") or {}, sorted(counts.get("by_year") or {})
    return {"total": counts.get("total_reports", 0), "deaths": by_type.get("Death", 0),
            "injuries": by_type.get("Injury", 0), "malfunctions": by_type.get("Malfunction", 0),
            "first_year": int(years[0]) if years else None,
            "last_year": int(years[-1]) if years else None}


def device_summary(backend: BigQueryBackend, entity_type: str, entity_id: str,
                   budget: Budget | None = None, names=None, premarket: bool = False) -> dict:
    """The entity, counts, top problems and recalls, in one budget-checked step. For a device with
    possible matches, a second step reads which other devices they also match (possible_others;
    names: see possible_others()).
    premarket: also read the premarket submissions in the same step ("premarket" in the result;
    None when the dataset has no entity_premarket table yet). Off for the chatbot, whose
    answers do not use them."""
    budget = budget or Budget()
    t = backend.table
    qs = [queries.catalog(t, entity_type, entity_id), queries.counts(t, entity_type, entity_id),
          queries.problems(t, entity_type, entity_id), queries.recalls(t, entity_type, entity_id)]
    with_premarket = premarket and backend.has_table("entity_premarket")
    if with_premarket:
        qs.append(queries.premarket(t, entity_type, entity_id))
    (cat, cnt, prob, rec, *pre), records = backend.run(qs, budget)
    counts = summarize_counts(cnt)
    others, total_others = [], 0
    if entity_type == "device" and counts["possible_reports"]:
        q = queries.possible_devices(t, entity_type, entity_id)
        (rows,), more = backend.run([q], budget)
        records, qs = records + more, qs + [q]
        others, total_others = possible_others(rows, names)
    return {
        "entity": {"type": entity_type, "id": entity_id, "found": bool(cat),
                   **({k: cat[0][k] for k in ("title", "subtitle", "product_codes")} if cat else {})},
        "counts": counts,
        "counts_note": counts_note(entity_type, counts, others, total_others),
        "possible_others": others,
        "possible_others_total": total_others,
        "problems": summarize_problems(prob),
        "recalls": {"total": rec[0]["total_recalls"] if rec else 0,
                    "shown": [{k: v for k, v in r.items() if k not in queries.RECALL_WINDOW_COLUMNS}
                              for r in rec]},
        "status": {"recalls": recall_status(rec), "reports": report_status(counts)},
        **({"premarket": summarize_premarket(entity_type, pre[0] if with_premarket else None)}
           if premarket else {}),
        "data_as_of": backend.data_as_of([q.tables[0] for q in qs]),
        "sources": _sources(records),
        "budget_gb": _budget(budget),
    }


# What a page's premarket rows rest on, and what their absence does not mean.
PREMARKET_NOTE = {
    "device": ("Premarket submission numbers from this device's GUDID records. A device without "
               "a PMA is often cleared through 510(k) or exempt; an approval or clearance does not "
               "mean a device is free of problems."),
    "product_code": ("PMAs whose original approval has this product code. 510(k) clearances are "
                     "not included."),
    "manufacturer": ("PMAs whose applicant name matches this manufacturer name. Applicant names "
                     "can differ from the names in MAUDE, so this list can be incomplete."),
}


def summarize_premarket(entity_type: str, rows: list[dict] | None) -> dict | None:
    """The page's premarket section; None when the dataset has no entity_premarket table."""
    if rows is None:
        return None
    return {"total": rows[0]["total"] if rows else 0,
            "pma_total": rows[0]["pma_total"] if rows else 0,
            "note": PREMARKET_NOTE[entity_type],
            "shown": [{k: v for k, v in r.items() if k not in ("total", "pma_total")} for r in rows]}


def excerpt(text: str, text_length: int, max_chars: int = config.NARRATIVE_MAX_CHARS) -> str:
    """At most max_chars, cut at a word boundary, "…" when shortened. Pure."""
    text = (text or "").strip()
    if text_length <= max_chars and len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    if " " in cut[max_chars // 2:]:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" ,.;:") + "…"


def pick_narratives(rows: list[dict], n: int = config.NARRATIVES_PER_QUESTION,
                    order=config.NARRATIVE_EVENT_ORDER) -> list[dict]:
    """One text per report; then take in turn one per event type (Death, Injury, Malfunction),
    newest first, until n. Deterministic. Pure."""
    per_report: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: (r["mdr_report_key"], str(r["mdr_text_key"]))):
        per_report.setdefault(r["mdr_report_key"], r)
    queues = {et: sorted((r for r in per_report.values() if r["event_type"] == et),
                         key=lambda r: (r["date_received"] or "", r["mdr_report_key"]),
                         reverse=True) for et in order}
    picked = []
    while len(picked) < n and any(queues.values()):
        for et in order:
            if queues[et] and len(picked) < n:
                picked.append(queues[et].pop(0))
    return picked


def narratives(backend: BigQueryBackend, entity_type: str, entity_id: str,
               n: int = config.NARRATIVES_PER_QUESTION,
               max_chars: int = config.NARRATIVE_MAX_CHARS,
               budget: Budget | None = None,
               event_types: tuple[str, ...] = config.NARRATIVE_EVENT_ORDER) -> dict:
    """A few report excerpts. Step 1 picks candidate reports (newest per event type) from
    entity_reports; step 2 reads only their texts, in their months of maude_text.
    event_types: only these (e.g. ("Death",) for "describe the death reports"), taken in
    NARRATIVE_EVENT_ORDER; the default is all three."""
    budget = budget or Budget()
    event_types = tuple(et for et in config.NARRATIVE_EVENT_ORDER if et in event_types)
    if not event_types:
        raise ValueError(f"event_types must be among {config.NARRATIVE_EVENT_ORDER}")
    entity = {"type": entity_type, "id": entity_id}
    (cands,), rec1 = backend.run(
        [queries.narrative_candidates(backend.table, entity_type, entity_id,
                                      event_types=event_types)], budget)
    if not cands:
        return {"entity": entity, "excerpts": [], "event_types": list(event_types),
                "sources": _sources(rec1), "budget_gb": _budget(budget)}
    # Step 2 reads whole months of maude_text: many candidates over many months can pass the
    # cap (DreamStation's 20 newest injury reports did). Then fewer, newest first, are read:
    # 2n, then n. The cap is checked by a dry run, so a refused try costs nothing.
    newest = sorted(cands, key=lambda c: (str(c["record_date"] or ""), c["mdr_report_key"]),
                    reverse=True)
    sizes = [len(newest)] + [k for k in (2 * n, n) if k < len(newest)]
    for i, k in enumerate(sizes):
        use = newest[:k]
        keys = [c["mdr_report_key"] for c in use]
        dates = sorted({c["record_date"] for c in use if c["record_date"]})
        try:
            (texts,), rec2 = backend.run([queries.narrative_texts(backend.table, keys, dates,
                                                                  max_chars=max_chars)], budget)
            break
        except QueryBudgetExceeded:
            if i == len(sizes) - 1:
                raise
    chosen = pick_narratives(texts, n, order=event_types)
    return {
        "entity": entity,
        "event_types": list(event_types),
        "excerpts": [{"mdr_report_key": r["mdr_report_key"], "event_type": r["event_type"],
                      "date_received": r["date_received"],
                      "text": excerpt(r["text"], r["text_length"], max_chars),
                      "shortened": r["text_length"] > max_chars} for r in chosen],
        "sources": _sources(rec1 + rec2),
        "budget_gb": _budget(budget),
    }


def identity(backend: BigQueryBackend, entity_type: str, entity_id: str,
             budget: Budget | None = None) -> dict:
    """Who makes it: for a device, its GUDID name, company, model numbers and product codes;
    for a product code or manufacturer, its catalog entry (top brand names, product codes)."""
    budget = budget or Budget()
    if entity_type == "device":
        (rows,), records = backend.run([queries.device_details(backend.table, entity_id)], budget)
    else:
        (rows,), records = backend.run([queries.catalog(backend.table, entity_type, entity_id)],
                                       budget)
    return {"entity": {"type": entity_type, "id": entity_id, "found": bool(rows)},
            "details": rows[0] if rows else None, "sources": _sources(records),
            "budget_gb": _budget(budget)}
