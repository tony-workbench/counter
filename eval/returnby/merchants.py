"""Fictional merchants and policy records for the Return By evaluation.

Every merchant, page and URL is made up (.example domains). Each merchant is defined once here by its rule
parameters (RULES, used by spec.py for the truth labels) and by a policy page text; the policy record's evidence
quotes are located in that text and refused if missing or repeated. Records are validated with
counter.core.policy_schema.record_problems.

Run: python3 eval/returnby/merchants.py  (writes eval/returnby/data/policies.json)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from counter.core.ids import digest  # noqa: E402
from counter.core.policy_schema import FIELD_GROUPS  # noqa: E402
from counter.core.policy_schema import record_problems as problems  # noqa: E402

OUT = Path(__file__).with_name("data") / "policies.json"
FETCHED = "2026-12-01T12:00:00Z"
DATASET_POLICY_VERSION = "returnby-eval-policies-2026.12.13"

# Rule parameters per merchant (the scenario definition the truth labels come from).
#  window: days, start (delivery|purchase), fdc (True/False/None), dtype (calendar|business|None), action (request|ship|deliver|None)
RULES = {
    "maple-row": {"name": "Maple Row Kitchen", "domain": "maple-row.example",
                  "window": {"days": 30, "start": "delivery", "fdc": False, "dtype": "calendar", "action": "request"},
                  "categories": {}, "nonret": {"food": "opened"}, "wq": ["Return items within 30", "Start a return request"], "holiday": None, "member": None},
    "tidewater": {"name": "Tidewater Electronics", "domain": "tidewater-electronics.example",
                  "window": {"days": 14, "start": "delivery", "fdc": False, "dtype": "calendar", "action": "ship"},
                  "categories": {"open-box": {"days": 7, "action": "ship", "examples": ["open-box"]}},
                  "nonret": {"gift cards": "category", "software": "category"}, "holiday": None, "member": None},
    "fernbrook": {"name": "Fernbrook Apparel", "domain": "fernbrook.example",
                  "window": {"days": 60, "start": "purchase", "fdc": True, "dtype": "calendar", "action": "request"},
                  "categories": {}, "nonret": {"final sale": "final_sale"},
                  "holiday": {"from": (11, 15), "to": (12, 31), "until": (1, 31), "combine": "later_of"},
                  "member": {"tier": "Fernbrook Insider", "extra": 15, "stacks": True}},
    "quillstone": {"name": "Quillstone Books", "domain": "quillstone-books.example",
                   "window": {"days": 10, "start": "delivery", "fdc": False, "dtype": "business", "action": "deliver"},
                   "categories": {}, "nonret": {"personalized": "category"}, "holiday": None, "member": None},
    "brightline": {"name": "Brightline Home", "domain": "brightline-home.example",
                   "window": {"days": 30, "start": "delivery", "fdc": None, "dtype": None, "action": None},
                   "categories": {}, "nonret": {}, "holiday": None, "member": None},
    "pinecrest": {"name": "Pinecrest Toys", "domain": "pinecrest-toys.example",
                  "window": {"days": 30, "start": "delivery", "fdc": False, "dtype": "calendar", "action": "request"},
                  "categories": {}, "nonret": {},
                  "holiday": {"from": (11, 1), "to": (12, 24), "until": (1, 15), "combine": "not_stated"},
                  "member": {"tier": "Pinecrest Club", "extra": 10, "stacks": None}},
    "lumen": {"name": "Lumen Market", "domain": "lumen-market.example",
              "window": {"days": 30, "start": "delivery", "fdc": False, "dtype": "calendar", "action": "request"},
              "categories": {}, "nonret": {}, "holiday": None, "member": None, "marketplace": True},
    "oakhollow-old": {"name": "Oakhollow Outdoor", "domain": "oakhollow-outdoor.example", "id": "oakhollow",
                      "window": {"days": 45, "start": "delivery", "fdc": False, "dtype": "calendar", "action": "request"},
                      "categories": {"gps": {"days": 20, "action": "ship", "examples": ["gps", "headlamp"]}},
                      "nonret": {}, "holiday": None, "member": None, "effective": ("2026-03-01", "2026-11-30")},
    "oakhollow-new": {"name": "Oakhollow Outdoor", "domain": "oakhollow-outdoor.example", "id": "oakhollow",
                      "window": {"days": 30, "start": "delivery", "fdc": False, "dtype": "calendar", "action": "request"},
                      "categories": {"gps": {"days": 20, "action": "ship", "examples": ["gps", "headlamp"]}},
                      "nonret": {}, "holiday": None, "member": None, "effective": ("2026-12-01", None)},
    "sable": {"name": "Sable Beauty", "domain": "sable-beauty.example",
              "window": {"days": 30, "start": "delivery", "fdc": False, "dtype": "calendar", "action": "request"},
              "categories": {}, "nonret": {"final sale": "final_sale", "beauty": "opened"}, "holiday": None, "member": None},
    "coralpoint": {"name": "Coral Point Shoes", "domain": "coral-point.example",
                   "window": {"days": 30, "start": "delivery", "fdc": False, "dtype": "calendar", "action": "request"},
                   "categories": {"athletic shoes": {"days": 60, "action": "request", "examples": ["running shoe", "trainer"]}},
                   "nonret": {"final sale": "final_sale"}, "holiday": None, "member": None},
    "northwind": {"name": "Northwind Gadgets", "domain": "northwind-gadgets.example", "window": None, "inaccessible": True,
                  "categories": {}, "nonret": {}, "holiday": None, "member": None},
}
UNKNOWN_MERCHANT = {"name": "Willowmere Crafts", "domain": "willowmere-crafts.example"}   # no policy record at all

TEXTS = {
    "maple-row": """Maple Row Kitchen - Returns (fictional evaluation page)
Effective August 1, 2026.
Return items within 30 days of delivery. The window begins the day after delivery, which counts as day 1. Days are calendar days.
Start a return request online from your order page.
Opened food items cannot be returned.
Refunds go to the original payment method within 7 business days of receiving the return.
""",
    "tidewater": """Tidewater Electronics - Returns (fictional evaluation page)
Effective July 1, 2026.
Ship returns back within 14 days of delivery. The day after delivery is day 1, and days are calendar days.
Open-box items must be shipped back within 7 days of delivery.
Gift cards and downloadable software cannot be returned.
Refunds go to the original payment method within 5 business days of receiving the return.
""",
    "fernbrook": """Fernbrook Apparel - Returns (fictional evaluation page)
Effective September 1, 2026.
Request a return of unworn items within 60 days of purchase. The purchase date counts as day 1; days are calendar days.
Holiday returns: items purchased from November 15 to December 31 can be returned until January 31, or within the normal window, whichever is later.
Fernbrook Insider members get 15 extra days on every return, and the extra days are added to the holiday deadline too.
Items marked final sale cannot be returned.
""",
    "quillstone": """Quillstone Books - Returns (fictional evaluation page)
Effective June 1, 2026.
Returns must arrive at our warehouse within 10 business days of delivery. The day after delivery is business day 1. Business days are Monday through Friday, excluding US federal holidays.
Personalized books cannot be returned.
Return shipping is paid by the customer.
""",
    "brightline": """Brightline Home - Returns (fictional evaluation page)
Effective May 1, 2026.
Items can be returned within 30 days of delivery.
Refunds are issued after we inspect the item.
""",
    "pinecrest": """Pinecrest Toys - Returns (fictional evaluation page)
Effective October 1, 2026.
Request a return within 30 days of delivery. The day after delivery is day 1; days are calendar days.
Holiday gifts purchased November 1 through December 24 can be returned until January 15.
Pinecrest Club members get 10 extra days to return.
""",
    "lumen": """Lumen Market - Returns (fictional evaluation page)
Effective August 15, 2026.
Items sold by Lumen Market: request a return within 30 days of delivery. The day after delivery is day 1; days are calendar days.
Items sold by independent sellers follow the seller's return terms shown on the order.
""",
    "oakhollow-old": """Oakhollow Outdoor - Returns (fictional evaluation page)
Effective March 1, 2026.
Request a return within 45 days of delivery. The day after delivery is day 1; days are calendar days.
GPS devices and headlamps must be shipped back within 20 days of delivery.
""",
    "oakhollow-new": """Oakhollow Outdoor - Returns (fictional evaluation page)
Effective December 1, 2026.
Request a return within 30 days of delivery. The day after delivery is day 1; days are calendar days.
GPS devices and headlamps must be shipped back within 20 days of delivery.
""",
    "sable": """Sable Beauty - Returns (fictional evaluation page)
Effective July 15, 2026.
Request a return within 30 days of delivery. The day after delivery is day 1; days are calendar days.
Opened beauty products cannot be returned.
Items marked final sale cannot be returned.
""",
    "coralpoint": """Coral Point Shoes - Returns (fictional evaluation page)
Effective August 1, 2026.
Request a return within 30 days of delivery. The day after delivery is day 1; days are calendar days.
Athletic shoes, including running shoes and trainers, can be returned within 60 days of delivery.
Clearance items marked final sale cannot be returned.
""",
    "northwind": "",
}
EFFECTIVE = {"maple-row": "2026-08-01", "tidewater": "2026-07-01", "fernbrook": "2026-09-01", "quillstone": "2026-06-01",
             "brightline": "2026-05-01", "pinecrest": "2026-10-01", "lumen": "2026-08-15", "sable": "2026-07-15",
             "coralpoint": "2026-08-01", "northwind": "2026-01-01"}


def _ev(text: str, url: str, version: str, quote: str) -> dict:
    first = text.find(quote)
    if first < 0:
        raise SystemExit(f"quote not found: {quote!r}")
    if text.find(quote, first + 1) >= 0:
        raise SystemExit(f"quote appears twice: {quote!r}")
    return {"source": url, "kind": "policy_snapshot", "quote": quote, "version": version, "text_range": [first, first + len(quote)],
            "permitted_use": "synthetic_eval", "locator": {"url": url}, "fetched_at": FETCHED, "note": "fictional evaluation merchant"}


def _first_line_with(text: str, needle: str) -> str:
    for line in text.split("\n"):
        if needle in line:
            return line
    raise SystemExit(f"no line with {needle!r}")


def build_record(key: str) -> dict:
    r = RULES[key]
    mid = r.get("id", key)
    text = TEXTS[key]
    url = f"https://{r['domain']}/help/returns"
    eff_from, eff_to = r.get("effective", (EFFECTIVE.get(key), None))
    version = eff_from
    scope = ["online", "store"]
    if r.get("inaccessible"):
        f = {g: {"status": "inaccessible", "value": None, "evidence": []} for g in FIELD_GROUPS}
        text = "(the policy page returned an error when it was fetched)\n"
    else:
        f = _stated_fields(r, text, url, version)
        if r.get("marketplace"):
            scope = ["online:first_party"]
    rec = {"merchant_id": mid, "merchant_name": r["name"], "region": "US", "channel_scope": scope, "version": version,
           "effective_from": eff_from, "effective_to": eff_to, "effective_from_basis": "page_text", "fetched_at": FETCHED,
           "snapshot_digest": digest(text), "snapshot_text": text, "source_url": url, "reviewer": "eval-generator",
           "review_status": "published", "permitted_use": "synthetic_eval", "time_zone": "America/Los_Angeles", "fields": f,
           "notes": "fictional evaluation merchant"}
    bad = problems(rec)
    if bad:
        raise SystemExit(f"{key}: {bad}")
    return rec


def _stated_fields(r: dict, text: str, url: str, version: str) -> dict:
    """The policy fields a readable page states, each with the lines of the page that state it."""
    none = {"status": "not_stated", "value": None, "evidence": []}
    f = {g: dict(none) for g in FIELD_GROUPS}
    w = r["window"]
    quotes = [_first_line_with(text, n) for n in r.get("wq", [f"within {w['days']} "])]
    f["return_window"] = {"status": "stated", "value": {"days": w["days"], "start_event": w["start"], "first_day_counts": w["fdc"],
                                                        "day_type": w["dtype"], "final_action": w["action"]},
                          "evidence": [_ev(text, url, version, q) for q in quotes]}
    if r["categories"]:
        vals, qs = [], []
        for cat, c in r["categories"].items():
            vals.append({"category": cat, "examples": c["examples"], "days": c["days"], "start_event": "delivery",
                         "final_action": c["action"], "seller": "any", "channel": "any"})
            qs.append(_first_line_with(text, f"within {c['days']} days"))
        f["category_exceptions"] = {"status": "stated", "value": vals, "evidence": [_ev(text, url, version, q) for q in qs]}
    if r["nonret"]:
        f["non_returnable"] = _non_returnable_field(r, text, url, version)
    if r["holiday"]:
        h = r["holiday"]
        f["holiday_extension"] = {"status": "stated", "value": {"purchase_from": "%02d-%02d" % h["from"], "purchase_to": "%02d-%02d" % h["to"],
                                                                "fixed_deadline": "%02d-%02d" % h["until"], "combine": h["combine"]},
                                  "evidence": [_ev(text, url, version, _first_line_with(text, "oliday"))]}
    if r["member"]:
        m = r["member"]
        f["membership_extension"] = {"status": "stated", "value": [{"tier": m["tier"], "extra_days": m["extra"], "eligibility_from": None,
                                                                    "stacks": m["stacks"]}],
                                     "evidence": [_ev(text, url, version, _first_line_with(text, m["tier"]))]}
    return f


def _non_returnable_field(r: dict, text: str, url: str, version: str) -> dict:
    """What the page says cannot be returned: final sale, opened items of a kind, or a whole kind of item."""
    vals, qs = [], []
    for label, kind in r["nonret"].items():
        if kind == "final_sale":
            vals.append({"label": "final sale", "categories": [], "exceptions": []})
            qs.append(_first_line_with(text, "final sale"))
        elif kind == "opened":
            vals.append({"label": f"opened {label}", "categories": [label], "condition": "opened", "exceptions": []})
            qs.append(_first_line_with(text, "Opened"))
        else:
            vals.append({"label": label, "categories": [label], "exceptions": []})
            qs.append(_first_line_with(text, "cannot be returned"))
    qs = list(dict.fromkeys(qs))
    return {"status": "stated", "value": vals, "evidence": [_ev(text, url, version, q) for q in qs]}


def build() -> list[dict]:
    recs = [build_record(k) for k in RULES]
    lumen = RULES["lumen"]
    text = TEXTS["lumen"]
    url = f"https://{lumen['domain']}/help/returns"
    f = {g: {"status": "not_stated", "value": None, "evidence": []} for g in FIELD_GROUPS}
    f["return_window"] = {"status": "not_stated", "value": None, "evidence": [_ev(text, url, "2026-08-15", _first_line_with(text, "independent sellers"))],
                          "note": "the seller's order-specific terms govern"}
    third = {"merchant_id": "lumen", "merchant_name": "Lumen Market", "region": "US", "channel_scope": ["online:third_party"],
             "version": "2026-08-15", "effective_from": "2026-08-15", "effective_to": None, "effective_from_basis": "page_text",
             "fetched_at": FETCHED, "snapshot_digest": digest(text), "snapshot_text": text, "source_url": url, "reviewer": "eval-generator",
             "review_status": "published", "permitted_use": "synthetic_eval", "time_zone": "America/Los_Angeles", "fields": f,
             "notes": "third-party listings follow the seller's terms"}
    bad = problems(third)
    if bad:
        raise SystemExit(f"lumen third party: {bad}")
    return recs + [third]


def main() -> None:
    recs = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"notice": "Fictional merchants for the Return By evaluation. Not real store policies.",
                               "version": DATASET_POLICY_VERSION, "records": recs}, indent=1) + "\n")
    print(f"wrote {OUT} with {len(recs)} records")


if __name__ == "__main__":
    main()
