"""Ask first, when a photo is read twice: the two requests are one question, one yes covers both, and a reading never
leaves this computer for nothing. And every request a call wrote down is tied to the result it was for, whether the
result is a first answer or a correction, and whether the request was sent or still waits."""
from __future__ import annotations

import unittest

from counter.core import outbound, reader
from counter.core.outbound import ReaderWaits

from test_billsplit_two_readings import COPIED, PHOTO, WHO, Base, Twice
from test_core_outbound import Base as QuoteBase

TASKS = ["billsplit_copy", "billsplit_copy#2"]


class APairWaitsAndGoesTogether(Base):
    def setUp(self):
        super().setUp()
        outbound.set_ask_first(self.kit.db, self.ws, True)
        self.first = self.split()
        self.ref = self.first["data"]["photo"]["photo_ref"]

    def rows(self, state=None):
        return [q for q in outbound.listing(self.kit.db, self.ws)["requests"] if state is None or q["state"] == state]

    def again(self):
        return self.kit.call(self.me, "POST", "/billsplit/split", {"photo_ref": self.ref, "who": WHO}, purpose="split_bill")

    def test_the_two_readings_are_listed_as_one_pair_that_needs_one_yes(self):
        waiting = self.rows("waiting")
        self.assertEqual(sorted(q["task"] for q in waiting), TASKS)
        self.assertEqual((len({q["pair"] for q in waiting}), waiting[0]["pair"] is not None), (1, True))
        self.assertEqual(outbound.listing(self.kit.db, self.ws)["waiting_for_your_yes"], 1)
        self.assertEqual(self.first["route"]["waiting_for_your_yes"], 1)
        for q in waiting:           # the fields a row always had are all still there, and the pair's key is not an attachment
            self.assertTrue({"outbound_id", "at", "tool", "kind", "sent_to", "task", "sent", "attachments", "state", "reply", "ms", "result_id"} <= set(q))
            self.assertEqual([a["kind"] for a in q["attachments"]], ["photo"])

    def test_one_yes_to_either_row_sends_both_readings(self):
        for pick in (0, 1):
            with self.subTest(row=pick):
                if not self.rows("waiting"):
                    self.again()
                waiting = sorted(self.rows("waiting"), key=lambda q: q["task"])
                said = outbound.decide(self.kit.db, self.ws, waiting[pick]["outbound_id"], True)
                self.assertEqual((said["state"], said["answered_together"]), ("approved", sorted(q["outbound_id"] for q in waiting)))
                self.assertEqual(self.rows("waiting"), [])
                self.reader.tasks.clear()
                r = self.again()
                self.assertEqual((r["status"], self.reader.tasks), ("split", TASKS))
                self.assertEqual(r["route"]["requests_sent"], 2)
                self.assertEqual(self.again()["status"], "needs_input")            # the yes was for one sending of the pair
                self.assertEqual(self.reader.tasks, TASKS)

    def test_a_yes_that_reached_only_one_row_sends_nothing_and_is_not_used_up(self):
        one, other = sorted(self.rows("waiting"), key=lambda q: q["task"])
        with self.kit.db.tx() as c:         # as a version without pairs left it: one row approved, its partner still waiting
            c.execute("UPDATE outbound SET state='approved' WHERE outbound_id=?", (one["outbound_id"],))
        for _ in range(3):
            self.assertEqual((self.again()["status"], self.reader.tasks), ("needs_input", []))
        self.assertEqual(sorted(q["state"] for q in self.rows()), ["approved", "waiting"])
        self.assertEqual(outbound.listing(self.kit.db, self.ws)["left_this_computer"], 0)
        outbound.decide(self.kit.db, self.ws, other["outbound_id"], True)
        self.assertEqual((self.again()["status"], self.reader.tasks), ("split", TASKS))

    def test_one_no_declines_both_and_keeps_neither_ones_words(self):
        waiting = self.rows("waiting")
        outbound.decide(self.kit.db, self.ws, waiting[1]["outbound_id"], False)
        self.assertEqual([(q["state"], q["sent"]) for q in self.rows()], [("declined", ""), ("declined", "")])
        self.assertEqual(outbound.decide(self.kit.db, self.ws, waiting[0]["outbound_id"], False)["state"], "declined")     # said again: the same
        with self.assertRaises(ValueError):
            outbound.decide(self.kit.db, self.ws, waiting[0]["outbound_id"], True)
        self.assertEqual(self.reader.tasks, [])

    def test_the_waiting_rows_are_tied_to_the_result_they_wait_for(self):
        self.assertEqual({q["result_id"] for q in self.rows("waiting")}, {self.first["result_id"]})
        mine = outbound.listing(self.kit.db, self.ws, self.first["result_id"])
        self.assertEqual((len(mine["requests"]), mine["waiting_for_your_yes"]), (2, 1))
        later = self.again()                # asked again: the same two rows, now waiting for the newer result
        self.assertEqual((len(self.rows()), {q["result_id"] for q in self.rows("waiting")}), (2, {later["result_id"]}))


class WithoutAskFirst(Base):
    def test_both_readings_go_as_before_and_nothing_is_paired(self):
        r = self.split()
        self.assertEqual((r["status"], self.reader.tasks), ("split", TASKS))
        rows = outbound.listing(self.kit.db, self.ws)["requests"]
        self.assertEqual([(q["state"], q["pair"], q["result_id"]) for q in rows], [("sent", None, r["result_id"])] * 2)

    def test_a_stand_in_reader_is_asked_twice_as_it_is(self):
        two = reader.read_twice(Twice(COPIED, COPIED), "t", "i")
        self.assertEqual((two.ok, two.calls), (True, 2))


class ACorrectionIsAResultLikeAnyOther(QuoteBase):
    def test_a_corrected_result_says_how_it_was_made_and_owns_its_requests(self):
        first = self.estimate()
        self.assertEqual((first["route"]["by"], first["route"]["requests_sent"]), ("reader_checked_by_rules", 1))
        fixed = self.kit.correct(self.token, first["result_id"], {"request": "Please scrub three ovens, thanks"})["result"]
        self.assertNotEqual(fixed["result_id"], first["result_id"])
        self.assertEqual((fixed["route"]["by"], fixed["route"]["requests_sent"], fixed["route"]["web_lookups"], fixed["route"]["waiting_for_your_yes"]),
                         ("reader_checked_by_rules", 1, 0, 0))
        self.assertEqual(set(fixed["route"]), set(first["route"]))
        mine = outbound.listing(self.kit.db, self.ws, fixed["result_id"])["requests"]
        self.assertEqual([(q["state"], "thanks" in q["sent"].lower()) for q in mine], [("sent", True)])
        self.assertEqual(self.kit.db.one("SELECT COUNT(*) n FROM outbound WHERE result_id IS NULL")["n"], 0)

    def test_a_request_that_waits_is_tied_to_the_result_of_its_call(self):
        outbound.set_ask_first(self.kit.db, self.ws, True)
        res = self.estimate()
        self.assertEqual([q["result_id"] for q in self.sent()["requests"]], [res["result_id"]])
        fixed = self.kit.correct(self.token, res["result_id"], {"request": "Please scrub four ovens"})["result"]
        self.assertEqual(fixed["route"]["waiting_for_your_yes"], 1)
        self.assertEqual(sorted(q["result_id"] for q in self.sent()["requests"]), sorted([res["result_id"], fixed["result_id"]]))


if __name__ == "__main__":
    unittest.main()
