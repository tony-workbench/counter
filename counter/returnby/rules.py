"""A store's return rules as the buyer enters them: pasted policy text, typed values, or both.

build(entry) turns one entry into a store-rule record (core/policy_schema.py, record_problems), so the date rules in
engine.py read it unchanged.

- Pasted text: each rule read from it keeps the exact sentence and its character range.
- Typed values: written under the pasted text as a block that starts at `typed_from`, so they are quoted the same way
  and are always shown as "entered by you". A typed value wins over the same value in the text; a difference is noted.
- A value neither typed nor stated stays unknown. It is never filled in: the date rules then use the earliest reading.
- Two different return windows in the text are kept as conflicting: no date until the buyer types the one that applies.

Pure functions: no storage, no network, no clock (the caller passes the time).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Sequence

from ..core.ids import digest
from ..core.policy_schema import COMBINE_RULES, DAY_TYPES, FIELD_GROUPS, FINAL_ACTIONS
from ..core.policy_schema import record_problems as problems
from . import dates, parse
from .policy_text import (  # noqa: F401  (read here before the pasted-text reading moved to policy_text.py)
    _CUSTOM, _DAYS, _EFFECTIVE, _EXCEPT, _EXTRA, _GENERIC, _HOLIDAY, _LEAD_CAT, _MEMBER, _NO_RETURN, _NONE_AT_ALL, _NUMBER, _OBJECT_CAT,
    _OTHER_TOPIC, _OTHER_UNIT, _PROCESS_TAIL, _PROCESSING, _RETURN, _SOLD_BY, _SUBJECT_END, _TRAIL_CAT, _action, _days, _first_day,
    _holiday, _month_day, _names, _sentences, _start_event, _subject, norm_name, read_text)

MAX_TEXT = 60000
SCOPE = ["online:first_party", "store:first_party"]      # a marketplace seller's items need that seller's own terms
TYPED_HEAD = "Entered by you"
START_EVENTS = ("delivery", "purchase", "pickup")
START_WORDS = {"delivery": "delivery", "purchase": "the order date", "pickup": "pickup", "ship": "the ship date"}
ACTION_WORDS = {"request": "ask for the return", "ship": "ship it back", "deliver": "have it arrive at the store"}
ALIASES = {"clothing": "apparel", "clothes": "apparel", "footwear": "shoes", "cosmetics": "beauty", "makeup": "beauty",
           "coats": "outerwear", "jackets": "outerwear", "downloads": "software", "digital downloads": "software"}


class RuleProblem(ValueError):
    """The entry cannot be used as written; the message says what to add."""


# ------------------------------------------------------------------ names
def store_id(name: str) -> str:
    return re.sub(r"[\W_]+", "-", (name or "").lower().replace("&", " and ")).strip("-")[:60]


def _website(url: Any) -> str:
    url = str(url or "").strip()
    if not url:
        return ""
    if not re.match(r"https?://", url, re.I):
        url = "https://" + url
    if not re.fullmatch(r"https?://[^\s/?#@\"'<>]+\.[^\s/?#@\"'<>]+([/?#][^\s\"'<>]*)?", url, re.I):
        raise RuleProblem("the website is not a web address")
    return url


# ------------------------------------------------------------------ typed values
def _choice(entry: dict, key: str, allowed: Sequence[str], label: str) -> Any:
    v = entry.get(key)
    if v in (None, "", "not_stated"):
        return None
    if v not in allowed:
        raise RuleProblem(f"{label} must be one of: {', '.join(allowed)}")
    return v


def _int(v: Any, label: str, low: int = 1, high: int = 730) -> int | None:
    if v in (None, ""):
        return None
    try:
        n = int(str(v).strip())
    except ValueError:
        raise RuleProblem(f"{label} must be a whole number") from None
    if not low <= n <= high:
        raise RuleProblem(f"{label} must be between {low} and {high}")
    return n


def _bool(v: Any) -> bool | None:
    if v in (None, "", "not_stated"):
        return None
    if isinstance(v, bool):
        return v
    if str(v).lower() in ("yes", "true", "1"):
        return True
    if str(v).lower() in ("no", "false", "0"):
        return False
    raise RuleProblem("answer yes or no")


def _md(v: Any, label: str) -> str:
    s = str(v or "").strip()
    m = re.fullmatch(r"(?:\d{4}-)?(\d{1,2})-(\d{1,2})", s) or re.fullmatch(r"(\d{1,2})/(\d{1,2})", s)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
    else:
        got = dates.find_date(s)
        mo, d = (got["month"], got["day"]) if got else (0, 0)
    if not (1 <= mo <= 12 and 1 <= d <= [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mo - 1]):
        raise RuleProblem(f"{label} must be a month and day, like 12-24")
    return f"{mo:02d}-{d:02d}"


def _text_list(v: Any) -> list[str]:
    items = v if isinstance(v, list) else re.split(r"[,\n]", str(v or ""))
    return [str(x).strip().lower()[:60] for x in items if str(x).strip()][:30]


def clean(entry: dict) -> dict:
    """The entry with every value checked, in the form it is stored, exported and edited again."""
    if not isinstance(entry, dict):
        raise RuleProblem("the rules must be an object")
    store = " ".join(str(entry.get("store") or "").split())[:80]
    if not norm_name(store):
        raise RuleProblem("add the store's name")
    text = str(entry.get("policy_text") or "").replace("\r\n", "\n").strip()
    if len(text) > MAX_TEXT:
        raise RuleProblem(f"the policy text is too long; paste the return part only (up to {MAX_TEXT} characters)")
    eff = str(entry.get("effective_from") or "").strip()
    if eff:
        try:
            eff = dates.parse_iso(eff).isoformat()
        except ValueError:
            raise RuleProblem("the date the rules took effect must be YYYY-MM-DD") from None
    out = {"store": store, "website": _website(entry.get("website")), "effective_from": eff, "policy_text": text,
           "days": _int(entry.get("days"), "the number of days"),
           "day_type": _choice(entry, "day_type", DAY_TYPES, "the kind of days"),
           "start_event": _choice(entry, "start_event", START_EVENTS, "what the days are counted from"),
           "first_day_counts": _bool(entry.get("first_day_counts")),
           "final_action": _choice(entry, "final_action", FINAL_ACTIONS, "what must be done by the last day"),
           "final_sale": bool(_bool(entry.get("final_sale"))), "not_returnable": _text_list(entry.get("not_returnable")),
           "categories": [], "holiday": None, "members": []}
    for c in entry.get("categories") or []:
        if not isinstance(c, dict) or not (str(c.get("category") or "").strip() or c.get("days") not in (None, "")):
            continue
        name = str(c.get("category") or "").strip().lower()[:60]
        days = _int(c.get("days"), f"the days for {name or 'an item kind'}")
        if not name or days is None:
            raise RuleProblem("an exception needs the kind of item and its days")
        out["categories"].append({"category": name, "days": days, "start_event": _choice(c, "start_event", START_EVENTS, "counted from"),
                                  "final_action": _choice(c, "final_action", FINAL_ACTIONS, "the final action")})
    h = entry.get("holiday")
    if isinstance(h, dict) and any(str(h.get(k) or "").strip() for k in ("purchase_from", "purchase_to", "fixed_deadline")):
        out["holiday"] = {k: _md(h.get(k), "each holiday date") for k in ("purchase_from", "purchase_to", "fixed_deadline")}
        out["holiday"]["combine"] = _choice(h, "combine", COMBINE_RULES, "how the holiday date combines") or "not_stated"
    for m in entry.get("members") or []:
        if not isinstance(m, dict) or not (str(m.get("tier") or "").strip() or m.get("extra_days") not in (None, "")):
            continue
        n = _int(m.get("extra_days"), "the extra days for members")
        if n is None:
            raise RuleProblem("add how many extra days members get")
        out["members"].append({"tier": " ".join(str(m.get("tier") or "Member").split())[:40] or "Member", "extra_days": n,
                               "stacks": _bool(m.get("stacks"))})
    return out


# ------------------------------------------------------------------ the record
def describe_window(v: dict) -> str:
    """One rule in words; what is not stated is said."""
    if not v.get("days"):
        return "No number of days"
    kind = {"calendar": "calendar ", "business": "business "}.get(v.get("day_type"), "")
    s = f"{v['days']} {kind}day{'' if v['days'] == 1 else 's'}"
    s += f" from {START_WORDS[v['start_event']]}" if v.get("start_event") in START_WORDS else ""
    s += f", to {ACTION_WORDS[v['final_action']]}" if v.get("final_action") in ACTION_WORDS else ""
    return s


UNSTATED = {"start_event": "what the days are counted from", "first_day_counts": "whether the first day counts", "day_type": "calendar or business days",
            "final_action": "what must be done by the last day"}


class _Typed:
    """The block of typed values written under the pasted text: its lines and where each one sits in the snapshot."""

    def __init__(self, base: int) -> None:
        self.base = base
        self.pos = base + len(TYPED_HEAD) + 1
        self.lines: list[str] = []
        self.spans: dict[str, list[list[int]]] = {}

    def add(self, key: str, line: str) -> None:
        self.spans.setdefault(key, []).append([self.pos, self.pos + len(line)])
        self.lines.append(line)
        self.pos += len(line) + 1


WINDOW_KEYS = ("days", "start_event", "first_day_counts", "day_type", "final_action")


def build(entry: dict, now_iso: str, version: str | None = None) -> dict:
    """One entry -> {"entry": cleaned entry, "record": policy record, "notes": [...]}. Raises RuleProblem."""
    e = clean(entry)
    text = e["policy_text"]
    got = read_text(text, e["store"])
    notes = [f"{u['why'][0].upper()}{u['why'][1:]}: \"{u['quote'][:160]}\"" for u in got["unread"]]
    typed = _Typed(len(text) + 2 if text else 0)
    mid = store_id(e["store"])
    if not mid:
        raise RuleProblem("add the store's name")
    eff = e["effective_from"] or (got["effective"] or {}).get("value") or ""
    if e["effective_from"]:
        typed.add("effective", f"In effect since: {e['effective_from']}")
        if got["effective"] and got["effective"]["value"] != e["effective_from"]:
            notes.append(f"You entered {e['effective_from']} as the start date; the text says {got['effective']['value']}. Yours is used.")
    # return window: the text first, then the typed values on top
    value, ranges, conflict = _window_from_text(e, got, notes)
    value = _typed_window(e, got, value, ranges, typed)
    stated = [("category_exceptions", "category", *_category_rules(e, got, typed)),
              ("non_returnable", "nonret", *_non_returnable_rules(e, got, typed)),
              ("holiday_extension", "holiday", *_holiday_rule(e, got, typed)),
              ("membership_extension", "member", *_member_rules(e, got, typed))]
    cats, nonret, hol = stated[0][2], stated[1][2], stated[2][2]
    _check_window_found(value, conflict, got, bool(cats or nonret or hol is not None), text, notes)
    snapshot = text + ("\n\n" if text and typed.lines else "") + ((TYPED_HEAD + "\n" + "\n".join(typed.lines) + "\n") if typed.lines else "")
    typed_from = typed.base if typed.lines else len(snapshot)
    ver = version or (eff or "undated")
    ev = _evidence_maker(typed, snapshot, typed_from, f"store-rules:{mid}", ver)
    fields = {g: {"status": "not_stated", "value": None, "evidence": []} for g in FIELD_GROUPS}
    if value is not None:
        fields["return_window"] = _window_field(ev, value, ranges, conflict)
    for group, key, val, rngs in stated:
        if val:
            fields[group] = {"status": "stated", "value": val, "evidence": ev(rngs, key)}
    excluded = [x for x in got["excluded"] if x not in {c["category"] for c in cats} and not any(x in n["categories"] for n in nonret)]
    if excluded:
        notes.append(f"The text leaves out {', '.join(excluded)} without giving their rule. Add an exception if you know it; they get no date until then.")
    record = {"merchant_id": mid, "merchant_name": e["store"], "region": "US", "channel_scope": list(SCOPE), "version": ver,
              "effective_from": eff, "effective_to": None, "fetched_at": now_iso, "snapshot_text": snapshot, "snapshot_digest": digest(snapshot),
              "typed_from": typed_from, "source_url": e["website"], "reviewer": "you", "review_status": "published",
              "permitted_use": "user_private", "fields": fields, "excluded_kinds": excluded}
    bad = problems(record)
    if bad:
        raise RuleProblem("; ".join(bad))
    if not eff:
        notes.append("No start date entered: these rules are used for every order date.")
    return {"entry": e, "record": record, "notes": notes}


def _check_window_found(value: dict | None, conflict: bool, got: dict, other_rules: bool, text: str, notes: list[str]) -> None:
    """Refuse an entry with no usable rule at all; note a missing or a conflicting general window."""
    if value is None and got["none_at_all"]:
        raise RuleProblem("the text says this store takes no returns, so there is no return date to work out")
    if value is None and not other_rules:
        raise RuleProblem("no return rule was found in the text: type the number of days" if text else
                          "paste the store's return policy or type the number of days")
    if value is None:
        notes.append("No general return window was found. Type the number of days so other items get a date.")
    elif conflict:
        notes.append("The text gives more than one return window. Type the number of days that applies to get a date.")


def _window_from_text(e: dict, got: dict, notes: list[str]) -> tuple[dict | None, list, bool]:
    """(the return window the text gives, the ranges of its sentences, whether the text gives more than one)."""
    wins = got["windows"]
    plain = [w for w in wins if not w.get("mixed")]
    value, ranges, conflict = None, [], False
    if wins and e["days"] is None:
        value = {k: None for k in WINDOW_KEYS}
        for k in value:
            stated = {w[k] for w in plain if w.get(k) is not None}
            if len(stated) > 1:
                conflict = True
            elif stated:
                value[k] = stated.pop()
        conflict = conflict or len(plain) != len(wins) or bool(got["none_at_all"])
        ranges = [w["range"] for w in wins] + ([got["none_at_all"]] if got["none_at_all"] else [])
    elif plain and {w["days"] for w in plain} == {e["days"]}:
        value = {k: next((w[k] for w in plain if w.get(k) is not None), None) for k in WINDOW_KEYS}
        ranges = [w["range"] for w in plain]
    elif plain:
        notes.append(f"You entered {e['days']} days; the text says {' and '.join(str(d) for d in sorted({w['days'] for w in plain}))}. Yours is used.")
    return value, ranges, conflict


def _typed_window(e: dict, got: dict, value: dict | None, ranges: list, typed: _Typed) -> dict | None:
    """The return window with the typed values on top of what the text gives; None when neither gives a window."""
    if e["days"] is not None and value is None:
        value = {k: None for k in WINDOW_KEYS}
    if value is None:
        if any(e[k] is not None for k in ("start_event", "day_type", "first_day_counts", "final_action")):
            raise RuleProblem("add the number of days" + (": none was found in the text" if e["policy_text"] else ""))
        return None
    for k, p in got["params"].items():
        if value.get(k) is None and e.get(k) is None:
            value[k] = p["value"]
            if p["range"] not in ranges:
                ranges.append(p["range"])
    if e["days"] is not None:
        value["days"] = e["days"]
        typed.add("window", f"Return window: {e['days']} days")
    for k, line in (("start_event", f"Counted from: {START_WORDS.get(e['start_event'] or '')}"),
                    ("day_type", f"Kind of days: {e['day_type']} days"),
                    ("first_day_counts", "First day: " + ("the start day is day 1" if e["first_day_counts"] else "the day after is day 1")),
                    ("final_action", f"By the last day: {ACTION_WORDS.get(e['final_action'] or '')}")):
        if e[k] is not None:
            value[k] = e[k]
            typed.add("window", line)
    return value


def _category_rules(e: dict, got: dict, typed: _Typed) -> tuple[list, list]:
    """(the kinds of item with their own window, typed ones first, the ranges of the sentences that state the others)."""
    cats, cat_ranges = [], []
    for c in e["categories"]:
        line = f"Exception: {c['category']}: {c['days']} days" + (f" from {START_WORDS[c['start_event']]}" if c["start_event"] else "") + \
            (f", {ACTION_WORDS[c['final_action']]}" if c["final_action"] else "")
        typed.add("category", line)
        cats.append({**c, "examples": _examples(c["category"]), "seller": "any", "channel": "any"})
    typed_names = {c["category"] for c in e["categories"]}
    for c in got["categories"]:
        if c["category"] in typed_names:
            continue
        cats.append({"category": c["category"], "examples": _examples(c["category"]), "days": c["days"], "start_event": c["start_event"],
                     "final_action": c["final_action"], "day_type": c["day_type"], "first_day_counts": c["first_day_counts"],
                     "seller": "any", "channel": "any"})
        if c["range"] not in cat_ranges:
            cat_ranges.append(c["range"])
    return cats, cat_ranges


def _non_returnable_rules(e: dict, got: dict, typed: _Typed) -> tuple[list, list]:
    """(what cannot be returned, typed entries first, the ranges of the sentences that state the others)."""
    nonret, nr_ranges = [], []
    if e["final_sale"]:
        typed.add("nonret", "Not returnable: final sale items")
        nonret.append({"label": "final sale", "categories": [], "condition": None})
    for x in e["not_returnable"]:
        typed.add("nonret", f"Not returnable: {x}")
        names = _names(x) or [x]
        opened = x.startswith("opened ")
        nonret.append({"label": x, "categories": _with_alias(names), "condition": "opened" if opened else None})
    for x in got["non_returnable"]:
        nonret.append({"label": x["label"], "categories": _with_alias(x["categories"]), "condition": x["condition"]})
        if x["range"] not in nr_ranges:
            nr_ranges.append(x["range"])
    return nonret, nr_ranges


def _holiday_rule(e: dict, got: dict, typed: _Typed) -> tuple[dict | None, list]:
    """(the holiday rule, typed before read, the range of the sentence it was read from)."""
    hol, hol_ranges = None, []
    if e["holiday"]:
        hol = dict(e["holiday"])
        how = {"later_of": "or the normal window, whichever is later", "replace": "instead of the normal window", "add": "added to the normal window"}
        typed.add("holiday", f"Holiday: ordered {hol['purchase_from']} to {hol['purchase_to']}, last day {hol['fixed_deadline']}"
                  + (f", {how[hol['combine']]}" if hol["combine"] in how else ""))
    elif got["holiday"]:
        hol = {k: got["holiday"][k] for k in ("purchase_from", "purchase_to", "fixed_deadline", "combine")}
        hol_ranges = [got["holiday"]["range"]]
    return hol, hol_ranges


def _member_rules(e: dict, got: dict, typed: _Typed) -> tuple[list, list]:
    """(the extra days for members: the typed ones, else the ones read; the ranges of the sentences read)."""
    mem, mem_ranges = [], []
    for m in e["members"]:
        typed.add("member", f"Members: {m['tier']}: {m['extra_days']} extra days" + ({True: ", also on the holiday date", False: ", not on the holiday date"}.get(m["stacks"], "")))
        mem.append(dict(m))
    if not mem:
        for m in got["members"]:
            mem.append({k: m[k] for k in ("tier", "extra_days", "stacks")})
            mem_ranges.append(m["range"])
    return mem, mem_ranges


def _evidence_maker(typed: _Typed, snapshot: str, typed_from: int, source: str, ver: str) -> Callable[..., list[dict]]:
    """ev(ranges, key): the quotes at `ranges` plus the typed lines stored under `key`, each marked pasted or entered by you."""
    def ev(rng: list, key: str | None = None) -> list[dict]:
        out = []
        for a, b in list(rng) + typed.spans.get(key, []):
            mine = a >= typed_from
            out.append({"source": source, "kind": "user_input" if mine else "policy_snapshot", "quote": snapshot[a:b], "text_range": [a, b],
                        "version": ver, "permitted_use": "user_private", "note": "entered by you" if mine else "from the text you pasted"})
        return out
    return ev


def _window_field(ev: Callable[..., list[dict]], value: dict, ranges: list, conflict: bool) -> dict:
    """The return-window field: stated, or conflicting with every passage quoted."""
    if conflict:
        evs = ev(ranges, "window")
        return {"status": "conflicting", "value": None, "evidence": evs if len(evs) > 1 else evs * 2}
    return {"status": "stated", "value": value, "evidence": ev(ranges, "window")}


def _examples(name: str) -> list[str]:
    """Words that mean the same kind of item, so "clothing" also covers an item read as apparel."""
    return [x for x in _with_alias([name]) if x != name]


def _with_alias(names: list) -> list[str]:
    out = []
    for n in names:
        for x in (n, ALIASES.get(n), n[:-1] if n.endswith("s") and n[:-1] in parse.CATEGORY_WORDS else None):
            if x and x not in out:
                out.append(x)
    if any(_CUSTOM.search(n) for n in names) and "custom" not in out:
        out += [x for x in ("custom", "personalized") if x not in out]
    return out


# ------------------------------------------------------------------ a record made elsewhere (a Store Policy Book record)
def check_record(rec: dict) -> dict:
    """Check a full policy record from a JSON file: the schema, and every quote against its text."""
    if not isinstance(rec, dict):
        raise RuleProblem("a policy record must be an object")
    bad = problems(rec)
    if bad:
        raise RuleProblem("; ".join(bad[:3]))
    text = rec.get("snapshot_text")
    if not isinstance(text, str) or not text:
        raise RuleProblem("the policy record has no policy text, so its quotes cannot be checked")
    if len(text) > MAX_TEXT:
        raise RuleProblem("the policy text in the record is too long")
    for k in ("merchant_id", "merchant_name", "version"):
        if not isinstance(rec.get(k), str) or not rec[k].strip():
            raise RuleProblem(f"the policy record needs {k}")
    for k in ("effective_from", "effective_to"):
        if rec.get(k):
            try:
                dates.parse_iso(rec[k])
            except ValueError:
                raise RuleProblem(f"{k} must be YYYY-MM-DD") from None
    if not isinstance(rec.get("channel_scope"), list):
        raise RuleProblem("channel_scope must be a list")
    if rec["review_status"] != "published":
        raise RuleProblem("the policy record is not published")
    for g, f in rec["fields"].items():
        for e in f.get("evidence") or []:
            r = e.get("text_range")
            if not (isinstance(r, list) and len(r) == 2 and all(isinstance(x, int) for x in r) and text[r[0]:r[1]] == e.get("quote") and e.get("quote")):
                raise RuleProblem(f"{g}: a quote does not match the policy text")
    rec = dict(rec)
    rec["source_url"] = rec.get("source_url") or ""
    if rec["source_url"] and not re.match(r"https?://", rec["source_url"]):
        raise RuleProblem("source_url must be a web address")
    rec["effective_from"] = rec.get("effective_from") or ""
    rec["typed_from"] = rec.get("typed_from") if isinstance(rec.get("typed_from"), int) else len(text)
    return rec


def entry_of(rec: dict) -> dict:
    """A form entry for a record made elsewhere, so it can be edited here."""
    f = rec["fields"]

    def val(g: str) -> Any:
        return f[g].get("value") if f.get(g, {}).get("status") == "stated" else None
    w = val("return_window") or {}
    nr = val("non_returnable") or []
    return {"store": rec["merchant_name"], "website": rec.get("source_url") or "", "effective_from": rec.get("effective_from") or "",
            "policy_text": (rec.get("snapshot_text") or "")[:rec.get("typed_from")].strip(),
            **{k: w.get(k) for k in ("days", "day_type", "start_event", "first_day_counts", "final_action")},
            "final_sale": any("final sale" in str(x.get("label", "")).lower() for x in nr),
            "not_returnable": [str(x.get("label", "")).lower() for x in nr if "final sale" not in str(x.get("label", "")).lower()],
            "categories": [{k: c.get(k) for k in ("category", "days", "start_event", "final_action")} for c in val("category_exceptions") or []],
            "holiday": val("holiday_extension"), "members": val("membership_extension") or []}


# ------------------------------------------------------------------ what the buyer sees
def summary(rec: dict) -> list[dict]:
    """The rules in words, each with the exact text behind it: [{label, text, quotes: [{text, by_you}], unstated}]."""
    f = rec["fields"]
    out = []

    def quotes(g: str, word: str | None = None) -> list[dict]:
        q = [{"text": e.get("quote"), "by_you": (e.get("text_range") or [0])[0] >= rec.get("typed_from", 1 << 30)} for e in f[g].get("evidence") or []]
        near = [x for x in q if word and word.lower().rstrip("s") in x["text"].lower()]
        return near or q

    w = f["return_window"]
    if w["status"] == "stated":
        v = w["value"]
        out.append({"label": "Return window", "text": describe_window(v), "quotes": quotes("return_window"),
                    "unstated": [label for k, label in UNSTATED.items() if v.get(k) is None]})
    elif w["status"] == "conflicting":
        out.append({"label": "Return window", "text": "The text gives more than one", "quotes": quotes("return_window"), "unstated": ["which one applies"]})
    for c in (f["category_exceptions"].get("value") or []) if f["category_exceptions"]["status"] == "stated" else []:
        out.append({"label": c["category"].capitalize(), "text": describe_window(c), "quotes": quotes("category_exceptions", c["category"]), "unstated": []})
    for x in (f["non_returnable"].get("value") or []) if f["non_returnable"]["status"] == "stated" else []:
        out.append({"label": x["label"].capitalize(), "text": "Not returnable", "quotes": quotes("non_returnable", (x.get("categories") or [x["label"]])[0]), "unstated": []})
    if f["holiday_extension"]["status"] == "stated":
        h = f["holiday_extension"]["value"]
        out.append({"label": "Holiday", "text": f"Ordered {h['purchase_from']} to {h['purchase_to']}: until {h['fixed_deadline']}", "quotes": quotes("holiday_extension"),
                    "unstated": ["how this combines with the normal window"] if (h.get("combine") or "not_stated") == "not_stated" else []})
    for m in (f["membership_extension"].get("value") or []) if f["membership_extension"]["status"] == "stated" else []:
        out.append({"label": f"{m['tier']} members", "text": f"{m['extra_days']} extra days", "quotes": quotes("membership_extension"), "unstated": []})
    return out


def special_kinds(rec: dict) -> list[str]:
    """Kinds of item with their own rule: an item whose kind is unknown may be one of them."""
    f = rec["fields"]
    out = [c["category"] for c in (f["category_exceptions"].get("value") or [])] if f["category_exceptions"]["status"] == "stated" else []
    if f["non_returnable"]["status"] == "stated":
        for x in f["non_returnable"].get("value") or []:
            out += [c for c in x.get("categories") or [] if not x.get("condition")]
    return list(dict.fromkeys(out))


def kinds_in_doubt(rec: dict, item: dict, matches: Callable[[str], bool]) -> list[str]:
    """The kinds with their own rule that this item may be, as far as is known: any of them when its kind was not given,
    otherwise those whose last word is its kind ("downloadable software" for a software item). Custom-made items are
    left out: an order says when an item is one."""
    kinds = special_kinds(rec)
    if any(matches(k) for k in kinds):
        return []
    known = (item.get("category") or "").lower()
    text = f"{known} {item.get('title') or ''}"
    return [k for k in kinds if not _CUSTOM.search(k) and (not known or (" " in k and parse.word_in(k.split()[-1].rstrip("s"), text)))]
