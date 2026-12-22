"""Every web look-up a tool makes by itself is one row of the outbound log: the host, what it was for, the method and
exact address, a short summary of the answer and the time, tied to the workspace and to the result. With the look-up
switched off nothing is requested and nothing is written. No test here touches the network."""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from unittest import mock

import counter.recallcheck.service as recalls
from counter.core import outbound
from counter.core.ids import pin_clock
from counter.core.kit import Toolkit
from counter.photocheck import labels
from counter.photocheck.service import PRODUCT as PHOTOCHECK
from counter.recallcheck import sources
from counter.scamcheck import live
from counter.scamcheck.service import PRODUCT as SCAMCHECK

SWITCHES = {live.ENV: "", labels.LIVE_ENV: "", "COUNTER_LIVE_RECALLS": "", "COUNTER_RECALL_FAIL": ""}
CAR = {"make": "Honda", "model": "Civic", "model_year": "2020"}


class FakeReply(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Base(unittest.TestCase):
    product, on = None, {}

    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.env = mock.patch.dict(os.environ, {**SWITCHES, **self.on})
        self.env.start()
        self.tmp = tempfile.mkdtemp(prefix="web-")
        self.kit = Toolkit(self.tmp).register(self.product)
        self.me = self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.me)["workspace_id"]
        self.urls = []

    def tearDown(self):
        labels.OPENER = sources.OPENER = None
        self.env.stop()
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rows(self, ws=None):
        return outbound.listing(self.kit.db, ws or self.ws)["requests"]

    def one_row(self, res, **want):
        """Exactly one row, of this workspace and this result, and nothing for anybody else."""
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        row = rows[0]
        self.assertEqual({k: row[k] for k in want}, want)
        self.assertEqual((row["kind"], row["result_id"], row["attachments"]), ("web", res["result_id"], []))
        self.assertIsInstance(row["ms"], int)
        self.assertEqual(outbound.listing(self.kit.db, self.ws, res["result_id"])["requests"], rows)
        self.assertEqual(outbound.listing(self.kit.db, self.ws)["left_this_computer"], 1)
        other = self.kit.session(self.kit.anonymous()["token"])["workspace_id"]
        self.assertEqual(self.rows(other), [])
        self.assertEqual(self.kit.db.query("SELECT 1 FROM outbound WHERE workspace_id<>?", (self.ws,)), [])
        return row


class ScamCheckLinks(Base):
    product, on = SCAMCHECK, {live.ENV: "1"}

    def check(self, text, opener):
        def open_(req, timeout, follow):
            self.urls.append((req.get_method(), req.full_url))
            return opener(req)
        with mock.patch.object(live, "default_opener", lambda: open_):
            return self.kit.call(self.me, "POST", "/scamcheck/check", {"text": text}, purpose="check_message")

    def test_following_a_short_link_writes_one_row(self):
        r = self.check("Your card is blocked: https://bit.ly/3fakeX", lambda req: (301, {"location": "https://natwest-unlock.top/x"}, b""))
        self.assertEqual(self.urls, [("HEAD", "https://bit.ly/3fakeX")])
        row = self.one_row(r, tool="scamcheck", sent_to="bit.ly", task="where a short link points", sent="HEAD https://bit.ly/3fakeX",
                           state="sent", reply="HTTP 301")
        self.assertNotIn("natwest", row["reply"])                              # a summary of the answer, not its content

    def test_a_domain_age_lookup_writes_one_row_and_keeps_no_body(self):
        body = json.dumps({"events": [{"eventAction": "registration", "eventDate": "2019-04-02T00:00:00Z"}]}).encode()
        r = self.check("Our catalogue is at https://quietharbourgoods.example/c", lambda req: (200, {}, body))
        self.assertEqual(self.urls, [("GET", live.RDAP + "quietharbourgoods.example")])
        row = self.one_row(r, sent_to="rdap.org", task="when a domain was registered", sent="GET " + live.RDAP + "quietharbourgoods.example",
                           state="sent", reply="HTTP 200")
        self.assertNotIn("2019", json.dumps(row))

    def test_a_lookup_that_gets_no_answer_is_written_down_as_such(self):
        def down(req):
            raise OSError("no route to host")
        r = self.check("See https://bit.ly/x", down)
        self.one_row(r, sent_to="bit.ly", sent="HEAD https://bit.ly/x", state="no_answer", reply="no answer (OSError)")

    def test_each_request_is_its_own_row(self):
        hops = {"https://bit.ly/a": "https://tinyurl.com/b", "https://tinyurl.com/b": "https://natwest-unlock.top/x"}
        r = self.check("Your card is blocked: https://bit.ly/a", lambda req: (302, {"Location": hops[req.full_url]}, b""))
        rows = self.rows()
        self.assertEqual(sorted(row["sent"] for row in rows), sorted(f"{m} {u}" for m, u in self.urls))
        self.assertEqual((len(rows), {row["result_id"] for row in rows}), (2, {r["result_id"]}))


class ScamCheckSwitchedOff(Base):
    product = SCAMCHECK

    def test_nothing_is_requested_and_nothing_is_written(self):
        def boom():
            raise AssertionError("the network was reached")
        with mock.patch.object(live, "default_opener", boom):
            r = self.kit.call(self.me, "POST", "/scamcheck/check", {"text": "Hi! See this https://bit.ly/3fakeX"}, purpose="check_message")
        self.assertEqual((r["data"]["facts"]["live_links"], self.rows()), (False, []))
        self.assertEqual(self.kit.db.query("SELECT 1 FROM outbound"), [])


class PhotoCheckLabels(Base):
    product, on = PHOTOCHECK, {labels.LIVE_ENV: "1"}
    RECORD = {"set_id": "set-ibuprofen", "effective_time": "20261110", "ask_doctor": ["Ask a doctor before use if you take a blood thinner."],
              "openfda": {"generic_name": ["IBUPROFEN"], "product_type": ["HUMAN OTC DRUG"]}}

    def check(self, opener, **payload):
        def open_(req, timeout=None):
            self.urls.append(req.full_url)
            return opener(req)
        labels.OPENER = open_
        return self.kit.call(self.me, "POST", "/photocheck/check", {"shows": {"medicine": "ibuprofen"}, **payload}, purpose="check_product_safety")

    def test_a_label_lookup_writes_one_row(self):
        r = self.check(lambda req: FakeReply(json.dumps({"results": [self.RECORD]}).encode()))
        self.assertEqual((r["data"]["what"], r["missing"][0]["field"], len(self.urls)), ("ibuprofen", "medicines", 1))    # the label was found
        row = self.one_row(r, tool="photocheck", sent_to="api.fda.gov", task="the warnings on a medicine's US label", sent="GET " + self.urls[0],
                           state="sent", reply="HTTP 200")
        self.assertNotIn("blood thinner", json.dumps(row))

    def test_no_label_found_is_an_answer_and_a_silent_source_is_not(self):
        def none(req):
            raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO())
        r = self.check(none)
        self.one_row(r, state="sent", reply="HTTP 404")

    def test_every_try_of_a_silent_source_is_a_row(self):
        def down(req):
            raise urllib.error.URLError("down")
        with mock.patch.object(labels, "RETRY_WAIT", 0):
            r = self.check(down)
        rows = self.rows()
        self.assertEqual((len(rows), len(self.urls), {row["state"] for row in rows}, {row["reply"] for row in rows}, {row["result_id"] for row in rows}),
                         (labels.TRIES, labels.TRIES, {"no_answer"}, {"no answer (URLError)"}, {r["result_id"]}))

    def test_the_persons_own_medicines_are_looked_up_too_each_in_its_own_row(self):
        class Proposes:
            name, sent_to = "stand-in", "stand-in at reader.test"

            def read(self, task, instructions, text="", images=()):
                return {"quote": "Ask a doctor before use if you take a blood thinner.", "names": ["blood thinner"]}
        self.kit.model = Proposes()
        r = self.check(lambda req: FakeReply(json.dumps({"results": [self.RECORD] if "ibuprofen" in req.full_url else []}).encode()),
                       medicines=["warfarin"])
        rows = [row for row in self.rows() if row["kind"] == "web"]
        self.assertEqual(sorted(row["sent"] for row in rows), sorted("GET " + u for u in self.urls))
        self.assertGreater(len(rows), 1)
        self.assertIn("what a medicine you take is, from its US label", {row["task"] for row in rows})
        self.assertEqual({row["result_id"] for row in self.rows()}, {r["result_id"]})
        self.assertEqual(len(self.rows()), len(rows) + 1)                     # and the one request to the reader


class PhotoCheckSwitchedOff(Base):
    product = PHOTOCHECK

    def test_nothing_is_requested_and_nothing_is_written(self):
        def boom(req, timeout=None):
            raise AssertionError("the network was reached")
        labels.OPENER = boom
        r = self.kit.call(self.me, "POST", "/photocheck/check", {"shows": {"medicine": "ibuprofen"}, "medicines": ["warfarin"]},
                          purpose="check_product_safety")
        self.assertEqual((r["missing"][0]["field"], self.rows()), ("label_text", []))
        pasted = self.kit.call(self.me, "POST", "/photocheck/check", {"shows": {"medicine": "ibuprofen"}, "medicines": ["warfarin"],
                                                                      "label_text": "Ask a doctor before use if you take warfarin."},
                               purpose="check_product_safety")
        self.assertEqual((pasted["data"]["answer"], self.rows()), ("NO", []))


class RecallCheckSources(Base):
    product, on = recalls.PRODUCT, {"COUNTER_LIVE_RECALLS": "1"}

    def check(self, opener):
        def open_(req, timeout=None):
            self.urls.append(req.full_url)
            return opener(req)
        sources.OPENER = open_
        return self.kit.call(self.me, "POST", "/recalls/check", {"category": "vehicle", "identifiers": CAR}, purpose="check_recalls")

    def test_a_query_at_an_official_source_writes_one_row(self):
        r = self.check(lambda req: FakeReply(json.dumps({"results": [{"NHTSACampaignNumber": "20V001000", "Summary": "A recall."}]}).encode()))
        self.assertEqual((r["data"]["mode"], len(self.urls)), ("live", 1))
        row = self.one_row(r, tool="recallcheck", sent_to="api.nhtsa.gov", task="vehicle and child-seat recalls at NHTSA", sent="GET " + self.urls[0],
                           state="sent", reply="HTTP 200")
        self.assertIn("make=Honda", row["sent"])
        self.assertNotIn("A recall.", json.dumps(row))

    def test_a_source_that_refuses_or_does_not_answer(self):
        def refuse(req):
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO())
        r = self.check(refuse)
        self.assertEqual(r["status"], "incomplete")
        self.one_row(r, state="sent", reply="HTTP 503")

    def test_a_source_that_is_silent(self):
        def down(req):
            raise urllib.error.URLError("down")
        r = self.check(down)
        self.one_row(r, state="no_answer", reply="no answer (URLError)")

    def test_a_source_marked_down_is_not_asked_and_writes_nothing(self):
        with mock.patch.dict(os.environ, {"COUNTER_RECALL_FAIL": "nhtsa_recalls"}):
            self.check(lambda req: FakeReply(b"{}"))
        self.assertEqual((self.urls, self.rows()), ([], []))


class RecallCheckSwitchedOff(Base):
    product = recalls.PRODUCT

    def test_nothing_is_requested_and_nothing_is_written(self):
        def boom(req, timeout=None):
            raise AssertionError("the network was reached")
        sources.OPENER = boom
        r = self.kit.call(self.me, "POST", "/recalls/check", {"category": "vehicle", "identifiers": CAR}, purpose="check_recalls")
        self.assertEqual((r["data"]["mode"], self.rows()), ("entered", []))
        with self.assertRaises(sources.SourceUnavailable):
            sources.fetch("nhtsa_recalls", CAR, "vehicle", log=lambda *a: self.fail("a row was written for a request never made"))


if __name__ == "__main__":
    unittest.main()
