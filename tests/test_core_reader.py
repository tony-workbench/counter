"""The model reader: where the key may go, what counts as a reply, and recorded replies."""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error

from counter.core import reader
from counter.core.model import ModelMalformed, ModelTimeout


class FakeReply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener(replies, seen):
    def open_(req, timeout=None):
        seen.append(req)
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return FakeReply(json.dumps({"choices": [{"message": {"content": r}}]}).encode())
    return open_


class KeyStaysHome(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.pop(reader.KEY_ENV, None)

    def tearDown(self):
        os.environ.pop(reader.KEY_ENV, None)
        if self.old is not None:
            os.environ[reader.KEY_ENV] = self.old

    def test_no_key_means_no_reader(self):
        with self.assertRaises(reader.ReaderOff):
            reader.LiveReader()

    def test_the_environment_key_goes_to_the_one_host_only(self):
        os.environ[reader.KEY_ENV] = "test-key-not-real"
        with self.assertRaises(reader.ReaderOff):
            reader.LiveReader(url="https://elsewhere.example/v1/chat/completions")
        seen = []
        r = reader.LiveReader(opener=opener(['{"a": 1}'], seen))
        self.assertEqual(r.read("t", "copy it", "hello"), {"a": 1})
        self.assertEqual((seen[0].full_url, seen[0].get_header("Authorization")), (reader.URL, "Key test-key-not-real"))
        self.assertNotIn("test-key-not-real", repr(r))

    def test_plain_http_is_refused_except_on_this_computer(self):
        with self.assertRaises(reader.ReaderOff):
            reader.LiveReader(key="k", url="http://elsewhere.example/v1")
        reader.LiveReader(key="k", url="http://127.0.0.1:9/v1")


class Replies(unittest.TestCase):
    def live(self, replies, tries=2):
        self.seen = []
        return reader.LiveReader(key="k", url="http://127.0.0.1:9/v1", tries=tries, opener=opener(replies, self.seen))

    def test_object_inside_text_or_a_fence_is_read(self):
        self.assertEqual(reader.parse_object('```json\n{"name": "x"}\n```'), {"name": "x"})
        for bad in ("no object here", "[1, 2]", '{"broken": ', 7):
            with self.assertRaises(ModelMalformed):
                reader.parse_object(bad)

    def test_a_reply_that_is_not_the_object_asked_for_is_malformed(self):
        with self.assertRaises(ModelMalformed):
            self.live(["I think it is a lily."]).read("t", "i", "x")

    def test_no_answer_in_time_is_a_timeout_after_the_retries(self):
        real_sleep, reader.time.sleep = reader.time.sleep, lambda s: None
        try:
            with self.assertRaises(ModelTimeout):
                self.live([urllib.error.URLError("down"), urllib.error.URLError("down")]).read("t", "i", "x")
            self.assertEqual(len(self.seen), 2)
            self.assertEqual(self.live([urllib.error.HTTPError("u", 503, "busy", {}, None), '{"ok": true}']).read("t", "i", "x"), {"ok": True})
            with self.assertRaises(ModelMalformed):
                self.live([urllib.error.HTTPError("u", 401, "no", {}, None)]).read("t", "i", "x")
        finally:
            reader.time.sleep = real_sleep

    def test_a_photo_is_sent_as_an_image_part(self):
        self.live(['{"ok": true}']).read("t", "i", "", images=[b"\xff\xd8bytes"])
        body = json.loads(self.seen[0].data)
        self.assertEqual(body["messages"][1]["content"][0]["type"], "image_url")
        self.assertEqual(body["temperature"], 0)


class Recorded(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="reader-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_recorded_once_then_replayed_without_calling_anything(self):
        seen = []
        live = reader.LiveReader(key="k", url="http://127.0.0.1:9/v1", opener=opener(['{"merchant": "Blue Bottle"}'], seen))
        rec = reader.Recorder(live, self.tmp)
        self.assertEqual(rec.read("name", "who is it", "SQ *BLUEBOTTLE"), {"merchant": "Blue Bottle"})
        self.assertEqual(rec.read("name", "who is it", "SQ *BLUEBOTTLE"), {"merchant": "Blue Bottle"})
        self.assertEqual(len(seen), 1)
        replay = reader.Replay(self.tmp)
        self.assertEqual(replay.read("name", "who is it", "SQ *BLUEBOTTLE"), {"merchant": "Blue Bottle"})
        self.assertEqual(replay.name, reader.MODEL)
        with self.assertRaises(ModelTimeout):
            replay.read("name", "who is it", "something never asked")
        self.assertEqual(replay.misses, ["name"])
        self.assertNotIn("Key ", "".join(p.read_text() for p in rec.folder.iterdir()))

    def test_the_same_question_has_the_same_name_and_a_different_photo_a_different_one(self):
        a = reader.request_id("t", "i", "x", [b"one"])
        self.assertEqual(a, reader.request_id("t", "i", "x", [b"one"]))
        self.assertNotEqual(a, reader.request_id("t", "i", "x", [b"two"]))
        self.assertNotEqual(reader.request_id("t", "ab", "c"), reader.request_id("t", "a", "bc"))


if __name__ == "__main__":
    unittest.main()
