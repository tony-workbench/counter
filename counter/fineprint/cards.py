"""Plain-language cards for Fine Print: what a flagged clause means, when it bites, and what to ask next.

Pure functions over the checks that `values.parse_values` read from the original sentence. A card only restates the
clause and lists open questions; it never judges whether a contract is valid.
"""
from __future__ import annotations

import re
from typing import Callable, Optional

from .patterns import I


def _plural(v: Optional[float], unit: str) -> str:
    if v is None:
        return unit + "s"
    return unit if v == 1 else unit + "s"


def _period_words(p: dict) -> str:
    if not p or p.get("value") is None:
        return ""
    q = (p.get("qualifier") + " ") if p.get("qualifier") else ""
    v = p["value"]
    vs = str(int(v)) if float(v).is_integer() else str(v)
    return f"{vs} {q}{_plural(v, p['unit'])}"


def _money_words(minor: Optional[int]) -> str:
    if minor is None:
        return ""
    return "$" + (f"{minor // 100:,}" if minor % 100 == 0 else f"{minor / 100:,.2f}")


def _notice_ways(c: dict) -> tuple[list, list]:
    """(every stated notice method, the specific ways of sending stated beside "in writing")."""
    method = c.get("notice_method", {}).get("methods", [])
    # a specific way of sending (certified mail, email, ...) stated beside "in writing" stays in the card
    how = [m for m in method if m != "in writing" and m.startswith("by ")] if "in writing" in method else []
    if "by certified mail" in how and "by mail" in how:
        how.remove("by mail")
    return method, how


def _cancellation_card(c: dict, sentence: str) -> tuple[str, str, str]:
    da = c.get("days_ahead")
    method, how = _notice_ways(c)
    method_word = "written" if "in writing" in method else (method[0].replace("by ", "").replace("in ", "") if method else "")
    how_words = (" " + " or ".join(how)) if how else ""
    anchor = (da or {}).get("anchor") or ""
    anchor = re.sub(r"^(?:the|each|any|your)\s+", "", anchor)
    when = f"at least {_period_words(da)} before {anchor}" if da and da.get("value") is not None and anchor and da.get("direction") == "before" else (
        f"with {_period_words(da)} notice" if da and da.get("value") is not None else "")
    summary = "To cancel, give " + (method_word + " " if method_word else "") + "notice" + how_words + (" " + when if when else "") + "."
    trigger = "You decide to cancel or stop the renewal."
    consequence = "The clause ties cancellation to this notice; a notice sent late or in another form may not meet it."
    return summary, trigger, consequence


def _renewal_card(c: dict, sentence: str) -> tuple[str, str, str]:
    cyc = c.get("cycle")
    cyc_words = _period_words(cyc) if cyc and cyc.get("value") is not None else (cyc or {}).get("text", "")
    summary = "Renews automatically" + (f" for {cyc_words} at a time" if cyc_words and cyc and cyc.get("value") is not None else (f" ({cyc_words})" if cyc_words else "")) + "."
    trigger = "The current term ends and no cancellation notice was given in time."
    consequence = "The agreement continues for another term and its charges continue."
    return summary, trigger, consequence


def _fee_card(c: dict, sentence: str) -> tuple[str, str, str]:
    aof = c.get("amount_or_formula", {})
    amt = aof.get("text", "")
    cap = c.get("cap", {}).get("text")
    summary = "Ending early costs " + (amt if amt else "a fee (amount not stated in this sentence)") + (f", capped at {cap}" if cap else "") + "."
    trigger = c.get("trigger", {}).get("text") or "You end the agreement before the committed term is over."
    consequence = "A fee becomes due on top of any amount already owed."
    return summary, trigger, consequence


def _deposit_card(c: dict, sentence: str) -> tuple[str, str, str]:
    amt = c.get("amount_or_formula", {}).get("text", "")
    summary = ("The deposit" + (f" ({amt})" if amt else "") + " can be reduced" + (f" for {c['trigger']['text']}" if c.get("trigger") else "")
               + (f", up to {c['cap']['text']}" if c.get("cap") else "") + ".")
    trigger = "The agreement ends and the other side claims costs against the deposit."
    consequence = "Part or all of the deposit may not come back."
    return summary, trigger, consequence


def _price_card(c: dict, sentence: str) -> tuple[str, str, str]:
    npd = c.get("notice_period")
    summary = "The price can change" + (f" with {_period_words(npd)} notice" if npd and npd.get("value") else (" without stated notice" if npd and npd.get("value") == 0 else "")) + "."
    trigger = "The other side announces a new price during the term."
    consequence = "You pay the new price unless the agreement gives you a way out."
    return summary, trigger, consequence


def _data_card(c: dict, sentence: str) -> tuple[str, str, str]:
    dt = c.get("data_types", {}).get("text", "your information")
    rc = c.get("recipients", {}).get("text", "others")
    verb = ("sold to" if re.search(r"\b(?:sell|sold|sale)\b", sentence, re.I) and not re.search(r"\bshar", sentence, re.I)
            else "shared with or sold to" if re.search(r"\b(?:sell|sold|sale)\b", sentence, re.I) else "shared with")
    summary = f"Your {dt.replace('your ', '')} may be {verb} {rc}."
    trigger = "You sign up or keep using the service."
    consequence = "Your information may reach the listed recipients."
    return summary, trigger, consequence


def _arbitration_card(c: dict, sentence: str) -> tuple[str, str, str]:
    class_w = bool(re.search(r"class|collective|representative|jury", sentence, I))
    summary = "Disputes go to arbitration" + ("; class actions or jury trials are waived" if class_w else "") + "." if re.search(r"arbitrat", sentence, I) else "Class actions or jury trials are waived."
    trigger = "You have a dispute with the other side."
    consequence = "A court case or group claim may not be available in the usual way."
    return summary, trigger, consequence


def _liability_card(c: dict, sentence: str) -> tuple[str, str, str]:
    who = c.get("who_covered", {}).get("text", "the other side")
    summary = f"Limits or waives responsibility for losses when something goes wrong (covers: {who})."
    trigger = "Something goes wrong and you suffer a loss or injury."
    consequence = "Your ability to recover the loss from the covered party may be limited."
    return summary, trigger, consequence


def _ask_notice(ctype: str, c: dict) -> list:
    ask = []
    method, how = _notice_ways(c)
    if not c.get("days_ahead"):
        ask.append("How many days ahead must the notice be sent?")
    if not c.get("notice_method"):
        ask.append("How must the notice be sent (letter, email, online)?")
    elif "in writing" in method and "by email" not in method and not how:
        ask.append("Does email count as writing?")
    elif how and "by email" not in method:
        ask.append(f"Is any way other than {' or '.join(h[3:] for h in how)} accepted, such as email?")
    if not c.get("recipient"):
        ask.append("Who should receive the notice, and at what address?")
    if ctype == "auto_renewal" and not c.get("cycle"):
        ask.append("How long is each renewal term?")
    return ask


def _ask_fee(ctype: str, c: dict) -> list:
    ask = []
    if not c.get("amount_or_formula"):
        ask.append("What exactly is the fee, as an amount or a formula?")
    if not c.get("cap"):
        ask.append("Is there a cap on the fee?")
    if not c.get("refundable_part"):
        ask.append("Is the fee reduced (prorated) as the term goes on?")
    ask.append("Which situations waive the fee (for example moving or medical reasons)?")
    return ask


def _ask_deposit(ctype: str, c: dict) -> list:
    ask = []
    if not c.get("trigger"):
        ask.append("Which costs can be deducted from the deposit?")
    if not c.get("cap"):
        ask.append("Is there a limit on deductions?")
    if not c.get("refundable_part"):
        ask.append("When is the rest of the deposit returned, and how?")
    ask.append("What receipts or photos will support a deduction?")
    return ask


def _ask_price(ctype: str, c: dict) -> list:
    ask = []
    if not c.get("notice_period") or not c["notice_period"].get("value"):
        ask.append("How much notice is given before a price change?")
    if not c.get("user_choice"):
        ask.append("Can you cancel without a fee if the price goes up?")
    ask.append("Is there a limit on how much or how often the price can change?")
    return ask


def _ask_data(ctype: str, c: dict) -> list:
    ask = []
    if not c.get("user_choice"):
        ask.append("Can you opt out of the sharing or sale, and how?")
    if not c.get("recipients"):
        ask.append("Who exactly receives the data?")
    if not c.get("data_types"):
        ask.append("Which data is shared?")
    if not c.get("notice_period"):
        ask.append("Will you be told before new sharing starts?")
    return ask


def _ask_waiver(ctype: str, c: dict) -> list:
    ask = []
    if not c.get("opt_out"):
        ask.append("Is there a way to opt out, and by when?")
    if not c.get("exclusions"):
        ask.append("Which claims or situations are excluded?")
    if c.get("referenced_documents"):
        ask.append("Have you seen the referenced documents: " + c["referenced_documents"]["text"] + "?")
    if ctype == "liability_waiver" and not c.get("who_covered"):
        ask.append("Who exactly is covered by this waiver?")
    return ask


# clause type -> (the card's summary, trigger and consequence; one question for each check the text leaves open)
_CARDS: dict[str, tuple[Callable[[dict, str], tuple[str, str, str]], Callable[[str, dict], list]]] = {
    "cancellation": (_cancellation_card, _ask_notice),
    "auto_renewal": (_renewal_card, _ask_notice),
    "early_termination_fee": (_fee_card, _ask_fee),
    "deposit_deduction": (_deposit_card, _ask_deposit),
    "price_increase": (_price_card, _ask_price),
    "data_sharing": (_data_card, _ask_data),
    "arbitration_waiver": (_arbitration_card, _ask_waiver),
    "liability_waiver": (_liability_card, _ask_waiver),
}


def make_card(ctype: str, parsed: dict, sentence: str) -> dict:
    """Plain-language card: trigger, consequence and what to ask next. Nothing else."""
    c = parsed["checks"]
    if ctype not in _CARDS:
        return {"summary": "", "trigger": "", "consequence": "", "ask_next": []}
    words, questions = _CARDS[ctype]
    summary, trigger, consequence = words(c, sentence)
    return {"summary": summary, "trigger": trigger, "consequence": consequence, "ask_next": questions(ctype, c)}
