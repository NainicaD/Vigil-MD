"""Device types in a question ("insulin pumps", "cpap", "hip implants") -> FDA product codes.

Three steps, most precise first:
  1. a product code named as such: "product code LZG", or a lone "LZG" that is no alias (checked
     after step 2: "cgm" and "icd" are also FDA codes for unrelated devices)
  2. device_types.json: types people name that FDA's names do not say word for word ("cpap",
     "cgm", "pacemaker"), each with its codes or the start of FDA's name for a family
  3. FDA's product code names (product_codes.json, from openFDA's classification): the codes
     whose name has every word of the phrase ("infusion pump" -> "Pump, Infusion"), when that
     is a small set (at most MAX_FDA_NAME_CODES); a broader match is no match

A type can be named inside a longer phrase ("medtronic insulin pump"): the words it did not use
come back as `rest` (the caller then looks for a company in them). Pure but for reading the two
files once.
"""
from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRODUCT_CODES_FILE = HERE / "product_codes.json"
DEVICE_TYPES_FILE = HERE / "device_types.json"
MAX_FDA_NAME_CODES = 25
# Words a device-type phrase may carry that say nothing about the type
_IGNORE = {"device", "devices", "product", "products", "system", "systems", "type", "types",
           "kind", "kinds", "model", "models", "brand", "brands", "the", "a", "an", "all", "any",
           "of", "and", "or", "for", "in"}


@dataclass(frozen=True)
class DeviceType:
    """Product codes for a phrase, how they were found, and the words not used."""
    codes: tuple[str, ...]
    how: str                       # code | alias | fda_name
    label: str                     # the words that named the type, e.g. "insulin pump"
    rest: str = ""                 # words of the phrase the type did not use


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def words(text: str) -> list[str]:
    """Lower-case words, singular ("Pumps, Infusion" -> ["pump", "infusion"]). Pure."""
    return [_singular(w) for w in re.findall(r"[a-z0-9]+", (text or "").lower())]


@functools.lru_cache(maxsize=1)
def product_codes(path: Path = PRODUCT_CODES_FILE) -> dict[str, tuple[str, str | None]]:
    """{code: (FDA name, medical specialty or None)} from the snapshot."""
    return {c: (v[0], v[1]) for c, v in json.loads(path.read_text())["codes"].items()}


@functools.lru_cache(maxsize=1)
def aliases(path: Path = DEVICE_TYPES_FILE) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """((alias words, codes), ...), longest alias first, with name_starts_with rules resolved
    against the FDA names."""
    names = product_codes()
    out = []
    for t in json.loads(path.read_text())["types"]:
        codes = list(t.get("codes", []))
        for prefix in t.get("name_starts_with", []):
            codes += [c for c, (n, _) in names.items() if n.lower().startswith(prefix.lower())]
        codes = tuple(dict.fromkeys(codes))
        for name in t["names"]:
            out.append((tuple(words(name)), codes))
    return tuple(sorted(out, key=lambda a: -len(a[0])))


def _find(seq: list[str], sub: tuple[str, ...]) -> int:
    for i in range(len(seq) - len(sub) + 1):
        if tuple(seq[i:i + len(sub)]) == sub:
            return i
    return -1


def match(phrase: str | None) -> DeviceType | None:
    """The product codes a phrase names, or None. `rest` keeps the other words as written ("philips",
    not the singular "philip": a company name). Pure but for the two files."""
    raw = [w for w in re.findall(r"[a-z0-9]+", (phrase or "").lower()) if _singular(w) not in _IGNORE]
    ws = [_singular(w) for w in raw]
    if not ws:
        return None
    names = product_codes()
    # 1. "product code LZG"
    m = re.search(r"\bproduct\s+codes?\s+([a-z0-9]{3})\b", (phrase or "").lower())
    if m and m.group(1).upper() in names:
        rest = re.sub(r"\bproduct\s+codes?\s+[a-z0-9]{3}\b", " ", (phrase or "").lower())
        return DeviceType((m.group(1).upper(),), "code", m.group(1).upper(),
                          " ".join(w for w in re.findall(r"[a-z0-9]+", rest) if _singular(w) not in _IGNORE))
    # 2. an alias inside the phrase (longest first). Before a lone code: "cgm" and "icd" are
    # also FDA product codes (CGM: an immunology test method, ICD: a stain).
    for alias, codes in aliases():
        i = _find(ws, alias)
        if i >= 0:
            return DeviceType(codes, "alias", " ".join(alias), " ".join(raw[:i] + raw[i + len(alias):]))
    # 1b. a product code alone: "LZG"
    if len(ws) == 1 and ws[0].upper() in names and len(ws[0]) == 3:
        return DeviceType((ws[0].upper(),), "code", ws[0].upper())
    # 3. FDA names with every word of the phrase
    hits = tuple(c for c, (n, _) in names.items() if set(ws) <= set(words(n)))
    if 0 < len(hits) <= MAX_FDA_NAME_CODES:
        return DeviceType(hits, "fda_name", " ".join(ws))
    return None


def name_of(code: str) -> str | None:
    """FDA's name of a product code ("Pump, Infusion, Insulin"), or None."""
    hit = product_codes().get((code or "").upper())
    return hit[0] if hit else None
