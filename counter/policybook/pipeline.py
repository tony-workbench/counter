"""From what the buyer typed and pasted to one saved policy version.

1. `propose(text)`: the reader (extract.py) reads the pasted text into the 8 field groups, the warranty and the effective
   date. `checked_fields` then checks every proposal: each quote verbatim at its character range, and the value must be
   what the quotes say. A field that fails is left for the buyer to read ("needs_reading"), never shown as a value.
2. `make_record(entry)`: combines that reading with what the buyer entered. A value equal to the reading keeps its quotes
   (source "text"); any other value is the buyer's own (source "you") and is never shown as quoted.
3. The effective date comes from the text, an announcement in it, or the buyer. The day the text was added never stands in.
4. `field_diff(old, new)` gives the field-level changes between two versions.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from counter.core.ids import digest
from counter.core.policy_schema import CHANNELS, ENTERED_STATUSES, FIELD_GROUPS

from . import extract, values

RULE_VERSION = "policybook-rules-2026.12.2"
ENTRIES = FIELD_GROUPS + ("warranty",)
PASTED = "the text you pasted"
MAX_TEXT = 200_000


def slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "store-" + digest(name)[7:15]


def norm_name(name: str) -> str:
    return " ".join((name or "").split()).casefold()


# ------------------------------------------------------------------------------------------------ reading the text
def _evidence(url: str, version: str, quote: str, rng: list[int], group: str, section: str = "") -> dict[str, Any]:
    return {"source": url or PASTED, "kind": "policy_snapshot", "quote": quote, "version": version, "text_range": rng,
            "permitted_use": "user_private", "locator": {"field": group, "section": section}, "fetched_at": "", "note": ""}


def checked_fields(proposal: dict, text: str, url: str = "", version: str = "") -> tuple[dict, list]:
    """Apply the rule checks to a proposal for the 8 groups and the warranty. Returns (fields, check_log)."""
    reference = extract.read_page_cached(text)
    props = proposal.get("fields", {}) if isinstance(proposal, dict) else {}
    fields, log = {}, []
    for g in ENTRIES:
        prop = props.get(g) if g != "warranty" else (proposal.get("warranty") if isinstance(proposal, dict) else None)
        ref = reference["fields"][g] if g != "warranty" else reference["warranty"]
        res = extract.verify_field(g, prop, text, ref)
        evid = [_evidence(url, version, q, r, g, extract._section_at(text, r[0])) for q, r in res["located"]]
        f = {"status": "needs_reading", "value": None, "source": "text", "evidence": evid, "reasons": res["reasons"]}
        if res["ok"]:
            f.update(status=prop["status"], value=prop.get("value") if prop["status"] == "stated" else None,
                     reasons=prop.get("review_reasons", []))
            if prop["status"] == "conflicting":
                f["reasons"] = ["two passages disagree"]
        fields[g] = f
        log.append({"field": g, "ok": res["ok"], "reasons": res["reasons"]})
    return fields, log


def propose(text: str, url: str = "", version: str = "") -> dict:
    """What the pasted text says: {"fields": {group and warranty: entry}, "effective": {...}}. Without a text, every entry
    is "not_entered", which is not the same as a store that says nothing."""
    if not text.strip():
        return {"fields": {g: {"status": "not_entered", "value": None, "source": "you", "evidence": [], "reasons": []} for g in ENTRIES},
                "effective": {"effective_from": None, "basis": "unknown", "quote": None}}
    reading = extract.read_page_cached(text)
    fields, _ = checked_fields(reading, text, url, version)
    return {"fields": fields, "effective": extract.verify_effective(reading["effective"], text)["effective"]}


# ------------------------------------------------------------------------------------------------ the buyer's entry
def _clean_date(v: Any) -> str | None:
    if v in (None, ""):
        return None
    try:
        if not isinstance(v, str) or len(v) != 10:
            raise ValueError
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise ValueError("effective_date must be YYYY-MM-DD") from None


def _clean_url(v: Any) -> str:
    v = v or ""
    if not isinstance(v, str):
        raise ValueError("url must be text")
    v = v.strip()
    if not v:
        return ""
    try:
        parts = urlsplit(v)
        host = parts.hostname
    except ValueError:
        host = None
    if len(v) > 2000 or not host or parts.scheme not in ("http", "https") or re.search(r"\s", v):
        raise ValueError("url must be a link that starts with http:// or https://")
    return v


def clean_entry(p: dict) -> dict:
    """The basic inputs: name, url, text, effective_date and channel (online, store or both)."""
    name, text = p.get("name"), p.get("text") or ""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("missing input: name (the store's name)")
    if len(name.strip()) > 120:
        raise ValueError("name must be at most 120 characters")
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise ValueError(f"text must be at most {MAX_TEXT} characters")
    channel = p.get("channel") or "both"
    if channel not in (*CHANNELS, "both"):
        raise ValueError("channel must be online, store or both")
    return {"name": " ".join(name.split()), "url": _clean_url(p.get("url")), "text": text.replace("\r\n", "\n"),
            "effective_date": _clean_date(p.get("effective_date")), "channel_scope": list(CHANNELS) if channel == "both" else [channel]}


def merge_entry(group: str, reading: dict, entered: Any) -> dict:
    """The stored entry for one field. Whether it is quoted or entered by the buyer is decided here by comparison, not by
    what the caller says: only a value equal to the checked reading keeps the quotes as its evidence."""
    if entered is None:
        return reading
    if not isinstance(entered, dict) or entered.get("status") not in (*ENTERED_STATUSES, "not_entered", "conflicting", "needs_reading"):
        raise ValueError(f"{group}: status must be one of {', '.join(ENTERED_STATUSES)}")
    st = entered["status"]
    if st not in ENTERED_STATUSES:
        return reading                       # the field was left as the text reads
    value = values.check_value(group, entered.get("value")) if st == "stated" else None
    if st == reading["status"] and norm_value(group, value) == norm_value(group, reading.get("value")):
        return reading
    return {"status": st, "value": value, "source": "you", "evidence": [], "reasons": [],
            "passages": [{"quote": e["quote"], "text_range": e["text_range"]} for e in reading.get("evidence", [])]}


def merge_entries(reading: dict, entered: Any, warranty: Any = None) -> dict:
    entered = entered or {}
    if not isinstance(entered, dict) or set(entered) - set(ENTRIES):
        raise ValueError("fields may only hold: " + ", ".join(ENTRIES))
    if warranty is not None:
        entered = {**entered, "warranty": warranty}
    return {g: merge_entry(g, reading[g], entered.get(g)) for g in ENTRIES}


def make_record(p: dict, merchant_id: str, added_at: str) -> dict:
    """One policy version from the buyer's entry {name, url, text, effective_date, channel, fields, warranty}."""
    e = clean_entry(p)
    text = e["text"]
    stated = propose(text)["effective"]
    eff, basis = stated.get("effective_from"), stated.get("basis", "unknown")
    if e["effective_date"] and e["effective_date"] != eff:
        eff, basis = e["effective_date"], "entered_by_you"
    version = eff or f"undated-{added_at[:10]}"
    reading = propose(text, e["url"], version)
    merged = merge_entries(reading["fields"], p.get("fields"), p.get("warranty"))
    if not text.strip() and all(merged[g]["status"] == "not_entered" for g in ENTRIES):
        raise ValueError("missing input: paste the policy text or enter at least one value")
    q = stated.get("quote") if basis in ("page_text", "announcement") else None
    rng = extract.locate(q, text) if q else None
    return {"merchant_id": merchant_id, "merchant_name": e["name"], "region": "US", "channel_scope": e["channel_scope"], "version": version,
            "effective_from": eff, "effective_from_basis": basis,
            "effective_quote": _evidence(e["url"], version, q, rng, "effective_from") if rng else None,
            "text_effective_from": stated.get("effective_from"), "page_last_updated": stated.get("page_last_updated"),
            "source_url": e["url"], "added_at": added_at, "snapshot_digest": digest(text) if text else None, "snapshot_text": text,
            "fields": {g: merged[g] for g in FIELD_GROUPS}, "warranty": merged["warranty"], "rule_version": RULE_VERSION}


SELLER_TERMS_NOTE = "Window and start event are set by each seller; add the seller's own return note for the order."

NO_SELLER_TERMS_NOTE = "Your saved policy gives no value for independent sellers."


def covers_third_party(rec: dict) -> bool:
    ce = rec["fields"]["category_exceptions"]
    return ce["status"] == "stated" and any(e.get("seller") == "third_party" for e in ce["value"])


def third_party_record(rec: dict) -> dict:
    """What the same policy says about items sold by independent sellers on the store's marketplace."""
    tp = json.loads(json.dumps(rec))
    ce = rec["fields"]["category_exceptions"]
    ev = [e for e in ce.get("evidence", []) if "third-party" in e["quote"]]
    blank = {"status": "not_stated", "value": None, "source": ce["source"], "evidence": [], "reasons": []}
    if not covers_third_party(rec):
        tp["fields"] = {g: {**blank, "note": NO_SELLER_TERMS_NOTE} for g in FIELD_GROUPS}
        return tp
    tp["fields"] = {g: {**blank, "note": "The policy does not say whether this applies to independent sellers."} for g in FIELD_GROUPS}
    tp["fields"]["return_window"] = {**blank, "evidence": ev, "note": SELLER_TERMS_NOTE}
    tp["fields"]["category_exceptions"] = {**json.loads(json.dumps(ce)), "evidence": ev,
                                           "value": [e for e in ce["value"] if e.get("seller") == "third_party"]}
    if rec["fields"]["refund_method"]["status"] == "stated":
        tp["fields"]["refund_method"] = {**json.loads(json.dumps(rec["fields"]["refund_method"])), "note": "Stated for the store as a whole."}
    return tp


# ------------------------------------------------------------------------------------------------ versions
def norm_value(group: str, value: Any) -> Any:
    """Order-insensitive form of a value, for diffs and for telling a quoted value from an entered one."""
    if value is None:
        return None
    if isinstance(value, list):
        return sorted(json.dumps(v, sort_keys=True) for v in value)
    if isinstance(value, dict):
        v = dict(value)
        if "methods" in v:
            v["methods"] = sorted(v["methods"] or [])
        return json.dumps(v, sort_keys=True)
    return json.dumps(value, sort_keys=True)


UNKNOWN = ("not_entered", "needs_reading", "conflicting")


def field_diff(old: dict, new: dict) -> dict:
    """Field-level diff between two versions of one store's policy, the warranty included. A field whose value is not known
    on either side is listed as not comparable: it is neither changed nor unchanged."""
    changed, wording, unknown = [], [], []
    for g in ENTRIES:
        a, b = ((r["warranty"] if g == "warranty" else r["fields"][g]) for r in (old, new))
        aq, bq = ([e.get("quote") for e in f.get("evidence", [])] for f in (a, b))
        if a["status"] in UNKNOWN or b["status"] in UNKNOWN:
            unknown.append({"field": g, "before_status": a["status"], "after_status": b["status"], "before_quotes": aq, "after_quotes": bq})
        elif a["status"] != b["status"] or norm_value(g, a.get("value")) != norm_value(g, b.get("value")):
            changed.append({"field": g, "before_status": a["status"], "after_status": b["status"], "before_value": a.get("value"),
                            "after_value": b.get("value"), "before_source": a["source"], "after_source": b["source"],
                            "before_quotes": aq, "after_quotes": bq})
        elif aq != bq:
            wording.append({"field": g, "before_quotes": aq, "after_quotes": bq})
    return {"merchant_id": new["merchant_id"], "from_version": old["version"], "to_version": new["version"],
            "text_changed": old.get("snapshot_digest") != new.get("snapshot_digest"),
            "changed_fields": [c["field"] for c in changed], "changes": changed, "wording_only": wording, "not_comparable": unknown}
