"""Text normalization for device search. Pure functions, no I/O.

Search text and the user's words are normalized the same way: lower case, every run of
characters other than a-z and 0-9 becomes one space ("DreamStation® Auto-CPAP" →
"dreamstation auto cpap"). Matching is on these words; typos are scored with difflib.
"""
from __future__ import annotations

import functools
import re
from difflib import SequenceMatcher

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
# A PMA number as people write it, on lower-case text: "p150033", "p150033/s003",
# "p150033 s003 a001", "p150033 supplement 3", "n18286". Group 1 is the number. Shared by the
# search box (search.DeviceIndex.pma_number) and the chat (answer.intents).
PMA_NUMBER = re.compile(r"\b(p\d{6}|n\d{4,6})(?:\s*/?\s*(?:s|supplement\s*)\d{1,4})?"
                        r"(?:\s*/?\s*a\d{1,4})?\b")


def norm(text: str | None) -> str:
    return _NON_ALNUM.sub(" ", (text or "").lower()).strip()


def words(text: str | None) -> list[str]:
    return norm(text).split()


def trigrams(word: str) -> list[str]:
    """The 3-letter pieces of a word ("dream" → dre, rea, eam), for the index's OR query."""
    return [word[i:i + 3] for i in range(len(word) - 2)] if len(word) >= 3 else []


@functools.lru_cache(maxsize=200_000)
def word_similarity(a: str, b: str) -> float:
    """1.0 for the same word or its plural ("implants" / "implant"); e.g. 0.96 for
    dreamstaton / dreamstation. Prefixes of at least 4 letters count as a match
    ("dreamst" → dreamstation).

    Cached: a search compares the same word pairs over and over (up to 3,000 entries), and
    difflib was about 75% of a search's time. Same results; about 2x faster on a new search,
    4-5x on repeated words (2026-11-19, PROD index). The cache is bounded (about 40 MB)."""
    if a == b or (len(a) > 3 and len(b) > 3 and a.rstrip("s") == b.rstrip("s")):
        return 1.0
    if len(a) >= 4 and b.startswith(a):
        return 0.95
    return SequenceMatcher(None, a, b).ratio()


def phrase_score(query_words: list[str], target_words: list[str]) -> float:
    """How well the query words are covered by the target: the mean, over query words, of
    the best similarity to any target word. 1.0 when every query word is in the target."""
    if not query_words or not target_words:
        return 0.0
    return sum(max(word_similarity(q, t) for t in target_words) for q in query_words) / len(query_words)
