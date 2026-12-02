"""Answers for ranking questions (answer/intents.py RANKING), from the search index: no BigQuery.

  "Which insulin pumps had the most death reports in 2025?"
  "Rank insulin pump makers by number of recalls"
  "Top 3 manufacturers by Class I recalls since 2022"
  "What year had the most device recalls?"

Where the numbers come from (all in the index file, built at deploy from the summary tables):
  reports, deaths, injuries,   entity_years (index version 5): reports per entry, year and event
  malfunctions                 type, the same confident counts as the device pages (UDI links and
                               reports matched by device details; possible matches are not in them).
                               An older index has all-time totals only (entities): years and
                               malfunctions then get NEEDS_NEWER_INDEX, never a wrong number.
  recalls                      the recalls table with the recall finder's own filters
                               (export/data.recall_where), so the counts equal the finder's; one row
                               per recall product. For devices: the recalls linked to each device
                               page (recall_links).

Scope (the words intents.detect() left): a device type (device_search/device_types.match: product
codes) and/or a company (the first words of the company name; aliases.json: philips ->
respironics). Ranking manufacturers within a device type adds up the reports of each company's
devices with those product codes, and the answer says so: a manufacturer's own total covers all
its products. A scope that names neither is not guessed: SCOPE_UNKNOWN asks.
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
from dataclasses import dataclass, field

from answer import intents
from answer import templates
from device_search import device_types
from device_search.build_index import load_aliases
from export.data import recall_where
from export.filters import CATEGORY_SLUGS, Filters

REPORT_METRICS = ("reports", "deaths", "injuries", "malfunctions")
# GUDID brand names that name no product ("NA": 289 devices with 113,108 reports on PROD,
# 2026-12-02). Their reports are real (UDI links), so a report ranking shows them as an unnamed
# device of their company. A recall ranking leaves them out, with the generic words below: their
# recalls were matched by that word in the recall text (entity_recalls), which says nothing.
PLACEHOLDER_NAMES = ("na", "n/a", "n.a.", "n a", "none", "unknown", "null", "not applicable",
                     "no brand", "-", "--", "---", "tbd", ".")
GENERIC_NAMES = ("generic", "no name")


def generic_brand(title: str | None) -> bool:
    """A brand that is only device words ("VENTILATOR", "Instrument", "infusion pump"): every
    word is in FDA's product code names. Such a brand is linked to every recall whose text has the
    word, so a recall ranking leaves it out. Real brands (MEDLINE, VITROS, Impella) are not FDA
    vocabulary. Pure but for the FDA names."""
    ws = re.findall(r"[a-z0-9]+", (title or "").lower())
    vocab = _fda_vocabulary()

    def device_word(w: str) -> bool:
        # as written, or a regular plural ("screws", "boxes"); "vitros" is not "vitro" + s
        return (w in vocab or (w.endswith("es") and w[:-2] in vocab)
                or (w.endswith("s") and w[:-1] in vocab and not w[:-1].endswith("o")))
    return bool(ws) and all(device_word(w) for w in ws)


def _fda_vocabulary() -> frozenset[str]:
    """The words of FDA's product code names, as written (lower case)."""
    global _VOCAB
    if _VOCAB is None:
        _VOCAB = frozenset(w for n, _ in device_types.product_codes().values()
                           for w in re.findall(r"[a-z0-9]+", n.lower()))
    return _VOCAB


_VOCAB: frozenset[str] | None = None
CODES_LISTED = 5               # product codes named in the answer; the rest as "and N more"


@dataclass(frozen=True)
class Scope:
    """What a ranking is limited to."""
    codes: tuple[str, ...] = ()            # product codes of a device type
    type_label: str | None = None          # "insulin pump"
    company_words: tuple[str, ...] = ()    # name starts: ("medtronic",) or ("respironics", "philips")
    company_label: str | None = None       # "medtronic" as the user wrote it

    @property
    def empty(self) -> bool:
        return not self.codes and not self.company_words


@dataclass
class Result:
    rows: list[dict] = field(default_factory=list)   # {kind, id, entity_id, title, subtitle, value}
    note_key: str | None = None                      # extra note: templates.RANKING_NOTES key
    problem: str | None = None                       # a templates text instead of a list


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                       (name,)).fetchone() is not None


def _company_words(con: sqlite3.Connection, phrase: str) -> tuple[str, ...]:
    """The company-name starts a phrase stands for, if some company in the index has one: the
    phrase itself ("medtronic") plus its aliases ("philips" -> "respironics")."""
    p = " ".join(phrase.lower().split()) if phrase else ""
    if not p:
        return ()
    starts = (p, *load_aliases().get(p, []))
    found = [s for s in starts
             if con.execute("SELECT 1 FROM entities WHERE company_norm = ? OR company_norm LIKE ? LIMIT 1",
                            (s, f"{s} %")).fetchone()]
    return tuple(found)


def resolve_scope(con: sqlite3.Connection, phrase: str | None) -> Scope | None:
    """The scope a phrase names; Scope() for no phrase; None when it names neither a device type
    nor a company (the answer then asks)."""
    if not phrase:
        return Scope()
    dt_match = device_types.match(phrase)
    rest = dt_match.rest if dt_match else phrase
    company = _company_words(con, rest) if rest else ()
    if rest and not company:
        return None                 # words left that are no company: not guessed
    return Scope(codes=dt_match.codes if dt_match else (), type_label=dt_match.label if dt_match else None,
                 company_words=company, company_label=rest or None)


def _codes_sql(column: str, codes: tuple[str, ...]) -> tuple[str, list]:
    """Entities whose comma-joined product codes contain one of codes."""
    if not codes:
        return "", []
    return (" AND (" + " OR ".join(f"instr(',' || {column} || ',', ',' || ? || ',') > 0" for _ in codes) + ")",
            list(codes))


def _company_sql(column: str, words: tuple[str, ...]) -> tuple[str, list]:
    if not words:
        return "", []
    parts, args = [], []
    for w in words:
        parts.append(f"({column} = ? OR {column} LIKE ?)")
        args += [w, f"{w} %"]
    return " AND (" + " OR ".join(parts) + ")", args


def _years_sql(intent: intents.Intent) -> tuple[str, list]:
    sql, args = "", []
    if intent.year_from:
        sql += " AND y.year >= ?"
        args.append(intent.year_from)
    if intent.year_to:
        sql += " AND y.year <= ?"
        args.append(intent.year_to)
    return sql, args


def _rows(cur) -> list[dict]:
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def rank_reports(con: sqlite3.Connection, intent: intents.Intent, scope: Scope) -> Result:
    """Devices, manufacturers or product codes by reports, deaths, injuries or malfunctions."""
    m, target, top = intent.metric, intent.target, intent.top_n
    if target == "manufacturer" and scope.company_words:
        return Result(problem="RANKING_UNSUPPORTED")       # companies within a company
    if target == "product_code" and scope.company_words:
        return Result(problem="RANKING_UNSUPPORTED")
    years = bool(intent.year_from or intent.year_to)
    has_years = _has_table(con, "entity_years")
    # All-time reports, deaths and injuries come from the entities totals: exactly the device
    # pages' numbers (entity_years has no row for a report without a date). Years, malfunctions
    # and companies within a device type need entity_years.
    use_totals = not years and m != "malfunctions" and not (target == "manufacturer" and scope.codes)
    if use_totals or not has_years:
        if years or m == "malfunctions":
            return Result(problem="NEEDS_NEWER_INDEX")
        if target == "manufacturer" and scope.codes:
            return Result(problem="NEEDS_NEWER_INDEX")
        kind = target
        where, args = f"kind = ? AND {m} > 0", [kind]
        c_sql, c_args = _codes_sql("product_codes", scope.codes) if kind == "device" else ("", [])
        if kind == "product_code" and scope.codes:
            c_sql, c_args = f" AND entity_id IN ({','.join('?' * len(scope.codes))})", list(scope.codes)
        co_sql, co_args = _company_sql("company_norm", scope.company_words)
        cur = con.execute(f"SELECT kind, id, entity_id, title, subtitle, {m} AS value FROM entities "
                          f"WHERE {where}{c_sql}{co_sql} ORDER BY value DESC, title LIMIT ?",
                          [*args, *c_args, *co_args, top])
        return Result(_rows(cur))
    y_sql, y_args = _years_sql(intent)
    if target == "manufacturer" and scope.codes:
        # each company's devices with these product codes (a manufacturer's own total covers all)
        c_sql, c_args = _codes_sql("e.product_codes", scope.codes)
        cur = con.execute(
            f"SELECT 'company' AS kind, NULL AS id, e.company_norm AS entity_id, "
            f"MAX(e.subtitle) AS title, NULL AS subtitle, SUM(y.{m}) AS value "
            f"FROM entity_years AS y JOIN entities AS e ON e.id = y.id "
            f"WHERE y.kind = 'device'{y_sql}{c_sql} AND e.company_norm IS NOT NULL "
            f"GROUP BY e.company_norm HAVING value > 0 ORDER BY value DESC, title LIMIT ?",
            [*y_args, *c_args, top])
        return Result(_rows(cur), note_key="company_devices")
    kind = target
    if kind == "device":
        c_sql, c_args = _codes_sql("e.product_codes", scope.codes)
    elif scope.codes:
        c_sql, c_args = f" AND e.entity_id IN ({','.join('?' * len(scope.codes))})", list(scope.codes)
    else:
        c_sql, c_args = "", []
    co_sql, co_args = _company_sql("e.company_norm", scope.company_words)
    cur = con.execute(
        f"SELECT e.kind, e.id, e.entity_id, e.title, e.subtitle, SUM(y.{m}) AS value "
        f"FROM entity_years AS y JOIN entities AS e ON e.id = y.id "
        f"WHERE y.kind = ?{y_sql}{c_sql}{co_sql} "
        f"GROUP BY e.id HAVING value > 0 ORDER BY value DESC, e.title LIMIT ?",
        [kind, *y_args, *c_args, *co_args, top])
    return Result(_rows(cur))


def _recall_filters(intent: intents.Intent) -> Filters:
    return Filters(categories=(CATEGORY_SLUGS[intent.category],) if intent.category else (),
                   classes=(intent.recall_class.split()[-1],) if intent.recall_class else (),
                   year_from=intent.year_from, year_to=intent.year_to)


def rank_recalls(con: sqlite3.Connection, intent: intents.Intent, scope: Scope) -> Result:
    """Devices, manufacturers, product codes or years by recalls (the recall finder's rows)."""
    where, args = recall_where(_recall_filters(intent))
    extra, extra_args = [], []
    if scope.codes:
        extra.append(f"product_code IN ({','.join('?' * len(scope.codes))})")
        extra_args += list(scope.codes)
    if scope.company_words and intent.target != "device":
        sql, a = _company_sql("manufacturer_name_norm", scope.company_words)
        extra.append(sql[5:])                     # without the leading " AND "
        extra_args += a
    if extra:
        where = (where + " AND " if where else " WHERE ") + " AND ".join(extra)
    args = [*args, *extra_args]
    top, target = intent.top_n, intent.target
    if target == "year":
        cur = con.execute(f"SELECT 'year' AS kind, NULL AS id, substr(record_date, 1, 4) AS entity_id, "
                          f"substr(record_date, 1, 4) AS title, NULL AS subtitle, COUNT(*) AS value "
                          f"FROM recalls{where}{' AND' if where else ' WHERE'} record_date IS NOT NULL "
                          f"GROUP BY entity_id ORDER BY value DESC, entity_id DESC LIMIT ?", [*args, top])
        return Result(_rows(cur))
    if target == "manufacturer":
        cur = con.execute(f"SELECT 'manufacturer' AS kind, 'manufacturer|' || manufacturer_name_norm AS id, "
                          f"manufacturer_name_norm AS entity_id, MAX(firm) AS title, NULL AS subtitle, "
                          f"COUNT(*) AS value FROM recalls{where}{' AND' if where else ' WHERE'} "
                          f"manufacturer_name_norm IS NOT NULL GROUP BY manufacturer_name_norm "
                          f"ORDER BY value DESC, title LIMIT ?", [*args, top])
        return Result(_rows(cur))
    if target == "product_code":
        cur = con.execute(f"SELECT 'product_code' AS kind, 'product_code|' || product_code AS id, "
                          f"product_code AS entity_id, 'Product code ' || product_code AS title, "
                          f"NULL AS subtitle, COUNT(*) AS value FROM recalls{where}"
                          f"{' AND' if where else ' WHERE'} product_code IS NOT NULL "
                          f"GROUP BY product_code ORDER BY value DESC, product_code LIMIT ?", [*args, top])
        return Result(_rows(cur))
    # devices: the recalls linked to each device page. Counted on recall_links' key (entry ids
    # 'device|...'), names joined for the counted rows only; without a filter no recalls scan.
    co_sql, co_args = _company_sql("e.company_norm", scope.company_words)
    skip = PLACEHOLDER_NAMES + GENERIC_NAMES
    in_sql = f" AND l.recall_number IN (SELECT recall_number FROM recalls{where})" if where else ""
    cur = con.execute(
        f"WITH c AS (SELECT l.entry_id, COUNT(DISTINCT l.recall_number) AS value FROM recall_links AS l "
        f"WHERE l.entry_id >= 'device|' AND l.entry_id < 'device}}'{in_sql} GROUP BY l.entry_id) "
        f"SELECT e.kind, e.id, e.entity_id, e.title, e.subtitle, c.value FROM c "
        f"JOIN entities AS e ON e.id = c.entry_id "
        f"WHERE lower(trim(e.title)) NOT IN ({','.join('?' * len(skip))}){co_sql} "
        f"ORDER BY c.value DESC, e.title LIMIT ?", [*args, *skip, *co_args, top * 20])
    rows = [r for r in _rows(cur) if not generic_brand(r["title"])][:top]
    return Result(rows, note_key="device_recalls")


# ── text ──────────────────────────────────────────────────────────────────────

def _years_text(intent: intents.Intent, today: dt.date) -> str:
    a, b = intent.year_from, intent.year_to
    if a and b:
        return f" in {a}" if a == b else f" from {a} to {b}"
    if a:
        return f" since {a}"
    if b:
        return f" up to {b}"
    return ""


def _metric_text(intent: intents.Intent) -> str:
    """"death reports", "Class I software recalls", ..."""
    if intent.metric == "recalls":
        words = " ".join(w for w in (intent.recall_class,
                                     templates.RANKING_CATEGORIES.get(intent.category or "")) if w)
        return f"{words} recalls" if words else "recalls"
    return templates.RANKING_METRICS[intent.metric]


def _scope_text(scope: Scope) -> str:
    """" (insulin pump, Medtronic)", " (product code LZG)" or ""."""
    parts = []
    if scope.type_label:
        parts.append(scope.type_label)
    elif scope.codes:
        parts.append("product code " + ", ".join(scope.codes))
    if scope.company_label:
        parts.append(scope.company_label.title())
    return f" ({', '.join(parts)})" if parts else ""


def _one(unit: str) -> str:
    """"death reports" -> "death report", "Class I recalls" -> "Class I recall"."""
    return unit[:-1] if unit.endswith("s") else unit


def _subtitle(row: dict) -> str | None:
    """What follows a row's name: a device's company; a product code's FDA name; nothing for a
    manufacturer (its index subtitle lists product codes)."""
    if row.get("kind") == "product_code":
        return device_types.name_of(row.get("entity_id") or "")
    if row.get("kind") in ("manufacturer", "company", "year"):
        return None
    return row.get("subtitle")


def _codes_line(scope: Scope) -> str | None:
    if not scope.codes:
        return None
    named = [f"{c} ({device_types.name_of(c) or 'no FDA name'})" for c in scope.codes[:CODES_LISTED]]
    more = len(scope.codes) - CODES_LISTED
    return templates.RANKING_CODES.format(
        codes="; ".join(named) + (f"; and {more} more" if more > 0 else ""))


def display(row: dict, intent: intents.Intent) -> tuple[str, str | None, str]:
    """A row as shown: its name ("Unnamed device" for a placeholder brand), what follows the name
    (company, FDA name or None) and the unit ("death reports" / "death report"). Pure."""
    sub = _subtitle(row)
    title = row["title"]
    if row.get("kind") == "device" and (title or "").strip().lower() in PLACEHOLDER_NAMES:
        title = templates.RANKING_UNNAMED
        sub = f"{sub}, {templates.RANKING_NO_BRAND}" if sub else templates.RANKING_NO_BRAND
    unit = _metric_text(intent)
    return title, (sub if sub and sub != title else None), (_one(unit) if row["value"] == 1 else unit)


def heading(intent: intents.Intent, scope: Scope, result: Result, today: dt.date) -> str:
    target = "company_devices" if result.note_key == "company_devices" else intent.target
    return templates.RANKING_TITLE[target].format(
        metric=_metric_text(intent), years=_years_text(intent, today), scope=_scope_text(scope))


def finder_filters(intent: intents.Intent, scope: Scope) -> dict | None:
    """The recall finder's filters (its URL parameters) that show exactly the recalls a recall
    ranking counted, or None when the finder cannot (more than one product code, a company
    scope) or the ranking is not about recalls. Pure."""
    if intent.metric != "recalls" or len(scope.codes) > 1 or scope.company_words:
        return None
    out = {"class": intent.recall_class.split()[-1] if intent.recall_class else None,
           "category": intent.category, "year_from": intent.year_from, "year_to": intent.year_to,
           "product_code": scope.codes[0] if scope.codes else None}
    return {k: v for k, v in out.items() if v is not None}


def render(intent: intents.Intent, scope: Scope, result: Result, today: dt.date) -> list[dict]:
    """The answer's sections: the list (or why there is none) and its notes."""
    target = "company_devices" if result.note_key == "company_devices" else intent.target
    head = heading(intent, scope, result, today)
    sections = []
    if result.problem:
        sections.append({"kind": "ranking", "text": getattr(templates, result.problem)})
        return sections
    if not result.rows:
        sections.append({"kind": "ranking", "text": templates.RANKING_NONE.format(
            metric=_metric_text(intent), years=_years_text(intent, today), scope=_scope_text(scope))})
    else:
        items = []
        for r in result.rows:
            title, sub, unit = display(r, intent)
            sub = f" ({sub})" if sub else ""
            items.append(f"- **{title}**{sub}: {r['value']:,} {unit}")
        sections.append({"kind": "ranking", "text": head + "\n" + "\n".join(items)})
    codes = _codes_line(scope)
    notes = [codes] if codes else []
    if intent.metric == "recalls":
        notes.append(templates.RANKING_NOTES["recalls"])
        if result.note_key == "device_recalls":
            notes.append(templates.RANKING_NOTES["device_recalls"])
    else:
        notes.append(templates.RANKING_NOTES[target if target in templates.RANKING_NOTES else "device"])
        notes.append(templates.DISCLAIMER)
    sections.append({"kind": "note", "text": "\n\n".join(notes)})
    return sections


def answer(intent: intents.Intent, con: sqlite3.Connection, today: dt.date | None = None) -> dict:
    """{status, sections, ranking}: one ranking answer. status: ranking | ranking_scope."""
    today = today or dt.date.today()
    scope = resolve_scope(con, intent.scope)
    if scope is None:
        return {"status": "ranking_scope", "ranking": None, "sections": [
            {"kind": "ranking", "text": templates.RANKING_SCOPE_UNKNOWN.format(phrase=intent.scope)}]}
    result = (rank_recalls(con, intent, scope) if intent.metric == "recalls"
              else rank_reports(con, intent, scope))
    # For the website: the heading and each row as shown, so it can make the rows links (by kind
    # and id, never from text) and offer the recall finder with the same filters.
    rows = []
    for r in result.rows:
        title, sub, unit = display(r, intent)
        rows.append({**{k: r.get(k) for k in ("kind", "id", "entity_id", "value")},
                     "title": title, "subtitle": sub, "unit": unit})
    data = {"target": intent.target, "metric": intent.metric, "year_from": intent.year_from,
            "year_to": intent.year_to, "recall_class": intent.recall_class, "category": intent.category,
            "codes": list(scope.codes), "company": list(scope.company_words),
            "type_label": scope.type_label, "company_label": scope.company_label,
            "problem": result.problem, "heading": heading(intent, scope, result, today) if rows else None,
            "finder": finder_filters(intent, scope), "rows": rows}
    return {"status": "ranking", "ranking": data, "sections": render(intent, scope, result, today)}
