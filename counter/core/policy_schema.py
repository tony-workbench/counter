"""The policy records of Store Policy Book and Return By.

Two shapes share the field groups below. A book record (Store Policy Book, problems()) is one version of one store's US return policy. Each of the eight field groups (and the separate warranty
entry) has a status code; only "stated" carries a value. A value has one of two sources: "text" (it is what a sentence
of the pasted text says, with that sentence as evidence at an exact character range) or "you" (the buyer entered it).

A store-rule record (Return By, record_problems()) is the record Return By builds from a store's rules the buyer added
there: every stated value carries evidence, and its statuses are RECORD_STATUS.
"""
from __future__ import annotations

from typing import Any

FIELD_GROUPS = (
    "return_window",        # 01 days, start event, whether day one counts, final action (request / ship / deliver)
    "category_exceptions",  # 02 category, opened condition, third-party seller, channel, exclusions
    "holiday_extension",    # 03 purchase date range, fixed deadline, how it combines with the default window
    "membership_extension", # 04 tier, when eligibility starts, whether it stacks
    "non_returnable",       # 05 clearance, custom and other stated exclusions and their exceptions
    "price_adjustment",     # 06 window, compared against, proof, number of claims
    "refund_method",        # 07 original payment, store credit, gift card, processing time
    "return_fees",          # 08 required shipping, restocking fee, store versus mail differences
)

STATUS = (
    "stated",                  # there is a value, from a quoted sentence or entered by the buyer
    "not_stated",              # the pasted text was read and no sentence about it was found
    "explicitly_not_offered",  # the store does not offer it
    "not_entered",             # no text was pasted and nothing was entered
    "conflicting",             # two passages disagree; both quotes kept
    "needs_reading",           # the text has a sentence about it that the reader cannot interpret
)
SOURCES = ("text", "you")
ENTERED_STATUSES = ("stated", "not_stated", "explicitly_not_offered")   # what a buyer can enter by hand

DAY_TYPES = ("calendar", "business")
START_EVENTS = ("purchase", "delivery", "pickup", "ship")
FINAL_ACTIONS = ("request", "ship", "deliver")
COMBINE_RULES = ("later_of", "replace", "add", "not_stated")
CHANNELS = ("online", "store")
# statuses a Return By store-rule record may carry: the book's, plus a page that could not be read and an unreviewed value
RECORD_STATUS = (*STATUS, "inaccessible", "pending_review")

# Fields that have a counterpart in schema.org MerchantReturnPolicy. Everything else is an extension.
SCHEMA_ORG_MAP = {
    "return_window.days": "merchantReturnDays",
    "return_window.final_action": "ext:return_window.final_action (schema.org has no term for request / ship / deliver)",
    "refund_method": "refundType (FullRefund, ExchangeRefund, StoreCreditRefund)",
    "return_fees": "returnFees, returnShippingFeesAmount, restockingFee",
    "region": "applicableCountry",
    "channels": "returnMethod (ReturnByMail, ReturnInStore)",
}


def entry_problems(name: str, f: Any) -> list[str]:
    """Problems of one field entry (a group, or the warranty)."""
    if not isinstance(f, dict):
        return [f"missing field group {name}"]
    out = []
    st = f.get("status")
    if st not in STATUS:
        return [f"{name}: bad status {st}"]
    if f.get("source") not in SOURCES:
        out.append(f"{name}: source must be text or you")
    if st == "stated" and f.get("value") in (None, {}, []):
        out.append(f"{name}: stated without a value")
    if st != "stated" and f.get("value") not in (None, {}, []):
        out.append(f"{name}: status {st} must not carry a value")
    if f.get("source") == "text" and st in ("stated", "explicitly_not_offered") and not f.get("evidence"):
        out.append(f"{name}: has a value from the text but no quote")
    if st == "conflicting" and len(f.get("evidence") or []) < 2:
        out.append(f"{name}: conflicting needs both quotes")
    return out


def problems(record: dict) -> list[str]:
    """Validate the shape of one policy record. Empty list means valid."""
    out = [f"missing {key}" for key in ("merchant_id", "merchant_name", "channel_scope", "version", "effective_from",
                                        "effective_from_basis", "added_at", "fields", "warranty") if key not in record]
    if not record.get("channel_scope") or any(c not in CHANNELS for c in record.get("channel_scope") or []):
        out.append("channel_scope must list online, store or both")
    fields = record.get("fields") if isinstance(record.get("fields"), dict) else {}
    for g in FIELD_GROUPS:
        out += entry_problems(g, fields.get(g))
    if "warranty" in record:
        out += entry_problems("warranty", record["warranty"])
    return out


def record_problems(record: dict) -> list[str]:
    """Validate one Return By store-rule record. Empty list means valid."""
    out = []
    for key in ("merchant_id", "merchant_name", "region", "channel_scope", "version", "effective_from", "fetched_at",
                "snapshot_digest", "source_url", "reviewer", "review_status", "fields"):
        if key not in record:
            out.append(f"missing {key}")
    fields = record.get("fields", {})
    for g in FIELD_GROUPS:
        f = fields.get(g)
        if f is None:
            out.append(f"{record.get('merchant_id')}: missing field group {g}")
            continue
        st = f.get("status")
        if st not in RECORD_STATUS:
            out.append(f"{g}: bad status {st}")
        if st == "stated" and (not f.get("evidence") or f.get("value") is None):
            out.append(f"{g}: stated without value or evidence")
        if st in ("not_stated", "explicitly_not_offered", "inaccessible") and f.get("value") not in (None, {}, []):
            out.append(f"{g}: status {st} must not carry a value")
        if st == "conflicting" and len(f.get("evidence", [])) < 2:
            out.append(f"{g}: conflicting needs both quotes")
    if record.get("fetched_at") and record.get("effective_from") and record.get("effective_from_basis") == "fetched_at":
        out.append("effective_from may not be taken from the fetch date")
    return out
