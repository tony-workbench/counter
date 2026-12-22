"""What leaves this computer is written down word for word, counted, tied to its result, and can be made to wait for a yes."""
import shutil
import tempfile
import unittest

from counter.core import outbound
from counter.core.ids import pin_clock
from counter.core.kit import Toolkit
from counter.core.model import ModelTimeout
from counter.core.reader import Replay

SHEET = {"currency": "USD", "tax_percent": "0", "effective_from": "2026-12-01", "items": [
    {"name": "room clean", "unit": "room", "unit_price": "$40.00"}, {"name": "oven clean", "unit": "oven", "unit_price": "$30.00"}]}
ESTIMATE = {"job_id": "J-1", "customer": "A customer", "request": "Please scrub three ovens", "valid_until": "2026-12-31"}


class Reader:
    name, sent_to = "test reader", "test reader at reader.test"

    def __init__(self):
        self.calls, self.down = 0, False

    def read(self, task, instructions, text="", images=()):
        self.calls += 1
        if self.down:
            raise ModelTimeout("slow")
        return {"lines": [{"part": 1, "item": "oven clean", "quantity": 3, "quote": "scrub three ovens"}]}


class Base(unittest.TestCase):
    reader = True

    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="outbound-")
        self.fake = Reader()
        self.kit = Toolkit(self.tmp, model=self.fake if self.reader else None).register_all()
        self.token = self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.token)["workspace_id"]
        self.kit.call(self.token, "POST", "/quotedesk/pricesheet", SHEET, purpose="save_price_sheet")

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def estimate(self, **changes):
        return self.kit.call(self.token, "POST", "/quotedesk/estimate", {**ESTIMATE, **changes}, purpose="prepare_estimate")

    def sent(self):
        return outbound.listing(self.kit.db, self.ws)


class NothingLeavesWithoutAReader(Base):
    reader = False

    def test_the_list_is_empty_and_the_answer_says_rules(self):
        res = self.estimate(request="3 oven clean")
        self.assertEqual((res["route"]["by"], res["route"]["requests_sent"]), ("rules", 0))
        self.assertEqual(self.sent(), {"left_this_computer": 0, "waiting_for_your_yes": 0, "ask_first": False, "requests": []})


class EveryRequestIsWrittenDown(Base):
    def test_the_exact_words_the_reply_the_time_and_the_result(self):
        res = self.estimate()
        self.assertEqual((res["status"], res["route"]["by"], res["route"]["requests_sent"]), ("ok", "reader_checked_by_rules", 1))
        got = self.sent()
        self.assertEqual((got["left_this_computer"], len(got["requests"])), (1, 1))
        row = got["requests"][0]
        self.assertEqual((row["tool"], row["kind"], row["sent_to"], row["state"], row["result_id"]),
                         ("quotedesk", "reader", "test reader at reader.test", "sent", res["result_id"]))
        self.assertIn("please scrub three ovens", row["sent"])
        self.assertIn("oven clean", row["sent"])                        # the list of item names goes too, and is shown
        self.assertNotIn("30.00", row["sent"])                          # no price does
        self.assertIn("scrub three ovens", row["reply"])
        self.assertIsInstance(row["ms"], int)
        self.assertEqual(outbound.listing(self.kit.db, self.ws, res["result_id"])["requests"], got["requests"])
        self.assertEqual(outbound.listing(self.kit.db, self.ws, "res_other")["requests"], [])

    def test_a_request_the_rules_settle_sends_nothing(self):
        self.assertEqual(self.estimate(request="3 oven clean")["route"]["by"], "rules")
        self.assertEqual((self.fake.calls, self.sent()["left_this_computer"]), (0, 0))

    def test_a_reader_that_does_not_answer_is_still_written_down(self):
        self.fake.down = True
        res = self.estimate()
        self.assertEqual(res["status"], "needs_clarification")
        self.assertEqual([r["state"] for r in self.sent()["requests"]], ["no_answer"])

    def test_another_workspace_sees_none_of_it_and_deleting_the_workspace_removes_it(self):
        self.estimate()
        other = self.kit.session(self.kit.anonymous()["token"])["workspace_id"]
        self.assertEqual(outbound.listing(self.kit.db, other)["requests"], [])
        self.kit.lifecycle.exit_workspace(self.ws)
        self.assertEqual(self.kit.db.query("SELECT 1 FROM outbound WHERE workspace_id=?", (self.ws,)), [])

    def test_recorded_replies_are_listed_but_not_counted_as_sent(self):
        self.kit.model = Replay(self.tmp + "/none")
        self.estimate()
        got = self.sent()
        self.assertEqual((got["left_this_computer"], [r["kind"] for r in got["requests"]]), (0, ["recorded_reply"]))


class AskFirst(Base):
    def test_the_request_waits_and_the_rules_answer_comes_first(self):
        outbound.set_ask_first(self.kit.db, self.ws, True)
        res = self.estimate()
        self.assertEqual((self.fake.calls, res["status"]), (0, "needs_clarification"))        # exactly as with no reader
        self.assertEqual((res["route"]["by"], res["route"]["waiting_for_your_yes"]), ("rules", 1))
        got = self.sent()
        self.assertEqual((got["left_this_computer"], got["waiting_for_your_yes"], got["ask_first"]), (0, 1, True))
        waiting = got["requests"][0]
        self.assertIn("please scrub three ovens", waiting["sent"])
        self.estimate()                                                                      # asking again does not pile up
        self.assertEqual(self.sent()["waiting_for_your_yes"], 1)
        # yes: the next run sends those words once
        outbound.decide(self.kit.db, self.ws, waiting["outbound_id"], True)
        res = self.estimate()
        self.assertEqual((self.fake.calls, res["status"], res["route"]["by"]), (1, "ok", "reader_checked_by_rules"))
        self.assertEqual((self.sent()["left_this_computer"], self.sent()["waiting_for_your_yes"]), (1, 0))
        # the yes was for one sending: the same words wait again
        self.estimate()
        self.assertEqual((self.fake.calls, self.sent()["waiting_for_your_yes"]), (1, 1))

    def test_no_means_nothing_is_sent_and_other_words_need_their_own_yes(self):
        outbound.set_ask_first(self.kit.db, self.ws, True)
        self.estimate()
        first = self.sent()["requests"][0]
        outbound.decide(self.kit.db, self.ws, first["outbound_id"], False)
        self.estimate(request="Please scrub four ovens")
        self.assertEqual((self.fake.calls, sorted(r["state"] for r in self.sent()["requests"])), (0, ["declined", "waiting"]))
        with self.assertRaises(ValueError):
            outbound.decide(self.kit.db, self.ws, first["outbound_id"], True)
        with self.assertRaises(LookupError):
            outbound.decide(self.kit.db, "ws_other", self.sent()["requests"][0]["outbound_id"], True)
        for bad in (None, 1, "yes"):
            with self.assertRaises(ValueError):
                outbound.set_ask_first(self.kit.db, self.ws, bad)


if __name__ == "__main__":
    unittest.main()
