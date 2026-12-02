"""Side-by-side answers for "Compare X and Y", "X vs Y" (answer/intents.py COMPARE).

Built from the device_summary() results the chatbot fetches anyway for each named entry, so a
comparison costs no extra query. One table (entries as columns, facts as rows) and a few fixed
lines that say which count is larger, never which device is better: counts are reports, not
rates, and the answer says so. The table goes to the website as data (section 'table'); the
text form is a list, because the chat shows bold, italic and lists only.

Pure functions.
"""
from __future__ import annotations

from answer import templates

# (key, the facts it reads). Order = rows of the table.
ROWS = ("reports", "deaths", "injuries", "malfunctions", "matched", "possible", "recalls",
        "top_problem", "years")
EVENT_ROWS = {"deaths": "Death", "injuries": "Injury", "malfunctions": "Malfunction"}
# Counts the difference lines compare, in this order; a metric named in the question goes first.
COMPARED = ("deaths", "injuries", "malfunctions", "recalls")
MAX_ENTRIES = 3


def _title(facts: dict) -> str:
    e = facts["entity"]
    if e["type"] == "product_code":
        return f"Product code {e['id']}"
    return e.get("title") or e["id"]


def _value(facts: dict, key: str):
    c = facts["counts"]
    if key == "reports":
        return c["total_reports"]
    if key in EVENT_ROWS:
        return (c.get("by_event_type") or {}).get(EVENT_ROWS[key], 0)
    if key == "matched":
        return (c.get("model_reports") or 0) if facts["entity"]["type"] == "device" else None
    if key == "possible":
        return (c.get("possible_reports") or 0) if facts["entity"]["type"] == "device" else None
    if key == "recalls":
        return facts["recalls"]["total"]
    if key == "top_problem":
        top = (facts.get("problems") or {}).get("device") or []
        return top[0]["term"] if top else None
    if key == "years":
        years = sorted(int(y) for y in c.get("by_year") or {})
        return None if not years else (str(years[0]) if years[0] == years[-1] else f"{years[0]}–{years[-1]}")
    raise ValueError(key)


def table(facts_list: list[dict]) -> dict:
    """{columns: [{type, id, title, subtitle}], rows: [{key, label, values}]}: entries as
    columns, facts as rows. A row nobody has a value for (matched, possible for non-devices) is
    left out. Pure."""
    cols = [{"type": f["entity"]["type"], "id": f["entity"]["id"], "title": _title(f),
             "subtitle": f["entity"].get("subtitle")} for f in facts_list]
    rows = []
    for key in ROWS:
        values = [_value(f, key) for f in facts_list]
        if all(v in (None, 0) for v in values) and key in ("matched", "possible"):
            continue
        if all(v is None for v in values):
            continue
        rows.append({"key": key, "label": templates.COMPARE_ROWS[key], "values": values})
    return {"columns": cols, "rows": rows}


def _num(v) -> str:
    return f"{v:,}" if isinstance(v, int) else (v if v is not None else "–")


def difference_lines(tbl: dict, metric: str | None = None) -> list[str]:
    """Which entry has more of each count, in fixed words. The question's metric first. Pure."""
    names = [c["title"] for c in tbl["columns"]]
    by_key = {r["key"]: r["values"] for r in tbl["rows"]}
    keys = ([metric] if metric in COMPARED else []) + [k for k in COMPARED if k != metric]
    lines = []
    for key in keys:
        vals = by_key.get(key)
        if not vals or any(not isinstance(v, int) for v in vals) or not any(vals):
            continue
        what = templates.COMPARE_METRICS[key]
        order = sorted(range(len(vals)), key=lambda i: (-vals[i], i))
        if len(vals) == 2:
            a, b = order
            if vals[a] == vals[b]:
                lines.append(templates.COMPARE_SAME.format(a=names[0], b=names[1], what=what, n=_num(vals[a])))
            else:
                lines.append(templates.COMPARE_MORE.format(a=names[a], b=names[b], what=what,
                                                           x=_num(vals[a]), y=_num(vals[b])))
        else:
            rest = ", ".join(f"{names[i]} ({_num(vals[i])})" for i in order[1:])
            lines.append(templates.COMPARE_MOST.format(a=names[order[0]], what=what,
                                                       x=_num(vals[order[0]]), rest=rest))
    return lines


def section(tbl: dict, facts_list: list[dict], metric: str | None = None) -> dict:
    """The comparison section: `text` (the whole answer as chat text: one list line per fact, the
    difference lines, the notes) and, for the website, `table`, `differences` and `notes`."""
    names = [c["title"] for c in tbl["columns"]]
    lines = [templates.COMPARE_TITLE]
    for r in tbl["rows"]:
        lines.append(f"- **{r['label']}:** " + " · ".join(f"{n} {_num(v)}" for n, v in zip(names, r["values"])))
    diff = difference_lines(tbl, metric)
    if diff:
        lines.append("")
        lines += diff
    notes = _notes(tbl, facts_list)
    return {"kind": "compare", "text": "\n".join(lines) + "\n\n" + notes, "table": tbl,
            "title": templates.COMPARE_TITLE, "differences": diff, "notes": notes}


def render(tbl: dict, facts_list: list[dict], metric: str | None = None) -> str:
    """The comparison as chat text (section()['text'])."""
    return section(tbl, facts_list, metric)["text"]


def _notes(tbl: dict, facts_list: list[dict]) -> str:
    codes = [set((f["entity"].get("product_codes") or [])) for f in facts_list
             if f["entity"]["type"] == "device"]
    notes = []
    if len(codes) >= 2 and all(codes) and not set.intersection(*codes):
        notes.append(templates.COMPARE_CODES_DIFFER)
    if len({c["type"] for c in tbl["columns"]}) > 1:
        notes.append(templates.COMPARE_KINDS_DIFFER)
    if any(c["type"] == "device" for c in tbl["columns"]):
        notes.append(templates.COMPARE_DEVICE_LINKS)
    notes.append(templates.COMPARE_NOTE)
    return " ".join(notes)
