"""Suggested questions: starters for an empty chat and follow-ups under an answer.

The assistant answers fixed kinds of questions, so it shows them. Each suggestion is
{"text", "entity"}: the question as shown and, when it is about one entry, that entry, sent with
the question so a click never depends on the device search finding it again.

Every suggestion is checked before it is shown, so a click always gets a real answer:
  - the router classifies it (no BigQuery, a few ms); anything refused, out of scope or with a
    guardrail rule hit is dropped
  - a ranking or glossary suggestion must be read back by answer/intents.py as the same kind
  - a comparison is offered only when the device search resolves it to exactly those two entries
Names come from the search index (the device with the most reports, a device sharing its product
code), so the same code works on every dataset. No BigQuery, no model writes text: the wording is
fixed (templates.SUGGEST).
"""
from __future__ import annotations

import datetime as dt
import re

from answer import intents
from answer import rankings
from answer import templates

MAX = 3
MIN_OVERLAP = 0.5            # a peer device shares at least half of the two product code sets
LABEL_ORDER = ("problems", "recalls", "premarket", "narratives", "counts", "identity")


# GUDID lists some variants of one product as brands ending in a number in brackets ("Dexcom G7
# GSS (161)", "(160)", "(1)"): fine on their own pages, but they read like codes in an example
# question. Grouping them into one site device is open in ISSUES.md.
_VARIANT_SUFFIX = re.compile(r"\(\s*\d+\s*\)\s*$")


def _ok_name(title: str | None) -> bool:
    t = (title or "").strip()
    return bool(t) and t.lower() not in rankings.PLACEHOLDER_NAMES and not rankings.generic_brand(t) \
        and t != templates.RANKING_UNNAMED and len(t) <= 60 and not _VARIANT_SUFFIX.search(t)


def _con(index):
    return getattr(index, "con", None)


def top_devices(index, n: int = 5) -> list[tuple[str, str]]:
    """(entity_id, title) of the n devices with the most reports and a real name."""
    con = _con(index)
    if con is None:
        return []
    out = []
    for eid, title in con.execute("SELECT entity_id, title FROM entities WHERE kind = 'device' "
                                  "ORDER BY reports DESC, title LIMIT 60"):
        if _ok_name(title):
            out.append((eid, title))
            if len(out) == n:
                break
    return out


def top_device(index) -> tuple[str, str] | None:
    """(entity_id, title) of the device with the most reports and a real name."""
    top = top_devices(index, 1)
    return top[0] if top else None


def _cache(index, name: str) -> dict:
    """A dict kept on the index object (it does not change while the process runs); a fresh one
    when the object takes no attributes. On the object, not keyed by id(): ids are reused."""
    try:
        cache = getattr(index, name, None)
        if cache is None:
            cache = {}
            setattr(index, name, cache)
        return cache
    except (AttributeError, TypeError):
        return {}


def peer(index, device_id: str) -> tuple[str, str] | None:
    """peer_uncached(), kept per device on the index (an index scan)."""
    cache = _cache(index, "_vigil_peers")
    if device_id not in cache:
        if len(cache) > 5000:
            cache.clear()
        cache[device_id] = peer_uncached(index, device_id)
    return cache[device_id]


def peer_uncached(index, device_id: str) -> tuple[str, str] | None:
    """(entity_id, title) of a similar device: the one whose product codes overlap most with this
    device's (at least half of the two sets together, Jaccard >= MIN_OVERLAP), then the most
    reports; a real name and a different title. None without one. (The index lists a device's
    codes alphabetically, so "the first code" would be arbitrary: Alaris and Trilogy share two
    monitoring codes but are an infusion pump and a ventilator.)"""
    con = _con(index)
    if con is None:
        return None
    row = con.execute("SELECT product_codes, title FROM entities WHERE id = ?", (f"device|{device_id}",)).fetchone()
    if not row or not row[0]:
        return None
    mine, own = set(row[0].split(",")), (row[1] or "").strip().lower()
    where = " OR ".join("instr(',' || product_codes || ',', ',' || ? || ',') > 0" for _ in mine)
    best = None
    for eid, title, codes, reports in con.execute(
            f"SELECT entity_id, title, product_codes, reports FROM entities WHERE kind = 'device' "
            f"AND entity_id != ? AND ({where}) ORDER BY reports DESC LIMIT 400", (device_id, *sorted(mine))):
        theirs = set((codes or "").split(","))
        overlap = len(mine & theirs) / len(mine | theirs)
        if overlap < MIN_OVERLAP or not _ok_name(title) or title.strip().lower() == own:
            continue
        key = (overlap, reports)
        if best is None or key > best[0]:
            best = (key, (eid, title))
    return best[1] if best else None


def _compare_text(index, a: tuple[str, str], b: tuple[str, str]) -> str | None:
    """"Compare A and B" when the device search resolves it to exactly these two devices."""
    text = templates.SUGGEST["compare"].format(a=a[1], b=b[1])
    try:
        res = index.resolve(text)
    except Exception:                                   # noqa: BLE001 (a fake index in tests)
        return None
    ids = [m.entity_id for m in getattr(res, "matches", [])]
    return text if res.status == "several" and sorted(ids) == sorted([a[0], b[0]]) else None


def _s(text: str, entity: tuple[str, str] | None = None) -> dict:
    return {"text": text, "entity": {"entity_type": entity[0], "entity_id": entity[1]} if entity else None}


def _router_ok(router, text: str, kind: str | None = None) -> bool:
    """Whether the chatbot would answer the suggestion, as answer/pipeline.py decides: no refusal,
    no out of scope, no rule hit; for a glossary question only a rule hit refuses (the pipeline's
    glossary_over_model: the definition is shown when the classifier alone flagged it)."""
    if router is None:
        return True
    try:
        d = router.classify(text)
    except Exception:                                   # noqa: BLE001
        return False
    if d.get("rule_hits"):
        return False
    if kind == intents.GLOSSARY:
        return d.get("reply_kind") in (None, "medical_refusal", "scope")
    return d.get("reply_kind") is None and not d.get("out_of_scope")


def _checked(items: list[dict], router, today: dt.date, limit: int = MAX) -> list[dict]:
    """The suggestions the router answers and the intent patterns read as meant, in order; at
    most `limit`, no repeats."""
    out, seen = [], set()
    for s in items:
        text, want = s["text"], s.pop("_kind", None)
        if text in seen:
            continue
        if want is not None:
            got = intents.detect(text, today)
            if got is None or got.kind != want:
                continue
        if not _router_ok(router, text, want):
            continue
        seen.add(text)
        out.append(s)
        if len(out) == limit:
            break
    return out


def _last_year(today: dt.date) -> int:
    return today.year - 1


def starters(index, router=None, entity: tuple[str, str] | None = None, title: str | None = None,
             today: dt.date | None = None) -> list[dict]:
    """Starter questions. With an entity (a device page): questions about it. Without: one per
    kind the assistant answers (device facts, ranking, recall ranking, comparison, glossary),
    kept per index, router and day (they name last year, and building them costs index scans)."""
    today = today or dt.date.today()
    if not entity:
        cache = _cache(index, "_vigil_starters")
        key = (id(router), today)
        if key not in cache:
            cache.clear()                       # one router, one day at a time
            cache[key] = _build_starters(index, router, today)
        return [dict(s) for s in cache[key]]
    return _build_starters(index, router, today, entity, title)


def _build_starters(index, router, today: dt.date, entity: tuple[str, str] | None = None,
                    title: str | None = None) -> list[dict]:
    items: list[dict] = []
    if entity:
        name = title or entity[1]
        for label in ("counts", "problems", "recalls", "narratives", "premarket"):
            items.append(_s(templates.SUGGEST[label].format(name=name), entity))
        return _checked(items, router, today, limit=4)
    year = _last_year(today)
    top = top_device(index)
    if top:
        items.append(_s(templates.SUGGEST["counts"].format(name=top[1]), ("device", top[0])))
    items.append({**_s(templates.SUGGEST["ranking_start"].format(year=year)), "_kind": intents.RANKING})
    items.append({**_s(templates.SUGGEST["recall_ranking_start"].format(year=year)), "_kind": intents.RANKING})
    for dev in top_devices(index, 5):              # the first top device with a valid comparison
        other = peer(index, dev[0])
        cmp = _compare_text(index, dev, other) if other else None
        if cmp:
            items.append({**_s(cmp), "_kind": intents.COMPARE})
            break
    items.append({**_s(templates.SUGGEST["glossary_start"]), "_kind": intents.GLOSSARY})
    return _checked(items, router, today, limit=5)


def _has_entry(index, kind: str, entity_id: str | None) -> bool:
    """Whether the index holds the entry (a recall firm need not be a MAUDE company)."""
    con = _con(index)
    if con is None or not entity_id:
        return False
    return con.execute("SELECT 1 FROM entities WHERE id = ?", (f"{kind}|{entity_id}",)).fetchone() is not None


def _ranking_follow_ups(out: dict, today: dt.date, index=None) -> list[dict]:
    r = out.get("ranking") or {}
    rows = [row for row in r.get("rows") or [] if row.get("kind") in ("device", "manufacturer", "product_code")
            and _ok_name(row.get("title")) and _has_entry(index, row["kind"], row.get("entity_id"))]
    items = []
    if rows:
        first = rows[0]
        items.append(_s(templates.SUGGEST["counts"].format(name=first["title"]), (first["kind"], first["entity_id"])))
    # the same ranking by another measure: written as a question the patterns read back
    other = {"deaths": "injuries", "injuries": "deaths", "malfunctions": "deaths", "reports": "deaths",
             "recalls": None}.get(r.get("metric"))
    if other and r.get("target") in ("device", "manufacturer", "product_code"):
        what = {"device": "devices", "manufacturer": "companies", "product_code": "product codes"}[r["target"]]
        scope = r.get("type_label")
        years = rankings._years_text(intents.Intent(intents.RANKING, year_from=r.get("year_from"),
                                                    year_to=r.get("year_to")), today)
        text = templates.SUGGEST["ranking_other"].format(
            what=what, metric=templates.RANKING_METRICS[other], years=years,
            scope=f" among {scope}s" if scope and not scope.endswith("s") else (f" among {scope}" if scope else ""))
        items.append({**_s(text), "_kind": intents.RANKING})
    return items


GLOSSARY_NEXT = {
    "class_1": ("class_2", "recall_ranking"), "class_2": ("class_3", "class_1"), "class_3": ("recall_classes",),
    "recall_classes": ("recall", "recall_ranking"), "recall": ("enforcement", "recall_classes"),
    "enforcement": ("recall",), "udi": ("udi_di", "matched"), "udi_di": ("gudid", "matched"),
    "product_code": ("gudid", "ranking"), "maude": ("adverse_event", "gudid"), "gudid": ("udi_di", "maude"),
    "adverse_event": ("malfunction", "injury"), "malfunction": ("injury", "death"),
    "injury": ("death", "malfunction"), "death": ("adverse_event", "ranking"),
    "matched": ("possible_match", "udi"), "possible_match": ("matched",),
}


def _glossary_follow_ups(out: dict, today: dt.date) -> list[dict]:
    term = (out.get("intent") or {}).get("term")
    items = []
    for nxt in GLOSSARY_NEXT.get(term, ()):
        if nxt == "recall_ranking":
            items.append({**_s(templates.SUGGEST["recall_ranking_start"].format(year=_last_year(today))),
                          "_kind": intents.RANKING})
        elif nxt == "ranking":
            items.append({**_s(templates.SUGGEST["ranking_start"].format(year=_last_year(today))),
                          "_kind": intents.RANKING})
        else:
            items.append({**_s(templates.SUGGEST_TERMS[nxt]), "_kind": intents.GLOSSARY})
    return items


def _recall_list_follow_ups(out: dict, today: dt.date) -> list[dict]:
    """After a recall count: the companies with the most of them, and what the class means."""
    r = out.get("recall_list") or {}
    items = []
    if not r.get("device"):
        years = rankings._years_text(intents.Intent(intents.RANKING, year_from=r.get("year_from"),
                                                    year_to=r.get("year_to")), today)
        what = " ".join(w for w in (r.get("recall_class"),
                                    templates.RANKING_CATEGORIES.get(r.get("category") or "")) if w)
        items.append({**_s(templates.SUGGEST["recall_ranking"].format(what=f"{what} " if what else "", years=years)),
                      "_kind": intents.RANKING})
    else:
        d = r["device"]
        items.append(_s(templates.SUGGEST["problems"].format(name=d["title"]), ("device", d["entity_id"])))
    term = {"Class I": "class_1", "Class II": "class_2", "Class III": "class_3"}.get(r.get("recall_class"), "recall_classes")
    items.append({**_s(templates.SUGGEST_TERMS[term]), "_kind": intents.GLOSSARY})
    return items


def follow_ups(out: dict, index, router=None, today: dt.date | None = None) -> list[dict]:
    """Up to MAX suggested next questions for an answer (chatbot.answer() output)."""
    today = today or dt.date.today()
    status = out.get("status")
    found = [e for e in out.get("entities") or [] if e.get("found")]
    items: list[dict] = []
    if status == "answered" and len(found) == 1:
        e = found[0]
        key, name = (e["type"], e["id"]), e.get("title") or e["id"]
        if e["type"] == "product_code":
            name = f"product code {e['id']}"
        asked = set(out.get("run_queries") or [])
        for label in LABEL_ORDER:
            if label not in asked and (label != "identity" or e["type"] != "product_code"):
                items.append(_s(templates.SUGGEST[label].format(name=name), key))
        items = items[:2]
        if e["type"] == "device":
            other = peer(index, e["id"])
            cmp = _compare_text(index, (e["id"], name), other) if other else None
            if cmp:
                items.append({**_s(cmp), "_kind": intents.COMPARE})
    elif status == "answered" and len(found) >= 2:
        for e in found[:2]:
            items.append(_s(templates.SUGGEST["problems"].format(name=e.get("title") or e["id"]), (e["type"], e["id"])))
        items.append(_s(templates.SUGGEST["recalls"].format(name=found[0].get("title") or found[0]["id"]),
                        (found[0]["type"], found[0]["id"])))
    elif status == "ranking":
        items = _ranking_follow_ups(out, today, index)
    elif status == "glossary":
        items = _glossary_follow_ups(out, today)
    elif status == "recall_list":
        items = _recall_list_follow_ups(out, today)
    elif status == "pma":
        items = [{**_s(templates.SUGGEST_TERMS[t]), "_kind": intents.GLOSSARY}
                 for t in ("pma_supplement", "pma_vs_510k")]
    elif status == "premarket_number":
        number = ((out.get("intent") or {}).get("scope") or "").upper()
        term = "de_novo" if number.startswith("DEN") else "hde" if number.startswith("H") else "510k"
        items = [{**_s(templates.SUGGEST_TERMS[t]), "_kind": intents.GLOSSARY}
                 for t in (term, "pma_vs_510k")]
    else:
        return starters(index, router, today=today)[:2] if status in (
            "help", "unclear", "need_device", "not_found", "ranking_scope", "refused") else []
    return _checked(items, router, today)
