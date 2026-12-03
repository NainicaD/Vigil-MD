"""Answers for recall questions with filters (answer/intents.py RECALL_LIST), from the search index.

  "How many Class I recalls were there in 2024?"      (no device: before this, "which device?")
  "How many recalls has Hologic had since 2017?"       (a company: before this, every year)
  "software recalls since 2022 - how many?"
  "Which Sigma Spectrum recalls were Class I?"          (a device found by the device search)

The count uses the recall finder's own filters (export/data.recall_where) on the index's recalls
table, so it always equals what the finder shows for the same filters: one row per recalled
product. With it: the companies with the most of them, the categories, the classes (when the
question names none) and the newest three. No BigQuery.

Scope as in answer/rankings.py (a device type -> product codes, a company -> name starts); words
that name neither are looked up with the device search: one device found -> the recalls linked to
its page (recall_links); anything else -> None, and the chatbot answers as before (it asks
"which one?" for an ambiguous name).
"""
from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass

from answer import intents
from answer import rankings
from answer import templates
from export.data import recall_where

TOP = 3                    # companies, newest recalls shown
REASON_CHARS = 140


@dataclass(frozen=True)
class Where:
    """The recalls a question selects: SQL on the recalls table and its parameters."""
    sql: str
    args: list
    scope: rankings.Scope
    device: tuple[str, str] | None = None     # (entity_id, title) of a device found by the search
    manufacturer: str | None = None           # a company's norm (the entry asked about)


def _entry_scope(con: sqlite3.Connection, entry: tuple[str, str]):
    """(scope, device, manufacturer norm) for an entry the question is about (a device page, or
    the previous answer's entry)."""
    kind, eid = entry
    if kind == "device":
        row = con.execute("SELECT title FROM entities WHERE id = ?", (f"device|{eid}",)).fetchone()
        return rankings.Scope(), (eid, row[0] if row else eid), None
    if kind == "product_code":
        return rankings.Scope(codes=(eid,), type_label=None), None, None
    return rankings.Scope(), None, eid                                  # a manufacturer's norm


def where_for(con: sqlite3.Connection, intent: intents.Intent, index=None,
              entry: tuple[str, str] | None = None) -> Where | None:
    """The recalls the question selects, or None when its words name no device type, company or
    single device (the chatbot then answers as before). entry: the entry the question is about
    when its words name none (a device page, or the previous answer's entry): its recalls, not
    every recall."""
    manufacturer = None
    if entry and not intent.scope:
        scope, device, manufacturer = _entry_scope(con, entry)
        return _where(intent, scope, device, manufacturer)
    scope = rankings.resolve_scope(con, intent.scope)
    device = None
    if scope is None:
        res = index.resolve(intent.scope) if index is not None and hasattr(index, "resolve") else None
        hits = getattr(res, "matches", []) if res is not None else []
        if res is None or res.status != "resolved" or len(hits) != 1 or hits[0].kind != "device":
            return None
        device, scope = (hits[0].entity_id, hits[0].title), rankings.Scope()
    return _where(intent, scope, device, manufacturer)


def _where(intent: intents.Intent, scope: rankings.Scope, device: tuple[str, str] | None,
           manufacturer: str | None) -> Where:
    sql, args = recall_where(rankings._recall_filters(intent))
    extra, extra_args = [], []
    if scope.codes:
        extra.append(f"product_code IN ({','.join('?' * len(scope.codes))})")
        extra_args += list(scope.codes)
    if scope.company_words:
        c_sql, c_args = rankings._company_sql("manufacturer_name_norm", scope.company_words)
        extra.append(c_sql[5:])
        extra_args += c_args
    if device:
        extra.append("recall_number IN (SELECT recall_number FROM recall_links WHERE entry_id = ?)")
        extra_args.append(f"device|{device[0]}")
    if manufacturer:
        extra.append("manufacturer_name_norm = ?")
        extra_args.append(manufacturer)
    if extra:
        sql = (sql + " AND " if sql else " WHERE ") + " AND ".join(extra)
    return Where(sql, [*args, *extra_args], scope, device, manufacturer)


def facts(con: sqlite3.Connection, w: Where, intent: intents.Intent) -> dict:
    """Total, top companies, categories, classes and the newest recalls of a selection."""
    q = lambda s, a=(): con.execute(s, [*w.args, *a]).fetchall()          # noqa: E731
    total = q(f"SELECT COUNT(*) FROM recalls{w.sql}")[0][0]
    companies = [] if w.scope.company_words or w.device or w.manufacturer else [
        {"entity_id": m, "title": f, "value": n} for m, f, n in q(
            f"SELECT manufacturer_name_norm, MAX(firm), COUNT(*) AS n FROM recalls{w.sql}"
            f"{' AND' if w.sql else ' WHERE'} manufacturer_name_norm IS NOT NULL "
            f"GROUP BY manufacturer_name_norm ORDER BY n DESC, MAX(firm) LIMIT ?", (TOP,))]
    categories = [{"title": c, "value": n} for c, n in q(
        f"SELECT category, COUNT(*) AS n FROM recalls{w.sql} GROUP BY category ORDER BY n DESC, category")]
    classes = [] if intent.recall_class else [{"title": c or templates.RECALL_LIST_NO_CLASS, "value": n} for c, n in q(
        f"SELECT recall_class, COUNT(*) AS n FROM recalls{w.sql} GROUP BY recall_class ORDER BY n DESC, recall_class")]
    newest = [{"recall_number": r, "recall_class": c, "record_date": d, "firm": f, "product": p, "reason": why}
              for r, c, d, f, p, why in q(
                  f"SELECT recall_number, recall_class, record_date, firm, product, reason_text FROM recalls{w.sql} "
                  f"ORDER BY record_date DESC, recall_number LIMIT ?", (TOP,))]
    return {"total": total, "companies": companies, "categories": categories, "classes": classes, "newest": newest}


def finder_filters(intent: intents.Intent, w: Where, companies_found: set[str]) -> dict | None:
    """The recall finder's URL parameters that show exactly these recalls, or None when the
    finder cannot (a device, several product codes, a company name that stands for several)."""
    if w.device or len(w.scope.codes) > 1 or (w.scope.company_words and len(companies_found) != 1):
        return None
    if w.manufacturer:
        companies_found = {w.manufacturer}
    out = {"class": intent.recall_class.split()[-1] if intent.recall_class else None,
           "category": intent.category, "year_from": intent.year_from, "year_to": intent.year_to,
           "product_code": w.scope.codes[0] if w.scope.codes else None,
           "manufacturer": next(iter(companies_found)) if w.scope.company_words or w.manufacturer else None}
    return {k: v for k, v in out.items() if v is not None}


def _short(text: str | None) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= REASON_CHARS else t[:REASON_CHARS].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def _scope_text(w: Where) -> str:
    if w.device:
        return f" ({w.device[1]})"
    if w.manufacturer:
        return f" ({w.manufacturer.title()})"
    return rankings._scope_text(w.scope)


def render(intent: intents.Intent, w: Where, f: dict, today: dt.date) -> str:
    what = rankings._metric_text(intents.Intent(intents.RANKING, metric="recalls",
                                                recall_class=intent.recall_class, category=intent.category))
    years, scope = rankings._years_text(intent, today), _scope_text(w)
    if not f["total"]:
        return templates.RANKING_NONE.format(metric=what, years=years, scope=scope)
    unit = rankings._one(what) if f["total"] == 1 else what
    lines = [templates.RECALL_LIST_TOTAL.format(n=f"{f['total']:,}", what=unit, years=years, scope=scope)]
    if f["companies"]:
        lines.append(templates.RECALL_LIST_COMPANIES.format(
            items=", ".join(f"{c['title']} ({c['value']:,})" for c in f["companies"])))
    if len(f["categories"]) > 1 or (f["categories"] and not intent.category):
        lines.append(templates.RECALL_LIST_CATEGORIES.format(
            items=", ".join(f"{c['title']} ({c['value']:,})" for c in f["categories"])))
    if f["classes"]:
        lines.append(templates.RECALL_LIST_CLASSES.format(
            items=", ".join(f"{c['title']} ({c['value']:,})" for c in f["classes"])))
    if f["newest"]:
        lines.append(templates.RECALL_LIST_NEWEST)
        for r in f["newest"]:
            lines.append(templates.RECALL_LIST_ITEM.format(
                date=r["record_date"] or templates.RECALL_LIST_NO_DATE,
                klass=r["recall_class"] or templates.RECALL_LIST_NO_CLASS,
                firm=r["firm"] or "", product=_short(r["product"]), reason=_short(r["reason"])))
    return "\n".join(lines)


def answer(intent: intents.Intent, con: sqlite3.Connection, index=None, today: dt.date | None = None,
           entry: tuple[str, str] | None = None) -> dict | None:
    """{status, sections, recall_list}, or None when the question names no recalls the index can
    select (the chatbot then answers as before). entry: see where_for()."""
    today = today or dt.date.today()
    w = where_for(con, intent, index, entry)
    if w is None:
        return None
    f = facts(con, w, intent)
    companies_found = {m for (m,) in con.execute(
        f"SELECT DISTINCT manufacturer_name_norm FROM recalls{w.sql} LIMIT 3", w.args).fetchall() if m}
    finder = finder_filters(intent, w, companies_found)
    notes = [rankings._codes_line(w.scope)] if w.scope.codes else []
    notes.append(templates.RANKING_NOTES["recalls"])
    if w.device:
        notes.append(templates.RECALL_LIST_DEVICE_NOTE)
    sections = [{"kind": "recall_list", "text": render(intent, w, f, today)},
                {"kind": "note", "text": "\n\n".join(n for n in notes if n)}]
    data = {**{k: f[k] for k in ("total", "companies", "categories", "classes")},
            "newest": [{k: r[k] for k in ("recall_number", "recall_class", "record_date", "firm")} for r in f["newest"]],
            "finder": finder, "device": {"entity_id": w.device[0], "title": w.device[1]} if w.device else None,
            "recall_class": intent.recall_class, "category": intent.category,
            "year_from": intent.year_from, "year_to": intent.year_to}
    return {"status": "recall_list", "recall_list": data, "sections": sections}
