"""Bill Split through the gateway: a typed bill, a Counter deal's invoice, a photo and a message with and without a
reader, bills that do not add up, each case that asks instead of guessing, remembered groups and workspace privacy."""
from __future__ import annotations

import base64
import copy
import json
import random
import shutil
import tempfile
import unittest

from counter.billsplit.service import PRODUCT, RULE_VERSION
from counter.core.envelope import check_envelope
from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit
from counter.core.model import ModelMalformed, ModelTimeout
from counter.deal.service import PRODUCT as DEAL

JPEG = b"\xff\xd8\xff\xe0" + b"receipt-bytes" * 8
PHOTO = base64.b64encode(JPEG).decode()
BILL = {"currency": "USD", "lines": [{"item": "Meatballs", "price": "12.00"}, {"item": "Margherita", "price": "18.00"},
                                     {"item": "Tiramisu", "price": "9.00"}], "subtotal": "39.00", "tax": "3.46", "total": "42.46"}
WHO = {"Ana": [1], "Ben": [2], "me": [2, 3]}
COPIED = {"currency": "USD", "lines": [{"item": "MEATBALLS", "qty": "1", "price": "12.00"}, {"item": "MARGHERITA", "qty": "1", "price": "18.00"},
                                       {"item": "TIRAMISU", "qty": "1", "price": "9.00"}],
          "subtotal": "39.00", "charges": [{"label": "Tax", "kind": "tax", "amount": "3.46", "included": False}], "total": "42.46", "unclear": []}
MAPPED = {"people": ["ana", "ben", "you"], "lines": [{"line": 1, "who": ["ana"], "parts": None}, {"line": 2, "who": ["ben", "you"], "parts": None},
                                                     {"line": 3, "who": ["you"], "parts": None}],
          "rest": None, "tip": {"percent": "20"}, "fixes": [], "tip_confirmed": False, "remember": None, "unclear": []}
INVOICE = ("Invoice INV-0007\nFor: Ana\nJob: J-12 v2\nIssued: 2026-12-13\n\n1. Oak shelf: 2 each x $20.00 = $40.00\n2. Fitting: 1 hour x $30.00 = $30.00\n\n"
           "Subtotal: $70.00\nDiscount (10%): -$7.00\nTax (8%): $5.04\nTotal: $68.04\nDeposit paid: $0.00\nBalance due: $68.04")


SAME = object()


class Scripted:
    """A stand-in reader: answers with the next scripted reply, or raises it; with nothing left it times out. A photo is
    read twice: the second reading (its task ends in "#2") repeats the first unless `second` gives another reply."""
    name = "scripted"

    def __init__(self, *replies, second=SAME):
        self.replies, self.calls, self.second, self.last = list(replies), [], second, None

    def read(self, task, instructions, text="", images=()):
        self.calls.append({"task": task, "instructions": instructions, "text": text, "images": tuple(images)})
        if task.endswith("#2"):
            reply = copy.deepcopy(self.last) if self.second is SAME else self.second
        else:
            reply = self.last = self.replies.pop(0) if self.replies else ModelTimeout("nothing scripted")
        if isinstance(reply, Exception):
            raise reply
        return reply


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="bs-")
        self.reader = Scripted()
        self.kit = Toolkit(self.tmp, model=self.reader).register(PRODUCT)
        self.me = self.kit.anonymous()["token"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def script(self, *replies, **more):
        self.reader = self.kit.model = Scripted(*replies, **more)

    def split(self, token=None, **payload):
        return self.kit.call(token or self.me, "POST", "/billsplit/split", payload, purpose="split_bill")

    def remember(self, token=None, **payload):
        return self.kit.call(token or self.me, "POST", "/billsplit/remember", payload, purpose="remember_split_habits")

    def habits(self, token=None):
        return self.kit.call(token or self.me, "GET", "/billsplit/habits", {}, purpose="view_split_habits")

    def shares(self, r):
        return {s["person"]: s["share_minor"] for s in r["data"]["shares"]}


class TypedBill(Base):
    def test_everyones_share_in_minor_units(self):
        r = self.split(bill=BILL, who=WHO, add_tip={"percent": "20"})
        d = r["data"]
        self.assertEqual(check_envelope(r), [])
        self.assertEqual((r["status"], r["rule_version"], d["outcome"], d["read_by"], d["mapped_by"], d["adds_up"]),
                         ("split", RULE_VERSION, "split", "typed", "typed", True))
        self.assertEqual(self.shares(r), {"ana": 1546, "ben": 1160, "you": 2320})
        self.assertEqual((d["bill_total"]["minor"], d["tip_added"]["minor"], d["total"], sum(self.shares(r).values())),
                         (4246, 780, {"minor": 5026, "currency": "USD", "display": "$50.26"}, 5026))
        self.assertEqual(d["shares"][2], {"person": "you", "share": {"minor": 2320, "currency": "USD", "display": "$23.20"}, "share_minor": 2320,
                                          "lines": [2, 3], "had": "1/2 Margherita, Tiramisu"})
        self.assertEqual(d["who"][1], {"line": 2, "item": "Margherita", "amount": {"minor": 1800, "currency": "USD", "display": "$18.00"},
                                       "parts": {"ben": "1/2", "you": "1/2"}})
        self.assertEqual((r["evidence"][0]["kind"], r["missing"]), ("computation", []))
        self.assertEqual(self.reader.calls, [])

    def test_gateway_shares_always_add_up(self):
        rng = random.Random(7)
        for _ in range(40):
            prices = [rng.randint(1, 9999) for _ in range(rng.randint(1, 6))]
            tax = sum(prices) * 8 // 100
            people = [f"p{i}" for i in range(rng.randint(1, 5))]
            who = {p: [] for p in people}
            for i in range(len(prices)):
                for p in rng.sample(people, rng.randint(1, len(people))):
                    who[p].append({"line": i + 1, "parts": rng.randint(1, 3)})
            r = self.split(bill={"currency": "EUR", "lines": [{"item": f"i{i}", "price_minor": v} for i, v in enumerate(prices)],
                                 "tax_minor": tax, "total_minor": sum(prices) + tax}, who={p: v for p, v in who.items() if v})
            self.assertEqual((r["status"], sum(self.shares(r).values())), ("split", sum(prices) + tax))

    def test_amounts_are_text_or_minor_units_never_floats(self):
        for bad in ({"bill": {**BILL, "total": 42.46}}, {"bill": {**BILL, "total": 4246}}, {"bill": BILL, "who": {"ana": [1.5]}},
                    {"bill": BILL, "who": WHO, "add_tip": 5}, {"bill": BILL, "who": WHO, "add_tip": {"amount": 5.0}},
                    {"bill": BILL, "who": WHO, "fixes": [{"what": "total", "amount": 42.46}]}, {"bill": {**BILL, "currency": "BTC"}},
                    {"bill": BILL, "who": {"ana": ["soup"]}}, {"bill": BILL, "people": [7]}, {"invoice_text": INVOICE, "currency": "XXX"}):
            with self.subTest(bad=bad):
                with self.assertRaises(InputError):
                    self.split(**bad)

    def test_pasted_invoice_text(self):
        r = self.split(invoice_text=INVOICE, currency="usd", who={"ana": [1, {"line": 2, "parts": 2}], "ben": [{"line": 2, "parts": 1}]})
        self.assertEqual((r["status"], r["data"]["read_by"], self.shares(r)), ("split", "invoice_text", {"ana": 5832, "ben": 972}))
        self.assertEqual(r["data"]["skipped_lines"], ["Deposit paid: $0.00", "Balance due: $68.04"])
        r = self.split(invoice_text=INVOICE, who={"ana": "all"})
        self.assertEqual((r["status"], r["data"]["reason"], r["missing"][0]["field"]), ("needs_input", "currency", "bill.currency"))


class DoesNotAddUp(Base):
    def test_never_split_and_the_misread_line_is_named(self):
        bill = {**BILL, "lines": [BILL["lines"][0], {"item": "Margherita", "price": "78.00"}, BILL["lines"][2]]}
        r = self.split(bill=bill, who=WHO, add_tip={"percent": "20"})
        d = r["data"]
        self.assertEqual(check_envelope(r), [])
        self.assertEqual((r["status"], d["outcome"], d["adds_up"], d["reason"]), ("does_not_add_up", "does_not_add_up", False, "items"))
        self.assertNotIn("shares", d)
        self.assertEqual(d["suspect"], {"kind": "line", "line": 2, "item": "Margherita", "read_as": {"minor": 7800, "currency": "USD", "display": "$78.00"},
                                        "would_add_up": {"minor": 1800, "currency": "USD", "display": "$18.00"}})
        self.assertEqual((d["gap"]["minor"], d["sums"]["items"]["minor"], d["sums"]["subtotal"]["minor"]), (-6000, 9900, 3900))
        self.assertIn("Line 2, Margherita $78.00, looks misread", r["missing"][0]["ask"])
        fixed = self.split(bill=bill, who=WHO, fixes=[{"what": "2", "amount": "18.00"}])
        self.assertEqual((fixed["status"], sum(self.shares(fixed).values())), ("split", 4246))
        again = self.kit.correct(self.me, r["result_id"], {"bill.lines.1.price": "18.00"})
        self.assertEqual((again["old_status"], again["new_status"]), ("does_not_add_up", "split"))

    def test_a_wrong_total_with_or_without_a_who_table(self):
        for more in ({}, {"who": WHO}, {"people": ["ana", "ben"], "rest": True}, {"message": "split it evenly between Ana and me"}):
            with self.subTest(more=more):
                r = self.split(bill={**BILL, "total": "45.00"}, **more)
                self.assertEqual((r["status"], r["data"]["suspect"], r["solved"] if "solved" in r else None), ("does_not_add_up", None, None))
                self.assertIn("I won't split a bill that doesn't add up", r["data"]["summary"])
        self.assertEqual(len(self.reader.calls), 1)         # only the message was worth a reader: it could have held the correction


class AsksInsteadOfGuessing(Base):
    def ask(self, reason, field, **payload):
        r = self.split(**payload)
        self.assertEqual((r["status"], r["data"]["outcome"], r["data"]["reason"], r["missing"][0]["field"], r["missing"][0]["blocking"]),
                         ("needs_input", "needs_input", reason, field, True))
        self.assertNotIn("shares", r["data"])
        self.assertEqual(r["missing"][0]["ask"], r["data"]["question"])
        return r

    def test_a_line_nobody_had(self):
        r = self.ask("unassigned", "who", bill=BILL, who={"ana": [1], "ben": [2]})
        self.assertEqual((r["data"]["question"], r["data"]["lines"]), ("Who had Tiramisu?", [3]))
        self.assertEqual(self.split(bill=BILL, who={"ana": [1], "ben": [2]}, rest=["ana", "ben"])["status"], "split")

    def test_a_tip_over_fifty_percent(self):
        self.ask("big_tip", "tip_confirmed", bill=BILL, who=WHO, add_tip="60%")
        self.ask("big_tip", "tip_confirmed", bill=BILL, who=WHO, add_tip={"amount": "30.00"})
        self.ask("big_tip", "tip_confirmed", bill=BILL, who=WHO, add_tip={"amount_minor": 3000})
        r = self.split(bill=BILL, who=WHO, add_tip="60%", tip_confirmed=True)
        self.assertEqual((r["status"], r["data"]["tip_added"]["minor"]), ("split", 2340))

    def test_a_second_tip_on_a_printed_one(self):
        tipped = {**BILL, "tip": "5.00", "total": "47.46"}
        self.ask("double_tip", "tip_confirmed", bill=tipped, who=WHO, add_tip={"percent": "10"})
        r = self.split(bill=tipped, who=WHO, add_tip={"percent": "10"}, tip_confirmed=True)
        self.assertEqual((r["status"], r["data"]["total"]["minor"]), ("split", 5136))
        self.assertEqual(self.split(bill=tipped, who=WHO)["data"]["total"]["minor"], 4746)

    def test_no_bill_nobody_named_an_unreadable_price_and_an_unknown_group(self):
        self.ask("no_bill", "bill")
        self.ask("no_who", "who", bill=BILL)
        self.ask("no_who", "who", bill=BILL, people=["ana", "ben"])
        self.ask("unreadable", "bill", bill={**BILL, "lines": [{"item": "Meatballs", "price": "1?.?0"}] + BILL["lines"][1:]}, who=WHO)
        self.ask("unknown_group", "people", bill=BILL, people="the gang", rest=True)
        self.ask("zero_total", "bill", bill={"currency": "USD", "lines": [{"item": "Water", "price": "0.00"}], "total": "0.00"}, who={"ana": "all"})


class DealInvoice(Base):
    def setUp(self):
        super().setUp()
        self.kit.register(DEAL)
        self.shop = self.kit.anonymous()["token"]
        code = self.deal_post(self.shop, "counters/open", "open_counter", title="Corner joinery")["code"]
        self.deal = self.deal_post(self.me, "start", "start_deal", code=code, subject="Shelves")["deal_id"]

    def deal_post(self, token, path, purpose, **payload):
        return self.kit.call(token, "POST", "/deal/" + path, payload, purpose=purpose)

    def send(self, token, kind, fields):
        return self.deal_post(token, "send", "send_message", deal_id=self.deal, kind=kind, fields=fields)

    def to_invoice(self, text=INVOICE, total=6804):
        self.send(self.shop, "quote", {"quote_ref": "Q-1", "version": 1, "text": "Shelves fitted", "currency": "USD", "total_minor": total,
                                       "valid_until": "2026-12-20"})
        self.send(self.me, "accept", {"quote_ref": "Q-1", "version": 1, "total_minor": total, "currency": "USD"})
        self.send(self.shop, "order", {"order_ref": "O-1", "quote_ref": "Q-1", "version": 1, "total_minor": total, "currency": "USD",
                                       "order_date": "2026-12-13", "text": "Order O-1"})
        self.send(self.shop, "invoice", {"invoice_ref": "INV-0007", "order_ref": "O-1", "total_minor": total, "currency": "USD", "text": text})

    def test_the_invoice_on_a_deal_is_the_bill(self):
        self.to_invoice()
        r = self.split(deal_id=self.deal, who={"me": [1], "ana": [2]})
        d = r["data"]
        self.assertEqual((r["status"], d["read_by"], self.shares(r)), ("split", "deal_invoice", {"you": 3888, "ana": 2916}))
        self.assertEqual((d["invoice"]["invoice_ref"], d["invoice"]["total_on_deal"]["minor"], d["total"]["minor"]), ("INV-0007", 6804, 6804))
        ev = r["evidence"][0]
        self.assertEqual((ev["kind"], ev["permitted_use"], ev["quote"], ev["locator"]["kind"]), ("seller_claim", "seller_claim", INVOICE, "invoice"))
        self.assertEqual(self.split(self.shop, deal_id=self.deal, who={"ana": "all"})["status"], "split")       # the shop is on the deal too

    def test_no_invoice_yet_is_a_question(self):
        r = self.split(deal_id=self.deal, who={"me": "all"})
        self.assertEqual((r["status"], r["data"]["reason"], r["missing"][0]["field"]), ("needs_input", "no_invoice", "deal_id"))

    def test_an_invoice_whose_text_disagrees_with_the_deal_is_never_split(self):
        self.to_invoice(INVOICE.replace("Total: $68.04", "Total: $86.04"))
        r = self.split(deal_id=self.deal, who={"me": "all"})
        self.assertEqual((r["status"], r["data"]["adds_up"]), ("does_not_add_up", False))
        self.assertNotIn("shares", r["data"])

    def test_a_total_that_adds_up_in_the_text_but_not_on_the_deal(self):
        self.to_invoice(total=6840)
        r = self.split(deal_id=self.deal, who={"me": "all"})
        self.assertEqual((r["status"], r["data"]["reason"], r["data"]["suspect"]["kind"]), ("does_not_add_up", "deal_total", "total"))
        self.assertIn("$68.04", r["data"]["summary"])
        self.assertIn("$68.40", r["data"]["summary"])

    def test_a_workspace_that_is_not_on_the_deal_learns_nothing(self):
        self.to_invoice()
        other = self.kit.anonymous()["token"]
        for deal_id in (self.deal, "deal_nosuch"):
            with self.assertRaises(PermissionError):
                self.split(other, deal_id=deal_id, who={"me": "all"})


class NoDealsHere(Base):
    def test_without_the_counter_a_deal_id_opens_nothing(self):
        with self.assertRaises(PermissionError):
            self.split(deal_id="deal_x", who={"me": "all"})


class NoReader(Base):
    def setUp(self):
        super().setUp()
        self.kit.model = None

    def test_a_photo_alone_asks_for_the_bill_and_is_not_kept(self):
        r = self.split(photo_base64=PHOTO, who=WHO)
        self.assertEqual((r["status"], r["data"]["reason"], r["missing"][0]["field"]), ("needs_input", "no_reader", "bill"))
        self.assertIn("bill.lines", r["missing"][0]["ask"])
        self.assertEqual(self.kit.db.query("SELECT * FROM blobs"), [])
        stored = json.loads(self.kit.db.one("SELECT input_json FROM results WHERE result_id=?", (r["result_id"],))["input_json"])["payload"]
        self.assertEqual(stored, {"who": WHO})

    def test_free_text_asks_for_the_table(self):
        r = self.split(bill=BILL, message="Ana had the meatballs, Ben and I split the margherita, the tiramisu was mine")
        self.assertEqual((r["status"], r["data"]["reason"], r["missing"][0]["field"]), ("needs_input", "no_reader", "who"))
        self.assertEqual([l["item"] for l in r["data"]["lines"]], ["Meatballs", "Margherita", "Tiramisu"])


class WithAReader(Base):
    MESSAGE = "Ana had the meatballs, Ben and I split the margherita, the tiramisu was mine, tip 20%"

    def test_the_reader_copies_the_photo_and_maps_the_message_and_code_splits(self):
        self.script(COPIED, MAPPED)
        r = self.split(photo_base64=PHOTO, message=self.MESSAGE)
        d = r["data"]
        self.assertEqual((r["status"], d["read_by"], d["mapped_by"], self.shares(r)), ("split", "model", "model", {"ana": 1546, "ben": 1160, "you": 2320}))
        first, again, mapping = self.reader.calls
        self.assertEqual((first["task"], first["images"], mapping["task"], mapping["images"]), ("billsplit_copy", (JPEG,), "billsplit_who_had_what", ()))
        self.assertEqual((again["task"], again["images"]), ("billsplit_copy#2", (JPEG,)))
        self.assertTrue(again["instructions"].startswith(first["instructions"]) and again["instructions"] != first["instructions"])
        self.assertIn("1. MEATBALLS 12.00\n2. MARGHERITA 18.00\n3. TIRAMISU 9.00", mapping["text"])
        self.assertIn(self.MESSAGE, mapping["text"])
        ref = d["photo"]["photo_ref"]
        self.assertEqual(self.kit.blobs.get(self.kit.db, self.kit.session(self.me)["workspace_id"], ref), JPEG)
        stored = json.loads(self.kit.db.one("SELECT input_json FROM results WHERE result_id=?", (r["result_id"],))["input_json"])["payload"]
        self.assertEqual(stored, {"message": self.MESSAGE, "photo_ref": ref})

    def test_a_misread_photo_is_caught_by_the_sums(self):
        wrong = {**COPIED, "lines": [COPIED["lines"][0], {"item": "MARGHERITA", "price": "78.00"}, COPIED["lines"][2]]}
        self.script(wrong)
        r = self.split(photo_base64=PHOTO, who=WHO)
        self.assertEqual((r["status"], r["data"]["suspect"]["line"], r["data"]["suspect"]["would_add_up"]["display"]), ("does_not_add_up", 2, "$18.00"))
        self.script({**COPIED, "total": 42.46, "subtotal": 39, "lines": [{"item": "A", "price": 12}, {"item": "B", "price": 18.0}, {"item": "C", "price": 9}]})
        r = self.split(photo_base64=PHOTO, who={"ana": "all"})           # bare numbers are the digits the reader copied
        self.assertEqual((r["status"], r["data"]["total"]["minor"]), ("split", 4246))

    def test_a_reader_that_fixes_the_total_cannot_hide_a_misread(self):
        self.script({**COPIED, "subtotal": None, "lines": COPIED["lines"][:2], "total": "33.46"})         # dropped a line and "fixed" the sum
        with self.assertRaises(InputError) as e:                  # the who table names line 3, which the copy no longer has
            self.split(photo_base64=PHOTO, who=WHO)
        self.assertIn("there is no line 3", str(e.exception))
        self.script({**COPIED, "subtotal": None, "lines": COPIED["lines"][:2], "total": "33.46"})
        r = self.split(photo_base64=PHOTO, people=["ana", "ben"], rest=True)     # an even split still shows what was read
        self.assertEqual((r["status"], [w["item"] for w in r["data"]["who"]], r["data"]["bill_total"]["display"]),
                         ("split", ["MEATBALLS", "MARGHERITA"], "$33.46"))

    def test_a_reader_that_times_out_or_returns_malformed_output_asks(self):
        for bad in (ModelTimeout("late"), ModelMalformed("junk"), "split it evenly", [COPIED], {"lines": "pizza"}, {"lines": [7]}):
            with self.subTest(bad=bad):
                self.script(bad)
                r = self.split(photo_base64=PHOTO, who=WHO)
                self.assertEqual((r["status"], r["data"]["reason"], r["missing"][0]["field"]), ("needs_input", "unread_photo", "bill"))
        for bad in (ModelTimeout("late"), ModelMalformed("junk"), "ana pays", None):
            with self.subTest(mapping=bad):
                self.script(bad)
                r = self.split(bill=BILL, message=self.MESSAGE)
                self.assertEqual((r["status"], r["data"]["reason"], r["missing"][0]["field"]), ("needs_input", "unmapped_message", "who"))

    def test_a_mapping_that_guesses_or_lies_never_moves_money_unseen(self):
        for name, reply, reason in (
                ("leaves a line out", {**MAPPED, "lines": MAPPED["lines"][:2]}, "unassigned"),
                ("names a line that is not there", {**MAPPED, "lines": MAPPED["lines"][:2] + [{"line": 9, "who": ["you"]}]}, "unassigned"),
                ("parts that are not parts", {**MAPPED, "lines": MAPPED["lines"][:2] + [{"line": 3, "who": ["you", "ben"], "parts": ["most", "rest"]}]}, "parts"),
                ("a huge tip", {**MAPPED, "tip": {"percent": "500"}}, "big_tip"),
                ("lines is text", {**MAPPED, "lines": "everything to ben"}, "unassigned"),
                ("its own answer", {"shares": {"ben": 4246}, "status": "split"}, "unassigned")):
            with self.subTest(name):
                self.script(reply)
                r = self.split(bill=BILL, message=self.MESSAGE)
                self.assertEqual((r["status"], r["data"]["reason"]), ("needs_input", reason))
                self.assertNotIn("shares", r["data"])
        self.script({**MAPPED, "tip": {"amount": 5}})               # a bare 5 is five dollars as written, not five cents
        self.assertEqual(self.split(bill=BILL, message=self.MESSAGE)["data"]["tip_added"]["minor"], 500)
        self.script({**MAPPED, "fixes": [{"what": "total", "amount": "99.99"}]})
        self.assertEqual(self.split(bill=BILL, message=self.MESSAGE)["status"], "does_not_add_up")

    def test_a_message_can_hold_the_correction_of_a_bill_that_did_not_add_up(self):
        self.script({**MAPPED, "tip": None, "fixes": [{"what": "total", "amount": "42.46"}]})
        r = self.split(bill={**BILL, "total": "42.64"}, message="the total is 42.46; " + self.MESSAGE)
        self.assertEqual((r["status"], r["data"]["total"]["minor"]), ("split", 4246))

    def test_a_habit_said_in_the_message_is_kept_only_with_its_words(self):
        said = {**MAPPED, "tip": None, "remember": {"split_with": "Ana and Ben", "usual_tip": "20%", "evidence": "we always tip 20%"}}
        self.script(said)
        r = self.split(bill=BILL, message="Ana had the meatballs. This time 20% tip.")
        self.assertEqual((r["status"], r["data"]["tip_added"]["minor"], self.habits()), ("split", 0, {"groups": {}, "usual_tip": None}))
        self.script(said)
        r = self.split(bill=BILL, message="I usually split with Ana and Ben and we always tip 20%. " + self.MESSAGE)
        self.assertEqual((r["data"]["tip_note"], r["data"]["remembered"]), ("your usual tip 20%", {"groups": {"usual": ["ana", "ben"]}, "usual_tip": "20"}))
        self.assertEqual(self.habits(), {"groups": {"usual": ["ana", "ben"]}, "usual_tip": "20"})
        self.script(MAPPED)
        self.split(bill=BILL, message="usual crew")
        self.assertIn("usual = ana, ben", self.reader.calls[0]["instructions"])


class Remembered(Base):
    def test_a_usual_group_and_a_usual_tip(self):
        self.assertEqual(self.habits(), {"groups": {}, "usual_tip": None})
        kept = self.remember(group="Usual", people=["Ana", "Ben", "me"], usual_tip="20%")
        self.assertEqual(kept["remembered"], {"groups": {"usual": ["ana", "ben", "you"]}, "usual_tip": "20"})
        r = self.split(bill=BILL, people="usual", rest=True)
        self.assertEqual((self.shares(r), r["data"]["used"], r["data"]["tip_note"]),
                         ({"ana": 1676, "ben": 1675, "you": 1675}, {"group": "usual", "usual_tip": "20"}, "your usual tip 20%"))
        r = self.split(bill=BILL, who={"ana": [1]}, rest="usual", add_tip={"percent": "0"})
        self.assertEqual((self.shares(r), r["data"]["used"]), ({"ana": 2286, "ben": 980, "you": 980}, {"group": "usual", "usual_tip": None}))

    def test_remembering_from_a_split_and_changing_and_forgetting(self):
        r = self.split(bill=BILL, who=WHO, remember={"group": "flat", "people": ["ana", "ben"], "usual_tip": "15"})
        self.assertEqual((r["status"], r["data"]["remembered"], r["data"]["tip_note"]),
                         ("split", {"groups": {"flat": ["ana", "ben"]}, "usual_tip": "15"}, "your usual tip 15%"))
        self.remember(group="flat", people=["ana", "cy"])
        self.assertEqual(self.habits(), {"groups": {"flat": ["ana", "cy"]}, "usual_tip": "15"})
        gone = self.kit.call(self.me, "POST", "/billsplit/forget", {"group": "flat", "usual_tip": True}, purpose="forget_split_habits")
        self.assertEqual((gone["forgotten"], gone["groups"], gone["usual_tip"]), ({"groups": ["flat"], "usual_tip": True}, {}, None))
        self.assertEqual(self.split(bill=BILL, who=WHO)["data"]["tip_added"]["minor"], 0)

    def test_what_cannot_be_remembered(self):
        for bad in ({}, {"group": "x"}, {"people": "ana"}, {"usual_tip": "80%"}, {"usual_tip": "a lot"}, {"group": 7, "people": ["a"]}):
            with self.subTest(bad=bad):
                with self.assertRaises(InputError):
                    self.remember(**bad)
        with self.assertRaises(InputError):
            self.kit.call(self.me, "POST", "/billsplit/forget", {}, purpose="forget_split_habits")


class WorkspacePrivacy(Base):
    def test_groups_tips_bills_and_photos_stay_in_their_workspace(self):
        other = self.kit.anonymous()["token"]
        self.remember(group="usual", people=["ana", "ben"], usual_tip="20%")
        self.script(COPIED)
        r = self.split(photo_base64=PHOTO, people="usual", rest=True)
        ref = r["data"]["photo"]["photo_ref"]
        self.assertEqual(self.habits(other), {"groups": {}, "usual_tip": None})
        mine = self.split(other, bill=BILL, who={"cy": "all"})
        self.assertEqual((mine["data"]["tip_added"]["minor"], mine["data"]["used"]), (0, {"group": None, "usual_tip": None}))
        self.assertEqual(self.split(other, bill=BILL, people="usual", rest=True)["data"]["reason"], "unknown_group")
        with self.assertRaises(PermissionError):
            self.kit.result(other, r["result_id"])
        with self.assertRaises(PermissionError):
            self.split(other, photo_ref=ref, who={"cy": "all"})
        with self.assertRaises(PermissionError):
            self.kit.correct(other, r["result_id"], {"rest": ["cy"]})
        theirs = [x["result_id"] for x in self.kit.results(other)]
        self.assertIn(mine["result_id"], theirs)
        self.assertNotIn(r["result_id"], theirs)
        self.assertEqual(self.kit.search(other, "billsplit"), [{"result_id": i, "product": "billsplit"} for i in sorted(theirs)])
        self.remember(other, group="usual", people=["dee"])
        self.assertEqual((self.habits()["groups"], self.habits(other)["groups"]), ({"usual": ["ana", "ben"]}, {"usual": ["dee"]}))
        self.kit.call(other, "POST", "/billsplit/forget", {"group": "usual", "usual_tip": True}, purpose="forget_split_habits")
        self.assertEqual(self.habits(), {"groups": {"usual": ["ana", "ben"]}, "usual_tip": "20"})


if __name__ == "__main__":
    unittest.main()
