"""Check a value the buyer enters by hand, one function per field group.

Each returns the value in the same shape the text reader produces, so lookups, diffs and exports treat both alike.
A detail the buyer leaves out stays None ("not said"); nothing is filled in by guess.
"""
from __future__ import annotations

from datetime import date
from typing import Any, NoReturn, Sequence

from counter.core.money import MINOR_DIGITS
from counter.core.policy_schema import COMBINE_RULES, DAY_TYPES, FINAL_ACTIONS, START_EVENTS

MAX_ITEMS = 40
RESPONSIBLE = ("manufacturer", "store_then_manufacturer", "manufacturer_only_store_declines")
METHODS = ("original_payment", "store_credit", "gift_card")
COMPARED = ("own_price_same_item", "competitor_same_item")
PROOFS = ("receipt", "competitor_ad")


def _bad(name: str, why: str) -> NoReturn:
    raise ValueError(f"{name}: {why}")


def _int(name: str, v: Any, lo: int, hi: int, optional: bool = False) -> int | None:
    if v in (None, "") and optional:
        return None
    if type(v) is not int or not lo <= v <= hi:
        _bad(name, f"must be a whole number from {lo} to {hi}")
    return v


def _pick(name: str, v: Any, allowed: Sequence[str], optional: bool = True) -> str | None:
    if v in (None, ""):
        if optional:
            return None
        _bad(name, "choose one of " + ", ".join(allowed))
    if not isinstance(v, str) or v not in allowed:
        _bad(name, "choose one of " + ", ".join(allowed))
    return v


def _flag(name: str, v: Any) -> bool | None:
    if v is not None and type(v) is not bool:
        _bad(name, "must be true, false or left out")
    return v


def _text(name: str, v: Any, optional: bool = False, limit: int = 200) -> str | None:
    if v is None and optional:
        return None
    if not isinstance(v, str) or (not v.strip() and not optional) or len(v) > limit:
        _bad(name, f"must be text of 1 to {limit} characters")
    return v.strip() or None


def _texts(name: str, v: Any) -> list[str | None]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > MAX_ITEMS:
        _bad(name, "must be a short list")
    return [_text(name, x) for x in v]


def _obj(name: str, v: Any, keys: Sequence[str]) -> dict[str, Any]:
    if not isinstance(v, dict):
        _bad(name, "must be an object")
    extra = sorted(set(v) - set(keys))
    if extra:
        _bad(name, "unknown detail " + ", ".join(map(str, extra)))
    return v


def _list(name: str, v: Any) -> list[Any]:
    if not isinstance(v, list) or not v or len(v) > MAX_ITEMS:
        _bad(name, f"must be a list of 1 to {MAX_ITEMS} entries")
    return v


def _month_day(name: str, v: Any) -> str:
    try:
        if not isinstance(v, str) or len(v) != 5:
            raise ValueError
        date.fromisoformat("2028-" + v)      # a leap year, so 02-29 is accepted
    except ValueError:
        _bad(name, "must be a month and day as MM-DD")
    return v


def _return_window(v: Any) -> dict[str, Any]:
    n = "return_window"
    _obj(n, v, ("days", "start_event", "first_day_counts", "day_type", "final_action"))
    return {"days": _int(n + ".days", v.get("days"), 0, 3650), "start_event": _pick(n + ".start_event", v.get("start_event"), START_EVENTS),
            "first_day_counts": _flag(n + ".first_day_counts", v.get("first_day_counts")),
            "day_type": _pick(n + ".day_type", v.get("day_type"), DAY_TYPES),
            "final_action": _pick(n + ".final_action", v.get("final_action"), FINAL_ACTIONS)}


def _category_exceptions(v: Any) -> list[dict[str, Any]]:
    n, out = "category_exceptions", []
    for e in _list(n, v):
        _obj(n, e, ("category", "days", "start_event", "opened", "condition", "seller", "channel", "exclusions", "final_action", "rule"))
        seller = _pick(n + ".seller", e.get("seller"), ("any", "third_party")) or "any"
        channel = _pick(n + ".channel", e.get("channel"), ("any", "online", "store")) or "any"
        days = _int(n + ".days", e.get("days"), 0, 3650, optional=True)
        opened = _pick(n + ".opened", e.get("opened"), ("opened",))
        if days is None and seller == "any" and channel == "any":
            _bad(n, "an exception needs a number of days, a channel or an independent seller")
        rule = ("seller_terms" if seller == "third_party" else "return_in_store" if days is None else
                "opened_condition" if opened else "shorter_window")
        out.append({"category": _text(n + ".category", e.get("category")).lower(), "days": days,
                    "start_event": _pick(n + ".start_event", e.get("start_event"), START_EVENTS), "opened": opened,
                    "condition": _text(n + ".condition", e.get("condition"), optional=True), "seller": seller, "channel": channel,
                    "exclusions": _texts(n + ".exclusions", e.get("exclusions")),
                    "final_action": _pick(n + ".final_action", e.get("final_action"), FINAL_ACTIONS), "rule": rule})
    return out


def _holiday(v: Any) -> dict[str, Any]:
    n = "holiday_extension"
    _obj(n, v, ("purchase_from", "purchase_to", "fixed_deadline", "combine"))
    return {**{k: _month_day(f"{n}.{k}", v.get(k)) for k in ("purchase_from", "purchase_to", "fixed_deadline")},
            "combine": _pick(n + ".combine", v.get("combine"), COMBINE_RULES) or "not_stated"}


def _membership(v: Any) -> list[dict[str, Any]]:
    n, out = "membership_extension", []
    for e in _list(n, v):
        _obj(n, e, ("tier", "extra_days", "total_days", "eligibility_from", "stacks"))
        extra, total = (_int(f"{n}.{k}", e.get(k), 1, 3650, optional=True) for k in ("extra_days", "total_days"))
        if (extra is None) == (total is None):
            _bad(n, "give either the extra days or the total days")
        out.append({"tier": _text(n + ".tier", e.get("tier")), "extra_days": extra, "total_days": total,
                    "eligibility_from": _pick(n + ".eligibility_from", e.get("eligibility_from"), ("join_date",)),
                    "stacks": _flag(n + ".stacks", e.get("stacks"))})
    return out


def _non_returnable(v: Any) -> list[dict[str, Any]]:
    n, out = "non_returnable", []
    for e in _list(n, v):
        _obj(n, e, ("label", "categories", "condition", "exceptions"))
        out.append({"label": _text(n + ".label", e.get("label")).lower(), "categories": _texts(n + ".categories", e.get("categories")),
                    "condition": _text(n + ".condition", e.get("condition"), optional=True),
                    "exceptions": _texts(n + ".exceptions", e.get("exceptions"))})
    return out


def _price_adjustment(v: Any) -> dict[str, Any]:
    n = "price_adjustment"
    _obj(n, v, ("window_days", "compared_against", "proof", "max_claims"))
    return {"window_days": _int(n + ".window_days", v.get("window_days"), 0, 3650),
            "compared_against": _pick(n + ".compared_against", v.get("compared_against"), COMPARED, optional=False),
            "proof": _pick(n + ".proof", v.get("proof"), PROOFS),
            "max_claims": _int(n + ".max_claims", v.get("max_claims"), 1, 100, optional=True)}


def _refund(v: Any) -> dict[str, Any]:
    n = "refund_method"
    _obj(n, v, ("methods", "processing"))
    ms = v.get("methods") or []
    if not isinstance(ms, list):
        _bad(n + ".methods", "must be a list")
    ms = list(dict.fromkeys(_pick(n + ".methods", m, METHODS, optional=False) for m in ms))
    p = v.get("processing")
    if p is not None:
        _obj(n + ".processing", p, ("days", "day_type", "from_event"))
        p = {"days": _int(n + ".processing.days", p.get("days"), 0, 365), "day_type": _pick(n + ".processing.day_type", p.get("day_type"), DAY_TYPES),
             "from_event": _pick(n + ".processing.from_event", p.get("from_event"), ("return_received",)) or "return_received"}
    if not ms and p is None:
        _bad(n, "choose how the refund is paid or enter how long it takes")
    return {"methods": ms, "processing": p}


def _fees(v: Any) -> dict[str, Any]:
    n = "return_fees"
    _obj(n, v, ("mail_shipping", "mail_fee", "store", "restocking"))
    ship, fee = _pick(n + ".mail_shipping", v.get("mail_shipping"), ("free", "fee")), v.get("mail_fee")
    if fee is not None:
        _obj(n + ".mail_fee", fee, ("minor", "currency"))
        fee = {"minor": _int(n + ".mail_fee.minor", fee.get("minor"), 0, 10_000_000),
               "currency": _pick(n + ".mail_fee.currency", fee.get("currency") or "USD", tuple(MINOR_DIGITS), optional=False)}
        if ship == "free" and fee["minor"]:
            _bad(n, "mail returns cannot be both free and cost a fee")
        ship = ship or "fee"
    rest = v.get("restocking") or []
    if not isinstance(rest, list) or len(rest) > MAX_ITEMS:
        _bad(n + ".restocking", "must be a short list")
    rest = [{"category": _text(n + ".restocking.category", _obj(n, r, ("category", "percent")).get("category")).lower(),
             "percent": _int(n + ".restocking.percent", r.get("percent"), 0, 100)} for r in rest]
    store = _pick(n + ".store", v.get("store"), ("free", "fee"))
    if not (ship or store or rest):
        _bad(n, "enter at least one fee or mark returns free")
    return {"mail_shipping": ship, "mail_fee": fee, "store": store, "restocking": rest}


def _warranty(v: Any) -> dict[str, Any]:
    n = "warranty"
    _obj(n, v, ("responsible", "store_days"))
    who = _pick(n + ".responsible", v.get("responsible"), RESPONSIBLE, optional=False)
    days = _int(n + ".store_days", v.get("store_days"), 1, 36500, optional=True)
    if days is not None and who != "store_then_manufacturer":
        _bad(n + ".store_days", "only applies when the store helps first")
    return {"responsible": who, "store_days": days}


CHECKS = {"return_window": _return_window, "category_exceptions": _category_exceptions, "holiday_extension": _holiday,
          "membership_extension": _membership, "non_returnable": _non_returnable, "price_adjustment": _price_adjustment,
          "refund_method": _refund, "return_fees": _fees, "warranty": _warranty}


def check_value(group: str, value: Any) -> Any:
    """The entered value in its stored shape. Raises ValueError that names the detail to fix."""
    return CHECKS[group](value)
