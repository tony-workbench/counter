"""In a workspace that asked to be asked before anything is sent, no tool makes a web look-up: each answers as it does
with the look-up switched off, and says "not looked up: ask-first is on" where it says what it did not check. And what
an official interface sends back is bounded and its links are web addresses or nothing."""
from __future__ import annotations

import io
import json
import unittest
from unittest import mock

import counter.recallcheck.service as recalls
from counter.core import outbound
from counter.core.weblog import NOT_LOOKED_UP
from counter.photocheck import labels
from counter.photocheck.service import PRODUCT as PHOTOCHECK
from counter.recallcheck import sources
from counter.scamcheck import live
from counter.scamcheck.service import PRODUCT as SCAMCHECK

from test_web_lookups_written_down import CAR, Base, FakeReply


def boom(*a, **k):
    raise AssertionError("the network was reached")


class AskFirst(Base):
    def setUp(self):
        super().setUp()
        outbound.set_ask_first(self.kit.db, self.ws, True)

    def nothing_left(self):
        self.assertEqual((self.rows(), self.kit.db.query("SELECT 1 FROM outbound")), ([], []))


class ScamCheckAsksFirst(AskFirst):
    product, on = SCAMCHECK, {live.ENV: "1"}

    def check(self, text):
        with mock.patch.object(live, "default_opener", boom):
            return self.kit.call(self.me, "POST", "/scamcheck/check", {"text": text}, purpose="check_message")

    def test_no_link_is_looked_up_and_the_result_says_why(self):
        r = self.check("Your card is blocked: https://bit.ly/3fakeX and https://quietharbourgoods.example/c")
        self.nothing_left()
        facts = r["data"]["facts"]
        self.assertEqual((facts["live_links"], facts["live_links_note"]), (False, NOT_LOOKED_UP))
        short, plain = facts["links"]
        self.assertEqual((short["why_unresolved"], plain["final"]["age_status"]), (NOT_LOOKED_UP, NOT_LOOKED_UP))
        self.assertIn(NOT_LOOKED_UP, [m["reason"] for m in r["missing"] if not m["blocking"]])

    def test_the_verdict_is_the_one_given_with_the_look_up_switched_off(self):
        text = "Your card is blocked: https://bit.ly/3fakeX"
        held = self.check(text)["data"]
        with mock.patch.dict("os.environ", {live.ENV: ""}):
            off = self.check(text)["data"]
        self.assertEqual((held["verdict"], held["reason_lines"]), (off["verdict"], off["reason_lines"]))
        self.assertNotIn("live_links_note", off["facts"])

    def test_a_message_without_a_link_says_nothing_about_look_ups(self):
        r = self.check("Hello, your parcel is ready to collect.")
        self.assertNotIn("live_links_note", r["data"]["facts"])
        self.assertNotIn(NOT_LOOKED_UP, [m["reason"] for m in r["missing"]])

    def test_with_ask_first_off_again_the_link_is_looked_up(self):
        outbound.set_ask_first(self.kit.db, self.ws, False)

        def open_(req, timeout, follow):
            return 301, {"location": "https://natwest-unlock.top/x"}, b""
        with mock.patch.object(live, "default_opener", lambda: open_):
            r = self.kit.call(self.me, "POST", "/scamcheck/check", {"text": "Your card is blocked: https://bit.ly/3fakeX"}, purpose="check_message")
        self.assertEqual((r["data"]["facts"]["live_links"], len(self.rows())), (True, 1))


class PhotoCheckAsksFirst(AskFirst):
    product, on = PHOTOCHECK, {labels.LIVE_ENV: "1"}

    def test_no_label_is_looked_up_and_the_answer_says_why(self):
        labels.OPENER = boom
        r = self.kit.call(self.me, "POST", "/photocheck/check", {"shows": {"medicine": "ibuprofen"}, "medicines": ["warfarin"]},
                          purpose="check_product_safety")
        self.nothing_left()
        self.assertEqual((r["data"]["answer"], r["missing"][0]["field"]), ("NOT_SURE", "label_text"))        # as with the look-up off: paste the label
        self.assertIn(NOT_LOOKED_UP, json.dumps(r["data"]))
        pasted = self.kit.call(self.me, "POST", "/photocheck/check", {"shows": {"medicine": "ibuprofen"}, "medicines": ["warfarin"],
                                                                      "label_text": "Ask a doctor before use if you take warfarin."},
                               purpose="check_product_safety")
        self.assertEqual(pasted["data"]["answer"], "NO")
        self.nothing_left()


class RecallCheckAsksFirst(AskFirst):
    product, on = recalls.PRODUCT, {"COUNTER_LIVE_RECALLS": "1"}

    def test_no_official_interface_is_queried_and_the_result_says_why(self):
        sources.OPENER = boom
        r = self.kit.call(self.me, "POST", "/recalls/check", {"category": "vehicle", "identifiers": CAR}, purpose="check_recalls")
        self.nothing_left()
        self.assertEqual((r["data"]["mode"], r["status"], r["data"]["sources_unchecked"]), ("entered", "needs_input", []))
        self.assertIn(NOT_LOOKED_UP, [m["reason"] for m in r["missing"]])
        self.assertTrue(any(w["text"].startswith(NOT_LOOKED_UP) for w in r["data"]["source_warnings"]))
        outbound.set_ask_first(self.kit.db, self.ws, False)
        with mock.patch.dict("os.environ", {"COUNTER_LIVE_RECALLS": ""}):
            off = self.kit.call(self.me, "POST", "/recalls/check", {"category": "vehicle", "identifiers": CAR}, purpose="check_recalls")
        self.assertEqual((off["status"], off["data"]["summary"]), (r["status"], r["data"]["summary"]))
        self.assertNotIn(NOT_LOOKED_UP, json.dumps(off))


class WhatAnOfficialInterfaceSendsBack(Base):
    product, on = recalls.PRODUCT, {"COUNTER_LIVE_RECALLS": "1"}

    def test_an_answer_over_five_megabytes_is_no_answer(self):
        asked = []

        class Endless(io.RawIOBase):
            """A reply that never ends: it would fill memory if it were read to the end."""
            def read(self, n=-1):
                asked.append(n)
                return b" " * (n if n and n > 0 else sources.MAX_ANSWER_BYTES * 3)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        sources.OPENER = lambda req, timeout=None: Endless()
        r = self.kit.call(self.me, "POST", "/recalls/check", {"category": "vehicle", "identifiers": CAR}, purpose="check_recalls")
        self.assertEqual(asked, [sources.MAX_ANSWER_BYTES + 1])
        self.assertEqual((r["status"], r["data"]["sources_checked"]), ("incomplete", []))
        row = self.rows()[0]
        self.assertEqual((row["state"], row["reply"]), ("no_answer", "no answer (an answer over 5 MB)"))

    def test_an_answer_within_the_limit_is_read_as_before(self):
        sources.OPENER = lambda req, timeout=None: FakeReply(json.dumps({"results": []}).encode())
        r = self.kit.call(self.me, "POST", "/recalls/check", {"category": "vehicle", "identifiers": CAR}, purpose="check_recalls")
        self.assertEqual((r["data"]["mode"], self.rows()[0]["reply"]), ("live", "HTTP 200"))

    def test_a_link_in_a_record_is_a_web_address_or_nothing(self):
        for bad in ("javascript:alert(1)", "data:text/html,<script>1</script>", "/recallcheck/../x", "ftp://files.test/x", "https://", 7, None, "x" * 600):
            self.assertEqual(sources.normalize("cpsc_recalls", {"RecallNumber": "24-001", "URL": bad})["notice_url"], "", bad)
        self.assertEqual(sources.normalize("cpsc_recalls", {"RecallNumber": "24-001", "URL": "https://www.cpsc.gov/Recalls/2024/x"})["notice_url"],
                         "https://www.cpsc.gov/Recalls/2024/x")

    def test_a_remedy_to_do_never_links_anywhere_but_a_web_address_or_its_own_page(self):
        def link_after(link):
            self.kit.call(self.me, "POST", "/recalls/remedy", {"notice_number": "24-001", "item_key": "item-1", "state": "following", "link": link},
                          purpose="track_recall_remedy")
            return self.kit.db.one("SELECT action_link FROM todos WHERE workspace_id=?", (self.ws,))["action_link"]
        for bad in ("javascript:alert(document.cookie)", "data:text/html,x", "//evil.test/x", "vbscript:x"):
            self.assertEqual(link_after(bad), "/recallcheck/", bad)
        self.assertEqual(link_after("https://www.cpsc.gov/Recalls/2024/x"), "https://www.cpsc.gov/Recalls/2024/x")


if __name__ == "__main__":
    unittest.main()
