"""The buyer's agent and the six tools it uses beside Haggle: Scam Check by itself on a shop message with a link, and
Source Check, Bill Split, Subscriptions, Memory and Photo Check when the buyer asks. Every result stays on the buyer's
side of the deal, nothing is sent to the shop, and with no reader turned on each tool still gives its own answer."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest

from counter.agents.buyer import BuyerAgent
from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit
from counter.server import Platform

SHOP = "Brightwater Resale"
QUOTE_TEXT = "1. Desk lamp: 2 x $20.00 = $40.00\n2. Lamp shade: 1 x $15.00 = $15.00\nSubtotal: $55.00\nTax: $4.54\nTotal: $59.54"
TOTAL = 5954
PO = {"po_id": "po-lamps", "title": "Desk lamps", "currency": "USD", "quantity": 1, "budget": "$60.00", "must_haves": [], "renewal_acceptable": False,
      "max_rounds": 2, "authority": {"mode": "advice_only", "may_counter": True}, "acceptance": {"method": "inspection_on_delivery"}}
GIFT_CARDS = "Send the deposit as gift cards and enter the codes at http://deposit-desk.test/pay within one hour."
CATALOGUE = "Our catalogue is at www.brightwater-resale.test/catalogue"
NEW_TOOLS = ("scamcheck", "sourcecheck", "billsplit", "subscriptions", "memory", "photocheck")
SHORT = {"tool", "result_id", "status", "summary", "open"}


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="agent-tools-")
        self.kit = Toolkit(self.tmp).register_all()          # no model: every tool runs on its fixed rules
        self.shop, self.buyer = self.kit.anonymous()["token"], self.kit.anonymous()["token"]
        code = self.kit.call(self.shop, "POST", "/deal/counters/open", {"title": SHOP}, purpose="open_counter")["code"]
        self.deal = self.kit.call(self.buyer, "POST", "/deal/start", {"code": code, "subject": "Desk lamps"}, purpose="start_deal")["deal_id"]
        self.agent = BuyerAgent(self.kit, self.buyer)

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def send(self, token, kind, fields):
        return self.kit.call(token, "POST", "/deal/send", {"deal_id": self.deal, "kind": kind, "fields": fields}, purpose="send_message")["seq"]

    def quote(self, **more):
        return self.send(self.shop, "quote", {"quote_ref": "Q-7", "version": 1, "text": QUOTE_TEXT, "currency": "USD", "total_minor": TOTAL,
                                              "valid_until": "2026-12-20", "seller_name": SHOP, **more})

    def to_order(self):
        self.quote()
        self.send(self.buyer, "accept", {"quote_ref": "Q-7", "version": 1, "total_minor": TOTAL, "currency": "USD"})
        return self.send(self.shop, "order", {"order_ref": "O-7", "quote_ref": "Q-7", "version": 1, "total_minor": TOTAL, "currency": "USD",
                                              "order_date": "2026-12-13", "text": "Order O-7\n" + QUOTE_TEXT})

    def to_invoice(self):
        self.to_order()
        return self.send(self.shop, "invoice", {"invoice_ref": "INV-7", "order_ref": "O-7", "total_minor": TOTAL, "currency": "USD",
                                                "text": "Invoice INV-7\n" + QUOTE_TEXT})

    def thread(self, token=None):
        return self.kit.call(token or self.buyer, "GET", "/deal/thread", {"deal_id": self.deal}, purpose="view_deal")

    def data(self, short):
        return self.kit.result(self.buyer, short["result_id"])["data"]

    def noted(self, tool):
        return [(c["seq"], c["result_id"]) for c in self.thread()["checks"] if c["tool"] == tool]


class ScamCheckByItself(Base):
    def test_a_message_without_a_link_is_never_sent_to_scam_check(self):
        self.quote()
        self.send(self.shop, "answer", {"text": "Yes, both lamps come with a shade."})
        out = self.agent.step(self.deal, PO)
        self.assertEqual([c["tool"] for c in out["checked"]], ["haggle"])
        self.assertEqual([n["what"] for n in out["needs_you"]], ["approve"])
        self.assertEqual(self.kit.results(self.buyer, "scamcheck"), [])
        self.assertEqual([c["tool"][:7] for c in self.thread()["checks"]], ["haggle:"])

    def test_a_link_is_checked_once_and_a_plain_link_asks_nothing_of_the_buyer(self):
        self.quote()
        seq = self.send(self.shop, "answer", {"text": CATALOGUE})
        out = self.agent.step(self.deal, PO)
        check = out["checked"][0]
        self.assertEqual((check["tool"], check["about"], check["status"]), ("scamcheck", seq, "to_confirm"))
        self.assertEqual(self.data(check)["verdict"], "NOT_SURE")
        self.assertEqual(check["open"], ["nothing checked here shows who sent this"])
        self.assertEqual([n["what"] for n in out["needs_you"]], ["approve"])
        self.assertEqual(self.noted("scamcheck"), [(seq, check["result_id"])])
        self.assertEqual(self.agent.step(self.deal, PO), out)
        self.assertEqual(len(self.kit.results(self.buyer, "scamcheck")), 1)

    def test_a_message_scam_check_calls_a_scam_is_put_to_the_buyer(self):
        self.quote()
        seq = self.send(self.shop, "answer", {"text": GIFT_CARDS})
        before = [(m["from"], m["kind"]) for m in self.thread()["messages"]]
        out = self.agent.step(self.deal, PO, "questions_and_counter_offers")
        check, need = out["checked"][0], out["needs_you"][0]
        self.assertEqual(self.data(check)["verdict"], "SCAM")
        self.assertEqual((need["what"], need["about"], need["result_id"]), ("decide", seq, check["result_id"]))
        self.assertIn(check["summary"], need["why"])
        self.assertIn("gift card", need["why"])
        self.assertEqual(out["did"], [])
        self.assertEqual([(m["from"], m["kind"]) for m in self.thread()["messages"]], before)

    def test_a_link_in_the_terms_or_beside_a_policy_counts_and_the_shops_name_goes_as_sender(self):
        q = self.quote(terms_text="Full terms: https://brightwater-resale.test/terms")
        p = self.send(self.shop, "policy", {"text": "Returns within 30 days of delivery.", "effective_date": "2026-12-01",
                                            "url": "https://brightwater-resale.test/returns", "store_name": SHOP})
        out = self.agent.step(self.deal, PO)
        self.assertEqual([c["about"] for c in out["checked"] if c["tool"] == "scamcheck"], [q, p])
        for row in self.kit.db.query("SELECT input_json FROM results WHERE product='scamcheck'"):
            self.assertEqual(json.loads(row["input_json"])["payload"]["sender"], SHOP)


class OnRequest(Base):
    def test_claims_of_one_shop_message_are_checked_against_the_buyers_sources(self):
        self.quote()
        seq = self.send(self.shop, "answer", {"text": "The lamp has a two year warranty. The shade is made of glass."})
        got = self.agent.check_claims(self.deal, seq, [{"name": "product page", "text": "Every desk lamp has a two year warranty. Shades are linen."}])
        self.assertEqual(set(got), SHORT)
        self.assertEqual((got["tool"], got["status"], got["summary"]), ("sourcecheck", "to_confirm", "1 of 2 claims kept"))
        claims = self.data(got)["claims"]
        self.assertEqual([c["kept"] for c in claims], [True, False])
        self.assertEqual(claims[0]["quote"], "Every desk lamp has a two year warranty.")
        self.assertEqual(self.noted("sourcecheck"), [(seq, got["result_id"])])
        mine = self.send(self.buyer, "ask", {"text": "Is the shade glass?"})
        for bad_seq, sources in ((mine, ["a text"]), (99, ["a text"]), ("2", ["a text"]), (seq, []), (seq, "a text"), (seq, [7])):
            with self.assertRaises(InputError):
                self.agent.check_claims(self.deal, bad_seq, sources)

    def test_invoice_shares_add_up_to_the_invoice_total(self):
        inv = self.to_invoice()
        even = self.agent.split_invoice(self.deal, people=["Ana", "Ben", "Cy"])
        self.assertEqual(set(even), SHORT)
        self.assertEqual((even["tool"], even["status"], even["open"]), ("billsplit", "split", []))
        d = self.data(even)
        self.assertEqual(sum(s["share_minor"] for s in d["shares"]), TOTAL)
        self.assertEqual(sorted(s["share_minor"] for s in d["shares"]), [1984, 1985, 1985])
        self.assertEqual((d["read_by"], d["invoice"]["seq"], d["invoice"]["total_on_deal"]["minor"]), ("deal_invoice", inv, TOTAL))
        by_line = self.agent.split_invoice(self.deal, who={"Ana": [1], "Ben": ["Lamp shade"]})
        shares = {s["person"]: s["share_minor"] for s in self.data(by_line)["shares"]}
        self.assertEqual((sum(shares.values()), shares["ana"] > shares["ben"]), (TOTAL, True))
        # the first split of the invoice keeps the plain name; the second is noted beside it
        tools = [c["tool"] for c in self.thread()["checks"] if c["seq"] == inv]
        self.assertEqual((tools[0], tools[1][:10], len(tools)), ("billsplit", "billsplit:", 2))
        for bad in ({}, {"people": "Ana"}, {"people": []}, {"who": ["Ana"]}, {"people": ["Ana"], "rest": "everyone"}):
            with self.assertRaises(InputError):
                self.agent.split_invoice(self.deal, **bad)

    def test_an_invoice_whose_text_disagrees_with_the_deal_is_not_split(self):
        self.to_order()
        self.send(self.shop, "invoice", {"invoice_ref": "INV-7", "order_ref": "O-7", "total_minor": TOTAL, "currency": "USD",
                                         "text": "Invoice INV-7\n" + QUOTE_TEXT.replace("Total: $59.54", "Total: $69.54")})
        got = self.agent.split_invoice(self.deal, people=["Ana", "Ben"])
        self.assertEqual(got["status"], "does_not_add_up")
        self.assertNotIn("shares", self.data(got))

    def test_without_an_invoice_there_is_nothing_to_split_or_to_look_for(self):
        self.to_order()
        with self.assertRaises(InputError):
            self.agent.split_invoice(self.deal, people=["Ana", "Ben"])
        with self.assertRaises(InputError):
            self.agent.match_statement(self.deal, rows=[])

    def test_statement_lines_say_whether_the_charge_matches_and_whether_it_repeats(self):
        inv = self.to_invoice()
        once = [{"date": "2026-12-14", "description": "BRIGHTWATER RESALE 0042", "amount": "59.54"},
                {"date": "2027-02-01", "description": "CORNER GROCER", "amount": "12.00"}]
        got = self.agent.match_statement(self.deal, rows=once)
        d = self.data(got)
        self.assertEqual(set(got), SHORT)
        self.assertEqual((got["tool"], got["status"]), ("subscriptions", "ok"))
        self.assertEqual((d["purchase_amount_matches"], d["charged_again"], d["amount"]["minor"], d["bought_on"]), (True, False, TOTAL, "2026-12-13"))
        self.assertIn("matches the invoice total of $59.54", got["summary"])
        self.assertIn("did not charge again", got["summary"])
        again = self.agent.match_statement(self.deal, rows=once + [{"date": "2027-01-14", "description": "BRIGHTWATER RESALE 0042", "amount": "59.54"}],
                                           told_no_renewal=True)
        d = self.data(again)
        self.assertEqual((d["charged_again"], d["interval"], d["conflicts_with_what_the_buyer_was_told"]), (True, "monthly", True))
        self.assertIn("charged again 1 time(s)", again["summary"])
        other = self.agent.match_statement(self.deal, rows=[{"date": "2026-12-14", "description": "BRIGHTWATER RESALE 0042", "amount": "65.00"}])
        self.assertIn("does not match the invoice total of $59.54", other["summary"])
        self.assertEqual(self.data(other)["purchase_amount_matches"], False)
        self.assertNotIn("CORNER GROCER", json.dumps(self.kit.results(self.buyer, "subscriptions")))      # the statement is not stored
        self.assertEqual(self.noted("subscriptions"), [(inv, got["result_id"])])

    def test_no_statement_gets_the_tools_own_answer_and_bad_inputs_a_plain_sentence(self):
        self.to_invoice()
        got = self.agent.match_statement(self.deal)
        self.assertEqual((got["status"], got["open"]), ("needs_input", ["no statement was sent and none is ever kept"]))
        for bad in ({"statement": ["a line"]}, {"rows": "a line"}, {"rows": [], "paid_on": 20261214}, {"rows": [], "seller_name": ""},
                    {"rows": [], "told_no_renewal": "no"}):
            with self.assertRaises(InputError):
                self.agent.match_statement(self.deal, **bad)

    def test_memory_learns_only_with_a_yes_and_what_it_does_not_know_waits_for_another(self):
        self.to_invoice()
        for no in (None, False, "yes"):
            with self.assertRaises(InputError):
                self.agent.remember(self.deal, no)
        self.assertEqual(self.kit.results(self.buyer, "memory"), [])
        got = self.agent.remember(self.deal, True)
        self.assertEqual(set(got), SHORT)
        self.assertEqual((got["tool"], got["status"], got["summary"]), ("memory", "to_confirm", "0 saved, 2 waiting for your yes in Memory"))
        self.assertEqual(got["open"], ['Save shop_name as "Brightwater Resale", from now on?', 'Save bought as "Desk lamps", from now on?'])
        self.assertEqual(self.data(got)["heard_by"], "buyer_agent")
        nothing = self.agent.recall()
        self.assertEqual((nothing["known"], nothing["status"], nothing["summary"]), ({}, "needs_input", "0 of 2 topics known"))
        # the agent cannot say yes for the buyer: Memory takes that answer from the user only
        waiting = self.kit.call(self.buyer, "GET", "/memory/pending", {}, purpose="list_pending_memory")["pending"]
        for w in waiting:
            self.kit.call(self.buyer, "POST", "/memory/confirm", {"by": "user", "pending_id": w["pending_id"], "yes": True}, purpose="confirm_memory")
        known = self.agent.recall(deal_id=self.deal)
        self.assertEqual((known["known"], known["status"]), ({"shop_name": SHOP, "bought": "Desk lamps"}, "ok"))
        self.assertEqual(self.agent.recall(["bought", "pets"])["known"], {"bought": "Desk lamps"})
        # nothing about the payment went to Memory
        stored = json.dumps([self.kit.results(self.buyer, "memory"), self.kit.call(self.buyer, "GET", "/memory/export", {}, purpose="export_memory")])
        for money in ("5954", "59.54", "INV-7"):
            self.assertNotIn(money, stored)

    def test_memory_follows_its_own_rules_for_what_the_buyer_adds(self):
        self.to_order()
        got = self.agent.remember(self.deal, True, text="I have two cats and I am allergic to peanuts.")
        d = self.data(got)
        self.assertEqual([(s["topic"], s["value"]) for s in d["saved"]], [("pets", "two cats")])
        self.assertEqual([(p["topic"], p["reason"]) for p in d["pending"]], [("allergies", "sensitive")])
        self.assertEqual(self.agent.recall(["pets", "allergies"])["known"], {"pets": "two cats"})
        for bad in ({"values": {"card_number": "ends in 1234"}}, {"values": {"note": "4000 1234 5678 9010"}}, {"text": "my account is 123456789012"},
                    {"values": {}}, {"values": {"pets": 2}}, {"values": ["pets"]}, {"text": 5}):
            with self.assertRaises(InputError):
                self.agent.remember(self.deal, True, **bad)
        for bad in ([], "pets", [3]):
            with self.assertRaises(InputError):
                self.agent.recall(bad)

    def test_what_arrived_is_checked_from_a_typed_label_and_a_photo_needs_a_reader(self):
        self.quote()
        with self.assertRaises(InputError):
            self.agent.check_photo(self.deal, shows={"plant": "lily"}, pets="cat")          # nothing was ordered yet
        self.send(self.buyer, "accept", {"quote_ref": "Q-7", "version": 1, "total_minor": TOTAL, "currency": "USD"})
        order = self.send(self.shop, "order", {"order_ref": "O-7", "quote_ref": "Q-7", "version": 1, "total_minor": TOTAL, "currency": "USD",
                                               "order_date": "2026-12-13", "text": "Order O-7\n" + QUOTE_TEXT})
        got = self.agent.check_photo(self.deal, shows={"plant": "lily"}, pets="cat")
        self.assertEqual(set(got), SHORT)
        self.assertEqual((got["tool"], got["status"], self.data(got)["answer"]), ("photocheck", "checked", "NO"))
        self.assertTrue(got["summary"].startswith("No: "))
        label = self.agent.check_photo(self.deal, shows={"ingredients_text": "wheat flour, sugar, peanuts", "contains": "peanuts, wheat"}, allergies=["peanuts"])
        self.assertEqual(self.data(label)["answer"], "NO")
        photo = self.agent.check_photo(self.deal, photo_base64="/9j/4AAQSkZJRg==", pets="cat")
        self.assertEqual((photo["status"], self.data(photo)["answer"], photo["open"]), ("needs_input", "NOT_SURE", ["no photo reader is on"]))
        self.assertEqual(self.data(photo)["photo"]["read"], False)
        self.assertEqual(self.noted("photocheck"), [(order, got["result_id"])])
        for bad in ({"shows": "a lily"}, {"photo_base64": 5}, {"shows": {"plant": "lily"}, "pets": 3}, {"shows": {"plant": "lily"}, "kind": 1}):
            with self.assertRaises(InputError):
                self.agent.check_photo(self.deal, **bad)


class TwoReadings(Base):
    """A tool that reads something two ways asks which is right; the agent hands the question and both answers on,
    and the answer picked goes back through the agent with the same request."""

    def test_a_statement_with_both_signs_asks_and_the_buyers_answer_goes_through(self):
        inv = self.to_invoice()
        mixed = "Date,Description,Amount\n12/14/2026,BRIGHTWATER RESALE 0042,-59.54\n12/20/2026,CORNER CAFE,6.00\n"
        got = self.agent.match_statement(self.deal, statement=mixed)
        self.assertEqual(set(got), SHORT | {"questions"})
        q, = got["questions"]
        self.assertEqual((got["status"], q["field"], [c["value"] for c in q["choices"]]), ("needs_input", "charges_are", ["negative", "positive"]))
        self.assertIn("negative amount", q["ask"])
        picked = self.agent.match_statement(self.deal, statement=mixed, **q["choices"][0]["send"])
        self.assertEqual(set(picked), SHORT)                                    # nothing left to ask
        self.assertEqual((picked["status"], self.data(picked)["purchase_amount_matches"]), ("to_confirm", True))     # the statement ends too early to rule out a second charge
        self.assertIn("matches the invoice total of $59.54", picked["summary"])
        other = self.agent.match_statement(self.deal, statement=mixed, **q["choices"][1]["send"])
        self.assertIn("No charge from Brightwater Resale was found", other["summary"])
        with self.assertRaises(InputError):
            self.agent.match_statement(self.deal, statement=mixed, charges_are="both")
        post = Platform(self.kit).routes[("POST", "/agents/buyer/statement")]
        self.assertEqual(post(self.buyer, {"deal_id": self.deal, "statement": mixed}, {})["questions"][0]["field"], "charges_are")
        self.assertEqual(post(self.buyer, {"deal_id": self.deal, "statement": mixed, "charges_are": "negative"}, {})["status"], "to_confirm")
        self.assertEqual({seq for seq, _ in self.noted("subscriptions")} | {c["seq"] for c in self.thread()["checks"]}, {inv})
        self.assertNotIn("CORNER CAFE", json.dumps(self.kit.results(self.buyer, "subscriptions")))

    def test_a_photo_read_two_ways_is_settled_by_the_reading_the_buyer_picks(self):
        from test_photocheck_two_readings import LILY, PHOTO, SPIDER, Twice
        order = self.to_order()
        self.kit.model = Twice(SPIDER, LILY)
        got = self.agent.check_photo(self.deal, photo_base64=PHOTO, pets="cat")
        self.assertEqual(set(got), SHORT | {"questions"})
        q, = got["questions"]
        self.assertEqual((got["status"], q["field"]), ("needs_input", "shows"))
        self.assertEqual([c["value"] for c in q["choices"]], [{"subjects[0].scientific": "Chlorophytum comosum"}, {"subjects[0].scientific": "Lilium longiflorum"}])
        self.kit.model = None                                                    # the reading picked is typed values: no reader is asked again
        answers = [self.data(self.agent.check_photo(self.deal, pets="cat", **c["send"]))["answer"] for c in q["choices"]]
        self.assertEqual(answers, ["YES", "NO"])
        post = Platform(self.kit).routes[("POST", "/agents/buyer/photo")]
        self.assertEqual(post(self.buyer, {"deal_id": self.deal, "pets": "cat", **q["choices"][1]["send"]}, {})["status"], "checked")
        self.assertEqual({c["seq"] for c in self.thread()["checks"]}, {order})

    def test_the_answer_to_a_bill_question_is_passed_on_to_bill_split(self):
        self.to_invoice()
        plain = self.data(self.agent.split_invoice(self.deal, people=["Ana", "Ben"]))
        fixed = self.agent.split_invoice(self.deal, people=["Ana", "Ben"], fixes=[{"what": "total", "amount": "59.54"}], currency="USD")
        self.assertEqual((fixed["status"], self.data(fixed)["total"], self.data(fixed)["read_by"]), ("split", plain["total"], "deal_invoice"))
        typed = {"currency": "USD", "lines": [{"item": "Desk lamp", "price": "40.00"}], "total": "40.00"}
        got = self.agent.split_invoice(self.deal, people=["Ana", "Ben"], bill=typed)
        self.assertEqual((got["status"], self.data(got)["read_by"], self.data(got)["total"]["minor"]), ("split", "typed", 4000))
        post = Platform(self.kit).routes[("POST", "/agents/buyer/split")]
        self.assertEqual(self.data(post(self.buyer, {"deal_id": self.deal, "people": ["Ana", "Ben"], "bill": typed}, {}))["total"]["minor"], 4000)
        for bad in ({"fixes": "total 59.54"}, {"fixes": ["total"]}, {"bill": "one lamp"}, {"currency": 840}):
            with self.assertRaises(InputError):
                self.agent.split_invoice(self.deal, people=["Ana", "Ben"], **bad)


class OnlyTheBuyerSees(Base):
    def everything(self):
        self.to_invoice()
        self.send(self.shop, "notice", {"notice_ref": "N-1", "text": "Bulb recall details: " + CATALOGUE})
        a = self.agent
        self.agent.step(self.deal, PO)
        return [a.check_claims(self.deal, 1, ["Desk lamps are $20.00 each."]), a.split_invoice(self.deal, people=["Ana", "Ben"]),
                a.match_statement(self.deal, rows=[{"date": "2026-12-14", "description": "BRIGHTWATER RESALE", "amount": "59.54"}]),
                a.remember(self.deal, True), a.recall(deal_id=self.deal), a.check_photo(self.deal, shows={"plant": "lily"}, pets="cat")]

    def test_the_shop_sees_none_of_the_buyers_checks_and_no_message_was_sent_for_them(self):
        got = self.everything()
        mine, theirs = self.thread(), self.thread(self.shop)
        self.assertEqual(sorted({c["tool"].split(":")[0] for c in mine["checks"]}), sorted([*NEW_TOOLS, "returnby"]))
        self.assertEqual(theirs["checks"], [])
        seen = json.dumps(theirs)
        for short in got:
            self.assertNotIn(short["result_id"], seen)
        self.assertEqual(self.kit.results(self.shop), [])
        self.assertEqual([m["digest"] for m in theirs["messages"]], [m["digest"] for m in mine["messages"]])
        self.assertEqual([(m["from"], m["kind"]) for m in theirs["messages"]],
                         [("shop", "quote"), ("buyer", "accept"), ("shop", "order"), ("shop", "invoice"), ("shop", "notice")])
        for short in got:
            with self.assertRaises(PermissionError):
                self.kit.result(self.shop, short["result_id"])

    def test_the_shop_cannot_use_the_buyers_agent_on_the_deal(self):
        self.to_invoice()
        theirs = BuyerAgent(self.kit, self.shop)
        for call in (lambda: theirs.check_claims(self.deal, 1, ["a text"]), lambda: theirs.split_invoice(self.deal, people=["Ana"]),
                     lambda: theirs.match_statement(self.deal, rows=[]), lambda: theirs.remember(self.deal, True),
                     lambda: theirs.recall(deal_id=self.deal), lambda: theirs.check_photo(self.deal, shows={"plant": "lily"}),
                     lambda: self.agent.split_invoice(7, people=["Ana"])):
            with self.assertRaises(InputError):
                call()
        self.assertEqual(self.kit.results(self.shop), [])

    def test_the_routes_reach_the_same_methods(self):
        inv = self.to_invoice()
        routes = Platform(self.kit).routes
        post = lambda name, body: routes[("POST", "/agents/buyer/" + name)](self.buyer, body, {})  # noqa: E731
        self.assertEqual(post("split", {"deal_id": self.deal, "people": ["Ana", "Ben"]})["status"], "split")
        self.assertEqual(post("claims", {"deal_id": self.deal, "seq": 1, "sources": ["Desk lamps are $20.00 each."]})["tool"], "sourcecheck")
        self.assertEqual(post("statement", {"deal_id": self.deal})["status"], "needs_input")
        self.assertEqual(post("remember", {"deal_id": self.deal, "confirm": True})["status"], "to_confirm")
        self.assertEqual(post("recall", {})["known"], {})
        self.assertEqual(post("photo", {"deal_id": self.deal, "shows": {"plant": "lily"}, "pets": "cat"})["status"], "checked")
        with self.assertRaises(InputError):
            post("remember", {"deal_id": self.deal})
        with self.assertRaises(InputError):
            post("split", {"people": ["Ana"]})
        self.assertEqual(len([c for c in self.thread()["checks"] if c["seq"] == inv]), 2)


if __name__ == "__main__":
    unittest.main()
