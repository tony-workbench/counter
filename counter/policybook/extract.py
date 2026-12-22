"""Read a pasted policy text into the eight field groups, then check every proposal against the text.

- `read_page(text)` is a deterministic reader: sentence patterns for each field group. A policy-looking sentence that no
  pattern understands is handed to the buyer with its quote ("needs_reading"); it is never dropped or guessed.
- `verify_field(proposal, text)` is the rule check: every quote must be an exact substring of the text, the value must be
  what the program reads from those quotes, and every sentence the program recognizes for that field must be accounted
  for (so a dropped conflicting passage is caught).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable

from counter.core.policy_schema import FIELD_GROUPS, STATUS

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
_MD = r"(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2})"
_LONG = _MD + r", (\d{4})"
# Group 05: the categories each exclusion covers. A label that names a kind of goods covers that kind; "final sale" and
# "clearance" cover whatever the store marks that way, unless the page lists categories ("Final sale items include ...").
NR_CATEGORIES = {"gift cards": ["gift cards"], "perishable food": ["perishable food"], "digital downloads": ["digital downloads"],
                 "custom": ["custom orders"], "opened personal care": ["personal care"], "final sale": [], "clearance": []}
NR_CONDITION = {"opened personal care": "opened"}
NR_CANON = {"final sale items": "final sale", "clearance items": "clearance", "gift cards": "gift cards", "custom orders": "custom",
            "perishable food": "perishable food", "opened personal care items": "opened personal care",
            "digital downloads": "digital downloads", "items marked final sale": "final sale"}
SKIP_SECTIONS = ("customer comments",)


def _mmdd(month: str, day: str) -> str:
    return f"{MONTHS.index(month.lower()) + 1:02d}-{int(day):02d}"


def _items(text: str | None) -> list[str]:
    """'a, b and c' -> ['a', 'b', 'c']."""
    return [x.strip() for x in re.split(r", | and ", text or "") if x.strip()]


def _iso(month: str, day: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS.index(month.lower()) + 1:02d}-{int(day):02d}"


def sentences(text: str) -> list[dict]:
    """Split the page into sentences with exact character ranges and the section they sit in."""
    out, pos, section = [], 0, ""
    for line in text.split("\n"):
        if line.startswith("## "):
            section = line[3:].strip()
        else:
            for m in re.finditer(r"\S.*?(?:[.!?](?=\s|$)|$)", line):
                s = m.group(0).strip()
                if s:
                    out.append({"text": s, "start": pos + m.start(), "end": pos + m.start() + len(s), "section": section})
        pos += len(line) + 1
    return out


# ------------------------------------------------------------------------------------------------ patterns
# (group, kind, compiled regex). Patterns match a whole sentence.
P = [
    ("return_window", "main_generic", r"Most items can be returned within (\d+) days of (purchase|delivery)\."),
    ("return_window", "main_request", r"You can request a return within (\d+) days of (purchase|delivery)\."),
    ("return_window", "main_ship", r"Most items must be shipped back to us within (\d+) days of (purchase|delivery)\."),
    ("return_window", "main_deliver", r"Returns must arrive at our returns center within (\d+) days of (purchase|delivery)\."),
    ("return_window", "faq", r"A: You have (\d+) days from (purchase|delivery) to return most items\."),
    ("return_window", "first_after", r"The day after (purchase|delivery) counts as day 1\."),
    ("return_window", "first_of", r"The day of (purchase|delivery) counts as day 1\."),
    ("return_window", "day_type", r"All return periods are counted in (calendar|business) days\."),
    ("category_exceptions", "shorter", r"(Electronics|Cameras|Laptops|Phones|Small appliances) must be (returned|shipped back) within (\d+) days of "
                                       r"(purchase|delivery)(?:, excluding ([a-z][a-z ,-]*?))?\."),
    ("category_exceptions", "opened", r"Opened ([a-z][a-z ]*?) can be returned within (\d+) days of (purchase|delivery) only if (.+?)"
                                      r"(?:, excluding ([a-z][a-z ,-]*?))?\."),
    ("category_exceptions", "third_party", r"Items sold by third-party sellers follow the seller's own return terms\."),
    ("category_exceptions", "in_store", r"([A-Z][a-z]+(?: [a-z]+)*) bought in store must be returned in store\."),
    ("holiday_extension", "range", r"Items purchased from " + _MD + r" to " + _MD + r" can be returned until " + _MD + r"\."),
    ("holiday_extension", "later_of", r"If your regular return window ends later, the later date applies\."),
    ("holiday_extension", "replace", r"The holiday deadline replaces the regular window\."),
    ("holiday_extension", "not_offered", r"We do not extend return windows for holiday purchases\."),
    ("membership_extension", "extra", r"([A-Z][a-z]+) members get (\d+) extra days on returns\."),
    ("membership_extension", "total", r"([A-Z][a-z]+) members have (\d+) days to return items\."),
    ("membership_extension", "eligibility", r"Membership benefits apply to purchases made after you join\."),
    ("membership_extension", "no_stack", r"Member extra days do not combine with holiday returns\."),
    ("membership_extension", "stack", r"Member extra days are added to holiday deadlines\."),
    ("membership_extension", "not_offered", r"Membership does not change the return window\."),
    ("non_returnable", "labels", r"([A-Z][a-z ,]+?) cannot be returned\."),
    ("non_returnable", "defective", r"Defective items are an exception and can be returned\."),
    ("non_returnable", "includes", r"(Final sale|Clearance) items include ([a-z][a-z ,-]*?)\."),
    ("price_adjustment", "own", r"If we lower our price within (\d+) days of purchase, we will refund the difference\."),
    ("price_adjustment", "competitor", r"We match a lower price from a competitor within (\d+) days of purchase\."),
    ("price_adjustment", "proof_receipt", r"Show your receipt to claim\."),
    ("price_adjustment", "proof_ad", r"Show the competitor's ad to claim\."),
    ("price_adjustment", "claims", r"Limit (one|two) adjustments? per item\."),
    ("price_adjustment", "not_offered", r"(?:We do not offer price adjustments|Price adjustments are not available)\."),
    ("refund_method", "orig", r"Refunds go to the original payment method\."),
    ("refund_method", "credit", r"Refunds are issued as store credit\."),
    ("refund_method", "choice", r"Refunds go to the original payment method or store credit, at your choice\."),
    ("refund_method", "gift_card", r"Returns without a receipt get a gift card\."),
    ("refund_method", "processing", r"Refunds are processed within (\d+) (business )?days of receiving the return\."),
    ("return_fees", "free", r"Return shipping is free\."),
    ("return_fees", "mail_fee", r"Mail returns cost \$(\d+)\.(\d\d), deducted from the refund; store returns are free\."),
    ("return_fees", "faq_fee", r"A: Mail returns cost \$(\d+)\.(\d\d)\."),
    ("return_fees", "restocking", r"A (\d+)% restocking fee applies to opened ([a-z][a-z ]*?)\."),
    ("warranty", "manufacturer", r"Manufacturer warranty claims go to the manufacturer\."),
    ("warranty", "store_then", r"We repair or replace defective items within (\d+) days; after that, the manufacturer's warranty applies\."),
    ("warranty", "declines", r"We do not handle warranty claims; contact the manufacturer\."),
]
PATTERNS = [(g, k, re.compile(r"^(?:Q: [^?]*\? )?" + rx + r"$")) for g, k, rx in P]
EFFECTIVE = re.compile(r"^Effective " + _LONG + r"\.$")
ANNOUNCED = re.compile(r"^This policy was announced on " + _LONG + r" and takes effect on " + _LONG + r"\.$")
UPDATED = re.compile(r"^Last updated " + _LONG + r"\.$")


def classify(sentence: str) -> list[tuple]:
    """Every (group, kind, groups) a sentence matches."""
    out = []
    for g, k, rx in PATTERNS:
        m = rx.match(sentence)
        if m:
            out.append((g, k, m.groups()))
    return out


def hits_by_group(text: str, sents: list[dict] | None = None) -> dict:
    sents = sents if sents is not None else sentences(text)
    hits = {g: [] for g in FIELD_GROUPS + ("warranty",)}
    for s in sents:
        if s["section"].lower() in SKIP_SECTIONS:
            continue
        for g, k, groups in classify(s["text"]):
            hits[g].append({"kind": k, "groups": groups, "quote": s["text"], "start": s["start"], "section": s["section"]})
    return hits


# ------------------------------------------------------------------------------------------------ assembly
def _field(status: str, value: Any = None, quotes: Iterable[str] = (), **extra: Any) -> dict:
    out = {"status": status, "value": value, "quotes": list(dict.fromkeys(quotes))}
    out.update(extra)
    return out


Kinds = dict[str, list[dict]]   # the hits of one field group, by the kind of sentence that matched


def _assemble_return_window(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    readings = []
    for k in ("main_generic", "main_request", "main_ship", "main_deliver", "faq"):
        for h in kinds.get(k, []):
            final = {"main_request": "request", "main_ship": "ship", "main_deliver": "deliver"}.get(k)
            readings.append((int(h["groups"][0]), h["groups"][1], final, h["quote"]))
    if not readings:
        return _field("not_stated", None, [], recognized=q)
    distinct = {(r[0], r[1]) for r in readings}
    if len(distinct) > 1:
        return _field("conflicting", None, [r[3] for r in readings], readings=[{"days": r[0], "start_event": r[1]} for r in readings])
    days, start = readings[0][0], readings[0][1]
    finals = [r[2] for r in readings if r[2]]
    first = None
    if kinds.get("first_after"):
        first = False
    if kinds.get("first_of"):
        first = True if first is None else None
    day_type = kinds["day_type"][0]["groups"][0] if kinds.get("day_type") else None
    return _field("stated", {"days": days, "start_event": start, "first_day_counts": first, "day_type": day_type,
                             "final_action": finals[0] if finals else None}, q)


def _exception_entry(h: dict) -> dict | None:
    """The category exception one recognized sentence states, or None for a sentence of another kind."""
    g = h["groups"]
    if h["kind"] == "shorter":
        return {"category": g[0].lower(), "days": int(g[2]), "start_event": g[3], "opened": None, "condition": None,
                "seller": "any", "channel": "any", "exclusions": _items(g[4]),
                "final_action": "ship" if g[1] == "shipped back" else None, "rule": "shorter_window"}
    if h["kind"] == "opened":
        return {"category": g[0], "days": int(g[1]), "start_event": g[2], "opened": "opened", "condition": g[3],
                "seller": "any", "channel": "any", "exclusions": _items(g[4]), "final_action": None,
                "rule": "opened_condition"}
    if h["kind"] == "third_party":
        return {"category": "third-party items", "days": None, "start_event": None, "opened": None, "condition": None,
                "seller": "third_party", "channel": "any", "exclusions": [], "final_action": None, "rule": "seller_terms"}
    if h["kind"] == "in_store":
        return {"category": g[0].lower(), "days": None, "start_event": None, "opened": None, "condition": None,
                "seller": "any", "channel": "store", "exclusions": [], "final_action": None, "rule": "return_in_store"}
    return None


def _assemble_category_exceptions(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    entries = []
    for h in hits:
        e = _exception_entry(h)
        if e is not None:
            entries.append(e)
    return _field("stated", entries, q) if entries else _field("not_stated")


def _assemble_holiday_extension(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    rng = kinds.get("range", [])
    no = kinds.get("not_offered", [])
    if rng and no:
        return _field("conflicting", None, q)
    if no:
        return _field("explicitly_not_offered", None, q)
    if not rng:
        return _field("not_stated")
    g = rng[0]["groups"]
    combine = "later_of" if kinds.get("later_of") else ("replace" if kinds.get("replace") else "not_stated")
    return _field("stated", {"purchase_from": _mmdd(g[0], g[1]), "purchase_to": _mmdd(g[2], g[3]),
                             "fixed_deadline": _mmdd(g[4], g[5]), "combine": combine}, q)


def _assemble_membership_extension(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    tiers = kinds.get("extra", []) + kinds.get("total", [])
    tiers.sort(key=lambda h: h["start"])
    no = kinds.get("not_offered", [])
    if tiers and no:
        return _field("conflicting", None, q)
    if no:
        return _field("explicitly_not_offered", None, q)
    if not tiers:
        return _field("not_stated")
    elig = "join_date" if kinds.get("eligibility") else None
    stacks = False if kinds.get("no_stack") else (True if kinds.get("stack") else None)
    entries = [{"tier": h["groups"][0], "extra_days": int(h["groups"][1]) if h["kind"] == "extra" else None,
                "total_days": int(h["groups"][1]) if h["kind"] == "total" else None, "eligibility_from": elig, "stacks": stacks}
               for h in tiers]
    return _field("stated", entries, q)


def _assemble_non_returnable(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    labels = []
    for h in kinds.get("labels", []):
        parts = re.split(r", | and ", h["groups"][0])
        for p in parts:
            canon = NR_CANON.get(p.strip().lower())
            if canon is None:
                return _field("needs_reading", None, q, review_reasons=[f"unrecognized exclusion label: {p.strip()}"])
            labels.append(canon)
    if not labels:
        return _field("not_stated")
    exc = ["defective"] if kinds.get("defective") else []
    listed = {}
    for h in kinds.get("includes", []):
        listed[h["groups"][0].lower()] = _items(h["groups"][1])
    if any(k not in labels for k in listed):
        return _field("needs_reading", None, q, review_reasons=["the page lists categories for an exclusion it does not state"])
    return _field("stated", [{"label": lab, "categories": list(listed.get(lab, NR_CATEGORIES.get(lab, []))),
                              "condition": NR_CONDITION.get(lab), "exceptions": list(exc)} for lab in labels], q)


def _assemble_price_adjustment(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    offer = kinds.get("own", []) + kinds.get("competitor", [])
    no = kinds.get("not_offered", [])
    if offer and no:
        return _field("conflicting", None, q)
    if no:
        return _field("explicitly_not_offered", None, q)
    if not offer:
        return _field("not_stated")
    h = offer[0]
    proof = "receipt" if kinds.get("proof_receipt") else ("competitor_ad" if kinds.get("proof_ad") else None)
    claims = None
    if kinds.get("claims"):
        claims = 1 if kinds["claims"][0]["groups"][0] == "one" else 2
    return _field("stated", {"window_days": int(h["groups"][0]),
                             "compared_against": "own_price_same_item" if h["kind"] == "own" else "competitor_same_item",
                             "proof": proof, "max_claims": claims}, q)


def _assemble_refund_method(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    methods = []
    for k, ms in (("choice", ["original_payment", "store_credit"]), ("orig", ["original_payment"]), ("credit", ["store_credit"]),
                  ("gift_card", ["gift_card"])):
        if kinds.get(k):
            methods += [m for m in ms if m not in methods]
    if not methods and not kinds.get("processing"):
        return _field("not_stated")
    processing = None
    if kinds.get("processing"):
        g = kinds["processing"][0]["groups"]
        processing = {"days": int(g[0]), "day_type": "business" if g[1] else None, "from_event": "return_received"}
    return _field("stated", {"methods": methods, "processing": processing}, q)


def _assemble_return_fees(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    if not hits:
        return _field("not_stated")
    free = bool(kinds.get("free"))
    fees = [int(h["groups"][0]) * 100 + int(h["groups"][1]) for h in kinds.get("mail_fee", []) + kinds.get("faq_fee", [])]
    if free and fees or len(set(fees)) > 1:
        return _field("conflicting", None, q)
    value = {"mail_shipping": "free" if free else ("fee" if fees else None),
             "mail_fee": {"minor": fees[0], "currency": "USD"} if fees else None,
             "store": "free" if kinds.get("mail_fee") else None,
             "restocking": [{"category": h["groups"][1], "percent": int(h["groups"][0])} for h in kinds.get("restocking", [])]}
    return _field("stated", value, q)


def _assemble_warranty(hits: list[dict], kinds: Kinds, q: list[str]) -> dict:
    if len(kinds) > 1:
        return _field("conflicting", None, q)
    for k, resp in (("store_then", "store_then_manufacturer"), ("manufacturer", "manufacturer"),
                    ("declines", "manufacturer_only_store_declines")):
        if kinds.get(k):
            days = int(kinds[k][0]["groups"][0]) if k == "store_then" else None
            return _field("stated", {"responsible": resp, "store_days": days}, q)
    return _field("not_stated")


_ASSEMBLERS: dict[str, Callable[[list[dict], Kinds, list[str]], dict]] = {
    "return_window": _assemble_return_window, "category_exceptions": _assemble_category_exceptions,
    "holiday_extension": _assemble_holiday_extension, "membership_extension": _assemble_membership_extension,
    "non_returnable": _assemble_non_returnable, "price_adjustment": _assemble_price_adjustment,
    "refund_method": _assemble_refund_method, "return_fees": _assemble_return_fees, "warranty": _assemble_warranty,
}


def assemble(group: str, hits: list[dict]) -> dict:
    """Turn the recognized sentences of one field group into {status, value, quotes}."""
    q = [h["quote"] for h in hits]
    kinds: Kinds = {}
    for h in hits:
        kinds.setdefault(h["kind"], []).append(h)
    if group not in _ASSEMBLERS:
        raise ValueError(f"unknown group {group}")
    return _ASSEMBLERS[group](hits, kinds, q)


def read_effective(text: str) -> dict:
    """The effective date and its basis. Fetch date never stands in: no stated date means basis 'unknown'."""
    for s in sentences(text):
        m = ANNOUNCED.match(s["text"])
        if m:
            g = m.groups()
            return {"effective_from": _iso(g[3], g[4], g[5]), "basis": "announcement", "quote": s["text"],
                    "announced_on": _iso(g[0], g[1], g[2])}
        m = EFFECTIVE.match(s["text"])
        if m:
            return {"effective_from": _iso(*m.groups()), "basis": "page_text", "quote": s["text"]}
    for s in sentences(text):
        m = UPDATED.match(s["text"])
        if m:
            return {"effective_from": None, "basis": "unknown", "quote": None, "page_last_updated": _iso(*m.groups()),
                    "note": "The page shows a last-updated date, which is not an effective date."}
    return {"effective_from": None, "basis": "unknown", "quote": None}


# Policy-looking sentences that no pattern understood. Such a field is never reported as "not stated":
# it goes to needs_reading so the buyer reads it (the reader only knows the sentence families it was written for).
_COUNT = r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten|fourteen|fifteen|thirty|forty-five|sixty|ninety)"
_SPAN = _COUNT + r"[- ](calendar |business |working )?(day|week|month|night|year)s?\b"
KEYWORDS = [
    ("price_adjustment", re.compile(r"price[- ](adjust|match|protect|drop|guarantee|change)|match(es|ing)?\b[^.]*\bprices?\b|\bprices?\b[^.]*\b(drops?|lower|reduced|match)|"
                                    r"lower\b[^.]*\bprice|refund the difference|one-time adjustment", re.I)),
    ("holiday_extension", re.compile(r"holiday|seasonal|christmas|black friday|\b(november|december|nov|dec)\b[^.]*\b(january|february|jan|feb)\b", re.I)),
    ("membership_extension", re.compile(r"\bmembers?(hip)?\b|rewards|loyalty|card ?holders?", re.I)),
    ("non_returnable", re.compile(r"(can(no|')t|can ?not|may not|not) be (returned|refunded|exchanged)|non-?(returnable|refundable)|not (returnable|refundable)|final sale|"
                                  r"sales are final|no returns|not (eligible|accepted) for (a )?(returns?|refunds?)|(can't|cannot|do not|don't) accept returns", re.I)),
    ("return_fees", re.compile(r"restocking|(return|original) shipping|shipping (fee|cost|charge)s?|cost of (return )?shipping|postage|(return|prepaid|shipping) label|"
                               r"\bfees?\b|free returns?|returns? (is|are) free|\$\d", re.I)),
    ("refund_method", re.compile(r"\brefund(s|ed|ing)?\b|(store|merchandise) credit|gift card|original (form of )?payment|credited", re.I)),
    ("category_exceptions", re.compile(r"third[- ]party|marketplace|\b(un)?opened\b|\b(electronics?|computers?|laptops?|tablets?|(cell )?phones?|cameras?|tvs?|televisions?|drones?|"
                                       r"(video )?games?|software|consoles?|appliances?|furniture|mattress(es)?|jewelry|watches|shoes|footwear|apparel|clothing|swimwear|underwear|"
                                       r"cosmetics|beauty|tools|toys|books|plants|food|perishables?)\b", re.I)),
    ("return_window", re.compile(r"return (window|period|policy (is|lasts))|" + _SPAN + r"[^.]*\b(return|exchange|send|bring|ship)|\b(return|exchange|send|bring|ship)(s|ed|ing)?\b[^.]*\b" + _SPAN
                                 + r"|within " + _SPAN, re.I)),
]


WARRANTY = re.compile(r"warrant|guarantee", re.I)
DURATION = re.compile(r"\b" + _SPAN, re.I)


def unrecognized(text: str) -> dict:
    """{group: [sentence, ...]} for policy-looking sentences no pattern matched."""
    out = {}
    for s in sentences(text):
        if s["section"].lower() in SKIP_SECTIONS or classify(s["text"]):
            continue
        if EFFECTIVE.match(s["text"]) or ANNOUNCED.match(s["text"]) or UPDATED.match(s["text"]):
            continue
        heading = s["text"][-1:] not in ".!?" and not DURATION.search(s["text"])
        for g, rx in KEYWORDS:
            if g == "category_exceptions" and heading:
                continue                                              # a page title that names a product is not a rule
            if rx.search(s["text"]):
                out.setdefault(g, []).append(s["text"])
        if WARRANTY.search(s["text"]):
            out.setdefault("warranty", []).append(s["text"])
        elif DURATION.search(s["text"]) and not any(s["text"] in v for v in out.values()):
            out.setdefault("return_window", []).append(s["text"])     # a stated period of some kind: the buyer decides
    return out


def read_page(text: str) -> dict:
    """The deterministic reader's proposal for one text."""
    hits = hits_by_group(text)
    fields = {g: assemble(g, hits[g]) for g in FIELD_GROUPS + ("warranty",)}
    for g, sents in unrecognized(text).items():
        f = fields[g]
        fields[g] = _field("needs_reading", None, f["quotes"] + sents,
                           review_reasons=["your text has a sentence about this that could not be read for certain"],
                           reader_status=f["status"])
    return {"warranty": fields.pop("warranty"), "fields": fields, "effective": read_effective(text)}


# ------------------------------------------------------------------------------------------------ verification
def locate(quote: str, text: str) -> list[int] | None:
    """[start, end) of the first exact occurrence, or None."""
    if not quote:
        return None
    i = text.find(quote)
    return None if i < 0 else [i, i + len(quote)]


def _derive_from_quotes(group: str, quotes: list[str], text: str) -> dict:
    sents = []
    for qt in quotes:
        rng = locate(qt, text)
        if rng is None:
            continue
        sents.append({"text": qt, "start": rng[0], "end": rng[1], "section": _section_at(text, rng[0])})
    hits = hits_by_group(text, sents)
    return assemble(group, hits[group])


def _section_at(text: str, pos: int) -> str:
    sec = ""
    for m in re.finditer(r"^## (.+)$", text[:pos], flags=re.M):
        sec = m.group(1).strip()
    return sec


def verify_field(group: str, prop: dict, text: str, reference: dict) -> dict:
    """Check one proposed field against the page. Returns {ok, field, reasons}.

    reference is the program's own reading of the whole page for this group (for the completeness check).
    """
    reasons = []
    if not isinstance(prop, dict) or prop.get("status") not in STATUS:
        return {"ok": False, "reasons": ["malformed proposal"], "located": []}
    quotes = list(prop.get("quotes") or [])
    located = []
    for qt in quotes:
        rng = locate(qt, text)
        if rng is None:
            reasons.append(f"quote not found in the text: {qt[:80]!r}")
        elif _section_at(text, rng[0]).lower() in SKIP_SECTIONS:
            reasons.append(f"quote comes from a non-policy section ({_section_at(text, rng[0])})")
        else:
            located.append((qt, rng))
    st = prop["status"]
    if st in ("stated", "explicitly_not_offered", "conflicting") and not located:
        reasons.append(f"status {st} needs at least one exact quote")
    if not reasons and st == "needs_reading":
        pass
    elif not reasons:
        derived = _derive_from_quotes(group, quotes, text)
        if derived["status"] != st:
            reasons.append(f"the quotes read as {derived['status']}, not {st}")
        elif st == "stated" and derived["value"] != prop.get("value"):
            reasons.append("the value differs from what the quoted text says")
    missing = [qt for qt in reference.get("quotes", []) if qt not in quotes]
    if missing:
        reasons.append(f"{len(missing)} passage(s) on the page for this field are not accounted for")
    if st == "conflicting" and len(located) < 2:
        reasons.append("conflicting needs both passages")
    return {"ok": not reasons, "reasons": reasons, "located": located}


def verify_effective(prop: dict, text: str) -> dict:
    """Accept an effective date only if an exact quote on the page states it."""
    prop = prop or {}
    ref = read_effective(text)
    if prop.get("basis") in ("page_text", "announcement") and prop.get("effective_from"):
        q = prop.get("quote")
        if q and locate(q, text) and ref.get("quote") == q and ref.get("effective_from") == prop["effective_from"]:
            return {"ok": True, "effective": ref, "reasons": []}
        return {"ok": False, "effective": {"effective_from": None, "basis": "unknown", "quote": None},
                "reasons": ["the proposed effective date is not stated by the quoted page text (a fetch date is never used)"]}
    return {"ok": ref["basis"] == "unknown", "effective": ref if ref["basis"] == "unknown" else {"effective_from": None, "basis": "unknown"},
            "reasons": [] if ref["basis"] == "unknown" else ["the page states an effective date the proposal left out"]}


_CACHE: dict = {}


def read_page_cached(text: str) -> dict:
    key = hash(text)
    if key not in _CACHE:
        if len(_CACHE) > 512:
            _CACHE.clear()
        _CACHE[key] = read_page(text)
    return _CACHE[key]
