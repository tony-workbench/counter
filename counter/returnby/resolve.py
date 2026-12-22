"""Return By resolution: one order in, per item the final action, the date, how sure it is and the quotes behind it.

resolve_core() builds the order (orders.py), reads the store's rules in force (policies.py), applies the rules
(engine.py), keeps only quotes that verify against their source text, guards what is shown as confirmed, and then
saves the order and its reminders and to-dos (saving.py).
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any, Callable

from ..core import ledger, reminders
from ..core.envelope import Evidence, Missing, Result, verify_quote
from ..core.ids import now_iso
from ..core.kit import Context, InputError
from ..shared.policies import PolicyIndex
from . import engine, parse, policies, rules
from .orders import PRODUCT_NAME, RULE_VERSION, _today, build_order, order_key
from .saving import _save, _schedule, _todos

LIVE = ("scheduled", "sent", "in_app")


# ------------------------------------------------------------------ evidence
BY_YOU = "entered by you"


def _order_evidence(text: str, src: str, rng: list, field: str, use: str, line_id: str | None = None, typed: bool = False) -> Evidence | None:
    if not rng:
        return None
    a, b = rng
    ev = Evidence(source=f"order:{src[7:23]}", kind="user_input" if typed else "document", quote=text[a:b], version=src, text_range=[a, b],
                  permitted_use=use, locator={"field": field, "line_id": line_id}, note=BY_YOU if typed else "")
    return ev if verify_quote(ev, text) else None


def _policy_evidence(ref: dict, rec: dict) -> Evidence | None:
    """A quote from the store's rules. Text the buyer typed (after `typed_from`) is marked "entered by you"."""
    typed = bool(ref.get("text_range")) and ref["text_range"][0] >= rec.get("typed_from", len(rec.get("snapshot_text") or ""))
    ev = Evidence(source=ref["source"] or f"store-rules:{rec['merchant_id']}", kind="user_input" if typed else "policy_snapshot", quote=ref["quote"],
                  version=ref.get("version") or "", text_range=ref.get("text_range"), permitted_use="user_private",
                  locator={"url": rec.get("source_url") or None, "field": ref["field"], "merchant_id": ref.get("merchant_id")},
                  note=BY_YOU if typed else ref.get("why", ""))
    return ev if verify_quote(ev, rec.get("snapshot_text") or "") else None


class _Quotes:
    """The verified quotes of one result, each kept once, and the source texts they are taken from."""

    def __init__(self, sources: dict) -> None:
        self.sources = sources
        self.evidence: list[Evidence] = []
        self.seen: set[str] = set()
        self.unverified = 0
        self.use = "user_private"

    def typed(self, src: str | None) -> bool:
        return self.sources.get(src, {}).get("kind") == "structured"

    def keep(self, ev: Evidence | None) -> str | None:
        if ev is not None and ev.digest not in self.seen:
            self.seen.add(ev.digest)
            self.evidence.append(ev)
        return ev.digest if ev is not None else None


class _ItemBasis:
    """What stands behind one item's rule: the quotes kept, how many are policy or order-terms quotes, who typed them."""

    def __init__(self) -> None:
        self.ids: list[str | None] = []
        self.basis = 0                    # verified policy or order-terms quotes behind this item's rule
        self.by_you: set[bool] = set()    # which of them the buyer typed


def _keep_order_ref(quotes: _Quotes, it: dict, d: dict, ref: dict, got: _ItemBasis) -> None:
    s = it.get("src")
    if s in quotes.sources:
        x = quotes.keep(_order_evidence(quotes.sources[s]["text"], s, ref["text_range"], ref["field"], quotes.use, d["line_id"], quotes.typed(s)))
        if x:
            got.ids.append(x)


def _keep_policy_ref(quotes: _Quotes, ref: dict, rec: dict, got: _ItemBasis) -> None:
    pe = _policy_evidence(ref, rec)
    x = quotes.keep(pe)
    if x:
        got.ids.append(x)
        got.basis += 1
        got.by_you.add(pe.kind == "user_input")
    else:
        quotes.unverified += 1


def _keep_terms_ref(quotes: _Quotes, it: dict, d: dict, ref: dict, got: _ItemBasis) -> None:
    sources, use = quotes.sources, quotes.use
    s = ref.get("source")
    if s == "order":
        s = it.get("src")
    text = sources.get(s, {}).get("text")
    if text:
        ev = Evidence(source=f"order-note:{s[7:23]}", kind="seller_claim" if sources.get(s, {}).get("kind") == "seller_note" else "document",
                      quote=text[ref["text_range"][0]:ref["text_range"][1]], version=s, text_range=list(ref["text_range"]),
                      permitted_use="seller_claim" if use == "user_private" else use,
                      locator={"field": "order_terms", "line_id": d["line_id"]}, note=ref.get("why", ""))
        if verify_quote(ev, text):
            got.ids.append(quotes.keep(ev))
            got.basis += 1


def _item_quotes(quotes: _Quotes, it: dict, d: dict) -> _ItemBasis:
    """Keep the quotes one item's decision refers to, each from the text it was read from."""
    got = _ItemBasis()
    rec0 = d.pop("_record", None)
    recs = d.pop("_records", {}) or {}
    for ref in d["refs"]:
        rec = recs.get(ref.get("version"), rec0) if ref["kind"] == "policy" else rec0
        if ref["kind"] == "order":
            _keep_order_ref(quotes, it, d, ref, got)
        elif ref["kind"] == "policy" and rec is not None:
            _keep_policy_ref(quotes, ref, rec, got)
        elif ref["kind"] == "terms":
            _keep_terms_ref(quotes, it, d, ref, got)
    return got


def _describe_item(it: dict, d: dict, got: _ItemBasis) -> None:
    """Put the kept quotes on the item's decision and say in words how sure the date is."""
    by_you = got.by_you
    d["evidence_ids"] = got.ids
    d["_basis"] = got.basis
    d.pop("refs", None)
    d["rule_basis"] = None if not by_you else ("entered by you" if by_you == {True} else ("policy text" if by_you == {False} else "policy text and what you entered"))
    d["certainty_label"] = _label(d)
    d["action_text"] = engine.ACTION_TEXT.get(d["final_action"] or "", "") if d["status"] in ("open", "closed", "maybe_closed") else ""
    if it.get("delivered_how"):
        d["delivered_how"] = it["delivered_how"]
    if it.get("expected_on"):
        d["expected_on"] = it["expected_on"]


def _collect_evidence(order: dict, items: list, corrected: list) -> _Quotes:
    """Every verified quote behind the result: the order's own values, each item's rule, and the buyer's corrections."""
    quotes = _Quotes(order.get("_sources") or {})
    sources = quotes.sources
    top_src = None
    for it in order.get("items", []):
        top_src = it.get("src") or top_src
    if top_src and top_src in sources:
        for f, rng in (order.get("evidence") or {}).items():
            quotes.keep(_order_evidence(sources[top_src]["text"], top_src, rng, f, quotes.use, typed=quotes.typed(top_src)))
    for it, d in zip(order["items"], items):
        _describe_item(it, d, _item_quotes(quotes, it, d))
    for c in corrected:
        quotes.keep(Evidence(source="user", kind="user_input", quote=f"{c['field']} = {c['after']}", version=now_iso(),
                             text_range=[0, len(f"{c['field']} = {c['after']}")], permitted_use="user_private",
                             locator={"field": c["field"]}, note="corrected by the user"))
    return quotes


# ------------------------------------------------------------------ the core resolution
def _decide(ctx: Context, order: dict, payload: dict, settings: dict) -> dict:
    """Policy lookup per item and the rules. Returns decisions and policy state."""
    service = "ok"
    index = None
    down_reason = None
    try:
        index = policies.index_for(ctx.kit, ctx.workspace_id)
    except policies.PolicyServiceDown as exc:
        service = "down"
        down_reason = str(exc)
    zone = order.get("time_zone")
    today = _today(zone)
    terms = []
    for t in order.get("order_terms", []):
        terms.append({**t, "parsed": engine.parse_terms(t["text"])})
    region = order.get("region") or "US"
    try:
        decided, versions = _decide_items(order, payload, settings, service, index, region, terms, today)
    except policies.PolicyServiceDown as exc:
        service, down_reason = "down", str(exc)
        decided, versions = _decide_items(order, payload, settings, service, index, region, terms, today)
    alt = versions.pop("_alternates", set())
    return {"items": decided, "service": service, "today": today.isoformat(), "versions": versions, "alternate_versions": sorted(alt),
            "down_reason": down_reason if service == "down" else None, "terms": terms, "stores": len(index.merchants()) if index is not None else 0,
            "records": [d.get("_record") for d in decided]}


def _without_window(rec: dict) -> dict:
    """The store's record for an item its text leaves out of the return window: no window is stated for it."""
    blank = {"status": "not_stated", "value": None, "evidence": []}
    return {**rec, "fields": {**rec["fields"], "return_window": blank}}


def _decide_items(order: dict, payload: dict, settings: dict, service: str, index: PolicyIndex | None, region: str, terms: list,
                  today: date) -> tuple[list, dict]:
    decided, versions = [], {}
    for it in order.get("items", []):
        if service == "down":
            pol = {"service": "down", "status": "service_unavailable", "record": None}
        elif not order.get("merchant_id"):
            pol = {"service": "ok", "status": "no_merchant", "record": None}
        else:
            try:
                pol = policies.pick(index, order["merchant_id"], order.get("order_date"),
                                    [i.get("delivered_on") for i in order["items"]], region, order.get("channel") or "online",
                                    it.get("seller", "first_party"), payload.get("policy_version"))
                pol["service"] = "ok"
            except Exception as exc:  # noqa: BLE001 - a failing lookup is an outage, never a guess
                raise policies.PolicyServiceDown(f"your stores' return rules cannot be read: {exc.__class__.__name__}") from exc
            left_out = [k for k in (pol.get("record") or {}).get("excluded_kinds") or [] if engine._category_match(it, {"category": k})]
            if left_out:
                pol["record"] = _without_window(pol["record"])
        # A seller's note on a marketplace order belongs to that seller's listings: untargeted notes apply only to
        # third-party items when the order has any; otherwise (a single-seller order) to every item.
        has_third = any(i.get("seller") == "third_party" for i in order.get("items", []))
        item_terms = [t for t in terms if (t.get("line_key") == it.get("line_key")) or
                      (not t.get("line_key") and (not has_third or it.get("seller") == "third_party"))]
        d = _kind_in_doubt(it, pol, lambda x: engine.decide_item(x, order, pol, item_terms, today, settings))
        d["_record"] = pol.get("record")
        _say_what_to_add(d, pol, order, index, it)
        d["_records"] = {r["version"]: r for r in [pol.get("record")] + list(pol.get("alternates") or []) if r}
        if pol.get("record"):
            versions[it["line_key"]] = pol["record"]["version"]
        for r in pol.get("alternates") or []:
            versions.setdefault("_alternates", set()).add(r["version"])
        decided.append(d)
    return decided, versions


def _kind_in_doubt(item: dict, pol: dict, decide: Callable[[dict], dict]) -> dict:
    """The decision for an item. When it may be a kind the store has its own rule for, the earliest date among those
    rules is used, never as a confirmed deadline, and the buyer is asked for the kind."""
    d, rec = decide(item), pol.get("record")
    if rec is None or not d.get("last_date"):
        return d
    exceptions = rec["fields"]["category_exceptions"].get("value") or []
    if any(engine._category_match(item, x) for x in exceptions):
        return d
    runs = [(k, decide({**item, "category": k})) for k in rules.kinds_in_doubt(rec, item, lambda k: engine._category_match(item, {"category": k}))]
    worse = [(k, a) for k, a in runs if a["status"] == "non_returnable" or (a.get("last_date") and a["last_date"] < d["last_date"])]
    if not runs:
        return d
    best = min([d] + [a for _, a in worse if a.get("last_date")], key=lambda a: a["last_date"])
    if "category" in best:
        best["category"] = item.get("category")
    if worse:
        best["certainty"] = "conservative"
        if best.get("reminder_plan"):
            best["reminder_plan"]["certainty"] = "conservative"
        best["rule_path"].append(f"kind of item not certain: it may be {', '.join(k for k, _ in worse)}; the earliest date is used")
    if worse or not item.get("category"):
        best["missing"].append({"field": "category", "reason": f"this store has its own rule for {', '.join(k for k, _ in runs)}",
                                "ask": "Set the kind of this item to get its own date.", "blocking": False})
    return best


def _what_to_add(pol: dict, order: dict, index: PolicyIndex, name: str | None) -> tuple[str, str, str]:
    """(reason, what to ask for, the field it is about) when an item has no rules to compare with."""
    if not order.get("merchant_id") and index.records:
        return "the store is not one you entered rules for", "Choose the store this order is from, or add its return rules.", "merchant_id"
    if pol["status"] == "no_version":
        first = min((r["effective_from"] for r in index.records if r["merchant_id"] == order["merchant_id"]), default="")
        return (f"your rules for {name} start on {first}, after this order", f"Add the rules {name} had on the order date.", "policy")
    if pol["status"] == "no_date":
        return "the order date and the delivery date are missing", "Add the order date or the delivery date.", "order_date"
    if pol["status"] == "no_merchant" and order.get("merchant_id") and any(r["merchant_id"] == order["merchant_id"] for r in index.records):
        return f"your rules for {name} are for US orders", "Add the rules for the country it shipped to.", "region"
    return "nothing to compare with yet", f"Add the return rules of {name or 'the store'}.", "policy"


def _say_what_to_add(d: dict, pol: dict, order: dict, index: PolicyIndex | None, item: dict) -> None:
    """No rules to compare with: no date, not even a check date, and what to add."""
    if pol["service"] == "down" or pol.get("record") is not None:
        return
    if d["status"] != "to_confirm" or not d["missing"]:
        return
    name = order.get("merchant_name") or order.get("store_seen")
    third = item.get("seller") == "third_party" and pol["status"] == "no_scope"
    if third:
        return                               # the engine already asks for the seller's own note; the order is known
    reason, ask, field = _what_to_add(pol, order, index, name)
    d["missing"] = [{"field": field, "reason": reason, "ask": ask}] + [m for m in d["missing"] if m["field"] != "policy"]
    d["check_date"] = d["reminder_plan"] = None
    d["rule_path"] = [f"no date: {reason}"]


def _nothing_read(order: dict, recognition: dict) -> Result:
    """The answer when no item line was recognized: what to send, and the first line that was read."""
    res = Result(PRODUCT_NAME, "needs_input", {"order": _public_order(order, recognition), "items": [],
                                                 "warnings": order.get("warnings", [])}, RULE_VERSION)
    res.missing.append(Missing("items", "no item lines were recognized", "Paste the whole order email or enter the items."))
    ev = _first_quote(order)
    if ev:
        res.evidence.append(ev)
    return res


def _whole_days(payload: dict, key: str) -> int:
    """A count of days sent by the person, as a whole number."""
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise InputError(f"{key} must be a whole number of days")
    try:
        return int(value)
    except ValueError:
        raise InputError(f"{key} must be a whole number of days") from None


def _settings_for(saved: dict | None, payload: dict) -> dict:
    """The saved reminder settings of the order with the ones sent now on top."""
    settings = dict((saved or {}).get("body", {}).get("settings") or {})
    if payload.get("days_before") is not None:
        db_ = _whole_days(payload, "days_before")
        if not 0 <= db_ <= 30:
            raise InputError("days_before must be between 0 and 30")
        settings["days_before"] = db_
    if payload.get("ship_buffer_days") is not None:
        settings["ship_buffer_days"] = _whole_days(payload, "ship_buffer_days")
    settings.update(payload.get("_settings") or {})
    return settings


def _live_reminders(ctx: Context, okey: str) -> tuple[list, list]:
    """(live reminders of the result this call replaces, live reminders of this order)."""
    prev_live = []
    if ctx.supersedes:
        prev_live = [dict(r) for r in ctx.db.query(
            f"SELECT {reminders.REMINDER_COLUMNS} FROM reminders WHERE workspace_id=? AND result_id=? AND state IN ('scheduled','sent','in_app')",
            (ctx.workspace_id, ctx.supersedes))]
    live_for_order = [dict(r) for r in ctx.db.query(
        f"SELECT {reminders.REMINDER_COLUMNS} FROM reminders WHERE workspace_id=? AND dedup_key LIKE ? AND state IN ('scheduled','sent','in_app')",
        (ctx.workspace_id, f"rb:{okey}:%"))]
    return prev_live, live_for_order


def _pinned_payload(payload: dict, handoff: dict | None) -> dict:
    """The payload the rules see: a policy version comes from an accepted hand-off, never from raw hand-off values."""
    pin_payload = dict(payload)
    pin_payload.pop("handoff", None)
    if (handoff or {}).get("fields", {}).get("policy_version"):
        pin_payload["policy_version"] = handoff["fields"]["policy_version"]
    return pin_payload


def _guard_what_is_shown(ctx: Context, items: list) -> None:
    """Final display guard (stop condition "unknown_rule_as_deadline")."""
    violations = display_guard(items)
    if violations:
        for d in items:
            if d["line_key"] in {v["line_key"] for v in violations}:
                d["certainty"] = "conservative" if d.get("last_date") else "to_confirm"
                if d["status"] == "non_returnable":
                    d["status"] = "to_confirm"
                d["certainty_label"] = _label(d)
                d["missing"].append({"field": "deadline", "reason": "the program could not tie this date to a verified rule; shown as "
                                     "not confirmed", "ask": "Ask the merchant to confirm.", "blocking": False})
        ctx.stop(PRODUCT_NAME, "unknown_rule_as_deadline", {"violations": violations, "rule_version": RULE_VERSION})
    for d in items:
        d.pop("_basis", None)


def _result_data(order: dict, built: dict, okey: str, store: dict, items: list, decided: dict, settings: dict) -> dict:
    return {
        "order": _public_order(order, built["recognition"]),
        "order_key": okey,
        "store": store,
        "items": items,
        "summary": engine.summarize(items),
        "answers": engine.answer_can_return(items),
        "policy": {"service": decided["service"], "versions": decided["versions"], "source": policies.SOURCE,
                   "undated": any((r or {}).get("effective_from") == "" for r in decided.pop("records")),
                   "reason": decided["down_reason"]},
        "today": decided["today"],
        "settings": {"days_before": int(settings.get("days_before", engine.DEFAULT_DAYS_BEFORE)), "remind": settings["remind"],
                     "ship_buffer_days": int(settings.get("ship_buffer_days", engine.DEFAULT_SHIP_BUFFER_DAYS))},
        "warnings": order.get("warnings", []),
        "suspicious": order.get("suspicious", []),
        "linked_packages": built["linked"],
        "corrections": built["corrected"],
        "submitted_for_user": False,
        "nothing_submitted_note": "Return By never submits a return for you; it links to the merchant's own page.",
        "saved": False,
        "reminders": [],
        "handoff": built.get("handoff"),
        "link_proposal": None,
    }


def _add_sources(res: Result, order: dict, decided: dict) -> None:
    """The rule versions the result relied on, so a stale or withdrawn policy can freeze it."""
    relied = sorted(set(decided["versions"].values()) | set(decided.get("alternate_versions") or []))
    res.sources = [(policies.SOURCE, v) for v in relied]
    # also list each merchant's policy record, so a stale or withdrawn policy can freeze this result
    if order.get("merchant_id"):
        res.sources += [(f"{policies.SOURCE}:{order['merchant_id']}", v) for v in relied]


def _add_missing(res: Result, order: dict, items: list, decided: dict, unverified: int, handoff: dict | None) -> None:
    """What is still missing: per item, then for the whole order."""
    for d in items:
        for m in d["missing"]:
            res.missing.append(Missing(f"{d['line_id']}.{m['field']}", m["reason"], m.get("ask", ""), m.get("blocking", True)))
    if decided["service"] == "down":
        res.missing.append(Missing("policy", decided["down_reason"] or "your stores' return rules cannot be read right now",
                                   "The order is kept and checked again when they can be read, or with Re-check saved orders."))
    if order.get("region") is None and items:
        res.missing.append(Missing("region", "no ship-to address was found; US dates and holidays are used",
                                   "Say so if the order shipped outside the US.", blocking=False))
    if unverified:
        res.missing.append(Missing("evidence", f"{unverified} policy quote(s) could not be verified and were left out", blocking=False))
    if handoff and not handoff["used"]:
        res.missing.append(Missing("handoff", handoff["reason"], "Accept the link first if you want those fields used.", blocking=False))


def _note_what_changed(ctx: Context, data: dict, live_for_order: list) -> None:
    """What changed against the result this one replaces (a correction or a rematch)."""
    if not ctx.supersedes:
        return
    old = ctx.db.one("SELECT body_json FROM results WHERE result_id=?", (ctx.supersedes,))
    if old is not None:
        data["what_changed"] = what_changed(json.loads(old["body_json"]).get("data", {}), data)
        data["what_changed"]["revoked_reminders"] = [{"reminder_id": r["reminder_id"], "due_date": r["due_date"], "title": r["title"],
                                                      "line_key": r["dedup_key"].split(":", 3)[-1] if r.get("dedup_key") else None}
                                                     for r in live_for_order]


def _remind(ctx: Context, okey: str, items: list, settings: dict, data: dict, service_down: bool) -> None:
    """Schedule the reminders, and say which old ones were renewed unchanged and which were replaced by a new date."""
    if service_down:
        data["reminders_note"] = "Reminders are created once your stores' rules can be read and the order is checked again."
        return
    _schedule(ctx, okey, items, settings, data)
    if data.get("what_changed"):
        new_due = {x["line_key"]: x["due_date"] for x in data["reminders"]}
        for r in data["what_changed"].get("revoked_reminders", []):
            nd = new_due.get(r.get("line_key"))
            r["outcome"] = "renewed with the same date" if nd == r["due_date"] else \
                (f"replaced: new due date {nd}" if nd else "removed: no reminder for this item now")


def _keep_order(ctx: Context, payload: dict, kept: dict, items: list, settings: dict, data: dict, service_down: bool) -> None:
    """Save the order (this workspace only), then its reminders and to-dos."""
    okey = kept["okey"]
    if payload.get("save", True):
        _save(ctx, kept["order"], okey, settings, data, kept["saved"], payload, kept["old_key"])
    if settings["remind"]:
        _remind(ctx, okey, items, settings, data, service_down)
    if not service_down:
        _todos(ctx, okey, items, settings)


def _answer(ctx: Context, payload: dict, built: dict, kept: dict, decided: dict, settings: dict, live_for_order: list) -> Result:
    """The result for a decided order: its quotes, its data, what is missing, and everything saved with it."""
    order, okey, items = built["order"], kept["okey"], decided["items"]
    service_down = decided["service"] == "down"
    quotes = _collect_evidence(order, items, built["corrected"])
    _guard_what_is_shown(ctx, items)
    status = engine.order_status(items, service_down)
    store = _store_state(order, decided, items)
    if store["state"] != "matched" and not any(i.get("last_date") for i in items):
        status = "needs_input" if not service_down else status
    data = _result_data(order, built, okey, store, items, decided, settings)
    res = Result(PRODUCT_NAME, status, data, RULE_VERSION, evidence=quotes.evidence)
    _add_sources(res, order, decided)
    _add_missing(res, order, items, decided, quotes.unverified, built.get("handoff"))
    if not payload.get("_trigger") and not payload.get("_batch"):
        data["link_proposal"] = _link_proposal(ctx, {**order, "_handoff_id": (built.get("handoff") or {}).get("handoff_id")}, okey)
    _note_what_changed(ctx, data, live_for_order)
    _keep_order(ctx, payload, kept, items, settings, data, service_down)
    if status == "ok":
        res.solved = True
        okey_items = {"order_key": okey, "items": len(items)}
        ctx.after(lambda conn, r: ledger.record_metric(conn, ctx.workspace_id, PRODUCT_NAME, "completion", okey_items,
                                                       result_id=r.result_id if r is not None else None))
    return res


def resolve_core(ctx: Context, payload: dict) -> Result:
    try:
        directory = parse.directory_from_index(policies.index_for(ctx.kit, ctx.workspace_id))
    except policies.PolicyServiceDown:
        directory = []
    built = build_order(ctx, payload, directory)
    order, saved = built["order"], built["saved"]
    if not order.get("items"):
        return _nothing_read(order, built["recognition"])
    settings = _settings_for(saved, payload)
    okey = order_key(order)
    prev_live, live_for_order = _live_reminders(ctx, okey)
    # the buyer named the store: the order moves to its new key
    old_key = saved["dedup_key"] if saved is not None and saved["dedup_key"] != okey else None
    remind = payload.get("remind")
    if remind is None:
        remind = bool(settings.get("remind")) or bool(prev_live) or bool(live_for_order)
    settings["remind"] = bool(remind)
    decided = _decide(ctx, order, _pinned_payload(payload, built.get("handoff")), settings)
    kept = {"order": order, "okey": okey, "saved": saved, "old_key": old_key}
    return _answer(ctx, payload, built, kept, decided, settings, live_for_order)


def _label(d: dict) -> str:
    """How sure the date is, in words, saying when it rests on a rule the buyer typed."""
    mine = d.get("rule_basis") == "entered by you"
    if d["status"] == "non_returnable":
        return "Non-returnable per the rules you entered" if mine else "Non-returnable per the policy text"
    if mine and d["certainty"] == "confirmed":
        return "Deadline from the rules you entered"
    return reminders.LABELS[d["certainty"]]


def _store_state(order: dict, decided: dict, items: list) -> dict:
    """Which of the buyer's stores this order is compared with, how it was matched, or what to ask."""
    seen, mid = order.get("store_seen"), order.get("merchant_id")
    out = {"seen": seen, "merchant_id": mid, "name": order.get("merchant_name") if mid else None, "how": order.get("merchant_how") if mid else None,
           "question": None}
    if decided["service"] == "down":
        return {**out, "state": "unavailable"}
    if decided["versions"]:
        return {**out, "state": "matched"}
    name = order.get("merchant_name") or seen or "this store"
    if mid and any((i.get("missing") or [{}])[0].get("reason", "").startswith("your rules for") for i in items):
        return {**out, "state": "no_rules_for_order"}
    if mid and any(i.get("policy_state") in ("no_scope", "no_date") for i in items):
        return {**out, "state": "matched"}
    if mid or not decided["stores"]:
        return {**out, "state": "no_rules", "question": f"Add the return rules of {name}."}
    return {**out, "state": "ask", "question": "Which store is this order from?"}


def _prior_proposal(prior: Any, row: Any, order: dict, question: str) -> dict | None:
    """The link already proposed for this purchase, or None when the user already said no (never asked again)."""
    if prior["state"] in ("declined", "unlinked"):
        return None   # the user already said no: do not ask again
    return {"handoff_id": prior["handoff_id"], "state": prior["state"], "question": question if prior["state"] == "proposed" else None,
            "dossier_id": row["dossier_id"], "dossier_title": row["title"], "from_product": row["product"],
            "fields": json.loads(prior["fields_json"]),
            "used_now": (order.get("_handoff_id") == prior["handoff_id"])}


def _new_proposal(ctx: Context, row: Any, data: dict, order: dict, question: str) -> dict | None:
    """Propose a hand-off from the purchase's result to Return By; None when it cannot be proposed."""
    from ..core import dossier
    values = {"merchant_id": order.get("merchant_id"), "policy_version": data.get("record_version"), "channel": data.get("channel") or order.get("channel"),
              "order_date": data.get("order_date"), "seller_id": data.get("seller_id"), "item_title": data.get("item_title")}
    try:
        prop = dossier.propose(ctx.db, ctx.workspace_id, {"product": row["product"], "result_id": row["result_id"]}, PRODUCT_NAME,
                               values, row["dossier_id"])
    except (dossier.HandoffError, PermissionError):
        return None
    return {**prop, "state": "proposed", "question": question, "dossier_id": row["dossier_id"], "dossier_title": row["title"],
            "from_product": row["product"],
            "how": "Accept with POST /links/{handoff_id}/accept, attach this result with POST /dossiers/{dossier_id}/attach "
                   "(role order), then resolve again with handoff_id so the accepted fields are used."}


def _link_proposal(ctx: Context, order: dict, okey: str) -> dict | None:
    """"Link this receipt to <purchase>?". When a dossier of this workspace holds a Policy Book or Haggle
    result for the same merchant and this order is not in that dossier yet, propose a hand-off from that result to
    Return By through core.dossier: the user sees exactly which fields would pass and nothing passes until they accept."""
    mid = order.get("merchant_id")
    if not mid:
        return None
    rows = ctx.db.query("SELECT i.dossier_id, d.title, r.result_id, r.product, r.body_json FROM dossier_items i "
                        "JOIN dossiers d ON d.dossier_id=i.dossier_id JOIN results r ON r.result_id=i.result_id "
                        "WHERE i.workspace_id=? AND i.unlinked_at IS NULL AND r.stale=0 AND r.product IN ('policybook','haggle') "
                        "ORDER BY i.linked_at DESC, i.item_id", (ctx.workspace_id,))
    for row in rows:
        data = json.loads(row["body_json"]).get("data") or {}
        if data.get("merchant_id") != mid:
            continue
        mine = ctx.db.one("SELECT 1 FROM dossier_items i JOIN results r ON r.result_id=i.result_id WHERE i.dossier_id=? AND "
                          "i.unlinked_at IS NULL AND r.product=? AND r.body_json LIKE ?", (row["dossier_id"], PRODUCT_NAME, f'%"order_key": "{okey}"%'))
        if mine:
            return None
        prior = ctx.db.one("SELECT handoff_id, state, fields_json FROM handoffs WHERE workspace_id=? AND to_product=? AND "
                           "(from_result=? OR dossier_id=?) ORDER BY created_at DESC, handoff_id LIMIT 1",
                           (ctx.workspace_id, PRODUCT_NAME, row["result_id"], row["dossier_id"]))
        question = f"Link this receipt to {row['title']}?"
        if prior is not None:
            return _prior_proposal(prior, row, order, question)
        return _new_proposal(ctx, row, data, order, question)
    return None


def _unverified_reason(d: dict) -> str | None:
    """Why an item marked confirmed has no verified rule behind what it shows; None when it has."""
    if d["status"] in ("open", "closed", "maybe_closed"):
        if not d.get("last_date") or d.get("final_action") not in engine.ACTION_TEXT:
            return "confirmed without a date or a final action"
        if len({r["date"] for r in d.get("readings") or []}) > 1:
            return "confirmed although the readings differ"
        if not d.get("_basis"):
            return "confirmed without a verified policy or order-terms quote"
        return None
    if d["status"] == "non_returnable" and not d.get("_basis"):
        return "non-returnable without a verified quote"
    if d["status"] == "to_confirm":
        return "to confirm marked as confirmed"
    return None


def display_guard(items: list) -> list:
    """Items that would show a confirmed deadline (or a confirmed exclusion) without a verified rule behind it."""
    bad = []
    for d in items:
        if d.get("certainty") != "confirmed":
            continue
        why = _unverified_reason(d)
        if why:
            bad.append({"line_key": d["line_key"], "title": d.get("title"), "why": why})
    return bad


def _first_quote(order: dict) -> Evidence | None:
    for s, info in (order.get("_sources") or {}).items():
        t = info["text"].strip()
        if t:
            line = t.split("\n")[0]
            a = info["text"].find(line)
            return Evidence(source=f"order:{s[7:23]}", kind="document", quote=line, version=s, text_range=[a, a + len(line)],
                            permitted_use="user_private", locator={"field": "first_line"})
    return None


def _public_order(order: dict, recognition: dict) -> dict:
    out = {k: order.get(k) for k in ("merchant_id", "merchant_name", "order_number", "order_date", "email_date", "region", "ship_to_state",
                                     "time_zone", "channel", "membership", "source_kind", "merchant_how", "store_seen")}
    out["recognition"] = recognition
    out["sources"] = [{"digest": k, "kind": v["kind"], "label": v["label"], "text": v["text"]} for k, v in (order.get("_sources") or {}).items()]
    out["order_terms"] = [{"text": t["text"], "source": t.get("source")} for t in order.get("order_terms", [])]
    out["quoted_dates_ignored"] = order.get("quoted_dates", [])
    return out


def what_changed(old: dict, new: dict) -> dict:
    """Per-item changes between two Return By results, with the reason."""
    olds = {i["line_key"]: i for i in old.get("items", [])}
    changes = []
    for i in new.get("items", []):
        o = olds.get(i["line_key"])
        if o is None:
            changes.append({"line_key": i["line_key"], "title": i["title"], "change": "new item line"})
            continue
        diff = {k: {"before": o.get(k), "after": i.get(k)} for k in ("delivered_on", "status", "final_action", "last_date", "certainty",
                                                                     "policy_version", "check_date") if o.get(k) != i.get(k)}
        if diff:
            changes.append({"line_key": i["line_key"], "title": i["title"], "fields": diff})
    return {"items": changes, "corrections": new.get("corrections", [])}
