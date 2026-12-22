"""Subscriptions service: which charges on a statement still repeat, and whether a bought service charged again.

  POST /subscriptions/find      a statement (CSV text) or typed rows: every repeating charge with its merchant, interval,
                                cost a month and a year, price rises, trials that turned paid and its exact statement lines
  POST /subscriptions/match     one service or plan from a purchase: does the statement show it charged again
  POST /subscriptions/keep      "this one is fine": the plan is shown apart and left out of the total next time
  POST /subscriptions/confirm   the answer to "is this steady charge a plan you signed up for"
  GET  /subscriptions/kept      the kept list and the answers given

Banks write money that left the account positive or negative. The statement's own lines say which (statement.py);
when they do not, the result asks, and the answer comes back as charges_are: "positive" or "negative".

The statement is processed in memory and never stored: the handler takes it out of the request before anything is
saved, so the saved result holds only the findings and the statement lines that prove them. Merchant naming is code
when no model is turned on; with a model only cleaned description strings are sent to it (names.py), and every rule,
group and sum is code (find.py). Text inside a description never changes a rule; such text is listed in
`ignored_instructions` and is not sent to a model.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Callable

from ..core.envelope import Evidence, Missing, Result
from ..core.kit import Context, Endpoint, InputError, Product
from ..core.money import MINOR_DIGITS, Money, MoneyError
from . import find as rules
from . import names as naming
from . import statement as st

RULE_VERSION = "subscriptions-rules-2026.12.2"
NAME = "subscriptions"
NOT_STORED = "processed in memory and not stored; send it again to run this again"
PURCHASE_WINDOW = (1, 5)        # a purchase posts from one day before to five days after the day it was bought
EARLIEST_RENEWAL = 37           # days of statement needed after a purchase before "not charged again" can be said
GENERIC_WORDS = {"the", "inc", "llc", "ltd", "co", "corp", "company", "com", "www", "store", "shop", "online", "and"}


# ------------------------------------------------------------------------------------------------ input
def _currency(p: dict) -> str:
    cur = p.get("currency") or "USD"
    if cur not in MINOR_DIGITS:
        raise InputError("currency must be one of " + ", ".join(sorted(MINOR_DIGITS)))
    return cur


def _money(v: Any, cur: str, what: str) -> Money:
    """An amount as text ("12.99", "$12.99") or as {minor, currency}. A bare number is refused: it could be cents or dollars."""
    try:
        if isinstance(v, dict):
            m = Money.from_json(v)
        elif isinstance(v, str):
            m = Money.parse(v, cur)
        else:
            raise MoneyError("not text")
    except (MoneyError, KeyError, TypeError):
        raise InputError(f"{what} must be text such as \"12.99\" or an object {{minor, currency}}") from None
    if m.currency != cur:
        raise InputError(f"{what} is in {m.currency}; the statement is read in {cur}")
    return m


def _day(v: Any, what: str) -> date:
    try:
        if not isinstance(v, str) or len(v) != 10:
            raise ValueError
        return date.fromisoformat(v)
    except ValueError:
        raise InputError(f"{what} must be YYYY-MM-DD") from None


def _statement(p: dict, cur: str) -> tuple[str, str, list[st.Charge], str] | None:
    """(source, layout, charges, text) of the statement in the request, or None when there is none. The statement is
    taken out of the request here, before anything can be saved; a short note takes its place."""
    text, rows = p.get("statement"), p.get("rows")
    for k in ("statement", "rows"):
        if p.get(k) is not None:
            p[k] = {"stored": False, "note": NOT_STORED}
    if isinstance(text, dict) or isinstance(rows, dict):
        raise InputError("The statement of this request was not kept. Send the statement again.")
    if text in (None, "") and rows in (None, "", []):
        return None
    if text not in (None, "") and rows not in (None, "", []):
        raise InputError("send statement or rows, not both")
    digits = MINOR_DIGITS[cur]
    said = p.get("charges_are")
    if said is not None and said not in st.SIGNS:
        raise InputError("charges_are must be \"positive\" or \"negative\": how money you paid is written on this statement")
    try:
        if text not in (None, ""):
            if not isinstance(text, str):
                raise InputError("statement must be the CSV text of the statement")
            layout, charges = st.read(text, digits, said)
            source = "statement"
        else:
            layout, charges, text = st.read_rows(rows, lambda v, n: _money(v, cur, f"row {n}: amount").minor, digits, said)
            source = "typed rows"
    except st.SignUnclear:
        raise
    except st.StatementError as exc:
        raise InputError(str(exc)) from None
    if len(charges) > st.MAX_CHARGES:
        raise InputError(f"more than {st.MAX_CHARGES:,} charges; send up to two years at a time")
    return source, layout, charges, text


def _no_statement(action: str) -> Result:
    return Result(NAME, "needs_input", {"action": action, "statement_stored": False}, RULE_VERSION,
                  missing=[Missing("statement", "no statement was sent and none is ever kept",
                                   ask="Send the statement as CSV text, or its rows (date, description, amount)")])


def _ask_sign(action: str) -> Result:
    """The statement mixes positive and negative amounts and nothing on it says which of them is money paid."""
    return Result(NAME, "needs_input", {"action": action, "statement_stored": False, "reason": "sign_unclear"}, RULE_VERSION,
                  missing=[Missing("charges_are", "the statement does not show whether money you paid is written as a positive or a negative amount",
                                   ask="On this statement, is money you paid written as a negative amount (like -105.00) or a positive one "
                                       "(like 105.00)? Send the statement again with charges_are set to \"negative\" or \"positive\".",
                                   choices=[{"value": v, "send": {"charges_are": v}} for v in ("negative", "positive")])])


def _ignored(charges: list) -> list:
    out = []
    for c in charges:
        hit = naming.instruction_like(c.text)
        if hit:
            out.append({"line": c.line, "text": hit, "why": "text in a description is data; it changes no rule and was not sent to a model"})
    return out


# ------------------------------------------------------------------------------------------------ views
def _line(c: st.Charge, cur: str) -> dict:
    return {"line": c.line, "date": c.day.isoformat(), "text": c.text, "amount": Money(c.amount, cur).to_json()}


def _evidence(c: st.Charge, text: str, source: str, layout: str, merchant: str) -> Evidence:
    return Evidence(source=source, kind="document", quote=text[c.start:c.end], text_range=[c.start, c.end],
                    locator={"line": c.line, "layout": layout, "merchant": merchant})


def _view(f: rules.Finding, cur: str, named_by: str, basis: str) -> dict:
    m = lambda v: Money(v, cur).to_json()  # noqa: E731
    return {"merchant": f.merchant, "interval": f.cadence, "price": m(f.price), "monthly": m(f.monthly), "yearly": m(f.yearly),
            "change": f.change, "old_price": m(f.old_price) if f.old_price is not None else None, "since": f.since,
            "still_bills": not f.stopped, "last_charge": f.charges[-1].day.isoformat(), "lines": f.lines,
            "charges": [_line(c, cur) for c in f.charges], "named_by": named_by, "plan_basis": basis}


def _covers(charges: list) -> dict:
    days = [c.day for c in charges]
    return {"from": min(days).isoformat(), "to": max(days).isoformat()} if days else {"from": None, "to": None}


def _saved(ctx: Context, kind: str) -> dict:
    return {r["dedup_key"]: r for r in ctx.records(kind)}


# ------------------------------------------------------------------------------------------------ POST /subscriptions/find
def _apply_answers(mapping: dict[str, dict], answers: dict[str, bool]) -> None:
    """The user's own answer beats a model's reading; a bill stays a bill."""
    for t, a in mapping.items():
        said = answers.get(rules.key(a["name"]))
        if said is not None and a["kind"] != "bill":
            mapping[t] = {**a, "kind": "subscription" if said else "purchase"}


def _ask_about(ctx: Context, maybe: list[rules.Finding], answers: dict[str, bool], sure: list[rules.Finding],
               basis: dict[int, str], info: dict[str, Any]) -> tuple[list[rules.Finding], int, int]:
    """Steady charges nobody has called a plan yet. One the model reads as a plan joins `sure`; one nobody answered
    about stays open. Returns (still open, how many the user said are no plan, how many were read as ordinary buying)."""
    open_ = []
    ask = [f for f in maybe if answers.get(rules.key(f.merchant)) is None]
    said_no = len(maybe) - len(ask)
    yes = naming.confirm(ctx.model, [{"name": f.merchant, "text": f.charges[-1].text, "cadence": f.cadence, "change": f.change}
                                     for f in ask], info)
    not_plans = 0
    for n, f in enumerate(ask):
        if yes.get(n) is True:
            sure.append(f)
            basis[id(f)] = "steady pattern, read as a plan"
        elif yes.get(n) is False:
            not_plans += 1
        else:
            open_.append(f)                 # nobody said it is a plan: a question, never a guess
    return open_, said_no, not_plans


def _charge_evidence(findings: list[rules.Finding], text: str, source: str, layout: str) -> list[Evidence]:
    """One Evidence per statement line behind these findings, each line once."""
    evidence, seen = [], set()
    for f in findings:
        for c in f.charges:
            if (c.start, c.end) not in seen:
                seen.add((c.start, c.end))
                evidence.append(_evidence(c, text, source, layout, f.merchant))
    return evidence


def _find_data(statement: tuple[str, str, list[st.Charge]], cur: str, shown: dict[str, list[dict]], plans: list[rules.Finding],
               total: dict[str, int], left_out: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    """The answer of `find`. `statement` is (source, layout, charges); `shown` holds the four lists of findings as shown;
    `plans` are the plans still billing, kept ones included."""
    source, layout, charges = statement
    money = lambda v: Money(v, cur).to_json()  # noqa: E731
    return {"action": "find", "source": source, "layout": layout, "currency": cur, "charges_read": len(charges),
            "statement_covers": _covers(charges), "statement_stored": False,
            **shown,
            "total": {"monthly": money(total["monthly"]), "yearly": money(total["yearly"]), "count": total["count"],
                      "counts": "plans still billing that you have not said are fine"},
            "left_out": left_out,
            "price_rises": [f.merchant for f in plans if f.change == "price_increase"],
            "trials_turned_paid": [f.merchant for f in plans if f.change == "trial_to_paid"],
            "ignored_instructions": _ignored(charges),
            "model": {"used": info["used"], "status": info["status"], "calls": info["calls"],
                      "sent": "cleaned description strings only" if info["used"] else "nothing"},
            "summary": f"{total['count']} repeating charges to check: {Money(total['monthly'], cur).fmt()} a month, "
                       f"{Money(total['yearly'], cur).fmt()} a year"}


def find(ctx: Context, p: dict[str, Any]) -> Result:
    cur = _currency(p)
    try:
        got = _statement(p, cur)
    except st.SignUnclear:
        return _ask_sign("find")
    if got is None:
        return _no_statement("find")
    source, layout, charges, text = got
    try:
        mapping, info = naming.name_all([c.text for c in charges], ctx.model)
    except ValueError as exc:
        raise InputError(str(exc)) from None
    by = {rules.key(a["name"]): a["by"] for a in mapping.values()}
    answers = {k: r["body"]["is_plan"] for k, r in _saved(ctx, "plan_answer").items()}
    kept = set(_saved(ctx, "kept"))
    _apply_answers(mapping, answers)
    sure, maybe, steady_bills = rules.find(charges, mapping)
    basis = {id(f): "you said so" if answers.get(rules.key(f.merchant)) else "read as a plan-billed service" for f in sure}
    open_, said_no, not_plans = _ask_about(ctx, maybe, answers, sure, basis, info)
    sure, open_ = rules.mark_stopped(sure, charges), rules.mark_stopped(open_, charges)
    fine = [f for f in sure if rules.key(f.merchant) in kept]
    review = [f for f in sure if rules.key(f.merchant) not in kept]
    stopped = [f for f in review if f.stopped]
    review = [f for f in review if not f.stopped]
    total = rules.totals(review)
    named = lambda f: by.get(rules.key(f.merchant), "code")  # noqa: E731
    view = lambda fs, b=None: [_view(f, cur, named(f), b or basis[id(f)]) for f in fs]  # noqa: E731
    evidence = _charge_evidence([*review, *stopped, *fine, *open_], text, source, layout)
    missing = [Missing(f"plan:{f.merchant}", "these charges come at a steady interval and price, but nothing says they are a plan",
                       ask=f"Is {f.merchant} a plan or membership you signed up for?", blocking=False) for f in open_]
    shown = {"findings": view(review), "stopped": view(stopped), "kept": view(fine), "to_confirm": view(open_, "not confirmed")}
    left_out = {"steady_bills": steady_bills, "said_not_a_plan": said_no, "read_as_ordinary_buying": not_plans,
                "note": "rent, loans and transfers are never counted"}
    data = _find_data((source, layout, charges), cur, shown, review + fine, total, left_out, info)
    names_now = sorted({f.merchant for f in [*sure, *open_]})
    ctx.after(lambda conn, res: ctx.save_record(conn, "last_answer", {"result_id": res.result_id, "merchants": names_now}, "latest"))
    return Result(NAME, "to_confirm" if missing else "ok", data, RULE_VERSION, evidence=evidence, missing=missing,
                  solved=not missing)


# ------------------------------------------------------------------------------------------------ kept list, answers
def _known(ctx: Context) -> dict:
    last = _saved(ctx, "last_answer").get("latest")
    return {rules.key(m): m for m in (last["body"]["merchants"] if last else [])}


def _merchants(p: dict) -> list:
    v = p.get("merchants") if p.get("merchants") is not None else [p.get("merchant")]
    if not isinstance(v, list) or not v or not all(isinstance(m, str) and m.strip() and len(m) <= 80 for m in v) or len(v) > 50:
        raise InputError("send merchant, or merchants: a list of up to 50 names from your last answer")
    return [m.strip() for m in v]


def _mark(ctx: Context, p: dict[str, Any], kind: str, body_of: Callable[[str], dict], on: bool) -> tuple[list[str], list[str]]:
    """Save (or with on=False remove) one entry per named merchant. Only names that were in the last answer count."""
    known, done, unknown = _known(ctx), [], []
    with ctx.db.tx() as c:
        for m in _merchants(p):
            k = rules.key(m)
            if k not in known:
                unknown.append(m)
            elif on:
                ctx.save_record(c, kind, body_of(known[k]), k)
                done.append(known[k])
            else:
                c.execute("DELETE FROM records WHERE workspace_id=? AND product=? AND kind=? AND dedup_key=?",
                          (ctx.workspace_id, NAME, kind, k))
                done.append(known[k])
    return done, unknown


def kept_list(ctx: Context, p: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"kept": sorted(r["body"]["merchant"] for r in ctx.records("kept")),
            "plan_answers": sorted(({"merchant": r["body"]["merchant"], "is_plan": r["body"]["is_plan"]} for r in ctx.records("plan_answer")),
                                   key=lambda a: a["merchant"]),
            "stores": "merchant names only; never statement lines, dates or amounts"}


def keep(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    fine = p.get("fine", True)
    if not isinstance(fine, bool):
        raise InputError("fine must be true or false")
    done, unknown = _mark(ctx, p, "kept", lambda name: {"merchant": name}, fine)
    return {"fine": fine, "changed": done, "not_in_last_answer": unknown, **kept_list(ctx)}


def confirm(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    is_plan = p.get("is_plan")
    if not isinstance(is_plan, bool):
        raise InputError("is_plan must be true or false")
    done, unknown = _mark(ctx, p, "plan_answer", lambda name: {"merchant": name, "is_plan": is_plan}, True)
    return {"is_plan": is_plan, "changed": done, "not_in_last_answer": unknown, **kept_list(ctx),
            "note": "send the statement again to see the total with this answer"}


# ------------------------------------------------------------------------------------------------ POST /subscriptions/match
def _words(name: str) -> list:
    out = ["".join(ch for ch in w if ch.isalnum()) for w in name.lower().replace(".", " ").split()]
    return [w for w in out if len(w) >= 3 and w not in GENERIC_WORDS]


def _purchase(p: dict[str, Any], cur: str) -> tuple[str, list[str], Money, date, bool | None]:
    """(seller name, its words, amount, day bought, what the buyer was told about renewal) of the purchase in the request."""
    seller = p["seller_name"]
    if not isinstance(seller, str) or len(seller) > 120:
        raise InputError("seller_name must be text of at most 120 characters")
    words = _words(seller)
    if not words:
        raise InputError("seller_name needs at least one word of three letters that is not a generic word")
    amount, bought = _money(p["amount"], cur, "amount"), _day(p["bought_on"], "bought_on")
    told = p.get("told_no_renewal")
    if told is not None and not isinstance(told, bool):
        raise InputError("told_no_renewal must be true, false or left out")
    return seller, words, amount, bought, told


def _outcome(seller: str, bought: date, end: date | None, covered: int | None, again: list[st.Charge], strong: list[st.Charge],
             weak: list[st.Charge]) -> tuple[str, list[Missing], str]:
    """(outcome, what is missing to say more, note) of a match."""
    if again:
        return "charged_again", [], ""
    if end is None:
        return "no_charges_on_statement", [Missing("statement", "no line of this statement was read as money you paid",
                                                   ask="Send the statement lines that show what you paid, with their dates and amounts")], ""
    if end < bought:
        return "statement_ends_before_purchase", [Missing("statement", "the statement ends before the day of the purchase",
                                                          ask="Send a statement that covers the weeks after the purchase")], ""
    if not strong and weak:
        return "not_sure_same_seller", [Missing("seller_name", "a description holds part of the seller's name only",
                                                ask=f"Is \"{weak[0].text}\" on the statement the same seller as {seller}?")], ""
    if not strong:
        return "seller_not_on_statement", [Missing("statement", "no description on this statement holds the seller's name",
                                                   ask="Was it paid from another account or card, or under another name?")], ""
    if covered < EARLIEST_RENEWAL:
        return "too_early_to_tell", [Missing("statement", f"the statement ends {covered} days after the purchase, before a monthly renewal would post",
                                             ask="Send a later statement")], ""
    return "not_charged_again", [], "a yearly renewal would not show yet" if covered < rules.CADENCES["yearly"][0][0][1] else ""


def match(ctx: Context, p: dict[str, Any]) -> Result:
    """Did a service or plan bought on `bought_on` from `seller_name` for `amount` charge again on this statement?"""
    cur = _currency(p)
    seller, words, amount, bought, told = _purchase(p, cur)
    try:
        got = _statement(p, cur)
    except st.SignUnclear:
        return _ask_sign("match")
    if got is None:
        return _no_statement("match")
    source, layout, charges, text = got
    charges = sorted(charges, key=lambda c: (c.day, c.line))
    keyed = [(c, "".join(ch for ch in c.text.lower() if ch.isalnum())) for c in charges]
    strong = [c for c, k in keyed if all(w in k for w in words)]
    weak = [c for c, k in keyed if words[0] in k and c not in strong]
    lo, hi = bought - timedelta(days=PURCHASE_WINDOW[0]), bought + timedelta(days=PURCHASE_WINDOW[1])
    window = [c for c in strong if lo <= c.day <= hi]
    purchase = next((c for c in window if rules.same_price(c.amount, amount.minor)), window[0] if window else None)
    again = strong[strong.index(purchase) + 1:] if purchase else [c for c in strong if c.day > hi]
    end = max((c.day for c in charges), default=None)
    covered = (end - bought).days if end else None
    outcome, missing, note = _outcome(seller, bought, end, covered, again, strong, weak)
    charged = True if again else (False if outcome == "not_charged_again" else None)
    conflict = None if told is None or charged is None else (told and charged)
    interval = rules.cadence_of([c.day for c in ([purchase] if purchase else []) + again]) if again else None
    shown = ([purchase] if purchase else []) + again
    evidence = [_evidence(c, text, source, layout, seller) for c in shown]
    if conflict:
        ctx.todo(f"subscriptions:charged-again:{rules.key(seller)}:{bought.isoformat()}", f"{seller[:60]} charged again",
                 f"You were told it does not renew, and the statement shows {len(again)} later charge(s), the first on {again[0].day.isoformat()}.",
                 "Ask the seller", "/subscriptions")
    data = {"action": "match", "seller_name": seller, "amount": amount.to_json(), "bought_on": bought.isoformat(),
            "told_no_renewal": told, "outcome": outcome, "charged_again": charged,
            "purchase_charge": _line(purchase, cur) if purchase else None,
            "purchase_amount_matches": rules.same_price(purchase.amount, amount.minor) if purchase else None,
            "later_charges": [_line(c, cur) for c in again],
            "same_amount_again": all(rules.same_price(c.amount, amount.minor) for c in again) if again else None,
            "interval": interval, "conflicts_with_what_the_buyer_was_told": conflict,
            "statement_covers": _covers(charges), "days_covered_after_purchase": covered, "note": note,
            "matched_by": "every word of the seller's name is in the description; code only, no model",
            "ignored_instructions": _ignored(charges), "statement_stored": False,
            "summary": {"charged_again": f"{seller[:60]} charged again {len(again)} time(s) after the purchase",
                        "not_charged_again": f"{seller[:60]} did not charge again on this statement"}.get(outcome, "Cannot say yet")}
    return Result(NAME, "to_confirm" if missing else "ok", data, RULE_VERSION, evidence=evidence, missing=missing, solved=not missing)


def _ep(method: str, path: str, handler: Callable[..., Any], purpose: str, doc: str, required: tuple[str, ...] = (),
        result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name=NAME, title="Subscriptions", rule_version=RULE_VERSION, keeps_sent_words=False,
    endpoints=[
        _ep("POST", "/subscriptions/find", find, "find_subscriptions",
            "Every repeating charge on a statement (CSV text or rows), its cost, changes and statement lines; the statement is not stored", (), True),
        _ep("POST", "/subscriptions/match", match, "match_purchase",
            "Whether a service or plan from a purchase charged again on a statement", ("seller_name", "amount", "bought_on"), True),
        _ep("POST", "/subscriptions/keep", keep, "keep_subscription", "Say a plan from your last answer is fine (or no longer fine)"),
        _ep("POST", "/subscriptions/confirm", confirm, "confirm_plan",
            "Answer whether a steady charge from your last answer is a plan you signed up for", ("is_plan",)),
        _ep("GET", "/subscriptions/kept", kept_list, "list_kept_subscriptions", "Your kept list and the answers you gave"),
    ],
)
