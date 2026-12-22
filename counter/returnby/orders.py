"""Return By orders: turning what was sent into one order, with its source texts, keys and saved copy.

An order comes from pasted text or an .eml file (parse.py), from typed values, or from a saved order. Corrections,
seller notes, split packages and the fields of an accepted hand-off are applied here, before any rule is read.
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, Callable
from urllib.parse import quote

from ..core.db import Database
from ..core.ids import digest, now
from ..core.kit import Context, InputError
from ..core.money import Money, MoneyError
from . import dates, engine, parse, rules

PRODUCT_NAME = "returnby"
RULE_VERSION = engine.RULE_VERSION
ISO_DAY = r"\d{4}-\d{2}-\d{2}"
ITEM_OVERRIDES = ("delivered_on", "category", "final_sale", "seller", "title", "opened", "custom", "expected_on")


# ------------------------------------------------------------------ building the order
def _today(zone: str | None) -> date:
    """Today's local date. Without a known time zone the latest US local date is used, so an item is never shown as
    still open when its last day has already ended where the person may be (no guessed default zone)."""
    if zone:
        return dates.to_local(now(), zone).date()
    return max(dates.to_local(now(), z).date() for z in parse.US_ZONES)


def _structured_text(order: dict) -> tuple[str, dict]:
    """Render structured input as text so every value can be quoted with a character range."""
    lines = ["Order entered by you"]
    spans: dict = {}
    pos = len(lines[0]) + 1

    def add(line: str, key: tuple[str, str] | None = None, sub: str | None = None) -> None:
        nonlocal pos
        if key is not None and sub:
            i = line.find(sub)
            spans[key] = [pos + i, pos + i + len(sub)]
        lines.append(line)
        pos += len(line) + 1

    for k in ("merchant_name", "order_number", "order_date", "region", "channel"):
        if order.get(k) and k not in order.get("_assumed", ()):
            add(f"{'store' if k == 'merchant_name' else k.replace('_', ' ')}: {order[k]}", ("order", k), str(order[k]))
    for i, it in enumerate(order.get("items", [])):
        _structured_item_lines(add, it, it.get("line_id") or f"L{i + 1}")
    return "\n".join(lines) + "\n", spans


def _structured_item_lines(add: Callable[..., None], it: dict, lid: str) -> None:
    """The lines of one typed item: its name, then each value the buyer entered."""
    line = f"item {lid}: {it.get('title', '')}"
    add(line, (lid, "line"), line)
    for k in ("category", "seller", "delivered_on", "expected_on"):
        if it.get(k) and k not in it.get("_assumed", ()):
            add(f"  {k.replace('_', ' ')}: {it[k]}", (lid, k), str(it[k]))
    if it.get("final_sale"):
        add("  final sale: yes", (lid, "final_sale"), "final sale: yes")


def order_link(okey: str) -> str:
    return "/?order=" + quote(okey, safe=":")


def _store_name(directory: list, merchant_id: str | None) -> str | None:
    return next((d["merchant_name"] for d in directory if d["merchant_id"] == merchant_id), None)


def _iso_day(v: Any, label: str) -> str:
    try:
        return dates.parse_iso(v).isoformat()
    except ValueError:
        raise InputError(f"{label} must be YYYY-MM-DD") from None


def _typed_order_head(raw: dict, directory: list) -> dict:
    """The order-level values of a typed order, with the store matched to the stores entered by name."""
    order = {k: raw.get(k) for k in ("merchant_id", "merchant_name", "order_number", "order_date", "region", "channel",
                                     "time_zone", "membership", "ship_to_state")}
    order["merchant_name"] = " ".join(str(raw.get("store") or raw.get("merchant_name") or "").split())[:80] or None
    order["store_seen"] = order["merchant_name"]
    if not order.get("merchant_id") and order["merchant_name"]:
        said = rules.norm_name(order["merchant_name"])
        hit = next((d for d in directory if said and rules.norm_name(d["merchant_name"]) == said), None)
        if hit:
            order.update(merchant_id=hit["merchant_id"], merchant_name=hit["merchant_name"], merchant_how="store name you entered")
    if order.get("merchant_id"):
        order["merchant_name"] = _store_name(directory, order["merchant_id"]) or order["merchant_name"] or order["merchant_id"]
    for k in ("order_date",):
        if order.get(k):
            order[k] = _iso_day(order[k], "the order date")
    order["_assumed"] = [] if order.get("channel") else ["channel"]      # values the buyer did not enter are never quoted as theirs
    order["channel"] = order.get("channel") or "online"
    return order


def _typed_item(it: Any, i: int, events: dict) -> dict:
    """One typed item line with its defaults filled in and its dates and price checked."""
    if not isinstance(it, dict) or not str(it.get("title") or "").strip():
        raise InputError("each item needs a name")
    x = dict(it)
    x["title"] = str(x["title"]).strip()
    x.setdefault("line_id", f"L{i + 1}")
    x["qty"] = x.get("qty") or 1
    x["_assumed"] = [k for k in ("seller", "category") if not x.get(k)]
    x["seller"] = x.get("seller") or "first_party"
    x.setdefault("final_sale", False)
    if not x.get("delivered_on") and events.get("delivered_on"):
        x["delivered_on"] = events["delivered_on"]
    if x.get("category"):
        x["category"] = str(x["category"]).strip().lower()
    else:
        x["category"] = parse.guess_category(x["title"])
        x["category_guessed"] = bool(x["category"])
    if x.get("expected_on"):
        x["expected_on"] = _iso_day(x["expected_on"], "the expected delivery date")
    if x.get("delivered_on") and re.fullmatch(ISO_DAY, str(x["delivered_on"])):
        x["delivered_on"] = _iso_day(x["delivered_on"], "the delivery date")
    if x.get("price") is not None and not isinstance(x["price"], dict):
        try:
            x["price"] = Money.parse(str(x["price"]), "USD").to_json()
        except MoneyError as exc:
            raise InputError(str(exc)) from exc
    return x


def _earliest_us_date(x: dict) -> tuple[date, str]:
    """No time zone given: one local date per plausible US zone; the earliest is used, never confirmed."""
    by_date: dict = {}
    for z in parse.US_ZONES:
        by_date.setdefault(dates.local_date(x["delivered_on"], z)[0].isoformat(), []).append(z)
    d = date.fromisoformat(min(by_date))
    how = "local date as written" if len(by_date) == 1 else \
        (f"no time zone given: {x['delivered_on']} is " + " or ".join(f"{k} ({', '.join(v)})" for k, v in sorted(by_date.items()))
         + f" depending on the time zone; earliest {d.isoformat()} used")
    if len(by_date) > 1:
        x["delivered_zone_guess"] = {"dates": {k: sorted(v) for k, v in sorted(by_date.items())}, "used": d.isoformat(),
                                     "reason": "no time zone given for the delivery time"}
    return d, how


def _local_delivery_dates(items: list, zone: str | None) -> None:
    """A delivery given as a time becomes the local date it fell on."""
    for x in items:
        if x.get("delivered_on") and not re.fullmatch(ISO_DAY, str(x["delivered_on"])):
            d, how = dates.local_date(x["delivered_on"], zone) if zone else _earliest_us_date(x)
            x["delivered_how"] = how
            x["delivered_on"] = d.isoformat()


def _quote_ranges(order: dict, items: list) -> str:
    """Write the order as text and give the order and each item the character range of every value entered."""
    text, spans = _structured_text(order)
    order["evidence"] = {k[1]: v for k, v in spans.items() if k[0] == "order"}
    seen_keys: dict = {}
    for x in items:
        x["evidence"] = {k[1]: v for k, v in spans.items() if k[0] == x["line_id"]}
        base = x.get("line_key") or parse.slug(x["title"])
        seen_keys[base] = seen_keys.get(base, 0) + 1
        x["line_key"] = base if seen_keys[base] == 1 else f"{base}-{seen_keys[base]}"
    return text


def _normalize_structured(raw: dict, directory: list) -> tuple[dict, str]:
    if not isinstance(raw, dict) or not isinstance(raw.get("items") or [], list):
        raise InputError("order must be an object with a list of items")
    order = _typed_order_head(raw, directory)
    events = raw.get("events") or {}
    items = [_typed_item(it, i, events) for i, it in enumerate(raw.get("items") or [])]
    if order.get("order_date") is None and events.get("ordered_on"):
        order["order_date"] = events["ordered_on"]
    _local_delivery_dates(items, order.get("time_zone"))
    order["items"] = items
    order["order_terms"] = []
    order["warnings"] = []
    order["suspicious"] = []
    text = _quote_ranges(order, items)
    order["source_digest"] = digest(text)
    return order, text


def _override_order_fields(order: dict, ov: dict, corrected: list, directory: list) -> None:
    """The store and the order-level values the buyer corrected."""
    if ov.get("merchant_id"):
        name = _store_name(directory, ov["merchant_id"])
        if name is None:
            raise InputError("no such store in this workspace: add its return rules first")
        order["merchant_name"], order["merchant_how"] = name, "chosen by you"
    for k in ("order_date", "merchant_id", "region", "channel", "order_number", "time_zone"):
        if ov.get(k) not in (None, ""):
            if order.get(k) != ov[k]:
                corrected.append({"field": k, "before": order.get(k), "after": ov[k]})
            order[k] = ov[k]
            order.setdefault("evidence", {}).pop(k, None)


def _override_time_zone(order: dict, ov: dict, corrected: list) -> None:
    """A time zone given later settles a delivery date that depended on the zone."""
    if not ov.get("time_zone"):
        return
    for it in order.get("items", []):
        g = it.get("delivered_zone_guess")
        hit = next((d for d, zs in (g or {}).get("dates", {}).items() if ov["time_zone"] in zs), None)
        if hit:
            corrected.append({"field": f"{it['line_key']}.delivered_on", "before": it.get("delivered_on"), "after": hit})
            it["delivered_on"] = hit
            it["delivered_how"] = f"local date in {ov['time_zone']} (time zone given by the user)"
            it.pop("delivered_zone_guess", None)


def _override_delivery(order: dict, ov: dict, corrected: list) -> None:
    """One delivery date corrected for the whole order."""
    if not ov.get("delivered_on"):
        return
    for it in order.get("items", []):
        if it.get("delivered_on") != ov["delivered_on"]:
            corrected.append({"field": f"{it['line_key']}.delivered_on", "before": it.get("delivered_on"), "after": ov["delivered_on"]})
        it["delivered_on"] = ov["delivered_on"]
        it.get("evidence", {}).pop("delivered_on", None)
        it.pop("delivered_zone_guess", None)
        it["delivered_how"] = "corrected by the user"


def _override_item_field(it: dict, f: str, v: Any, corrected: list) -> None:
    """One corrected value of one item."""
    if f in ("delivered_on", "expected_on") and v:
        v = _iso_day(v, "the delivery date")
    if f == "category":
        v = str(v or "").strip().lower() or None
        it.pop("category_guessed", None)
    if f not in ITEM_OVERRIDES:
        return
    if it.get(f) != v:
        corrected.append({"field": f"{it['line_key']}.{f}", "before": it.get(f), "after": v})
    it[f] = v
    it.get("evidence", {}).pop(f, None)
    if f == "delivered_on":
        it["delivered_how"] = "corrected by the user"
        it.pop("delivered_zone_guess", None)


def _override_items(order: dict, ov: dict, corrected: list) -> None:
    """Values corrected per item, addressed by line key or line id."""
    for key, vals in (ov.get("items") or {}).items():
        for it in order.get("items", []):
            if key not in (it.get("line_key"), it.get("line_id")):
                continue
            for f, v in (vals or {}).items():
                _override_item_field(it, f, v, corrected)


def _apply_overrides(order: dict, ov: dict, corrected: list, directory: list) -> None:
    if ov.get("order_date"):
        ov = {**ov, "order_date": _iso_day(ov["order_date"], "the order date")}
    if ov.get("delivered_on"):
        ov = {**ov, "delivered_on": _iso_day(ov["delivered_on"], "the delivery date")}
    _override_order_fields(order, ov, corrected, directory)
    _override_time_zone(order, ov, corrected)
    if "membership" in ov:
        m = ov["membership"]
        order["membership"] = [m] if isinstance(m, str) and m else (m or [])
    _override_delivery(order, ov, corrected)
    _override_items(order, ov, corrected)


def _merge_saved(saved: dict, new: dict) -> tuple[dict, list]:
    """Link split packages: items of the same order from several imports become one order."""
    merged = json.loads(json.dumps(saved))
    linked = []
    by_key = {it["line_key"]: it for it in merged["items"]}
    for it in new["items"]:
        old = by_key.get(it["line_key"])
        if old is None:
            merged["items"].append(it)
            by_key[it["line_key"]] = it
            linked.append({"line_key": it["line_key"], "change": "added from a later email"})
        else:
            if it.get("delivered_on") and it.get("delivered_on") != old.get("delivered_on"):
                linked.append({"line_key": it["line_key"], "change": f"delivery {old.get('delivered_on') or 'pending'} -> {it['delivered_on']}"})
                old.update({k: it[k] for k in ("delivered_on", "delivered_how", "evidence", "src", "package", "start_event_seen") if k in it})
                if it.get("delivered_zone_guess"):
                    old["delivered_zone_guess"] = it["delivered_zone_guess"]
                else:
                    old.pop("delivered_zone_guess", None)
                old.pop("expected_on", None)
    for k in ("order_date", "region", "ship_to_state", "time_zone", "membership"):
        if not merged.get(k) and new.get(k):
            merged[k] = new[k]
    known = {t["text"] for t in merged.get("order_terms", [])}
    merged.setdefault("order_terms", []).extend(t for t in new.get("order_terms", []) if t["text"] not in known)
    for i, it in enumerate(merged["items"]):
        it["line_id"] = f"L{i + 1}"
    return merged, linked


def order_key(order: dict) -> str:
    ref = order.get("order_number") or (order.get("source_digest") or "")[7:23]
    seen = parse.slug(order["store_seen"]) if order.get("store_seen") else ""
    return f"{order.get('merchant_id') or ('unknown-' + seen if seen else 'unknown')}:{str(ref).replace(':', '-')}"


def reminder_key(okey: str, line_key: str) -> str:
    return f"rb:{okey}:{line_key}"


# ------------------------------------------------------------------ saved orders
def _load_saved(ctx: Context, okey: str) -> dict | None:
    for r in ctx.records("order"):
        if r["dedup_key"] == okey:
            return r
    return None


def _find_saved(ctx: Context, okey: str) -> dict | None:
    """The saved order under this key, or under the key it had before its store was known."""
    return _load_saved(ctx, okey) or next((r for r in ctx.records("order") if okey in r["body"].get("past_keys", [])), None)


def _replaced_record(ctx: Context) -> dict | None:
    """The saved order behind the result this call replaces (its key changes when the buyer names the store)."""
    if not ctx.supersedes:
        return None
    return next((r for r in ctx.records("order") if r["body"].get("last_result_id") == ctx.supersedes), None)


def _order_for(ctx: Context, payload: dict) -> tuple[str, dict]:
    okey = payload.get("order_key")
    if not okey and payload.get("result_id"):
        r = ctx.db.one("SELECT body_json, workspace_id FROM results WHERE result_id=?", (payload["result_id"],))
        if r is None or r["workspace_id"] != ctx.workspace_id:
            raise PermissionError("no such result in this workspace")
        okey = json.loads(r["body_json"]).get("data", {}).get("order_key")
    if not okey:
        raise InputError("send order_key or result_id")
    saved = _find_saved(ctx, okey)
    if saved is None:
        raise InputError("no saved order with that key in this workspace")
    return saved["dedup_key"], saved


def _sources_map(order: dict, text: str | None, src: str | None, kind: str, label: str) -> dict:
    out = dict(order.get("_sources") or {})
    if text is not None and src:
        out[src] = {"text": text, "kind": kind, "label": label}
    return out


def _order_from_source(source: Any, directory: list) -> tuple[dict, dict]:
    """(order, how it was recognized) read from pasted text or an .eml file."""
    try:
        got = parse.read_source(source)
    except parse.ImportProblem as exc:
        raise InputError(str(exc)) from exc
    text = got["text"]
    if not text.strip():
        raise InputError("nothing to read: paste the order email or receipt, or type the order")
    order = parse.parse_order(text, directory, got["kind"])
    src = order["source_digest"]
    for it in order["items"]:
        it["src"] = src
    for t in order["order_terms"]:
        t["source"] = src
    order["_sources"] = _sources_map(order, text, src, got["kind"], got["label"])
    order["source_kind"] = got["kind"]
    return order, {"kind": got["kind"], "label": got["label"]}


def _order_from_typed(raw: dict, directory: list) -> dict:
    """The order the buyer typed, with the text its quotes are taken from."""
    order, text = _normalize_structured(raw, directory)
    src = order["source_digest"]
    for it in order["items"]:
        it["src"] = src
    order["_sources"] = _sources_map(order, text, src, "structured", "Entered by you")
    order["source_kind"] = "structured"
    return order


def _order_from_saved(ctx: Context, okey: str, directory: list) -> tuple[dict, dict]:
    """(a copy of the saved order matched to the stores entered by now, its saved record)."""
    saved = _find_saved(ctx, okey)
    if saved is None:
        raise InputError("no saved order with that key in this workspace")
    order = json.loads(json.dumps(saved["body"]["order"]))
    _match_again(order, directory)
    return order, saved


def _read_order(ctx: Context, payload: dict, directory: list) -> tuple[dict, dict | None, dict]:
    """(order, its saved record when it was asked for by key, how it was recognized)."""
    if payload.get("source"):
        order, recognition = _order_from_source(payload["source"], directory)
        return order, None, recognition
    if payload.get("order"):
        return _order_from_typed(payload["order"], directory), None, {"kind": "structured", "label": "Entered by you"}
    if payload.get("order_key"):
        order, saved = _order_from_saved(ctx, payload["order_key"], directory)
        return order, saved, {"kind": "saved", "label": "Saved order"}
    raise InputError("send source (pasted text or an .eml file), order (store, dates and items) or order_key")


def _join_saved(ctx: Context, order: dict) -> tuple[dict, dict | None, list]:
    """(order, saved record, linked packages): a new import of an order already saved is joined with the saved one."""
    prior = _replaced_record(ctx)
    if prior is None and (order.get("merchant_id") or (order.get("store_seen") and order.get("order_number"))):
        prior = _load_saved(ctx, order_key(order))
    if prior is None:
        return order, None, []
    linked: list = []
    old = prior["body"]["order"]
    sources = dict(old.get("_sources") or {})
    if not (order.get("source_kind") == "structured" and old.get("source_kind") == "structured"):
        sources.update(order.get("_sources") or {})
        mid, name, how = order.get("merchant_id"), order.get("merchant_name"), order.get("merchant_how")
        order, linked = _merge_saved(old, order)
        if mid and not order.get("merchant_id"):
            order.update(merchant_id=mid, merchant_name=name, merchant_how=how)
        order["_sources"] = sources
    else:                                # typed again: the new values replace the old ones, added notes stay
        order["order_terms"] = list(old.get("order_terms") or [])
        order["_sources"] = {**{k: v for k, v in sources.items() if v["kind"] != "structured"}, **order["_sources"]}
    return order, prior, linked


def _add_seller_notes(order: dict, notes: list) -> None:
    """Seller's notes sent with the order become order terms, each with its own source text."""
    for t in notes:
        txt = str(t).strip()
        if txt and txt not in {x["text"] for x in order.get("order_terms", [])}:
            note_src = digest(txt)
            order.setdefault("_sources", {})[note_src] = {"text": txt, "kind": "seller_note", "label": "Seller's order-specific note added by the user."}
            order.setdefault("order_terms", []).append({"text": txt, "span": [0, len(txt)], "source": note_src})


def build_order(ctx: Context, payload: dict, directory: list) -> dict:
    """Turn the payload into one order with its source texts. Returns {order, saved, linked, corrected, recognition}."""
    order, saved, recognition = _read_order(ctx, payload, directory)
    if payload.get("merchant_id") and not order.get("merchant_id"):
        order["merchant_id"] = payload["merchant_id"]
        order["merchant_name"] = _store_name(directory, payload["merchant_id"]) or payload["merchant_id"]
        order["merchant_how"] = "chosen by you"
    if payload.get("channel") and not order.get("channel"):
        order["channel"] = payload["channel"]
    handoff = _apply_handoff(ctx, order, payload, directory)
    linked: list = []
    if saved is None:
        order, saved, linked = _join_saved(ctx, order)
    _add_seller_notes(order, payload.get("terms") or [])
    corrected: list = []
    _apply_overrides(order, payload.get("overrides") or {}, corrected, directory)
    if payload.get("membership"):
        m = payload["membership"]
        order["membership"] = [m] if isinstance(m, str) else list(m)
    return {"order": order, "saved": saved, "linked": linked, "corrected": corrected, "recognition": recognition, "handoff": handoff}


def _match_again(order: dict, directory: list) -> None:
    """A saved order is matched to the stores entered by now: a deleted store is let go, a store added later is found."""
    known = {d["merchant_id"] for d in directory}
    if order.get("merchant_id") and order["merchant_id"] not in known:
        order.update(merchant_id=None, merchant_name=order.get("store_seen"), merchant_how=None)
    if order.get("merchant_id"):
        order["merchant_name"] = _store_name(directory, order["merchant_id"])
        return
    for info in (order.get("_sources") or {}).values():
        if info["kind"] == "structured":
            said = rules.norm_name(order.get("store_seen"))
            hit = next((d for d in directory if said and rules.norm_name(d["merchant_name"]) == said), None)
            hit = {**hit, "how": "store name you entered"} if hit else None
        elif info["kind"] in ("paste", "eml"):
            hit = parse.match_merchant(info["text"], parse.sender_of(info["text"]), directory)
        else:
            continue
        if hit:
            order.update(merchant_id=hit["merchant_id"], merchant_name=hit["merchant_name"], merchant_how=hit["how"])
            return


# ------------------------------------------------------------------ hand-offs
HANDOFF_USED = ("merchant_id", "policy_version", "channel", "order_date")   # what Return By takes from an accepted hand-off


def accepted_handoff_fields(db: Database, workspace_id: str, handoff_id: str) -> dict | None:
    """Fields of a hand-off to Return By that the user accepted; None when it was only proposed, declined, unlinked,
    addressed to another product or belongs to another workspace (only accepted fields pass)."""
    try:
        from ..core.dossier import accepted_fields   # the shared helper, when core provides it
    except ImportError:
        accepted_fields = None
    if accepted_fields is not None:
        try:
            got = accepted_fields(db, workspace_id, handoff_id, PRODUCT_NAME)
        except (PermissionError, ValueError, LookupError):
            return None
        return dict(got) if got else None
    row = db.one("SELECT to_product, state, fields_json FROM handoffs WHERE handoff_id=? AND workspace_id=?", (handoff_id, workspace_id))
    if row is None or row["to_product"] != PRODUCT_NAME or row["state"] != "accepted":
        return None
    return json.loads(row["fields_json"])


def _apply_handoff(ctx: Context, order: dict, payload: dict, directory: list) -> dict | None:
    """Use merchant_id / policy_version / channel / order_date from another product only through a hand-off the user
    accepted. Raw hand-off values in the payload are never used."""
    hid = payload.get("handoff_id")
    if not hid:
        if payload.get("handoff"):
            return {"used": False, "fields": {}, "reason": "hand-off values arrive only through a hand-off you accepted (handoff_id); "
                                                           "none were used"}
        return None
    fields = accepted_handoff_fields(ctx.db, ctx.workspace_id, str(hid))
    if fields is None:
        return {"handoff_id": hid, "used": False, "fields": {},
                "reason": "this hand-off was not accepted by you (or was unlinked), so none of its fields were used"}
    used = {}
    if fields.get("merchant_id") and not order.get("merchant_id"):
        order["merchant_id"] = fields["merchant_id"]
        order["merchant_name"] = _store_name(directory, fields["merchant_id"]) or fields["merchant_id"]
        order["merchant_how"] = "from a hand-off you accepted"
        used["merchant_id"] = fields["merchant_id"]
    if fields.get("channel") and not order.get("channel"):
        order["channel"] = fields["channel"]
        used["channel"] = fields["channel"]
    if fields.get("order_date") and not order.get("order_date"):
        order["order_date"] = fields["order_date"]
        used["order_date"] = fields["order_date"]
    if fields.get("policy_version"):
        used["policy_version"] = fields["policy_version"]
    return {"handoff_id": hid, "used": True, "fields": used, "accepted_fields": {k: v for k, v in fields.items() if k in HANDOFF_USED},
            "reason": "fields from a hand-off you accepted"}
