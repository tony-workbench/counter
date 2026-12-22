"""The recorded purchase the home page plays: played again from its stored reader replies it is the stored file, word
for word, and a stored file that says anything else fails the check."""
import contextlib
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from counter import RECORDED_EXAMPLE
from counter.core.ids import pin_clock
from counter.core.reader import Replay

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("record_purchase_script", ROOT / "scripts" / "record_purchase.py")
record = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(record)


class RecordedPurchase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="recorded-purchase-"))
        self.copy = self.tmp / "replay"
        self.copy.mkdir()
        for rel in RECORDED_EXAMPLE:
            shutil.copyfile(ROOT / rel, self.copy / Path(rel).name)

    def tearDown(self):
        pin_clock(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self) -> str:
        """`record_purchase.py --check` against the copy. Returns what it printed; SystemExit when the copy differs."""
        said, work = io.StringIO(), self.tmp / "readings"
        work.mkdir(exist_ok=True)
        with mock.patch.object(record, "OUT", self.copy), contextlib.redirect_stdout(said):
            record._main(["--check"], work)
        return said.getvalue()

    def edit(self, change):
        path = self.copy / "purchase.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        change(doc)
        path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    def test_the_replay_is_the_stored_file(self):
        work = self.tmp / "readings"
        work.mkdir()
        stored = (ROOT / "site" / "replay" / "purchase.json").read_text(encoding="utf-8")
        replies = Replay(record._unpack(work))
        doc = record.play(replies)
        doc["model"] = json.loads(stored)["model"]
        self.assertEqual(replies.misses, [])
        self.assertEqual(record.steady(doc) + "\n", stored)
        self.assertEqual((len(doc["frames"]), doc["messages"], doc["chain_ok"]), (17, 14, True))

    def test_the_check_passes_on_an_exact_copy(self):
        self.assertIn("ok: the recorded purchase plays back the same: 17 steps, 14 messages", self.check())

    def test_an_altered_copy_fails(self):
        def drop_a_step(doc):
            doc["frames"].pop()

        def another_count(doc):
            doc["messages"] += 1

        def another_word(doc):
            text = json.dumps(doc["frames"][0])
            doc["frames"][0] = json.loads(text.replace("a", "e", 1))
        for change in (drop_a_step, another_count, another_word):
            with self.subTest(change=change.__name__):
                shutil.copyfile(ROOT / "site" / "replay" / "purchase.json", self.copy / "purchase.json")
                self.edit(change)
                with self.assertRaises(SystemExit) as e:
                    self.check()
                self.assertIn("the stored recording is not what the program does now", str(e.exception))

    def test_a_copy_that_only_changed_its_spacing_fails_too(self):
        path = self.copy / "purchase.json"
        path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8"))), encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.check()

    def test_a_missing_reader_reply_fails(self):
        path = self.copy / "readings.json"
        replies = json.loads(path.read_text(encoding="utf-8"))
        replies.pop(sorted(replies)[0])
        path.write_text(json.dumps(replies), encoding="utf-8")
        with self.assertRaises(SystemExit) as e:
            self.check()
        self.assertIn("reader replies are not in the recording", str(e.exception))


if __name__ == "__main__":
    unittest.main()
