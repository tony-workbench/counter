""""What do you have?" routing. Picks the tool for what the user brought and says what comes next.

Deterministic keyword rules over the pasted text and the file name. It suggests; the user can always pick another tool.
A store name routes to Store Policy Book when it is one of the stores in the caller's own book (`stores`); no store
names ship with the toolkit.
"""
from __future__ import annotations

import re
from typing import Iterable

ROUTES = {
    "returnby": {"label": "Order or receipt", "product": "Return By",
                 "next": ["Confirm each item, the actual seller and the delivery date", "Turn on the reminder"],
                 "page": "/returnby/"},
    "recallcheck": {"label": "Nameplate or packaging", "product": "Recall Check",
                    "next": ["Enter the model and lot", "Add the recall notices to compare with"], "page": "/recallcheck/"},
    "fineprint": {"label": "Contract or terms", "product": "Fine Print",
                  "next": ["Tap a card to find the original text", "Export the questions to ask before signing"], "page": "/fineprint/"},
    "haggle": {"label": "Purchase need or quote", "product": "Haggle",
               "next": ["Set the budget and the must-haves", "Compare quotes and risks"], "page": "/haggle/"},
    "policybook": {"label": "Store name or policy text", "product": "Store Policy Book",
                   "next": ["Add the store and its policy text", "Look up the date and channel"], "page": "/policybook/"},
}

RULES = [
    ("returnby", [r"\border\s*(#|number|no\.?)", r"\bdelivered\b", r"\breceipt\b", r"\bshipped\b", r"\bsubtotal\b", r"\bitems? in your order\b"]),
    ("recallcheck", [r"\bmodel\s*(no\.?|number|#)?\s*[:#]", r"\bserial\b", r"\blot\b", r"\bmfg\b", r"\bmanufactured\b", r"\bvin\b", r"\bupc\b"]),
    ("fineprint", [r"\bagreement\b", r"\bterms (and|&) conditions\b", r"\bsection\s+\d", r"\bhereby\b", r"\bterminat", r"\bauto-?renew", r"\barbitration\b"]),
    ("haggle", [r"\bquote\b", r"\bbudget\b", r"\bbest price\b", r"\boffer\b", r"\bi (want|need) to buy\b", r"\$\s?\d+.*\bfee\b"]),
    ("policybook", [r"https?://\S*(return|refund|polic)", r"\breturn policy\b", r"\brefund policy\b", r"\bprice (adjustment|match)\b"]),
]


def _norm(text: str) -> str:
    t = re.sub(r"[^\w]+", " ", (text or "").casefold().replace("&", " and "))
    return " " + " ".join(t.split()) + " "


def find_stores(text: str, stores: Iterable[dict]) -> list[str]:
    """Ids of the given stores ({"merchant_id", "name"}) whose name appears as whole words in the text."""
    blob = _norm(text)
    return [s["merchant_id"] for s in stores if len(_norm(s["name"]).strip()) >= 3 and _norm(s["name"]) in blob]


def classify(text: str = "", filename: str = "", stores: Iterable[dict] = ()) -> dict:
    blob = f"{text or ''} {filename or ''}".lower()
    scores = {}
    for product, patterns in RULES:
        hits = [p for p in patterns if re.search(p, blob)]
        if hits:
            scores[product] = hits
    mine = find_stores(blob, stores)
    if mine:
        scores.setdefault("policybook", []).append("store:" + mine[0])
    if not scores:
        return {"product": None, "product_id": None, "confidence": "none", "ask": "Which is it? Pick one of the five options.",
                "options": [_where({**v, "product_id": k}) for k, v in ROUTES.items()]}
    best = max(scores, key=lambda k: (len(scores[k]), -list(ROUTES).index(k)))
    tied = [k for k in scores if len(scores[k]) == len(scores[best]) and k != best]
    out = {**ROUTES[best], "product_id": best, "confidence": "tied" if tied else "rule_match",
           "matched": scores[best], "also_possible": tied,
           "note": "Suggested by keyword rules; pick another tool if this is wrong."}
    if mine:
        out["stores"] = mine
        if best == "policybook":
            out["page"] = ROUTES["policybook"]["page"] + "?merchant=" + mine[0]
    return _where(out)


def _where(route: dict) -> dict:
    """Say that the tool a text points to is part of this program."""
    return {**route, "installed": True} if route.get("product_id") else route
