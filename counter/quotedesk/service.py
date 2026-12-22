"""Quote Desk service: the shop's quoting tool.

The shop saves a price sheet, then turns a customer's request into an estimate:
  POST /quotedesk/pricesheet   save one price sheet version (a saved version is never edited)
  POST /quotedesk/estimate     price a request from the sheet; a new estimate for a job replaces its earlier draft
                               (with preview: true it shows what the next version would be and saves no version)
  POST /quotedesk/approve      record the customer's approval (refused after the valid-until date)
  POST /quotedesk/complete     mark the work complete
  POST /quotedesk/invoice      issue the one invoice of an approved, completed quote
  POST /quotedesk/reprice      answer a customer's counter-offer total: accept, counter, or hand it to the owner
Around them: the saved price sheets, the workspace's quotes, one quote, and deleting a job.

A quote moves Draft -> Approved -> Completed -> Issued and never backwards. Each step can be sent again and answers the
same. An approved quote is never replaced: the next estimate for that job is a separately numbered change order.
The lowest price the owner allows (floor_minor) stays on the price sheet; it is never copied into a quote, a result,
an invoice or any text meant for a customer.
"""
from __future__ import annotations

import json
from datetime import date
from sqlite3 import Connection
from typing import Any, Callable, Optional

from counter.core.envelope import Evidence, Missing, Result
from counter.core.ids import digest, new_id, now, now_iso
from counter.core.kit import Conflict, Context, Endpoint, InputError, Product, boolean, items, number, text, whole
from counter.core.money import Money

from . import engine, reading, store
from .engine import RULE_VERSION
from .store import Source

NAME = store.PRODUCT
STATES = ("Draft", "Approved", "Completed", "Issued")      # the fixed order; "Superseded" is a replaced draft
_AMOUNTS = ("subtotal", "discount", "tax", "total", "deposit", "balance_due")
_HIDDEN = ("_record_id", "request_digest", "seq")


# ------------------------------------------------------------------------------------------------ helpers
def _checked(fn: Callable[..., Any], *args: Any) -> Any:
    try:
        return fn(*args)
    except engine.QuoteError as exc:
        raise InputError(str(exc)) from None


def _today() -> str:
    return now().date().isoformat()


def _date(value: Any, what: str) -> str:
    try:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise InputError(f"{what} must be a date written YYYY-MM-DD") from None


def _name(value: Any, what: str, limit: int = 120) -> str:
    text = " ".join(str(value).split()) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    if not text or len(text) > limit:
        raise InputError(f"{what} must be text of 1 to {limit} characters")
    return text


def _money(minor: int, currency: str) -> dict:
    return Money(minor, currency).to_json()


def _sheet_view(s: dict) -> dict:
    """A price sheet for its owner. floor_minor is private to the shop."""
    return {"version": s["version"], "version_no": s["version_no"], "currency": s["currency"], "tax_percent": s["tax_percent"],
            "effective_from": s["effective_from"], "saved_at": s["saved_at"], "private_fields": ["items[].floor_minor"],
            "items": [{"line": it["line"], "name": it["name"], "unit": it["unit"],
                       "unit_price": _money(it["unit_price_minor"], s["currency"]), "floor_minor": it["floor_minor"]}
                      for it in s["items"]]}


def _view(q: dict) -> dict:
    """A quote as stored, without bookkeeping fields. Holds nothing private to the shop."""
    out = {k: v for k, v in q.items() if k not in _HIDDEN}
    if q.get("invoice_no"):
        out["invoice"] = {"invoice_no": q["invoice_no"], "issued_at": q["issued_at"], "quote_id": q["quote_id"],
                          "job_id": q["job_id"], "customer": q["customer"], "currency": q["currency"], "lines": q["lines"],
                          **{k: q[k] for k in _AMOUNTS}, "agreed_total": q.get("agreed_total"),
                          "adjustment": q.get("adjustment"), "discount_percent": q["discount_percent"],
                          "tax_percent": q["tax_percent"], "deposit_receipt_ref": q["deposit_receipt_ref"],
                          "invoice_text": q["invoice_text"]}
    return out


def _summary(q: dict) -> dict:
    return {k: q.get(k) for k in ("quote_id", "job_id", "customer", "document", "change_order_no", "version", "label", "state",
                                  "total", "balance_due", "valid_until", "pricesheet_version", "created_at", "approved_at",
                                  "completed_at", "invoice_no", "superseded_by")}


def _own_quote(src: Source, ctx: Context, quote_id: Any) -> dict:
    q = store.get(src, ctx.workspace_id, "quote", str(quote_id))
    if q is None:
        raise PermissionError("no such quote in this workspace")
    return q


# ------------------------------------------------------------------------------------------------ price sheet
def save_pricesheet(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Save a price sheet version. The same sheet sent again answers the same; a version label is never reused for other prices."""
    sheet = _checked(engine.clean_sheet, p)
    sheet["effective_from"] = _date(p.get("effective_from"), "effective_from")
    content = digest({k: sheet[k] for k in ("currency", "tax_bp", "effective_from", "items")})
    label = None if p.get("version") in (None, "") else _name(p["version"], "version", 40)
    with ctx.db.tx() as c:
        have = store.sheets(c, ctx.workspace_id)
        if label is not None:
            old = next((s for s in have if s["version"] == label), None)
            if old is not None and old["digest"] != content:
                raise Conflict(f"price sheet version {label} is already saved with other content; save a new version instead")
        else:
            old = have[-1] if have and have[-1]["digest"] == content else None
            taken, n = {s["version"] for s in have}, len(have) + 1
            while str(n) in taken:
                n += 1
            label = str(n)
        if old is not None:
            return {"saved": True, "created": False, **_sheet_view(old)}
        body = {**sheet, "version": label, "version_no": 1 + max([s["version_no"] for s in have], default=0),
                "digest": content, "saved_at": now_iso()}
        store.put(c, ctx.workspace_id, "pricesheet", label, body)
    return {"saved": True, "created": True, **_sheet_view(body)}


def list_pricesheets(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    sheets = store.sheets(ctx.db, ctx.workspace_id)
    current = store.sheet_in_force(ctx.db, ctx.workspace_id, _today())
    return {"count": len(sheets), "in_force": current["version"] if current else None, "pricesheets": [_sheet_view(s) for s in sheets]}


# ------------------------------------------------------------------------------------------------ estimate
def _problem_missing(problem: dict, n: int, version: str, names: str) -> Missing:
    field = problem.get("field") or f"request[{n}].{'quantity' if problem['kind'] == 'quantity' else 'item'}"
    if problem["kind"] == "quantity":
        return Missing(field, f"no usable quantity for {problem['item']}: \"{problem['text']}\"",
                       f"How many of {problem['item']} do you need?")
    if problem["kind"] == "request":
        return Missing("request", "the request names no item", f"Which of these do you need: {names}?")
    return Missing(field, f"\"{problem['text']}\" is not on price sheet version {version}",
                   f"Which of these do you mean: {names}?")


def _agreed_total(p: dict[str, Any], discount_bp: int) -> int | None:
    if p.get("agreed_total_minor") is None:
        return None
    agreed = _checked(engine.minor, p["agreed_total_minor"], "agreed_total_minor")
    if agreed <= 0:
        raise InputError("agreed_total_minor must be more than zero")
    if discount_bp:
        raise InputError("send agreed_total_minor or discount_percent, not both")
    return agreed


def _estimate_inputs(p: dict[str, Any]) -> dict[str, Any]:
    """The inputs of an estimate, each checked in turn."""
    job_id, customer = _name(p["job_id"], "job_id"), _name(p["customer"], "customer")
    job_key = engine.norm(job_id)
    valid_until = _date(p["valid_until"], "valid_until")
    if valid_until < _today():
        raise InputError("valid_until is already in the past")
    discount_bp = _checked(engine.percent_bp, p.get("discount_percent") or 0, "discount_percent")
    deposit = _checked(engine.minor, p.get("deposit_minor") or 0, "deposit_minor")
    receipt = _name(p["deposit_receipt_ref"], "deposit_receipt_ref") if p.get("deposit_receipt_ref") else ""
    agreed = _agreed_total(p, discount_bp)
    if p.get("owner_approved") not in (None, True, False):
        raise InputError("owner_approved must be true or false")
    if p.get("preview") not in (None, True, False):
        raise InputError("preview must be true or false")
    return {"job_id": job_id, "customer": customer, "job_key": job_key, "valid_until": valid_until, "discount_bp": discount_bp,
            "deposit": deposit, "receipt": receipt, "agreed": agreed}


def _sheet_for(ctx: Context, p: dict[str, Any]) -> dict[str, Any] | None:
    """The price sheet version asked for, or the one in force today; None when there is none to use."""
    if p.get("pricesheet_version") not in (None, ""):
        sheet = store.get(ctx.db, ctx.workspace_id, "pricesheet", str(p["pricesheet_version"]))
        if sheet is None:
            raise InputError(f"no price sheet version {str(p['pricesheet_version'])[:40]} in this workspace")
        return sheet
    return store.sheet_in_force(ctx.db, ctx.workspace_id, _today())


def _quote_lines(read: dict[str, Any], cur: str) -> list[dict[str, Any]]:
    return [{"line": n, "item": it["name"], "unit": it["unit"], "quantity": engine.show_qty(q),
             "unit_price": _money(it["unit_price_minor"], cur),
             "line_total": _money(engine.line_total(q, it["unit_price_minor"]), cur), "pricesheet_line": it["line"]}
            for n, (it, q) in enumerate(read["lines"], 1)]


def _sheet_evidence(sheet: dict[str, Any], lines: list[dict[str, Any]], source: str) -> list[Evidence]:
    """The price sheet lines a quote's unit prices come from, and its tax line."""
    evidence, version = [], sheet["version"]
    for it in sheet["items"]:
        used = [str(ln["line"]) for ln in lines if ln["pricesheet_line"] == it["line"]]
        if used:
            quote, span = engine.line_range(sheet, it["line"] - 1)
            evidence.append(Evidence(source, "document", quote, version, span, fetched_at=sheet["saved_at"],
                                     locator={"pricesheet_version": version, "line": it["line"], "item": it["name"], "field": "unit_price"},
                                     note="unit price of quote line " + ", ".join(used)))
    quote, span = engine.line_range(sheet, len(sheet["items"]))
    evidence.append(Evidence(source, "document", quote, version, span, fetched_at=sheet["saved_at"],
                             locator={"pricesheet_version": version, "field": "tax_percent"}, note="tax percent"))
    return evidence


def _discount_below_floor(read: dict[str, Any], priced: list[tuple[int, int]], discount_bp: int) -> bool:
    if not (not read["problems"] and discount_bp and all(it["floor_minor"] is not None for it, _ in read["lines"])):
        return False
    after = engine.calculate(priced, discount_bp, 0, 0)
    return after["subtotal"] - after["discount"] < engine.floor_totals([(q, it["floor_minor"]) for it, q in read["lines"]], 0)["subtotal"]


def _check_agreed(ctx: Context, p: dict[str, Any], inp: dict[str, Any], sheet: dict[str, Any], read: dict[str, Any],
                  priced: list[tuple[int, int]], data: dict[str, Any], missing: list[Missing]) -> str:
    """An agreed all-in total: never above the list total, never below the lowest total the owner allows. Adds what
    is missing and returns the status to answer with while something is."""
    agreed, cur = inp["agreed"], sheet["currency"]
    list_total = engine.calculate(priced, 0, sheet["tax_bp"], 0)
    if agreed > list_total["total"]:
        raise InputError(f"agreed_total_minor is above the list total of {Money(list_total['total'], cur).fmt()}")
    open_lines = list(dict.fromkeys(it["name"] for it, _ in read["lines"] if it["floor_minor"] is None))
    if agreed < list_total["total"] and open_lines and p.get("owner_approved") is not True:
        missing.append(Missing("lowest_price", "no lowest price is set for: " + ", ".join(open_lines),
                               "Owner: approve this agreed total, or set a lowest price on the price sheet"))
        data["lines_without_lowest_price"] = open_lines
        ctx.todo(f"quotedesk:agreed:{inp['job_key']}", f"Decide on an agreed total for job {inp['job_id']}",
                 f"{inp['customer']}: an agreed total of {Money(agreed, cur).fmt()} against a list total of "
                 f"{Money(list_total['total'], cur).fmt()}. No lowest price is set for: " + ", ".join(open_lines) + ".",
                 "Open the job", "/quotedesk/quotes")
        return "owner"
    if not open_lines and agreed < engine.floor_totals([(q, it["floor_minor"]) for it, q in read["lines"]], sheet["tax_bp"])["total"]:
        missing.append(Missing("agreed_total_minor", "this total is below the lowest total the owner allows",
                               "Use a higher total, or ask the owner to decide"))
        return "needs_clarification"
    found = engine.reach(list_total["subtotal"], sheet["tax_bp"], agreed)
    if not found["exact"]:
        near = [Money(n, cur) for n in found["nearest"]]
        data["reachable_totals"] = [m.to_json() for m in near]
        missing.append(Missing("agreed_total_minor", f"no pre-tax adjustment gives exactly {Money(agreed, cur).fmt()} once tax is rounded",
                               f"Pick one of the two nearest totals: {near[0].fmt()} or {near[1].fmt()}"))
    return "needs_clarification"


def _next_version(mine: list[dict[str, Any]], last: dict[str, Any] | None, data: dict[str, Any], request_digest: str,
                  result_id: str | None) -> dict[str, Any]:
    """The next version of a job's quote: a new draft in place of the last draft, or the next change order."""
    order_no = 0 if last is None else last["change_order_no"] + (0 if last["state"] == "Draft" else 1)
    q = {**data, "quote_id": new_id("quote"), "document": "change_order" if order_no else "quote", "change_order_no": order_no,
         "version": 1 + max([x["version"] for x in mine if x["change_order_no"] == order_no], default=0), "state": "Draft",
         "seq": 1 + max([x["seq"] for x in mine], default=0), "request_digest": request_digest, "created_at": now_iso(),
         "result_id": result_id, "supersedes_quote_id": None, "follows_quote_id": None}
    if last is not None and last["state"] == "Draft":
        q["supersedes_quote_id"] = last["quote_id"]
    elif last is not None:
        q["follows_quote_id"] = last["quote_id"]
    q["label"] = engine.label(q)
    q["quote_text"] = engine.quote_text(q)
    return q


def _commit_version(conn: Connection, ws: str, job_key: str, data: dict[str, Any], request_digest: str, res: Result,
                    preview: bool) -> None:
    """Number the version under the write lock: replace the job's draft, or open the next change order."""
    mine = store.quotes(conn, ws, job_key)
    live = [q for q in mine if q["state"] != "Superseded"]
    last = live[-1] if live else None
    if last is not None and last["state"] == "Draft" and last["request_digest"] == request_digest:
        data.update(_view(last), unchanged=True)
        return
    q = _next_version(mine, last, data, request_digest, res.result_id)
    if preview:
        # what the next version would be, and nothing saved: the job's quotes stay as they are until the estimate is sent without preview
        data.update(_view({**q, "quote_id": None, "state": "Preview"}), unchanged=False, preview=True)
        return
    if last is not None and last["state"] == "Draft":
        store.put(conn, ws, "quote", last["quote_id"], {**last, "state": "Superseded", "superseded_by": q["quote_id"]})
        conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND workspace_id=? AND stale=0",
                     (f"replaced by a newer estimate for this job ({q['quote_id']})", last.get("result_id"), ws))
    store.put(conn, ws, "quote", q["quote_id"], q)
    data.update(_view(q), unchanged=False)


def _priced_estimate(ctx: Context, p: dict[str, Any], inp: dict[str, Any], sheet: dict[str, Any], read: dict[str, Any],
                     priced: list[tuple[int, int]], data: dict[str, Any], evidence: list[Evidence], sources: list[tuple[str, str]]) -> Result:
    """The estimate with its amounts; its version is numbered and saved when the result is."""
    ws, cur, agreed, deposit = ctx.workspace_id, sheet["currency"], inp["agreed"], inp["deposit"]
    if agreed is not None:
        calc = _checked(engine.calculate_agreed, priced, sheet["tax_bp"], deposit, agreed)
        data.update(agreed_total=_money(agreed, cur), adjustment=_money(calc["adjustment"], cur))
    else:
        calc = _checked(engine.calculate, priced, inp["discount_bp"], sheet["tax_bp"], deposit)
    data.update({k: _money(calc[k], cur) for k in _AMOUNTS}, deposit_receipt_ref=inp["receipt"],
                summary=f"Estimate for {inp['customer']}, job {inp['job_id']}: {Money(calc['total'], cur).fmt()}")
    request_digest = digest({"customer": inp["customer"], "valid_until": inp["valid_until"], "sheet": sheet["digest"],
                             "discount": inp["discount_bp"], "deposit": deposit, "receipt": inp["receipt"], "agreed": agreed,
                             "lines": [[it["line"], q] for it, q in read["lines"]]})
    evidence.append(Evidence("quotedesk:arithmetic", "computation", version=RULE_VERSION, note=engine.ROUNDING))
    res = Result(NAME, "ok", data, RULE_VERSION, evidence=evidence, solved=True, result_id=new_id("res"), sources=sources)

    def commit(conn: Connection, _res: Result) -> None:
        _commit_version(conn, ws, inp["job_key"], data, request_digest, res, p.get("preview") is True)

    ctx.after(commit)
    return res


def _no_sheet(ctx: Context, data: dict[str, Any]) -> Result:
    waiting = bool(store.sheets(ctx.db, ctx.workspace_id))
    return Result(NAME, "needs_clarification", data, RULE_VERSION, missing=[Missing(
        "pricesheet", "no saved price sheet has taken effect yet" if waiting else "no price sheet is saved",
        "Save a price sheet with an effective date of today or earlier")])


def estimate(ctx: Context, p: dict[str, Any]) -> Result:
    inp = _estimate_inputs(p)
    job_id, customer, discount_bp = inp["job_id"], inp["customer"], inp["discount_bp"]
    request = p["request"]
    data = {"summary": f"Estimate for {customer}, job {job_id}", "job_id": job_id, "job_key": inp["job_key"], "customer": customer,
            "valid_until": inp["valid_until"], "quote_id": None, "state": None, "pricesheet_version": None, "lines": [],
            "ignored_instructions": [], "quote_text": None, "rounding": engine.ROUNDING, "agreed_total": None, "adjustment": None}
    sheet = _sheet_for(ctx, p)
    if sheet is None:
        return _no_sheet(ctx, data)

    cur, version = sheet["currency"], sheet["version"]
    read = _checked(engine.read_lines if isinstance(request, list) else engine.read_text, request, sheet)
    reader_info = None
    if not isinstance(request, list):       # parts of a request in words that the rules could not place: a reader may place them, checked by code
        read, reader_info = reading.with_reader(ctx.model, sheet, request, read)
    names = ", ".join(it["name"] for it in sheet["items"][:40])
    missing = [_problem_missing(pr, n, version, names) for n, pr in enumerate(read["problems"])]
    lines = _quote_lines(read, cur)
    data["reader"] = reader_info
    data.update(pricesheet_version=version, pricesheet_effective_from=sheet["effective_from"], currency=cur, lines=lines,
                ignored_instructions=read["ignored"], discount_percent=engine.show_pct(discount_bp), tax_percent=sheet["tax_percent"])
    source = f"quotedesk:pricesheet/{version}"
    evidence = _sheet_evidence(sheet, lines, source)
    if inp["deposit"] and not inp["receipt"]:
        missing.append(Missing("deposit_receipt_ref", "a deposit is entered without its receipt", "What is the receipt reference of the deposit?"))
    priced = [(q, it["unit_price_minor"]) for it, q in read["lines"]]
    if _discount_below_floor(read, priced, discount_bp):
        missing.append(Missing("discount_percent", "this discount goes below the lowest price the owner allows",
                               "Use a smaller discount, or ask the owner to decide"))
    sources = [("quotedesk-rules", RULE_VERSION), (source, sheet["digest"][:26])]
    status = "needs_clarification"
    if inp["agreed"] is not None and not missing:
        status = _check_agreed(ctx, p, inp, sheet, read, priced, data, missing)
    if missing:
        return Result(NAME, status, data, RULE_VERSION, evidence=evidence, missing=missing, sources=sources)
    return _priced_estimate(ctx, p, inp, sheet, read, priced, data, evidence, sources)


# ------------------------------------------------------------------------------------------------ approve, complete, invoice
def _step(ctx: Context, p: dict[str, Any], action: str) -> dict:
    """One state change under the write lock. Sent again, it changes nothing and answers the same."""
    with ctx.db.tx() as c:
        q = _own_quote(c, ctx, p["quote_id"])
        state, before = q["state"], dict(q)
        if state == "Superseded":
            raise Conflict(f"this version was replaced by {q.get('superseded_by')}; use the current version")
        if action == "approve":
            who = _name(p["approved_by"], "approved_by")
            if state == "Draft":
                if q["valid_until"] < _today():
                    raise Conflict(f"this quote was valid until {q['valid_until']}; make a new estimate")
                q.update(state="Approved", approved_by=who, approved_at=now_iso())
            elif engine.norm(q["approved_by"]) != engine.norm(who):
                raise Conflict(f"This quote was already approved by {q['approved_by']}. To change it, make a change order.")
        elif action == "complete":
            if state == "Draft":
                raise Conflict("record the customer's approval before marking the work complete")
            if state == "Approved":
                q.update(state="Completed", completed_at=now_iso())
        else:
            if state in ("Draft", "Approved"):
                raise Conflict("an invoice is issued after the approval and after the work is marked complete")
            if state == "Completed":
                q.update(state="Issued", invoice_no=store.next_invoice_no(c, ctx.workspace_id), issued_at=now_iso())
                q["invoice_text"] = engine.invoice_text(q)
        if q != before:
            store.put(c, ctx.workspace_id, "quote", q["quote_id"], q)
    return _view(q)


def approve(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return _step(ctx, p, "approve")


def complete(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return _step(ctx, p, "complete")


def invoice(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return _step(ctx, p, "invoice")


# ------------------------------------------------------------------------------------------------ revised offer
def _version_at(q: dict[str, Any], total: int) -> dict[str, Any]:
    """The estimate payload that makes a version of this quote at this total."""
    return {"job_id": q["job_id"], "customer": q["customer"], "valid_until": q["valid_until"],
            "request": [{"item": ln["item"], "quantity": ln["quantity"]} for ln in q["lines"]],
            "pricesheet_version": q["pricesheet_version"], "deposit_minor": q["deposit"]["minor"],
            "deposit_receipt_ref": q["deposit_receipt_ref"] or None, "agreed_total_minor": total}


def _owner_decides(ctx: Context, q: dict[str, Any], offer: int, lines: list[tuple[int, Optional[int]]], data: dict[str, Any]) -> Missing:
    """An offer only the owner can answer: say which lines have no lowest price and put the decision on the owner's list."""
    open_lines = [ln["item"] for ln, (_, floor) in zip(q["lines"], lines) if floor is None]
    data["lines_without_lowest_price"] = open_lines
    missing = Missing("lowest_price", "no lowest price is set for: " + ", ".join(open_lines),
                      "Owner: accept, counter or decline this offer, or set a lowest price on the price sheet")
    ctx.todo(f"quotedesk:offer:{q['quote_id']}", f"Decide on a customer's offer for job {q['job_id']}",
             f"{q['customer']} offers {Money(offer, q['currency']).fmt()} against a quote of {q['total']['display']}. "
             "No lowest price is set for: " + ", ".join(open_lines) + ".",
             "Open the quote", f"/quotedesk/quote?quote_id={q['quote_id']}")
    return missing


def reprice(ctx: Context, p: dict[str, Any]) -> Result:
    """Answer a customer's counter-offer total with arithmetic only. Never goes below a floor; never shows one."""
    q = _own_quote(ctx.db, ctx, p["quote_id"])
    if q["state"] != "Draft":
        raise Conflict("this version was replaced; use the current version" if q["state"] == "Superseded" else
                       "this quote is already approved; a new price needs a change order")
    cur = q["currency"]
    offer = _checked(engine.minor, p["offer_total_minor"], "offer_total_minor")
    if offer <= 0:
        raise InputError("offer_total_minor must be more than zero")
    sheet = store.get(ctx.db, ctx.workspace_id, "pricesheet", q["pricesheet_version"])
    floors = {it["line"]: it["floor_minor"] for it in sheet["items"]} if sheet else {}
    lines = [(engine.quantity_milli(ln["quantity"]), floors.get(ln["pricesheet_line"])) for ln in q["lines"]]
    answer = engine.reprice(q["total"]["minor"], offer, lines, sheet["tax_bp"] if sheet else 0)
    decision = answer["decision"]
    data = {"summary": f"Counter-offer on job {q['job_id']}: {decision}", "decision": decision, "reason": answer["reason"],
            "quote_id": q["quote_id"], "job_id": q["job_id"], "job_key": q["job_key"], "customer": q["customer"],
            "offer_total": _money(offer, cur), "quote_total": q["total"], "agreed_total": None, "counter_total": None,
            "lines_without_lowest_price": [], "next": None}
    missing = []
    if decision == "accept":
        agreed = answer["agreed_total"]
        if agreed < q["total"]["minor"]:
            # the nearest total at or below the offer that an adjustment can give exactly; the lowest total is one such
            agreed = engine.reach(q["subtotal"]["minor"], engine.percent_bp(q["tax_percent"]), agreed)["nearest"][0]
            data["next"] = _version_at(q, agreed)
        data["agreed_total"] = _money(agreed, cur)
    elif decision == "counter":
        data["counter_total"] = _money(answer["counter_total"], cur)
        if answer["counter_total"] < q["total"]["minor"]:
            data["next"] = _version_at(q, answer["counter_total"])
    else:
        missing.append(_owner_decides(ctx, q, offer, lines, data))
    evidence = [Evidence(f"quotedesk:quote/{q['quote_id']}", "computation", version=RULE_VERSION,
                         note="offer compared with the quote total and with the lowest total the owner allows")]
    return Result(NAME, decision, data, RULE_VERSION, evidence=evidence, missing=missing, solved=decision != "owner",
                  sources=[("quotedesk-rules", RULE_VERSION)])


# ------------------------------------------------------------------------------------------------ read back, delete
def list_quotes(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    job_key = engine.norm(p["job_id"]) if p.get("job_id") else None
    rows = store.quotes(ctx.db, ctx.workspace_id, job_key)
    if p.get("state"):
        rows = [q for q in rows if q["state"] == p["state"]]
    return {"count": len(rows), "quotes": [_summary(q) for q in rows]}


def get_quote(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return _view(_own_quote(ctx.db, ctx, p["quote_id"]))


def delete_job(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Delete a job: every version of its quotes and change orders, and every result made for it."""
    ws, job_key = ctx.workspace_id, engine.norm(p["job_id"])
    mine = store.quotes(ctx.db, ws, job_key)
    rows = ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=?", (ws, NAME))
    results = [r["result_id"] for r in rows if (json.loads(r["body_json"]).get("data") or {}).get("job_key") == job_key]
    if not mine and not results:
        raise InputError("no such job in this workspace")
    ctx.kit.lifecycle.purge_items(ws, result_ids=results, record_ids=[q["_record_id"] for q in mine],
                                  refs=[q["quote_id"] for q in mine], drop_reminders=True)
    return {"deleted": True, "job_id": p["job_id"], "versions_deleted": len(mine), "results_deleted": len(results)}


# Type and upper bound of every input, checked at the gateway before the handler (core/kit.check_fields). A name may be
# typed as text or as a number; a percent as a number or as text ("8.25"); a date is checked as a date by the handler.
_ID, _NAME, _DATE, _MINOR = text(200), (text(120), whole(0, 2 ** 53)), text(40), whole(0, 10 ** 15)
_PERCENT, _VERSION = (number(0, 100), text(20)), (text(40), whole(0, 10 ** 9))
FIELDS = {
    ("POST", "/quotedesk/pricesheet"): {"items": items(engine.MAX_ITEMS), "currency": text(8), "tax_percent": _PERCENT,
                                        "effective_from": _DATE, "version": _VERSION},
    ("POST", "/quotedesk/estimate"): {"job_id": _NAME, "customer": _NAME, "request": (text(engine.MAX_TEXT), items(engine.MAX_LINES)),
                                      "valid_until": _DATE, "discount_percent": _PERCENT, "deposit_minor": _MINOR,
                                      "deposit_receipt_ref": _NAME, "agreed_total_minor": _MINOR, "owner_approved": boolean(),
                                      "preview": boolean(), "pricesheet_version": _VERSION},
    ("POST", "/quotedesk/approve"): {"quote_id": _ID, "approved_by": _NAME},
    ("POST", "/quotedesk/complete"): {"quote_id": _ID},
    ("POST", "/quotedesk/invoice"): {"quote_id": _ID},
    ("POST", "/quotedesk/reprice"): {"quote_id": _ID, "offer_total_minor": _MINOR},
    ("GET", "/quotedesk/quotes"): {"job_id": text(120), "state": text(40)},
    ("GET", "/quotedesk/quote"): {"quote_id": _ID},
    ("POST", "/quotedesk/delete"): {"job_id": _NAME},
}


def _ep(method: str, path: str, handler: Callable[[Context, dict[str, Any]], Any], purpose: str, doc: str,
        required: tuple[str, ...] = (), result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc,
                    fields=FIELDS.get((method, path), {}))


PRODUCT = Product(
    name="quotedesk", title="Quote Desk", rule_version="quotedesk-rules-2026.12.1",
    endpoints=[
        _ep("POST", "/quotedesk/pricesheet", save_pricesheet, "save_price_sheet",
            "Save a price sheet version: items with unit prices, tax percent and an effective date", ("items", "currency", "tax_percent", "effective_from")),
        _ep("GET", "/quotedesk/pricesheets", list_pricesheets, "list_price_sheets", "List your saved price sheet versions"),
        _ep("POST", "/quotedesk/estimate", estimate, "prepare_estimate",
            "Price a customer's request from your price sheet; unknown items and quantities come back as questions",
            ("job_id", "customer", "request", "valid_until"), True),
        _ep("POST", "/quotedesk/approve", approve, "record_approval", "Record the customer's approval of a quote", ("quote_id", "approved_by")),
        _ep("POST", "/quotedesk/complete", complete, "mark_complete", "Mark the work of an approved quote complete", ("quote_id",)),
        _ep("POST", "/quotedesk/invoice", invoice, "issue_invoice", "Issue the one invoice of a completed quote", ("quote_id",)),
        _ep("POST", "/quotedesk/reprice", reprice, "answer_counter_offer",
            "Answer a customer's counter-offer total: accept, counter, or hand it to the owner", ("quote_id", "offer_total_minor"), True),
        _ep("GET", "/quotedesk/quotes", list_quotes, "list_quotes", "List your quotes and change orders, optionally for one job"),
        _ep("GET", "/quotedesk/quote", get_quote, "view_quote", "One quote with its lines, text, state and invoice", ("quote_id",)),
        _ep("POST", "/quotedesk/delete", delete_job, "delete_job", "Delete a job with all its quote versions and results", ("job_id",)),
    ],
)
