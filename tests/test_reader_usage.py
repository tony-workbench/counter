"""What a request to a reader cost, as the service reported it: kept by the live reader, stored with the outbound row
and shown by GET /outbound. A stand-in or a recorded reply reports nothing, and its row says nothing."""
import io
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from counter import server
from counter.core import outbound, reader
from counter.core.ids import pin_clock
from counter.core.kit import Toolkit
from counter.core.model import ModelMalformed
from test_core_outbound import ESTIMATE, SHEET

REPLY = {"lines": [{"part": 1, "item": "oven clean", "quantity": 3, "quote": "scrub three ovens"}]}
USAGE = {"prompt_tokens": 812, "completion_tokens": 41, "total_tokens": 853, "prompt_tokens_details": {"cached_tokens": 640}}
KEPT = {"input_tokens": 812, "cached_input_tokens": 640, "output_tokens": 41}


class FakeReply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def live(replies):
    """A LiveReader whose service answers with these (content, usage) pairs, in order."""
    def open_(req, timeout=None):
        content, usage = replies.pop(0)
        doc = {"choices": [{"message": {"content": content}}]}
        if usage is not None:
            doc["usage"] = usage
        return FakeReply(json.dumps(doc).encode())
    return reader.LiveReader(key="k", url="http://127.0.0.1:9/v1", tries=1, opener=open_)


class WhatTheServiceReports(unittest.TestCase):
    def test_the_counts_are_read_under_our_own_names(self):
        self.assertEqual(reader.usage_of({"usage": USAGE}), KEPT)
        self.assertEqual(reader.usage_of({"usage": {"prompt_tokens": 5, "completion_tokens": 2}}),
                         {"input_tokens": 5, "cached_input_tokens": None, "output_tokens": 2})
        for nothing in ({}, {"usage": None}, {"usage": "many"}, {"usage": {}}, {"usage": {"prompt_tokens": "5"}}, {"usage": {"prompt_tokens": -1}},
                        {"usage": {"prompt_tokens": True}}, {"usage": {"prompt_tokens": 1.5}}, None, "text"):
            self.assertIsNone(reader.usage_of(nothing), nothing)

    def test_the_live_reader_keeps_the_last_usage_once_and_per_thread(self):
        r = live([(json.dumps(REPLY), USAGE), (json.dumps(REPLY), None), ("not an object", USAGE)])
        self.assertIsNone(r.take_usage())
        self.assertEqual(r.read("t", "copy it", "x"), REPLY)
        seen = []
        other = threading.Thread(target=lambda: seen.append(r.take_usage()))
        other.start()
        other.join()
        self.assertEqual(seen, [None])
        self.assertEqual((r.take_usage(), r.take_usage()), (KEPT, None))
        r.read("t", "copy it", "x")
        self.assertIsNone(r.take_usage())                   # the service said nothing: nothing is made up, and the last one is not repeated
        with self.assertRaises(ModelMalformed):
            r.read("t", "copy it", "x")
        self.assertEqual(r.take_usage(), KEPT)              # an unusable reply was still paid for

    def test_a_stand_in_reports_nothing(self):
        class Plain:
            name = "plain"
        self.assertIsNone(reader.take_usage(Plain()))
        self.assertIsNone(reader.take_usage(reader.Replay(tempfile.gettempdir())))


class Recordings(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="dk-usage-rec-")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_a_new_recording_keeps_the_usage_and_the_recorder_passes_it_along(self):
        rec = reader.Recorder(live([(json.dumps(REPLY), USAGE), (json.dumps(REPLY), None)]), self.folder)
        self.assertEqual(rec.read("t", "copy it", "x"), REPLY)
        self.assertEqual(rec.take_usage(), KEPT)
        path = next(iter(Path(self.folder).glob("*.json")))
        self.assertEqual(json.loads(path.read_text())["usage"], KEPT)
        self.assertEqual(rec.read("t", "copy it", "x"), REPLY)      # answered from the folder: nothing was asked, nothing was used
        self.assertIsNone(rec.take_usage())
        rec.read("t2", "copy it", "x")
        self.assertIsNone(rec.take_usage())
        self.assertNotIn("usage", json.loads((Path(self.folder) / (reader.request_id("t2", "copy it", "x") + ".json")).read_text()))

    def test_a_recording_without_usage_is_still_played(self):
        path = Path(self.folder) / (reader.request_id("t", "copy it", "x") + ".json")
        path.write_text(json.dumps({"task": "t", "model": "m", "reply": REPLY}))
        before = path.read_bytes()
        self.assertEqual(reader.Replay(self.folder).read("t", "copy it", "x"), REPLY)
        self.assertEqual(reader.Recorder(live([]), self.folder).read("t", "copy it", "x"), REPLY)
        self.assertEqual(path.read_bytes(), before)

    def test_the_shipped_recordings_carry_no_usage_and_are_played_as_they_are(self):
        root = Path(__file__).resolve().parent.parent / "eval" / "purchase" / "data"
        files = sorted(root.rglob("*.json"))
        self.assertGreater(len(files), 1000)
        for f in files:
            doc = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and set(doc) >= {"task", "reply"}:
                self.assertNotIn("usage", doc, f.name)


class TheOutboundRow(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="dk-usage-")

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, model):
        self.kit, self.platform = server.build(self.tmp, model)
        self.token = self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.token)["workspace_id"]
        self.kit.call(self.token, "POST", "/quotedesk/pricesheet", SHEET, purpose="save_price_sheet")
        return self.kit.call(self.token, "POST", "/quotedesk/estimate", ESTIMATE, purpose="prepare_estimate")

    def test_the_row_stores_the_counts_and_get_outbound_shows_them(self):
        res = self.start(live([(json.dumps(REPLY), USAGE)]))
        self.assertEqual(res["route"]["requests_sent"], 1)
        row = self.kit.db.one("SELECT input_tokens, cached_input_tokens, output_tokens FROM outbound WHERE workspace_id=?", (self.ws,))
        self.assertEqual(dict(row), KEPT)
        code, out = self.platform.respond("GET", "/outbound", self.token)
        self.assertEqual(code, 200)
        self.assertEqual([r["usage"] for r in out["requests"]], [KEPT])
        self.assertEqual(out["requests"][0]["state"], "sent")

    def test_a_service_that_reports_nothing_and_a_stand_in_give_null(self):
        self.start(live([(json.dumps(REPLY), None)]))
        self.assertEqual([r["usage"] for r in outbound.listing(self.kit.db, self.ws)["requests"]], [None])
        self.kit.db.close()
        shutil.rmtree(self.tmp)
        self.tmp = tempfile.mkdtemp(prefix="dk-usage-")

        class StandIn:
            name, sent_to = "stand-in", "stand-in at reader.test"

            def read(self, task, instructions, text="", images=()):
                return REPLY
        self.start(StandIn())
        self.assertEqual([r["usage"] for r in outbound.listing(self.kit.db, self.ws)["requests"]], [None])

    def test_a_waiting_request_and_a_web_look_up_have_no_usage(self):
        self.kit, self.platform = server.build(self.tmp, live([(json.dumps(REPLY), USAGE)]))
        self.token = self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.token)["workspace_id"]
        self.kit.call(self.token, "POST", "/quotedesk/pricesheet", SHEET, purpose="save_price_sheet")
        outbound.set_ask_first(self.kit.db, self.ws, True)
        self.kit.call(self.token, "POST", "/quotedesk/estimate", ESTIMATE, purpose="prepare_estimate")
        rows = outbound.listing(self.kit.db, self.ws)["requests"]
        self.assertEqual([(r["state"], r["usage"]) for r in rows], [("waiting", None)])


if __name__ == "__main__":
    unittest.main()
