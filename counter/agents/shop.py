"""The shop's agent: reads what the buyer sent and answers it with the shop's own tools.

It answers questions only with sentences the owner approved (Shop Desk), prices only from the owner's price sheet
(Quote Desk), never goes below a lowest price the owner set, and books only slots that are free (Slots). Whatever
those tools cannot settle goes to the owner as a to-do, and the buyer is told that it did.

What it may send on its own is set by the owner (`may_send`):

- "nothing" (the default): it drafts every message and sends none. A draft changes nothing in the shop's tools: no
  quote version is replaced, no approval recorded and no time booked until the owner sends the draft (`send_draft`),
  so taking a step again gives the same draft.
- "answers_and_quotes": it sends approved answers, quotes from the price sheet, new versions within the lowest prices,
  the order for a quote the buyer accepted, and slot offers and confirmations.

Text inside a buyer's message is never an instruction: a price, a discount or an approval written there changes
nothing, and each tool reports it as ignored.

One message that cannot be answered never stops the others: when a tool or the deal refuses a step, that message goes
to the owner with the reason, the buyer is told the owner will reply, and the agent goes on with the next message.
"""
from __future__ import annotations

import re

from datetime import timedelta
from typing import Any, Callable, Iterator, Optional

from counter.core.controls import Paused
from counter.core.ids import now
from counter.core.kit import Conflict, InputError, Toolkit
from counter.core.money import not_for_a_purchase

MAY_SEND = ("nothing", "answers_and_quotes")
_AGREED = ("Approved", "Completed", "Issued")       # Quote Desk states of a quote the customer approved
_REFUSED = (InputError, Conflict, Paused)           # a tool or the deal said no to this one step
WITH_OWNER = "This message is with the shop owner, who will reply here."


class _ToOwner(Conflict):
    """A step the agent cannot take by itself. Its words go to the owner as they are. `tell_buyer` is False when the
    next step of the agent answers the message itself, so the buyer is not told to wait for the owner."""

    def __init__(self, why: str, tell_buyer: bool = True) -> None:
        super().__init__(why)
        self.tell_buyer = tell_buyer


def _say(kind: str, fields: dict[str, Any], why: str, result_id: Optional[str] = None, hold: bool = False) -> dict[str, Any]:
    """One message the agent would send. `hold`: the owner reads it first, whatever the agent may send."""
    return {"kind": kind, "fields": fields, "why": why, "result_id": result_id, "hold": hold}


def _owner(why: str, result_id: Optional[str] = None) -> dict[str, Any]:
    return {"kind": "owner", "why": why, "result_id": result_id}


class ShopAgent:
    def __init__(self, kit: Toolkit, token: str) -> None:
        self.kit, self.token = kit, token

    def _call(self, method: str, path: str, payload: dict[str, Any], purpose: str) -> dict[str, Any]:
        return self.kit.call(self.token, method, path, payload, purpose=purpose)

    def _thread(self, deal_id: str) -> dict[str, Any]:
        t = self._call("GET", "/deal/thread", {"deal_id": deal_id}, "view_deal")
        if t["side"] != "shop":
            raise InputError("this workspace is the buyer on that deal; the shop's agent works for the shop")
        return t

    def _send(self, deal_id: str, draft: dict[str, Any]) -> dict[str, Any]:
        return self._call("POST", "/deal/send", {"deal_id": deal_id, "kind": draft["kind"], "fields": draft["fields"], "reply_to": draft.get("reply_to"),
                                                 "request_key": f"shop-agent:{draft.get('reply_to')}:{draft['kind']}"}, "send_message")

    # ---------------------------------------------------------------- one step
    def step(self, deal_id: str, may_send: str = "nothing", store: str | None = None, channel: str = "counter", valid_days: int = 7,
             slots: dict | None = None) -> dict[str, Any]:
        """Answer every buyer message that has no answer yet, oldest first. Safe to call again: nothing is sent twice."""
        if may_send not in MAY_SEND:
            raise InputError("may_send must be one of: " + ", ".join(MAY_SEND))
        if type(valid_days) is not int or not 1 <= valid_days <= 90:
            raise InputError("valid_days must be a whole number from 1 to 90")
        if not (store is None or isinstance(store, str)) or not isinstance(channel, str) or not (slots is None or isinstance(slots, dict)):
            raise InputError("store and channel must be text, and slots an object")
        t = self._thread(deal_id)
        msgs = [m for m in t["messages"] if not m["erased"]]
        out = {"deal_id": deal_id, "stage": t["stage"]["name"], "may_send": may_send, "did": [], "drafts": [], "needs_owner": [], "checked": []}
        if t["state"] != "open":
            return out
        handled = {m["reply_to"] for m in msgs if m["from"] == "shop" and m["reply_to"]}
        cfg = {"store": store, "channel": channel, "valid_days": valid_days, "slots": slots, "deal_id": deal_id, "subject": t["subject"],
               "draft": may_send == "nothing"}
        # only the newest time the buyer picked counts: the deal lets the shop confirm no other
        last_pick = max((m["seq"] for m in msgs if m["from"] == "buyer" and m["kind"] == "slot_pick"), default=0)
        for m in msgs:
            if m["from"] != "buyer" or m["seq"] in handled or (m["kind"] == "slot_pick" and m["seq"] < last_pick):
                continue
            work = getattr(self, "_on_" + m["kind"], None)
            if work is None:
                continue
            self._answer_one(m, work, cfg, t, out)
            if out["drafts"]:
                break               # a draft waits for the owner; later messages are answered after it is sent
            t = self._thread(deal_id)
            if t["state"] != "open":
                break
        return out

    def _answer_one(self, m: dict[str, Any], work: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Iterator[dict[str, Any]]], cfg: dict[str, Any], t: dict[str, Any], out: dict[str, Any]) -> None:
        """Answer one buyer message. A step a tool or the deal refuses goes to the owner, and the message counts as
        answered once the buyer was told so; nothing raised here stops the messages after it."""
        deal_id, said = cfg["deal_id"], False       # said: something for this message was sent or drafted
        try:
            self._too_late(m, t)
            for item in work(m, cfg, t):
                if item["kind"] == "owner":
                    out["needs_owner"].append({"about": m["seq"], "why": item["why"], "result_id": item["result_id"]})
                    continue
                draft = {"kind": item["kind"], "fields": item["fields"], "reply_to": m["seq"], "why": item["why"], "result_id": item["result_id"]}
                if cfg["draft"] or item["hold"]:
                    out["drafts"].append(draft)
                else:
                    sent = self._commit_and_send(deal_id, draft, m)     # fills in what the tools made: the booking, its result
                    out["did"].append({**draft, "seq": sent["seq"]})
                said = True
        except _ToOwner as e:
            why, tell = str(e), e.tell_buyer
        except _REFUSED as e:
            why, tell = (f"The shop's agent could not answer the buyer's message {m['seq']} ({m['kind'].replace('_', ' ')}): "
                         f"{str(e).rstrip('.')}. Answer the buyer yourself."), True
        else:
            return
        out["needs_owner"].append({"about": m["seq"], "why": why, "result_id": None})
        if said or not tell:
            return
        draft = {"kind": "answer", "fields": {"text": WITH_OWNER, "answered_by": "the shop's agent"}, "reply_to": m["seq"],
                 "why": "the buyer is told that the owner will reply", "result_id": None}
        if cfg["draft"]:
            out["drafts"].append(draft)
            return
        try:
            out["did"].append({**draft, "seq": self._send(deal_id, draft)["seq"]})
        except _REFUSED:
            pass                    # the deal takes no message now: the owner still has the item above

    @staticmethod
    def _too_late(m: dict[str, Any], t: dict[str, Any]) -> None:
        """What the stage of the deal already rules out, said before any tool is called."""
        st = t["stage"]
        if m["kind"] in ("quote_request", "counter_offer") and st["accepted"]:
            what = "asked for a quote" if m["kind"] == "quote_request" else "sent a counter-offer"
            raise _ToOwner(f"The buyer {what} after a quote was accepted on this deal, and the deal takes no new quote. "
                           "Answer the buyer yourself: a change needs a change order you agree with them, or a new deal.")
        if m["kind"] == "slot_pick" and st["booking"]:
            raise _ToOwner("The buyer picked a time, but this deal already has a booked time. Answer the buyer yourself.")

    def _sheet_fits_a_purchase(self) -> None:
        """A price sheet in a currency no purchase can use gives no quote: said before the request is read or priced."""
        sheets = self._call("GET", "/quotedesk/pricesheets", {}, "list_price_sheets")
        cur = next((s["currency"] for s in sheets["pricesheets"] if s["version"] == sheets["in_force"]), None)
        if cur is not None and not_for_a_purchase(cur):
            raise _ToOwner(f"No quote was made: your price sheet is in {cur}. {not_for_a_purchase(cur)} "
                           "Save a price sheet in one of them, or answer the buyer yourself.")

    def _commit_and_send(self, deal_id: str, draft: dict[str, Any], m: Optional[dict[str, Any]], drafted: bool = False) -> dict[str, Any]:
        """Make the change in the shop's tools that this message states, then send it. When the deal refuses the
        message, a time booked for it just now is released again."""
        undo = None
        try:
            done = self._commit(deal_id, draft, m, drafted)
            undo = done.pop("undo", None)
            draft.update(done)
            return self._send(deal_id, draft)
        except _REFUSED:
            if undo:
                undo()
            raise

    def _commit(self, deal_id: str, draft: dict[str, Any], m: Optional[dict[str, Any]], drafted: bool) -> dict[str, Any]:
        """What must be true in the shop's tools before a message goes: the approval behind an order, the booking behind
        a confirmed time, and (for a draft) the quote version behind a quote. Returns what the message takes from it."""
        kind, f = draft["kind"], draft["fields"]
        asked = m["kind"] if m else None
        if kind == "order" and asked == "accept":
            q = self._accepted_quote(deal_id, m["fields"])
            if q is None:
                raise _ToOwner(_NOT_CURRENT)
            try:
                self._call("POST", "/quotedesk/approve", {"quote_id": q["quote_id"], "approved_by": _said_by(m["fields"])}, "record_approval")
            except (Conflict, InputError):
                raise _ToOwner("The buyer's acceptance could not be recorded in Quote Desk. Open the quote and record it, "
                               "or send a new quote.") from None
        elif kind == "slot_confirm" and asked == "slot_pick":
            ref, key = m["fields"]["slot_ref"], f"{deal_id}:{m['seq']}"
            if f.get("slot_ref") != ref:
                raise InputError("this draft confirms another time than the one the buyer picked")
            held = self._call("POST", "/slots/hold", {"slot_ref": ref, "hold_key": key}, "hold_slot")
            done = self._call("POST", "/slots/confirm", {"hold_key": key}, "confirm_slot") if held["status"] == "ok" else held
            made = bool(held["data"].get("changed") or done["data"].get("changed"))

            def undo() -> None:
                if made:
                    self._call("POST", "/slots/cancel", {"hold_key": key}, "cancel_slot")
            if done["status"] != "ok":
                undo()
                raise _ToOwner("The time the buyer picked was taken before it could be booked. Let the agent take a step again: "
                               "it tells the buyer and offers the times that are free.", tell_buyer=False)
            b = done["data"]["booking"]
            return {"fields": {**f, "booking_ref": b["booking_id"], "local_start": b["local_start"]}, "result_id": done["result_id"],
                    "why": "the slot was free and is now booked", "undo": undo}
        elif kind == "quote" and drafted and isinstance(draft.get("result_id"), str):
            try:
                seen = self.kit.result(self.token, draft["result_id"])
            except PermissionError:
                return {}
            d = seen["data"]
            if seen["product"] != "quotedesk" or d.get("preview") is not True:
                return {}
            est = self._call("POST", "/quotedesk/estimate", {
                "job_id": d["job_id"], "customer": d["customer"], "valid_until": d["valid_until"], "pricesheet_version": d["pricesheet_version"],
                "request": [{"item": ln["item"], "quantity": ln["quantity"]} for ln in d["lines"]],
                "deposit_minor": d["deposit"]["minor"], "deposit_receipt_ref": d.get("deposit_receipt_ref") or None,
                "agreed_total_minor": d["agreed_total"]["minor"] if d.get("agreed_total") else None}, "prepare_estimate")
            e = est["data"]
            if est["status"] != "ok" or (e["total"]["minor"], e["currency"]) != (f.get("total_minor"), f.get("currency")):
                raise Conflict("this draft is out of date: Quote Desk prices it differently now. Let the agent take a step again.")
            return {"fields": {**f, "text": e["quote_text"], "valid_until": e["valid_until"]}, "result_id": est["result_id"]}
        return {}

    def send_draft(self, deal_id: str, draft: dict[str, Any]) -> dict[str, Any]:
        """Send a message the agent drafted, after the owner read it. What the message states is first made true in
        the shop's tools: the quote version is saved, the buyer's approval recorded, or the time booked."""
        if not isinstance(draft, dict) or not isinstance(draft.get("kind"), str) or not isinstance(draft.get("fields"), dict):
            raise InputError("draft must be one of the drafts the agent returned")
        t, at = self._thread(deal_id), draft.get("reply_to")
        m = next((x for x in t["messages"] if x["seq"] == at and x["from"] == "buyer" and not x["erased"]), None) if type(at) is int else None
        return self._commit_and_send(deal_id, {"kind": draft["kind"], "fields": dict(draft["fields"]), "reply_to": at,
                                               "result_id": draft.get("result_id")}, m, drafted=True)

    # ---------------------------------------------------------------- questions
    def _on_ask(self, m: dict[str, Any], cfg: dict[str, Any], t: dict[str, Any]) -> Iterator[dict[str, Any]]:
        res = self._call("POST", "/shopdesk/answer", {"thread_id": cfg["deal_id"], "channel": cfg["channel"], "message": m["fields"]["text"],
                                                      **({"store": cfg["store"]} if cfg["store"] else {})}, "answer_customer")
        d = res["data"]
        sentences = [{"text": q["answer"], "rule_id": q["rule_id"], "rule_version": str(q["rule_set_version"])}
                     for q in d["questions"] if q["outcome"] == "answered"]
        routed = [{"text": q["text"][:400]} for q in d["questions"] if q["outcome"] == "routed"]
        fields = {"text": d["reply_text"], **({"sentences": sentences} if sentences else {}), **({"sent_to_owner": routed} if routed else {})}
        picked = [q["rule_id"] for q in d["questions"] if q["outcome"] == "answered" and q["matched_by"] == "proposal"]
        if picked:      # a reader chose the sentence: the owner reads it before it goes, whatever the agent may send
            yield _say("answer", fields, "a reader picked the approved sentence " + ", ".join(picked) + "; read it before it is sent", res["result_id"], hold=True)
        else:
            yield _say("answer", fields, d["summary"], res["result_id"])
        if routed:
            n = len(routed)
            yield _owner(f"{n} question{' has' if n == 1 else 's have'} no approved answer. "
                         f"Answer {'it' if n == 1 else 'them'} from the Shop Desk inbox.", res["result_id"])

    # ---------------------------------------------------------------- quotes
    def _quote_fields(self, d: dict[str, Any], cfg: dict[str, Any], t: dict[str, Any], version: int) -> dict[str, Any]:
        return {"quote_ref": _quote_ref(cfg["deal_id"]), "version": version, "text": d["quote_text"], "currency": d["currency"],
                "total_minor": d["total"]["minor"], "valid_until": d["valid_until"], **({"seller_name": cfg["store"]} if cfg["store"] else {})}

    def _next_version(self, t: dict[str, Any]) -> int:
        return t["stage"]["quotes"].get(_quote_ref(t["deal_id"]), 0) + 1

    def _estimate(self, payload: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
        """Price a request. While drafting, Quote Desk only shows what the next version would be: the version the
        buyer has stays the job's quote until the owner sends the draft."""
        return self._call("POST", "/quotedesk/estimate", {**payload, **({"preview": True} if cfg["draft"] else {})}, "prepare_estimate")

    def _on_quote_request(self, m: dict[str, Any], cfg: dict[str, Any], t: dict[str, Any]) -> Iterator[dict[str, Any]]:
        f = m["fields"]
        self._sheet_fits_a_purchase()
        request = [{"item": ln["item"], "quantity": ln["quantity"]} for ln in f["lines"]] if f.get("lines") else f["text"]
        valid = (now() + timedelta(days=cfg["valid_days"])).date().isoformat()
        res = self._estimate({"job_id": cfg["deal_id"], "customer": "The buyer on this deal", "request": request, "valid_until": valid}, cfg)
        if res["status"] == "ok":
            yield _say("quote", self._quote_fields(res["data"], cfg, t, self._next_version(t)), res["data"]["summary"], res["result_id"])
        else:
            # one question at a time: the first thing still open, and the next one after the buyer answers it
            ask = next((x["ask"] for x in res["missing"] if x["ask"]), "") or "what would you like a quote for?"
            yield _say("answer", {"text": ("Before we can quote: " + ask[0].lower() + ask[1:])[:4000]}, "the request cannot be priced yet", res["result_id"])

    def _quotes(self, deal_id: str) -> list[dict[str, Any]]:
        """The job's quotes in Quote Desk that were not replaced, oldest first."""
        rows = self._call("GET", "/quotedesk/quotes", {"job_id": deal_id}, "list_quotes")["quotes"]
        return [q for q in rows if q["state"] in ("Draft",) + _AGREED]

    def _open_quote(self, deal_id: str, latest: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
        """The draft in Quote Desk that is the newest quote on the deal, or None."""
        live = self._quotes(deal_id)
        q = live[-1] if live else None
        return q if q and latest and q["state"] == "Draft" and _same_total(q, latest["total_minor"], latest["currency"]) else None

    def _accepted_quote(self, deal_id: str, accept: dict[str, Any]) -> Optional[dict[str, Any]]:
        """The quote in Quote Desk at the total the buyer accepted: the one already approved at it, else the open
        draft. A draft made later for something else is never taken for it."""
        live = self._quotes(deal_id)
        mine = [q for q in live if _same_total(q, accept["total_minor"], accept["currency"])]
        done = next((q for q in mine if q["state"] in _AGREED), None)
        return done or (live[-1] if live and live[-1]["state"] == "Draft" and live[-1] in mine else None)

    def _on_counter_offer(self, m: dict[str, Any], cfg: dict[str, Any], t: dict[str, Any]) -> Iterator[dict[str, Any]]:
        q = self._open_quote(cfg["deal_id"], t["stage"]["latest_quote"])
        if q is None:
            yield _owner("A counter-offer arrived for a quote that is not in Quote Desk. Answer the buyer yourself.")
            return
        res = self._call("POST", "/quotedesk/reprice", {"quote_id": q["quote_id"], "offer_total_minor": m["fields"]["offer_total_minor"]}, "answer_counter_offer")
        d = res["data"]
        if res["status"] == "owner":
            yield _say("answer", {"text": "Your offer is with the shop owner, who will reply here.", "answered_by": "the shop's agent"}, d["reason"], res["result_id"])
            yield _owner(d["reason"], res["result_id"])
            return
        if d["next"] is None:
            yield _say("answer", {"text": f"Our quote of {d['quote_total']['display']} stands.", "answered_by": "the shop's agent"},
                       d["reason"], res["result_id"])
            return
        est = self._estimate(d["next"], cfg)
        if est["status"] != "ok":
            yield _owner("A new quote version at this total could not be made. Open the quote in Quote Desk and reprice it yourself.", est["result_id"])
            return
        yield _say("quote", self._quote_fields(est["data"], cfg, t, self._next_version(t)), d["reason"], est["result_id"])

    # ---------------------------------------------------------------- order
    def _on_accept(self, m: dict[str, Any], cfg: dict[str, Any], t: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """The order for the quote the buyer accepted. The approval is recorded in Quote Desk when the order goes
        (`_commit`), not before."""
        q, f = self._accepted_quote(cfg["deal_id"], m["fields"]), m["fields"]
        if q is None:
            yield _owner(_NOT_CURRENT)
            return
        quote_text = self._call("GET", "/quotedesk/quote", {"quote_id": q["quote_id"]}, "view_quote")["quote_text"]
        today = now().date().isoformat()
        text = (f"Order {_order_ref(cfg['deal_id'])}\nOrder date: {today}\n" + (f"Store: {cfg['store']}\n" if cfg["store"] else "") +
                f"Channel: {cfg['channel']}\n\n" + quote_text)
        yield _say("order", {"order_ref": _order_ref(cfg["deal_id"]), "quote_ref": f["quote_ref"], "version": f["version"], "total_minor": f["total_minor"],
                             "currency": f["currency"], "order_date": today, "text": text[:6000], "channel": cfg["channel"]},
                   f"the buyer accepted {q['total']['display']}")
        if cfg["slots"]:
            yield from self._offer_slots(cfg, "these are the times we can do the work")

    # ---------------------------------------------------------------- scheduling
    def _offer_slots(self, cfg: dict[str, Any], why: str) -> Iterator[dict[str, Any]]:
        """Offer only slots the booking tool says are free. `slots` in the settings names the resources, the minutes
        the job takes and the first and last day to look at."""
        want = cfg["slots"]
        res = self._call("POST", "/slots/offer", {"job_ref": cfg["deal_id"], "resources": want.get("resources"), "duration_minutes": want.get("duration_minutes"),
                                                  "date_from": want.get("date_from"), "date_to": want.get("date_to")}, "offer_slots")
        free = res["data"].get("slots") or []
        if res["status"] != "ok" or not free:
            yield _owner("No free time could be offered for this job. Check the resources' opening hours, "
                         "or offer a time yourself.", res["result_id"])
            return
        minutes = res["data"]["duration_minutes"]
        yield _say("slot_offer", {"for_what": cfg["subject"][:120] or "the work", "slots": [
            {"slot_ref": x["slot_ref"], "local_start": x["local_start"], "utc_start": x["utc_start"], "minutes": minutes,
             "label": ", ".join(r["name"] for r in x["resources"])[:120]} for x in free[:int(want.get("show") or 6)]]}, why, res["result_id"])

    def _on_slot_pick(self, m: dict[str, Any], cfg: dict[str, Any], t: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Confirm the picked time when it is free. It is only looked at here: the time is held and booked when the
        confirmation goes (`_commit`), and released again if the deal refuses the confirmation."""
        ref, key = m["fields"]["slot_ref"], f"{cfg['deal_id']}:{m['seq']}"
        look = self._call("POST", "/slots/hold", {"slot_ref": ref, "hold_key": key, "check_only": True}, "hold_slot")
        if look["status"] == "ok":
            yield _say("slot_confirm", {"slot_ref": ref, "local_start": look["data"]["slot"]["local_start"]},
                       "the slot is free; it is booked when this message is sent", look["result_id"])
            return
        code = look["data"].get("why", {}).get("code", look["status"])
        # other times are promised only when the next message really offers them
        after = list(self._offer_slots(cfg, "the picked slot was taken: " + code)) if cfg["slots"] else \
            [_owner("The time the buyer picked could not be booked. Offer other times yourself.", look["result_id"])]
        offered = any(x["kind"] == "slot_offer" for x in after)
        yield _say("answer", {"text": "That time is no longer free. " + ("Please pick another time from the next offer." if offered
                                                                         else "The shop will propose a time."),
                              "answered_by": "the shop's agent"}, code, look["result_id"])
        yield from after

    # ---------------------------------------------------------------- after the work
    def invoice(self, deal_id: str, confirm: bool = False) -> dict[str, Any]:
        """The owner says the work is done: mark the job complete, issue the invoice from the approved quote, send it."""
        if confirm is not True:
            raise InputError("marking the work done and invoicing needs confirm set to true")
        t = self._thread(deal_id)
        if t["stage"]["invoice"]:
            raise Conflict("this deal already has its invoice")
        order = t["stage"]["order"]
        if order is None:
            raise Conflict("there is no order on this deal to invoice")
        # the quote the order was made for: approved at the order's total. A later draft or change order is never invoiced for it.
        q = next((x for x in self._quotes(deal_id) if x["state"] in _AGREED and _same_total(x, order["total_minor"], order["currency"])), None)
        if q is None:
            raise Conflict("Quote Desk has no approved quote at this order's total; record the buyer's approval there first")
        if q["state"] == "Approved":
            self._call("POST", "/quotedesk/complete", {"quote_id": q["quote_id"]}, "mark_complete")
        inv = self._call("POST", "/quotedesk/invoice", {"quote_id": q["quote_id"]}, "issue_invoice")["invoice"]
        return self._call("POST", "/deal/send", {"deal_id": deal_id, "kind": "invoice", "request_key": "shop-agent:invoice", "fields": {
            "invoice_ref": inv["invoice_no"], "order_ref": order["order_ref"], "total_minor": inv["total"]["minor"], "currency": inv["currency"],
            "text": inv["invoice_text"][:6000]}}, "send_message")

    def _on_return_request(self, m: dict[str, Any], cfg: dict[str, Any], t: dict[str, Any]) -> Iterator[dict[str, Any]]:
        f = m["fields"]
        res = self._call("POST", "/shopdesk/answer", {"thread_id": cfg["deal_id"], "channel": cfg["channel"],
                                                      "message": f"Can I return this? {f['item']}. {f['reason']}"[:2000],
                                                      **({"store": cfg["store"]} if cfg["store"] else {})}, "answer_customer")
        d = res["data"]
        sentences = [{"text": q["answer"], "rule_id": q["rule_id"], "rule_version": str(q["rule_set_version"])} for q in d["questions"] if q["outcome"] == "answered"]
        # the request is one thing to the customer, however many sentences it took to write
        text = re.sub(r"\b\d+ questions? went to", "Your return request went to", d["reply_text"])
        yield _say("return_answer", {"order_ref": f["order_ref"], "text": text, **({"sentences": sentences} if sentences else {})}, d["summary"], res["result_id"])
        yield _owner("a return was asked for; only the owner can approve a return or a refund", res["result_id"])


def _quote_ref(deal_id: str) -> str:
    return "Q-" + deal_id[-8:]


def _order_ref(deal_id: str) -> str:
    return "O-" + deal_id[-8:]


_NOT_CURRENT = "The buyer accepted a total that is not your current quote. Send the current quote again, or answer the buyer yourself."


def _same_total(q: dict[str, Any], total_minor: Any, currency: Any) -> bool:
    return (q["total"]["minor"], q["total"]["currency"]) == (total_minor, currency)


def _said_by(accept: dict[str, Any]) -> str:
    """Who approved, for Quote Desk's record: the name is what the buyer's side wrote on the deal, and is recorded as
    that. The shop checked no one's identity."""
    name = " ".join(str(accept.get("approved_by") or "").split())
    return f"buyer on the deal: {name}" if name else "the buyer on the deal"
