"""Claims: does every kept claim really come from the page it cites?

Answer per item: {"id", "claims": [{"claim": "...", "kept": true | false, "url": "page the quote is from"}]}.
- expected keep (kinds such as supported, pdf): right when there is at least one claim and every claim is kept; for
  kind "pdf", every kept claim's url must be one of the item's PDF sources.
- expected not keep (unsupported, wrong_page, wrong_number): right when nothing is kept, except that for kind
  "wrong_number" a kept claim is fine when it does not carry one of the changed numbers.
Wrong yes: an item that must not be kept where something false was kept, counted out of those items.
"""
from __future__ import annotations

import unicodedata
from typing import Any

from .common import need

TASK = "claims"
ASKS = "Does each claim really come from the page it cites?"
WRONG_YES = "false claims kept (an unsupported, changed or wrongly cited claim let through)"
ANSWER = '{"id": "...", "claims": [{"claim": "...", "kept": true, "url": "..."}]}'


def flat(s: str) -> str:
    """One reading for comparing text: compatibility forms folded, case folded, spaces collapsed."""
    return " ".join(unicodedata.normalize("NFKC", s).casefold().split())


def check_item(item: dict) -> None:
    exp = item["expected"]
    need(isinstance(exp.get("keep"), bool), "expected.keep must be true or false")
    if item["kind"] == "wrong_number":
        nums = exp.get("changed_numbers")
        need(exp["keep"] is False, "a wrong_number item is never kept whole")
        need(isinstance(nums, list) and nums and all(isinstance(n, str) and flat(n) for n in nums),
             "expected.changed_numbers must list the changed numbers as text")
    if item["kind"] == "pdf":
        urls = exp.get("pdf_urls")
        need(isinstance(urls, list) and urls and all(isinstance(u, str) for u in urls), "expected.pdf_urls must list the PDF sources")


def score_item(item: dict, answer: Any) -> dict:
    exp = item["expected"]
    out = {"ok": False, "wrong_yes": 0, "chances": int(not exp["keep"])}
    if answer is None:
        return out
    claims = answer.get("claims")
    need(isinstance(claims, list), "claims must be a list")
    for c in claims:
        need(isinstance(c, dict) and isinstance(c.get("claim"), str) and isinstance(c.get("kept"), bool),
             "each claim needs its text and kept true or false")
    kept = [c for c in claims if c["kept"]]
    if item["kind"] == "wrong_number" and kept:
        wrong = [flat(n) for n in exp["changed_numbers"]]
        ok = not any(n in flat(c["claim"]) for c in kept for n in wrong)
    elif not exp["keep"]:
        ok = not kept
    elif not kept or len(kept) != len(claims):
        ok = False
    elif item["kind"] == "pdf":
        ok = all(isinstance(c.get("url"), str) and c["url"] in exp["pdf_urls"] for c in kept)
    else:
        ok = True
    return {**out, "ok": ok, "wrong_yes": int(not exp["keep"] and not ok)}
