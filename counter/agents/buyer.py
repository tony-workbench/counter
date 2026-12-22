"""The buyer's agent: reads what the shop sent, checks it with the buyer's tools, and takes the next step it is allowed.

What it may do on its own is set per deal by the buyer (`may_send`):

- "nothing" (the default): it drafts every message and sends none. The buyer sends the draft.
- "questions_and_counter_offers": it sends questions and counter-offers the buyer's own budget allows, as many rounds
  as the purchase order gives.

In neither mode does it accept a quote. Accepting needs the buyer's own yes on the exact total (`approve`), and that
yes is recorded by Haggle against the quote's digest before anything is sent.

The agent has no knowledge of its own: every number comes from a tool's result, and the step it reports names that
result. A total the shop states beside a quote text that adds up to something else is not trusted: the agent asks.

While it reads the shop's messages it also runs Scam Check, once, on any message that carries a link. A message
without a link is not sent there. Scam Check and Fine Print each read at most 20 messages of one deal this way; a
message after that is listed as not checked, with the reason.

Six more things happen only when the buyer asks. None of them sends a message or decides anything about money:

- `check_claims`: Source Check compares what the shop said in one message with source texts the buyer supplies.
- `split_invoice`: Bill Split divides the deal's invoice between the people the buyer names; the shares add up to the
  invoice total exactly.
- `match_statement`: Subscriptions looks for this purchase on bank statement lines the buyer pastes: was it charged
  at the invoice total, and did the shop charge again later.
- `remember`: with the buyer's yes, Memory learns what this purchase showed (the shop's name, what was bought, or
  what the buyer adds). Memory's own rules decide what is saved and what waits for another yes; no amount and no
  card or account number is passed on.
- `recall`: what Memory lets the buyer's agent know about some topics, to prefill a later purchase.
- `check_photo`: Photo Check answers whether what arrived is safe for the buyer, from a photo or a typed label.

Each of these results is saved in the buyer's workspace and noted on the deal as the buyer's own check. The shop
never sees it.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from counter.core.kit import InputError, Toolkit
from counter.core.ids import digest
from counter.core.money import Money, not_for_a_purchase

MAY_SEND = ("nothing", "questions_and_counter_offers")
MEMORY_NAME = "buyer_agent"                 # the name Memory knows this agent by
MEMORY_TOPICS = ("shop_name", "bought")     # what `remember` takes from a deal when the buyer names nothing else
_LINK = re.compile(r"(?i)https?://|\bwww\.")
_LINK_FIELDS = ("text", "terms_text", "url")
_SCAM_TEXT = 12000                          # the longest message Scam Check reads
AUTO_RUNS = 20                              # how many messages of one deal Scam Check, and Fine Print, read without being asked
_CAPPED = {"scamcheck": "Scam Check", "fineprint": "Fine Print"}
_NOT_MEMORY = re.compile(r"(?i)card|bank|iban|account|payment|password")
_LONG_NUMBER = re.compile(r"\d(?:[ -]?\d){11,}")


class BuyerAgent:
    def __init__(self, kit: Toolkit, token: str) -> None:
        self.kit, self.token = kit, token

    # ---------------------------------------------------------------- gateway
    def _call(self, method: str, path: str, payload: dict[str, Any], purpose: str) -> dict[str, Any]:
        return self.kit.call(self.token, method, path, payload, purpose=purpose)

    def _thread(self, deal_id: str) -> dict[str, Any]:
        t = self._call("GET", "/deal/thread", {"deal_id": deal_id}, "view_deal")
        if t["side"] != "buyer":
            raise InputError("this workspace is the shop on that deal; the buyer's agent works for the buyer")
        return t

    def _send(self, deal_id: str, kind: str, fields: dict[str, Any], key: Optional[str]) -> dict[str, Any]:
        return self._call("POST", "/deal/send", {"deal_id": deal_id, "kind": kind, "fields": fields, "request_key": key}, "send_message")

    # ---------------------------------------------------------------- one step
    def step(self, deal_id: str, purchase_order: dict[str, Any], may_send: str = "nothing", want: Any = None) -> dict[str, Any]:
        """Look at the deal once and do, or draft, the one next thing. Safe to call again: it never repeats a message.
        `want` is what to ask a quote for, in words or as lines of item and quantity, used while the deal has no quote."""
        _check_step_inputs(purchase_order, may_send, want)
        t = self._thread(deal_id)
        st, msgs = t["stage"], [m for m in t["messages"] if not m["erased"]]
        out = {"deal_id": deal_id, "stage": st["name"], "may_send": may_send, "did": [], "drafts": [], "needs_you": [], "checked": []}
        if t["state"] != "open":
            out["needs_you"].append({"what": "nothing", "why": "this deal is closed"})
            return out
        self._check_messages(t, msgs, out)
        if st["order"]:
            self._after_order(st, msgs, out)
            return out
        if st["accepted"]:
            out["needs_you"].append({"what": "wait", "why": "you accepted this quote; the shop's order comes next"})
            return out
        q = st["latest_quote"]
        if q is None:
            self._ask_for_quote(deal_id, msgs, may_send, want, out)
            return out
        mine = [m for m in msgs if m["from"] == "buyer" and m["seq"] > q["seq"] and m["kind"] in ("counter_offer", "ask")]
        if mine:
            _after_own_reply(msgs, q, mine[-1], out)
            return out
        quote = next(m for m in msgs if m["seq"] == q["seq"])["fields"]
        if quote["currency"] != purchase_order.get("currency"):
            # nothing is compared across currencies and no rate is guessed: the buyer decides, or asks for a quote in their own currency
            out["needs_you"].append({"what": "decide", "quote_ref": q["quote_ref"], "version": q["version"],
                                     "why": f"The quote is in {quote['currency']} and your budget is in {purchase_order.get('currency')}, "
                                            f"so they are not compared. Ask the shop for a quote in {purchase_order.get('currency')}, "
                                            "or decide yourself."})
            return out
        res = self._haggle_check(t, deal_id, purchase_order, q, quote)
        out["checked"].append({"tool": "haggle", "result_id": res["result_id"], "status": res["status"], "summary": res["data"]["summary"]})
        self._answer_quote(deal_id, q, quote, res, may_send, out)
        return out

    def _ask_for_quote(self, deal_id: str, msgs: list[dict[str, Any]], may_send: str, want: Any, out: dict[str, Any]) -> None:
        """The deal has no quote yet: wait for one, or ask for one with what the buyer wants."""
        if any(m["from"] == "buyer" and m["kind"] == "quote_request" for m in msgs):
            out["needs_you"].append({"what": "wait", "why": "your request for a quote is with the shop"})
            return
        if want is None:
            out["needs_you"].append({"what": "wait", "why": "the shop has not sent a quote yet"})
            return
        fields = {"lines": want} if isinstance(want, list) else {"text": want}
        draft = {"kind": "quote_request", "fields": fields, "why": "ask the shop for a quote", "result_id": None}
        if may_send == "questions_and_counter_offers":
            sent = self._send(deal_id, "quote_request", fields, "buyer-agent:quote-request")
            out["did"].append({**draft, "seq": sent["seq"]})
        else:
            out["drafts"].append(draft)
            out["needs_you"].append({"what": "send_draft", "why": "ask the shop for a quote"})

    def _haggle_check(self, t: dict[str, Any], deal_id: str, purchase_order: dict[str, Any], q: dict[str, Any],
                      quote: dict[str, Any]) -> dict[str, Any]:
        """Haggle's check of the newest quote against this purchase order: the one noted on the deal, else a new one."""
        memo = "haggle:" + digest(purchase_order)[-12:]
        seen = next((c for c in t["checks"] if c["seq"] == q["seq"] and c["tool"] == memo), None)
        if seen:
            return self.kit.result(self.token, seen["result_id"])
        res = self._evaluate(deal_id, purchase_order, quote)
        self._note(deal_id, q["seq"], memo, res["result_id"])
        return res

    def _act(self, deal_id: str, q: dict[str, Any], res: dict[str, Any], may_send: str, out: dict[str, Any], kind: str,
             fields: dict[str, Any], why: str) -> None:
        """Send one message about the newest quote when the buyer allows it, else draft it for the buyer."""
        draft = {"kind": kind, "fields": fields, "why": why, "result_id": res["result_id"]}
        if may_send == "questions_and_counter_offers":
            sent = self._send(deal_id, kind, fields, f"buyer-agent:{q['quote_ref']}:{q['version']}")
            out["did"].append({**draft, "seq": sent["seq"]})
        else:
            out["drafts"].append(draft)
            out["needs_you"].append({"what": "send_draft", "why": why})

    def _answer_quote(self, deal_id: str, q: dict[str, Any], quote: dict[str, Any], res: dict[str, Any], may_send: str,
                      out: dict[str, Any]) -> None:
        """The one next thing after Haggle checked the newest quote: a question, a counter-offer, or the buyer's turn."""
        d = res["data"]
        if d["total_known"] and d["total_minor"] != quote["total_minor"]:
            self._act(deal_id, q, res, may_send, out, "ask",
                      {"text": f"Your quote {q['quote_ref']} version {q['version']} states a total of {_fmt(quote['total_minor'], quote['currency'])}, "
                               f"but its lines add up to {d['total']['display']}. Which is right?"},
                      "the shop's stated total and the quote's own lines disagree")
            return
        if res["status"] == "within_budget" and not d["approvable"]:
            self._act(deal_id, q, res, may_send, out, "ask", {"text": _questions(res["missing"], q)}, d["summary"])
            return
        if res["status"] == "within_budget" and d["approvable"]:
            out["needs_you"].append({"what": "approve", "why": d["summary"], "evaluation_id": res["result_id"],
                                     "total_minor": d["total_minor"], "currency": d["currency"], "quote_ref": q["quote_ref"], "version": q["version"]})
            return
        if res["status"] == "blocked" and d["counter_offer"]:
            self._act(deal_id, q, res, may_send, out, "counter_offer",
                      {"quote_ref": q["quote_ref"], "version": q["version"], "offer_total_minor": d["counter_offer"]["amount"]["minor"],
                       "currency": d["currency"], "note": d["counter_offer"]["message"]}, d["summary"])
            return
        if res["status"] == "paused":
            asks = [m["ask"] or m["reason"] for m in res["missing"]] or [p["detail"] for p in d["pause_reasons"]]
            self._act(deal_id, q, res, may_send, out, "ask", {"text": " ".join(dict.fromkeys(a.strip() for a in asks if a))[:2000]}, d["summary"])
            return
        out["needs_you"].append({"what": "decide", "why": d["summary"]})

    # ---------------------------------------------------------------- what the shop sent, checked once each
    def _note(self, deal_id: str, seq: int, tool: str, result_id: str) -> None:
        self._call("POST", "/deal/check", {"deal_id": deal_id, "seq": seq, "tool": tool, "result_id": result_id}, "note_check")

    def _check_messages(self, t: dict[str, Any], msgs: list[dict[str, Any]], out: dict[str, Any]) -> None:
        """Run the buyer's own tools over what the shop sent: contract terms, the shop's policy text, the order.
        Each message is checked once; the saved result is remembered with the deal and only this side sees it."""
        deal_id, done = t["deal_id"], {(c["seq"], c["tool"]) for c in t["checks"]}
        runs = {tool: sum(1 for c in t["checks"] if c["tool"] == tool) for tool in _CAPPED}
        for m in msgs:
            if m["from"] != "shop":
                continue
            f, jobs = m["fields"], []
            if m["kind"] == "quote" and f.get("terms_text"):
                jobs.append(("fineprint", "/clauses/review", "review_clauses",
                             {"text": f["terms_text"], "title": f"Terms of quote {f['quote_ref']} version {f['version']}"}))
            if m["kind"] == "order":
                jobs.append(("returnby", "/returns/resolve", "resolve_returns",
                             {"order": {"store": _shop_name(msgs), "order_date": f["order_date"], "order_number": f["order_ref"],
                                        "items": [{"title": t["subject"]}]}}))
            said = "\n".join(f[k] for k in _LINK_FIELDS if isinstance(f.get(k), str))
            if _LINK.search(said):          # a link from the shop: is this message what it claims to be
                name = f.get("seller_name") or f.get("store_name") or _shop_name(msgs, None)
                jobs.append(("scamcheck", "/scamcheck/check", "check_message", {"text": said[:_SCAM_TEXT], **({"sender": name} if name else {})}))
            for tool, path, purpose, payload in jobs:
                if (m["seq"], tool) in done:
                    res = self.kit.result(self.token, next(c["result_id"] for c in t["checks"] if (c["seq"], c["tool"]) == (m["seq"], tool)))
                elif runs.get(tool, 0) >= AUTO_RUNS:
                    # a shop cannot make the buyer's tools work without end by sending message after message
                    out["checked"].append({"tool": tool, "about": m["seq"], "result_id": None, "status": "not_checked", "summary": "not checked",
                                           "open": [f"not checked: {_CAPPED[tool]} already read {AUTO_RUNS} messages of this deal by itself; "
                                                    f"give this message to {_CAPPED[tool]} yourself if you want it read"]})
                    continue
                else:
                    runs[tool] = runs.get(tool, 0) + 1
                    res = self._call("POST", path, payload, purpose)
                    self._note(deal_id, m["seq"], tool, res["result_id"])
                summary = res["data"].get("summary")
                out["checked"].append({"tool": tool, "about": m["seq"], "result_id": res["result_id"], "status": res["status"],
                                       "summary": summary if isinstance(summary, str) else res["status"].replace("_", " "),
                                       "open": [x["reason"] for x in res["missing"]][:8]})
                if tool == "scamcheck" and res["data"]["verdict"] == "SCAM":
                    out["needs_you"].append({"what": "decide", "about": m["seq"], "result_id": res["result_id"],
                                             "why": "Scam Check on a message with a link from the shop: " + res["data"]["summary"]})
            if m["kind"] == "policy":       # read only: nothing is saved to your policy book until you save it there
                read = self._call("POST", "/policies/read", {"name": f.get("store_name") or _shop_name(msgs), "text": f["text"],
                                                             "effective_date": f["effective_date"]}, "read_policy_text")
                out["checked"].append({"tool": "policybook", "about": m["seq"], "result_id": None, "status": "read",
                                       "summary": f"{sum(1 for x in read['fields'] if x['status'] != 'not_found')} part(s) of the shop's policy found in its text",
                                       "open": [x["label"] for x in read["fields"] if x["status"] == "needs_reading"][:8]})
            if m["kind"] == "notice":
                out["needs_you"].append({"what": "check_recall", "about": m["seq"], "notice_ref": f["notice_ref"],
                                         "why": "the shop sent a safety notice; compare it with the label on your item in Recall Check"})

    def _after_order(self, st: dict[str, Any], msgs: list[dict[str, Any]], out: dict[str, Any]) -> None:
        out["needs_you"].append(_next_after_order(st, msgs))

    def pick_slot(self, deal_id: str, slot_ref: str, note: str | None = None) -> dict[str, Any]:
        """Send the time the buyer picked. The thread refuses a slot the shop did not offer."""
        return self._send(deal_id, "slot_pick", {"slot_ref": slot_ref, **({"note": note} if note else {})}, f"buyer-pick:{slot_ref}")

    def ask_return(self, deal_id: str, item: str, reason: str) -> dict[str, Any]:
        """Ask the shop for a return on this deal's order. Sent only when the buyer says so."""
        order = self._thread(deal_id)["stage"]["order"]
        if order is None:
            raise InputError("there is no order on this deal to return")
        return self._send(deal_id, "return_request", {"order_ref": order["order_ref"], "item": item, "reason": reason}, None)

    def _evaluate(self, deal_id: str, purchase_order: dict[str, Any], quote: dict[str, Any]) -> dict[str, Any]:
        seller = {"seller_id": quote.get("seller_id") or f"counter-{deal_id}", "display_name": quote.get("seller_name") or "The shop on this deal"}
        payload = {"purchase_order": purchase_order,
                   "quote": {"quote_id": quote["quote_ref"], "thread_id": f"{deal_id}:{quote['quote_ref']}", "version": quote["version"],
                             "currency": quote["currency"], "valid_until": quote["valid_until"], "seller": seller, "text": quote["text"]}}
        if quote.get("item"):
            item = dict(quote["item"])
            color = item.pop("color", None)
            payload["quote"]["item"] = {**item, **({"attributes": {"color": color}} if color else {})}
        return self._call("POST", "/quotes/evaluate", payload, "evaluate_quote")

    # ---------------------------------------------------------------- the buyer's yes
    def approve(self, deal_id: str, evaluation_id: str, confirm: Any) -> dict[str, Any]:
        """The buyer said yes to this check. Haggle records the approval against the quote; then the acceptance is sent
        with the total that check found. Refused when the shop has sent a newer quote since."""
        if confirm is not True:
            raise InputError("accepting a quote needs confirm: true from you")
        t = self._thread(deal_id)
        q = t["stage"]["latest_quote"]
        if not isinstance(evaluation_id, str):
            raise InputError("evaluation_id must be the id of the agent's check of the quote, as text")
        ev = self.kit.result(self.token, evaluation_id)
        dq = ev["data"].get("quote") if isinstance(ev.get("data"), dict) else None
        if ev.get("product") != "haggle" or not isinstance(dq, dict) or "thread_id" not in dq or "total_minor" not in ev["data"]:
            raise InputError("evaluation_id must be the agent's check of this deal's quote (the evaluation_id it asked you to approve), "
                             "not another saved result")
        if q is None or dq["thread_id"] != f"{deal_id}:{q['quote_ref']}" or dq.get("version") != q["version"]:
            raise InputError("this check is not of the newest quote on the deal; run the agent again")
        if ev["data"]["total_minor"] != q["total_minor"]:
            raise InputError("the total you checked is not the total the shop stated; ask the shop which is right")
        approval = self._call("POST", "/haggle/approve", {"evaluation_id": evaluation_id, "confirm": True}, "approve_quote")
        sent = self._send(deal_id, "accept", {"quote_ref": q["quote_ref"], "version": q["version"], "total_minor": q["total_minor"],
                                              "currency": q["currency"], "approved_by": "the buyer"}, f"buyer-accept:{q['quote_ref']}:{q['version']}")
        return {"deal_id": deal_id, "accepted": sent["fields"], "seq": sent["seq"], "approval_result_id": approval["result_id"],
                "note": "No money moved. The shop's order must carry exactly this total."}

    def send_draft(self, deal_id: str, draft: dict[str, Any]) -> dict[str, Any]:
        """Send a message the agent drafted, after the buyer read it."""
        if not isinstance(draft, dict) or draft.get("kind") not in ("ask", "counter_offer", "quote_request"):
            raise InputError("only a drafted request, question or counter-offer can be sent this way")
        return self._send(deal_id, draft["kind"], draft["fields"], None)

    # ---------------------------------------------------------------- the buyer's other tools, only when asked
    def _deal(self, deal_id: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if not isinstance(deal_id, str) or not deal_id.strip():
            raise InputError("deal_id must be the id of one of your deals, as text")
        t = self._thread(deal_id)
        return t, [m for m in t["messages"] if not m["erased"]]

    def _keep(self, deal_id: str, seq: int, tool: str, res: dict[str, Any], summary: Optional[str] = None, asks: bool = False) -> dict[str, Any]:
        """Note a saved result on the deal as the buyer's own check of message `seq`, and give its short form. The first
        check of a message with a tool is noted under the tool's name; a later one beside it, under the name and its own id.
        When the tool asks a question with a short list of answers (two readings that differ), the question and its answers
        come along as `questions`, each answer with the fields to send with the same request again."""
        note = {"deal_id": deal_id, "seq": seq, "tool": tool, "result_id": res["result_id"]}
        if self._call("POST", "/deal/check", note, "note_check")["kept_earlier"]:
            self._call("POST", "/deal/check", {**note, "tool": f"{tool}:{res['result_id'][-12:]}"}, "note_check")
        said = summary or res["data"].get("summary")
        out = {"tool": tool, "result_id": res["result_id"], "status": res["status"],
               "summary": said if isinstance(said, str) else res["status"].replace("_", " "),
               "open": [(asks and x["ask"]) or x["reason"] for x in res["missing"]][:8]}
        questions = [{"field": x["field"], "ask": x["ask"] or x["reason"], "choices": x["choices"]} for x in res["missing"] if x.get("choices")]
        return {**out, "questions": questions[:8]} if questions else out

    def _invoice(self, deal_id: Any, to_do: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        t, msgs = self._deal(deal_id)
        at = t["stage"]["invoice"]
        if at is None:
            raise InputError(f"there is no invoice on this deal to {to_do}")
        return msgs, next(m for m in msgs if m["seq"] == at["seq"])

    @staticmethod
    def _anchor(t: dict[str, Any], msgs: list[dict[str, Any]], why: str) -> int:
        """The message a result that is about the whole purchase is noted against: the order, else the newest quote."""
        at = t["stage"]["order"] or t["stage"]["latest_quote"] or (msgs[-1] if msgs else None)
        if at is None:
            raise InputError(why)
        return at["seq"]

    def check_claims(self, deal_id: str, seq: int, sources: list[Any]) -> dict[str, Any]:
        """Check what the shop said in message `seq` against source texts the buyer supplies. Source Check keeps a claim
        only with the exact sentence of a source that supports it."""
        t, msgs = self._deal(deal_id)
        m = next((m for m in msgs if m["seq"] == seq and m["from"] == "shop"), None) if type(seq) is int else None
        if m is None:
            raise InputError("seq must be the number of one of the shop's messages on this deal")
        if not isinstance(sources, list) or not sources or not all(isinstance(s, (str, dict)) for s in sources):
            raise InputError("sources must be a list of texts, or of objects with a name and a text")
        said = "\n".join(m["fields"][k] for k in ("text", "terms_text") if isinstance(m["fields"].get(k), str))
        if not said.strip():
            raise InputError("that message carries no text to check")
        res = self._call("POST", "/sourcecheck/check", {"text": said, "sources": sources}, "check_claims")
        return self._keep(deal_id, seq, "sourcecheck", res)

    def split_invoice(self, deal_id: str, people: Any = None, who: Any = None, rest: Any = None, fixes: Any = None, bill: Any = None,
                      currency: Any = None) -> dict[str, Any]:
        """Split this deal's invoice. `people`: everyone who pays; `who`: {person: [line numbers or item names]}; `rest`:
        who shares every other line. With only `people`, everyone shares every line. Bill Split reads the invoice from
        the deal and splits nothing that does not add up to the total the deal carries. `fixes`, `bill` and `currency`
        are the buyer's answer to a question Bill Split asked (the `send` of the answer picked), passed on as they are."""
        _, inv = self._invoice(deal_id, "split")
        if people is None and who is None:
            raise InputError("name the people who share the invoice, or say who had which line")
        if people is not None:
            _names(people, "people")
        if who is not None and (not isinstance(who, dict) or not who or not all(isinstance(k, str) and isinstance(v, list) for k, v in who.items())):
            raise InputError("who must be an object of person: the lines that person had")
        if rest is not None and rest is not True:
            _names(rest, "rest")
        if who is None and rest is None:
            rest = True
        if fixes is not None and not (isinstance(fixes, list) and all(isinstance(x, dict) for x in fixes)):
            raise InputError("fixes must be a list of {what, amount}")
        if bill is not None and not isinstance(bill, dict):
            raise InputError("bill must be the bill as typed values")
        if currency is not None and not isinstance(currency, str):
            raise InputError("currency must be text")
        payload = {"deal_id": deal_id, "people": people, "who": who, "rest": rest, "fixes": fixes, "bill": bill, "currency": currency}
        res = self._call("POST", "/billsplit/split", {k: v for k, v in payload.items() if v is not None}, "split_bill")
        return self._keep(deal_id, inv["seq"], "billsplit", res)

    def match_statement(self, deal_id: str, statement: Any = None, rows: Any = None, paid_on: Any = None, seller_name: Any = None,
                        told_no_renewal: Any = None, charges_are: Any = None) -> dict[str, Any]:
        """Look for this purchase on the buyer's bank statement (`statement`: its CSV text, or `rows`: date, description,
        amount): was it charged at the invoice total, and did the shop charge again. `paid_on` is the day the buyer paid;
        left out, the day of the invoice is used. `charges_are` ("negative" or "positive") is the buyer's answer when the
        statement does not show how money paid is written. The statement is never stored."""
        msgs, inv = self._invoice(deal_id, "look for on a statement")
        if statement is not None and not isinstance(statement, str):
            raise InputError("statement must be the lines of the bank statement as text")
        if rows is not None and not isinstance(rows, list):
            raise InputError("rows must be a list of statement rows: date, description, amount")
        for name, v in (("paid_on", paid_on), ("seller_name", seller_name)):
            if v is not None and not (isinstance(v, str) and v.strip()):
                raise InputError(f"{name} must be text")
        if told_no_renewal is not None and not isinstance(told_no_renewal, bool):
            raise InputError("told_no_renewal must be true, false or left out")
        if charges_are is not None and charges_are not in ("negative", "positive"):
            raise InputError('charges_are must be "negative" or "positive": how money you paid is written on this statement')
        seller = seller_name or _shop_name(msgs, None)
        if seller is None:
            raise InputError("the shop gave no name on this deal; give seller_name as it shows on your statement")
        f, day = inv["fields"], paid_on or inv["at"][:10]
        payload = {"seller_name": seller, "amount": {"minor": f["total_minor"], "currency": f["currency"]}, "currency": f["currency"],
                   "bought_on": day, "statement": statement, "rows": rows, "told_no_renewal": told_no_renewal, "charges_are": charges_are}
        res = self._call("POST", "/subscriptions/match", {k: v for k, v in payload.items() if v is not None}, "match_purchase")
        d, total, summary = res["data"], _fmt(f["total_minor"], f["currency"]), None
        if d.get("purchase_charge"):
            c = d["purchase_charge"]
            summary = (f"The charge of {c['amount']['display']} on {c['date']} "
                       + ("matches" if d["purchase_amount_matches"] else "does not match") + f" the invoice total of {total}. {d['summary']}.")
        elif d.get("outcome"):
            summary = f"No charge from {seller[:60]} was found near {day} for the invoice total of {total}. {d['summary']}."
        return self._keep(deal_id, inv["seq"], "subscriptions", res, summary)

    def remember(self, deal_id: str, confirm: Any, values: Any = None, text: Any = None) -> dict[str, Any]:
        """With the buyer's yes, let Memory learn from this purchase. `values` is topic: text and `text` one sentence in
        the buyer's words; with neither, the shop's name and what was bought. Memory decides what is saved now and what
        waits for another yes; its questions come back in `open`. No amount is taken from the deal."""
        if confirm is not True:
            raise InputError("remembering something from a purchase needs confirm: true from you")
        t, msgs = self._deal(deal_id)
        if values is None and text is None:
            shop = _shop_name(msgs, None)
            values = {**({MEMORY_TOPICS[0]: shop} if shop else {}), MEMORY_TOPICS[1]: t["subject"]}
        if values is not None and (not isinstance(values, dict) or not values
                                   or not all(isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in values.items())):
            raise InputError("values must be an object of topic: text")
        if text is not None and not (isinstance(text, str) and text.strip()):
            raise InputError("text must be one sentence in your own words")
        if any(_NOT_MEMORY.search(k) for k in values or {}) or any(_LONG_NUMBER.search(v) for v in [*(values or {}).values(), text or ""]):
            raise InputError("This looks like a card, bank or account detail, and those are never remembered. Remove it and send again.")
        seq = self._anchor(t, msgs, "there is nothing on this deal to remember yet")
        payload = {"heard_by": MEMORY_NAME, "task_id": deal_id, "values": values, "text": text}
        res = self._call("POST", "/memory/learn", {k: v for k, v in payload.items() if v is not None}, "learn_memory")
        d = res["data"]
        return self._keep(deal_id, seq, "memory", res, f"{len(d['saved'])} saved, {len(d['pending'])} waiting for your yes in Memory", asks=True)

    def recall(self, topics: Any = None, deal_id: Any = None) -> dict[str, Any]:
        """What Memory lets the buyer's agent know about these topics (left out: the shop's name and what was bought),
        under `known`, to prefill a later purchase. With a deal, the answer is also noted on that deal."""
        topics = list(MEMORY_TOPICS) if topics is None else topics
        if not isinstance(topics, list) or not topics or not all(isinstance(x, str) and x.strip() for x in topics):
            raise InputError("topics must be a list of topic names")
        t, msgs = self._deal(deal_id) if deal_id is not None else (None, None)
        seq = self._anchor(t, msgs, "there is nothing on this deal to note the answer against yet") if t else None
        res = self._call("POST", "/memory/recall", {"agent": MEMORY_NAME, "topics": topics, **({"task_id": deal_id} if t else {})}, "recall_memory")
        d = res["data"]
        out = {"tool": "memory", "result_id": res["result_id"], "status": res["status"],
               "summary": f"{len(d['items'])} of {len(d['topics'])} topics known", "open": [x["reason"] for x in res["missing"]][:8]}
        if t:
            out = self._keep(deal_id, seq, "memory", res, out["summary"])
        return {**out, "known": {i["topic"]: i["value"] for i in d["items"]}}

    def check_photo(self, deal_id: str, shows: Any = None, photo_base64: Any = None, pets: Any = None, allergies: Any = None,
                    medicines: Any = None, kind: Any = None, label_text: Any = None) -> dict[str, Any]:
        """Is what arrived safe for the buyer: `shows` is the label as typed values, or `photo_base64` a photo (read only
        when a reader is turned on). `pets`, `allergies` and `medicines` say who it is for. Photo Check answers YES, NO
        or NOT_SURE from its lists; the agent adds nothing."""
        t, msgs = self._deal(deal_id)
        if t["stage"]["order"] is None:
            raise InputError("there is no order on this deal yet, so nothing has arrived to check")
        if shows is not None and not isinstance(shows, dict):
            raise InputError("shows must be an object: what the photo or label shows, as typed values")
        for name, v in (("photo_base64", photo_base64), ("kind", kind), ("label_text", label_text)):
            if v is not None and not isinstance(v, str):
                raise InputError(f"{name} must be text")
        for name, v in (("pets", pets), ("allergies", allergies), ("medicines", medicines)):
            if v is not None and not isinstance(v, (str, list)):
                raise InputError(f"{name} must be a name or a list of names")
        payload = {"shows": shows, "photo_base64": photo_base64, "pets": pets, "allergies": allergies, "medicines": medicines,
                   "kind": kind, "label_text": label_text}
        res = self._call("POST", "/photocheck/check", {k: v for k, v in payload.items() if v is not None}, "check_product_safety")
        return self._keep(deal_id, t["stage"]["order"]["seq"], "photocheck", res)


def _check_step_inputs(purchase_order: Any, may_send: Any, want: Any) -> None:
    """Refuse a step whose permission, purchase order or wish is not of the expected shape."""
    if may_send not in MAY_SEND:
        raise InputError("may_send must be one of: " + ", ".join(MAY_SEND))
    if not isinstance(purchase_order, dict):
        raise InputError("purchase_order must be an object")
    if want is not None and not (isinstance(want, str) and want.strip()) and not (isinstance(want, list) and want):
        raise InputError("want must be text, or lines of item and quantity")
    if purchase_order.get("currency") not in (None, "") and not_for_a_purchase(purchase_order["currency"]):
        # said before anything is asked or checked: no quote on a deal could ever be compared with this budget
        raise InputError("purchase_order.currency: " + str(not_for_a_purchase(purchase_order["currency"])))


def _after_own_reply(msgs: list[dict[str, Any]], q: dict[str, Any], last: dict[str, Any], out: dict[str, Any]) -> None:
    """The buyer already answered the newest quote with `last`: wait for the shop, or hand its answer to the buyer."""
    what = last["kind"].replace("_", "-")
    reply = next((m for m in msgs if m["from"] == "shop" and m["reply_to"] == last["seq"]), None)
    if reply is None:
        out["needs_you"].append({"what": "wait", "why": f"your {what} is with the shop"})
    else:       # the shop answered without a new quote: nothing more is sent for you on this version
        out["needs_you"].append({"what": "decide", "why": f"The shop answered your {what} and sent no new quote. Read the answer, then send a new question "
                                        "or counter-offer, or close the deal.",
                                 "shop_said": reply["fields"].get("text", "")[:600], "quote_ref": q["quote_ref"], "version": q["version"]})


def _next_after_order(st: dict[str, Any], msgs: list[dict[str, Any]]) -> dict[str, Any]:
    """What the buyer does next once the deal has an order."""
    asked = next((m for m in reversed(msgs) if m["kind"] == "return_request"), None)
    if asked:
        reply = next((m for m in msgs if m["kind"] == "return_answer" and m["seq"] > asked["seq"]), None)
        return ({"what": "wait", "why": "your return request is with the shop"} if reply is None else
                {"what": "read", "why": "the shop answered your return request", "shop_said": reply["fields"]["text"][:1200]})
    if st["invoice"]:
        return {"what": "nothing", "why": "the invoice carries the order's reference and total; no money moves here"}
    if st["booking"]:
        return {"what": "wait", "why": "your time is booked; the invoice comes after the work"}
    if st["slot_picked"]:
        return {"what": "wait", "why": "the time you picked is with the shop"}
    if st["slots_offered"]:
        offer = next(m for m in reversed(msgs) if m["kind"] == "slot_offer")
        return {"what": "pick_slot", "why": "the shop offered times; pick one", "slots": offer["fields"]["slots"]}
    return {"what": "wait", "why": "the order is in; the shop has not offered a time yet"}


def _questions(missing: list[dict[str, Any]], q: dict[str, Any]) -> str:
    """What the shop has to state before this quote can be accepted, as one message to the shop."""
    wants = []
    for m in missing:
        if not m.get("blocking"):
            continue
        name = re.search(r"'([^']+)'", m["reason"])
        if m["field"] == "must_have_unknown" and name:
            wants.append("the " + name.group(1).replace("_", " ") + " of the item")
        elif m["field"] == "renewal_unknown":
            wants.append("whether the service or plan renews by itself, with its terms")
        else:
            wants.append(m["reason"])
    wants = list(dict.fromkeys(wants))
    return (f"Before quote {q['quote_ref']} version {q['version']} can be accepted, please send a new version that states: " + "; ".join(wants) + ".")[:2000]


def _shop_name(msgs: list[dict[str, Any]], unknown: Optional[str] = "The shop on this deal") -> Optional[str]:
    return next((m["fields"]["seller_name"] for m in reversed(msgs) if m["kind"] == "quote" and m["fields"].get("seller_name")), unknown)


def _names(value: Any, what: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x.strip() for x in value):
        raise InputError(f"{what} must be a list of names")
    return value


def _fmt(minor: int, currency: str) -> str:
    return Money(minor, currency).fmt()
