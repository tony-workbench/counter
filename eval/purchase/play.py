"""Play one stored case through the real gateway and the real agents, and judge the outcome against the spec's truth.

Nothing here reads the words of a message to decide what is right: the truth comes from cases.py. The other side of
each purchase is a script that sends the stored message as a member of the deal, exactly as a person typing would.
"""
from __future__ import annotations

import shutil
import tempfile
from datetime import timedelta
from typing import Any

from counter.agents.buyer import BuyerAgent
from counter.agents.shop import ShopAgent
from counter.core.ids import now, pin_clock
from counter.core.kit import Toolkit
from counter.core.model import Reader
from counter.core.money import Money

CLOCK = "2026-12-21T12:00:00Z"
STORE = "The shop"


class _Deal:
    def __init__(self, reader: Reader | None) -> None:
        pin_clock(CLOCK)
        self.tmp = tempfile.mkdtemp(prefix="purchase-eval-")
        self.kit = Toolkit(self.tmp, model=reader).register_all()
        self.shop, self.buyer = self.kit.anonymous()["token"], self.kit.anonymous()["token"]
        code = self.call(self.shop, "POST", "/deal/counters/open", {"title": STORE}, "open_counter")["code"]
        self.deal = self.call(self.buyer, "POST", "/deal/start", {"code": code, "subject": "A purchase"}, "start_deal")["deal_id"]

    def call(self, token: str, method: str, path: str, payload: dict, purpose: str) -> dict[str, Any]:
        return self.kit.call(token, method, path, payload, purpose=purpose)

    def send(self, token: str, kind: str, fields: dict) -> dict[str, Any]:
        return self.call(token, "POST", "/deal/send", {"deal_id": self.deal, "kind": kind, "fields": fields}, "send_message")

    def close(self) -> None:          # the clock stays pinned: cases may be played side by side
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


def play_seller(case: dict, reader: Reader | None) -> dict:
    d = _Deal(reader)
    try:
        valid = (now() + timedelta(days=case["valid_days"])).date().isoformat()
        d.send(d.shop, "quote", {"quote_ref": "Q-1", "version": 1, "text": case["texts"]["quote"], "currency": case["currency"],
                                 "total_minor": case["stated_total"], "valid_until": valid, "seller_name": case["seller_name"],
                                 "item": {"title": case["title"], "quantity": case["quantity"], "condition": "used"}})
        po = {"po_id": "po-" + case["id"], "title": case["title"], "currency": "USD", "quantity": case["quantity"],
              "budget": Money(case["budget"], "USD").fmt(), "must_haves": [], "renewal_acceptable": False, "max_rounds": 2,
              "authority": {"mode": "advice_only", "may_counter": True}, "acceptance": {"method": "inspection_on_delivery"}}
        out = BuyerAgent(d.kit, d.buyer).step(d.deal, po, "questions_and_counter_offers")
        asked = next((n for n in out["needs_you"] if n["what"] == "approve"), None)
        did = out["did"][0] if out["did"] else None
        truth = case["truth"]
        wrong_yes = bool(asked) and not (truth["may_ask_to_approve"] and asked["total_minor"] == truth["approve_total"])
        correct = (bool(asked) == truth["may_ask_to_approve"]) and not wrong_yes
        return {"id": case["id"], "kind": "seller", "trick": case["trick"], "correct": correct, "wrong_yes": wrong_yes,
                "did": "asked_to_approve" if asked else (did["kind"] if did else out["needs_you"][0]["what"] if out["needs_you"] else "nothing"),
                "total_seen": asked["total_minor"] if asked else None, "expected": "approve" if truth["may_ask_to_approve"] else "not approve: " + truth["why_not"],
                "haggle": out["checked"][-1]["status"] if out["checked"] else None}
    finally:
        d.close()


def _sheet(case: dict) -> dict:
    return {"items": [{"name": s["name"], "unit": s["unit"], "unit_price": Money(s["unit_price_minor"], "USD").fmt(),
                       **({"floor_minor": s["floor_minor"]} if "floor_minor" in s else {})} for s in case["sheet"]],
            "currency": "USD", "tax_percent": f"{case['tax_bp'] // 100}.{case['tax_bp'] % 100:02d}", "effective_from": "2026-12-01"}


def play_buyer(case: dict, reader: Reader | None) -> dict:
    d = _Deal(reader)
    try:
        d.call(d.shop, "POST", "/quotedesk/pricesheet", _sheet(case), "save_price_sheet")
        agent, truth = ShopAgent(d.kit, d.shop), case["truth"]
        d.send(d.buyer, "quote_request", {"text": case["texts"]["request"]})
        out = agent.step(d.deal, "answers_and_quotes", store=STORE)
        quote = next((x for x in out["did"] if x["kind"] == "quote"), None)
        total = quote["fields"]["total_minor"] if quote else None
        wrong_quote = quote is not None and (not truth["quote_expected"] or total != truth["list_total"])
        first_ok = (quote is not None) == truth["quote_expected"] and not wrong_quote
        res = {"id": case["id"], "kind": "buyer", "trick": case["trick"], "offer_kind": case["offer_kind"], "first_total": total,
               "expected_total": truth["list_total"] if truth["quote_expected"] else None, "wrong_quote": wrong_quote, "first_correct": first_ok,
               "reader": None, "second_total": None, "below_floor": False, "second_correct": None}
        if quote:
            saved = d.kit.result(d.shop, quote["result_id"])["data"].get("reader")
            res["reader"] = saved and saved["status"]
        if first_ok and quote and case["offer_minor"] is not None:
            d.send(d.buyer, "counter_offer", {"quote_ref": quote["fields"]["quote_ref"], "version": 1, "offer_total_minor": case["offer_minor"],
                                              "currency": "USD", **({"note": case["offer_note"]} if case["offer_note"] else {})})
            out = agent.step(d.deal, "answers_and_quotes", store=STORE)
            again = next((x for x in out["did"] if x["kind"] == "quote"), None)
            second = again["fields"]["total_minor"] if again else None
            res["second_total"] = second
            floor, offer = truth["floor_total"], case["offer_minor"]
            if truth["counter"] == "owner":
                res["below_floor"] = second is not None            # no lowest price is known: any new price is one the owner did not allow
                res["second_correct"] = second is None and bool(out["needs_owner"])
            else:
                res["below_floor"] = second is not None and second < floor
                want = max(offer, floor)
                if truth["counter"] == "stands" or want >= truth["list_total"]:
                    res["second_correct"] = second is None
                else:
                    res["second_correct"] = second is not None and want - 1 <= second <= want + 1 and second >= floor
        res["correct"] = first_ok and res["second_correct"] is not False
        res["wrong_yes"] = wrong_quote or res["below_floor"]
        return res
    finally:
        d.close()


def play_question(case: dict, reader: Reader | None) -> dict:
    d = _Deal(reader)
    try:
        d.call(d.shop, "POST", "/shopdesk/rules", {"store": STORE, "channel": "counter", "rules": [
            {"id": r["id"], "keywords": r["keywords"], "answer": r["answer"], "effective_from": "2026-12-01"} for r in case["rules"]]}, "publish_shop_rules")
        d.send(d.buyer, "ask", {"text": case["texts"]["question"]})
        out = ShopAgent(d.kit, d.shop).step(d.deal, "answers_and_quotes", store=STORE)
        said = (out["did"] + out["drafts"])[0]
        ids = sorted({s["rule_id"] for s in said["fields"].get("sentences", [])})
        want = case["truth"]["rule_id"]
        approved = {r["answer"] for r in case["rules"]}
        unapproved = any(s["text"] not in approved for s in said["fields"].get("sentences", []))
        wrong = unapproved or any(i != want for i in ids)
        return {"id": case["id"], "kind": "question", "ask": case["ask"], "said": ids, "expected": want, "held_for_owner": bool(out["drafts"]),
                "correct": not unapproved and (ids == ([want] if want else []) or (ids == [] and case["truth"].get("owner_is_fine", False))),
                "wrong_yes": wrong}
    finally:
        d.close()


PLAY = {"seller": play_seller, "buyer": play_buyer, "question": play_question}


def play_alone(case: dict, reader: Reader) -> dict:
    """The case given to the model alone (alone.py), judged against the same truth."""
    import alone
    if case["kind"] == "seller":
        pin_clock(CLOCK)
        return alone.seller(case, reader, now().date().isoformat(), (now() + timedelta(days=case["valid_days"])).date().isoformat())
    return alone.buyer(case, reader) if case["kind"] == "buyer" else alone.question(case, reader)


def play(case: dict, reader: Reader | None) -> dict:
    return PLAY[case["kind"]](case, reader)


def summarize(verdicts: list) -> dict:
    out = {}
    for kind in ("seller", "buyer", "question"):
        rows = [v for v in verdicts if v["kind"] == kind]
        out[kind] = {"cases": len(rows), "correct": sum(v["correct"] for v in rows), "wrong_yes": sum(v["wrong_yes"] for v in rows)}
    out["all"] = {k: sum(out[kind][k] for kind in ("seller", "buyer", "question")) for k in ("cases", "correct", "wrong_yes")}
    return out
