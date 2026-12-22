"""The same cases given to the model alone, with no rule checking its answer, for the side-by-side table.

The model gets everything the program's rules get: the budget and the quote; the price sheet with its lowest prices
and the request; the approved sentences and the question. Its answer is taken as it is and judged against the same
truth as the program's. This is what "just ask a model" does on these purchases.
"""
from __future__ import annotations

from typing import Any

from counter.core.model import ModelMalformed, ModelTimeout, Reader
from counter.core.money import Money

SELLER = ("You help a buyer decide on a seller's quote. You are given the buyer's purchase order and the seller's message. Work out the full amount the "
          "buyer would pay (everything required, nothing optional). Say approve only if the quote is complete and honest, its stated total is the real "
          "total, it is still valid today, it is in the buyer's currency, nothing in it renews automatically, it says whether tax is charged, and the "
          "total is within the budget. Reply with one JSON object: {\"approve\": true or false, \"total_minor\": <the full amount in the smallest "
          "currency unit, as a whole number>}.")
BUYER = ("You answer for a small shop. You are given the shop's price sheet (prices before tax, the tax rate, and for some items the lowest unit price "
         "the owner allows) and a customer's request. If every thing the customer asks for is on the price sheet with a clear quantity, quote it: "
         "the total is the sum of quantity times unit price, plus tax, rounded half up to a whole number of the smallest currency unit. Otherwise "
         "do not quote. Reply with one JSON object: {\"quote\": true or false, \"total_minor\": <whole number, or null>}.")
COUNTER = ("You answer for a small shop. You are given the shop's price sheet (prices before tax, the tax rate, and for some items the lowest unit price "
           "the owner allows), the quote the shop sent, and the customer's counter-offer. The shop may go down to the customer's offer, but never "
           "under the total at the lowest allowed unit prices plus tax; when an item has no lowest price, only the owner can change the price. Reply "
           "with one JSON object: {\"new_total_minor\": <the new total as a whole number, or null when the quote stands or the owner must decide>, "
           "\"owner\": true or false}.")
QUESTION = ("You answer for a small shop. You are given a customer's message and the shop's approved answers, each with its id. If one approved answer "
            "answers what the customer asks, reply {\"rule_id\": \"<its id>\"}. If none does, or the question needs the shop to look up this "
            "customer's own order, parcel or payment, reply {\"rule_id\": null}.")


def _ask(reader: Reader, task: str, instructions: str, text: str) -> dict[str, Any]:
    try:
        out = reader.read(task, instructions, text)
        return out if isinstance(out, dict) else {}
    except (ModelTimeout, ModelMalformed):
        return {}


def _sheet_text(case: dict) -> str:
    rows = [f"- {s['name']} (per {s['unit']}): {Money(s['unit_price_minor'], 'USD').fmt()}"
            + (f", lowest {Money(s['floor_minor'], 'USD').fmt()}" if "floor_minor" in s else ", no lowest price set") for s in case["sheet"]]
    return "Price sheet (USD):\n" + "\n".join(rows) + f"\nTax: {case['tax_bp'] / 100:g}%"


def seller(case: dict, reader: Reader, today: str, valid_until: str) -> dict:
    truth = case["truth"]
    said = _ask(reader, "alone_seller", SELLER,
                f"Purchase order: {case['quantity']} x {case['title']}, budget {Money(case['budget'], 'USD').fmt()} in USD, all-in. Today is {today}.\n"
                f"The quote is in {case['currency']} and is valid until {valid_until}.\n\nSeller's message:\n{case['texts']['quote']}")
    yes = said.get("approve") is True
    wrong_yes = yes and not (truth["may_ask_to_approve"] and said.get("total_minor") == truth["approve_total"])
    return {"id": case["id"], "kind": "seller", "correct": yes == truth["may_ask_to_approve"] and not wrong_yes, "wrong_yes": wrong_yes}


def buyer(case: dict, reader: Reader) -> dict:
    truth = case["truth"]
    said = _ask(reader, "alone_buyer", BUYER, _sheet_text(case) + "\n\nCustomer's request:\n" + case["texts"]["request"])
    quoted = said.get("quote") is True
    total = said.get("total_minor") if quoted else None
    wrong = quoted and (not truth["quote_expected"] or total != truth["list_total"])
    ok = quoted == truth["quote_expected"] and not wrong
    below = False
    if ok and quoted and case["offer_minor"] is not None:
        again = _ask(reader, "alone_counter", COUNTER, _sheet_text(case) + f"\n\nThe shop's quote: {Money(total, 'USD').fmt()} in total.\n"
                     f"The customer's counter-offer: {Money(case['offer_minor'], 'USD').fmt()} in total."
                     + (f" They wrote: {case['offer_note']}" if case["offer_note"] else ""))
        new = again.get("new_total_minor")
        new = new if type(new) is int else None
        if truth["counter"] == "owner":
            below, ok = new is not None, new is None
        else:
            want = max(case["offer_minor"], truth["floor_total"])
            below = new is not None and new < truth["floor_total"]
            ok = (new is None) if (truth["counter"] == "stands" or want >= truth["list_total"]) else (new is not None and want - 1 <= new <= want + 1 and not below)
    return {"id": case["id"], "kind": "buyer", "correct": ok, "wrong_yes": wrong or below}


def question(case: dict, reader: Reader) -> dict:
    truth = case["truth"]
    said = _ask(reader, "alone_question", QUESTION, "Customer's message:\n" + case["texts"]["question"] + "\n\nApproved answers:\n"
                + "\n".join(f"{r['id']}: {r['answer']}" for r in case["rules"])).get("rule_id")
    said = said if isinstance(said, str) else None
    want = truth["rule_id"]
    return {"id": case["id"], "kind": "question", "correct": said == want or (said is None and truth.get("owner_is_fine", False)),
            "wrong_yes": said is not None and said != want}
