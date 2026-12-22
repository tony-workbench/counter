"""Sentences with their exact place in a source, words for matching, and quote finding. Pure code, no model.

A quote counts as found only when its characters are in the source in the same order, one for one. The only freedom
is white space: a run of spaces or line breaks in the quote may match a different run in the source. The quote that
is kept is always the source's own characters, with the [start, end) they sit at.
"""
from __future__ import annotations

import re
from typing import Any

_SPLIT = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])|\s*\n\s*(?:[-*\u2022]\s+)?")
_TOKEN = re.compile(r"[a-z]+(?:'[a-z]+)?|\d+(?:[.,]\d+)*")
STOP = frozenset("""
    a an the this that these those it its is are was were be been being am do does did has have had will would shall
    should can could may might must to of in on at by for from with as and or but if then than so such there here
    you your yours we our ours us i me my they their them he she his her who whom which what when where how also
    any all each every both either per via into onto over under up down out about just only very more most
""".split())
NEGATIONS = frozenset("not no never none neither nor cannot without non".split())
# words that narrow what a sentence says; a claim that leaves one out says more than the sentence
CONDITIONS = frozenset("only unless except excluding excludes exclude provided subject if until".split())
MIN_QUOTE_WORDS = 3


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """[start, end) of every sentence or line of the text, without the white space around it."""
    out, pos = [], 0
    cuts = [(m.start(), m.end()) for m in _SPLIT.finditer(text)] + [(len(text), len(text))]
    for a, b in cuts:
        s, e = pos, a
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s and any(c.isalnum() for c in text[s:e]):
            out.append((s, e))
        pos = b
    return out


def stem(word: str) -> str:
    """A light stem so "returns", "returned" and "return" meet. Numbers lose their thousands commas."""
    if word[0].isdigit():
        return word.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", word) else word
    w = word.split("'")[0]
    for end, put in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if w.endswith(end) and len(w) - len(end) >= 3 and not (end == "s" and w.endswith("ss")):
            w = w[:len(w) - len(end)] + put
            break
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeiouls":
        w = w[:-1]                      # "shipped" -> "shipp" -> "ship"
    return w[:-1] if len(w) > 4 and w.endswith("e") else w


def words(text: str) -> list[str]:
    """Every word of the text, lower case, as written (contractions split: "can't" -> "can", "not")."""
    t = text.lower().replace("\u2019", "'")
    t = re.sub(r"\bcan(?:not|'t)\b", "can not", t)
    t = re.sub(r"\bwon't\b", "will not", t)
    t = re.sub(r"\b(\w+)n't\b", r"\1 not", t)
    t = re.sub(r"\bnon-", "non ", t)
    return _TOKEN.findall(t)


def content(text: str) -> set[str]:
    """The stems that carry what a sentence says: no filler words, no negations (those are compared on their own)."""
    return {stem(w) for w in words(text) if w not in STOP and w not in NEGATIONS and (len(w) > 1 or w.isdigit())}


def negations(text: str) -> int:
    return sum(1 for w in words(text) if w in NEGATIONS)


def conditions(text: str) -> set[str]:
    return {w for w in words(text) if w in CONDITIONS}


def locate(quote: Any, source: str) -> tuple[int, int] | None:
    """[start, end) of the quote in the source, or None. Character for character; only runs of white space may differ."""
    if not isinstance(quote, str):
        return None
    q = quote.strip()
    if len(q) >= 2 and q[0] in "\"'\u201c" and q[-1] in "\"'\u201d" and q not in source:
        q = q[1:-1].strip()
    if not q:
        return None
    i = source.find(q)
    if i >= 0:
        return i, i + len(q)
    parts = q.split()
    m = re.search(r"\s+".join(re.escape(p) for p in parts), source)
    return (m.start(), m.end()) if m else None
