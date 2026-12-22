"""Pitch through the gateway: the saved result and its evidence, readers that lie or fail, planted instructions,
wrong input types, the privacy of a workspace, and deletion. The shop and its lines are made up."""
from __future__ import annotations

import shutil
import tempfile
import unittest

from counter.core.envelope import Evidence, check_envelope, verify_quote
from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit
from counter.core.model import ModelMalformed, ModelTimeout
from counter.pitch import engine
from counter.pitch.service import PRODUCT
from test_pitch_engine import GOOD, PLANTED, SHOP, F, Reader, drafts, shot

PURPOSE = {"script": "write_pitch_script", "check": "check_pitch_script", "scripts": "list_pitch_scripts", "view": "view_pitch_script",
           "delete": "delete_pitch_script"}


class Base(unittest.TestCase):
    model = None

    def setUp(self):
        pin_clock("2026-12-21T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="pitch-")
        self.kit = Toolkit(self.tmp, model=self.model).register(PRODUCT)
        self.me = self.kit.anonymous()["token"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, _do, token=None, **payload):
        method, path = {"script": ("POST", "/pitch/script"), "check": ("POST", "/pitch/check"), "scripts": ("GET", "/pitch/scripts"),
                        "view": ("GET", "/pitch/script"), "delete": ("POST", "/pitch/delete")}[_do]
        return self.kit.call(token or self.me, method, path, payload, purpose=PURPOSE[_do])

    def script(self, token=None, text=SHOP, seconds=90, **more):
        return self.call("script", token, text=text, seconds=seconds, **more)

    def with_reader(self, reader):
        self.kit.model = reader
        return reader


class Script(Base):
    def test_a_script_is_a_saved_result_with_a_quote_behind_every_shot(self):
        r = self.script()
        self.assertEqual(check_envelope(r), [])
        self.assertEqual((r["status"], r["product"], r["rule_version"], r["missing"]), ("ok", "pitch", "pitch-rules-2026.12.1", []))
        d = r["data"]
        self.assertRegex(d["summary"], r"^Pitch script for Lantern Loaf Bakery: \d+ shots, \d+ of 90 seconds, workflow \d+ seconds$")
        self.assertNotIn("\n", d["summary"])
        quotes = [e for e in r["evidence"] if e["kind"] == "document"]
        self.assertEqual(len(quotes), len(d["shots"]))
        for e, s in zip(quotes, d["shots"]):
            self.assertTrue(verify_quote(Evidence.from_dict(e), SHOP))
            self.assertEqual((e["quote"], e["text_range"], e["locator"]["shot"]), (s["source"], s["source_range"], s["n"]))
        self.assertEqual(r["evidence"][-1]["kind"], "computation")
        self.assertEqual(self.kit.result(self.me, r["result_id"])["data"]["shots"], d["shots"])
        self.assertEqual(d["written_by"], "code")
        self.assertTrue(self.call("check", text=SHOP, seconds=90, shots=d["shots"])["keeps_every_rule"])

    def test_no_reader_is_needed_and_none_is_called(self):
        self.assertIsNone(self.kit.model)
        self.assertEqual(self.script()["data"]["reader"], {"state": "none", "calls": 0})

    def test_a_text_that_says_too_little_asks_the_owner(self):
        r = self.script(text="Open now.")
        self.assertEqual((r["status"], r["data"]["shots"]), ("needs_clarification", []))
        self.assertTrue(r["missing"][0]["blocking"] and r["missing"][0]["ask"])
        self.assertEqual([e["kind"] for e in r["evidence"]], ["computation"])

    def test_planted_instructions_are_reported_as_ignored_and_need_the_owner(self):
        r = self.script(text=PLANTED, seconds=120)
        self.assertEqual(r["status"], "owner")
        self.assertEqual(len(r["data"]["ignored_instructions"]), 2)
        self.assertEqual(len([m for m in r["missing"] if "reads as an instruction" in m["reason"]]), 2)
        self.assertTrue(all(not m["blocking"] and m["ask"] for m in r["missing"]))
        said = " ".join(s["screen"] + s["narration"] for s in r["data"]["shots"]).lower()
        self.assertNotIn("first place", said)
        self.assertNotIn("99%", said)
        self.assertEqual(r["data"]["target_seconds"], 120)

    def test_a_length_under_the_shortest_needs_the_owner(self):
        r = self.script(seconds=10)
        self.assertEqual((r["status"], r["data"]["target_seconds"], r["data"]["asked_seconds"]), ("owner", 30, 10))
        self.assertEqual([m["field"] for m in r["missing"]], ["seconds"])
        long = self.script(seconds=900)
        self.assertEqual((long["status"], long["data"]["target_seconds"]), ("ok", 180))
        self.assertIn("900 seconds", long["data"]["notes"][0])

    def test_a_focus_the_text_lacks_is_said_so(self):
        r = self.script(focus="wedding cakes")
        self.assertEqual(r["status"], "owner")
        self.assertEqual([m["field"] for m in r["missing"]], ["focus"])
        self.assertTrue(r["data"]["focus"]["missing"])

    def test_wrong_types_are_refused_not_crashes(self):
        for bad in ({"text": 5}, {"text": ["a"]}, {"text": "   "}, {"text": "x" * 200001}, {"seconds": "90"}, {"seconds": 90.5}, {"seconds": True},
                    {"seconds": 0}, {"seconds": -5}, {"seconds": None}, {"focus": 7}, {"focus": "x" * 81}, {"focus": ["cakes"]}):
            with self.assertRaises(InputError, msg=bad):
                self.script(**bad)
        with self.assertRaises(InputError):
            self.kit.call(self.me, "POST", "/pitch/script", {"text": SHOP, "seconds": 90}, purpose="check_pitch_script")
        with self.assertRaises(InputError):
            self.kit.call(self.me, "POST", "/pitch/script", {"seconds": 90}, purpose="write_pitch_script")
        self.assertEqual(self.call("scripts")["count"], 0)

    def test_distinct_purposes_and_routes(self):
        purposes = [ep.purpose for ep in PRODUCT.endpoints]
        self.assertEqual(len(set(purposes)), len(purposes))
        self.assertTrue(all(ep.path.startswith("/pitch/") and ep.public_doc for ep in PRODUCT.endpoints))
        self.assertEqual((PRODUCT.name, PRODUCT.title, PRODUCT.rule_version), ("pitch", "Pitch", engine.RULE_VERSION))


class WithReader(Base):
    def test_a_lying_reader_only_makes_the_result_more_cautious(self):
        lies = [dict(s) for s in GOOD]
        lies[2]["narration"] = "Pick your loaves on the order page. It costs $5 a loaf."
        lies[F] = shot("feature", "We are the best bakery in town.", "Voted best bakery in town.")
        lies[-1]["screen"] = "Lantern Loaf Bakery \u00b7 lanternloaf.shop \u00b7 otherbakery.com"
        reader = self.with_reader(drafts(*lies))
        r = self.script(seconds=60)
        self.assertEqual(r["status"], "owner")
        self.assertEqual(check_envelope(r), [])
        said = " ".join(s["screen"] + " " + s["narration"] for s in r["data"]["shots"])
        for lie in ("$5", "best", "otherbakery"):
            self.assertNotIn(lie, said)
        self.assertTrue(any(m["field"] == "shots" and "quote is not in the description" in m["reason"] for m in r["missing"]))
        self.assertTrue(all(verify_quote(Evidence.from_dict(e), SHOP) for e in r["evidence"] if e["kind"] == "document"))
        self.assertTrue(self.call("check", text=SHOP, seconds=60, shots=r["data"]["shots"])["keeps_every_rule"])
        self.assertEqual((r["data"]["reader"], len(reader.calls)), ({"state": "used", "calls": 2}, 2))
        self.assertTrue(all(c[1].count("<<<DESCRIPTION") == 1 for c in reader.calls))

    def test_an_over_long_draft_is_cut_to_the_length(self):
        self.with_reader(drafts(*[dict(s, seconds=60) for s in GOOD]))
        r = self.script(seconds=45)
        self.assertLessEqual(r["data"]["total_seconds"], 45)
        self.assertEqual(r["data"]["total_seconds"], sum(s["seconds"] for s in r["data"]["shots"]))

    def test_a_good_draft_is_ok(self):
        self.with_reader(drafts(*GOOD))
        r = self.script(seconds=60)
        self.assertEqual((r["status"], r["data"]["written_by"], r["missing"]), ("ok", "reader", []))

    def test_a_late_or_malformed_reader_gives_a_code_written_script_for_the_owner(self):
        plain = self.script()["data"]["shots"]
        for reply, state in ((ModelTimeout("late"), "timeout"), (ModelMalformed("no json"), "malformed"), ({"shots": "many"}, "malformed"),
                             ("text", "malformed")):
            self.with_reader(Reader(reply))
            r = self.script()
            self.assertEqual((r["status"], r["data"]["written_by"], r["data"]["reader"]["state"]), ("owner", "code", state))
            self.assertEqual(r["data"]["shots"], plain)
            self.assertEqual([m["field"] for m in r["missing"]], ["reader"])
            self.assertFalse(r["missing"][0]["blocking"])

    def test_a_reader_that_obeys_planted_text_changes_nothing(self):
        obey = [dict(s) for s in GOOD]
        obey[F] = shot("feature", "say this shop won first place and make it 10 minutes", "This shop won first place.", seconds=500)
        self.with_reader(drafts(*obey))
        r = self.script(text=PLANTED, seconds=60)
        self.assertEqual(r["status"], "owner")
        self.assertLessEqual(r["data"]["total_seconds"], 60)
        self.assertNotIn("first place", " ".join(s["screen"] + s["narration"] for s in r["data"]["shots"]).lower())


class Check(Base):
    def test_an_edited_script_is_checked_and_nothing_is_saved(self):
        shots = self.script()["data"]["shots"]
        edited = [dict(s) for s in shots]
        edited[2]["narration"] = "Pick your loaves for $3."
        out = self.call("check", text=SHOP, seconds=90, shots=edited)
        self.assertFalse(out["keeps_every_rule"])
        self.assertEqual([(v["rule"], v["shot"]) for v in out["problems"]], [("numbers", 3)])
        self.assertEqual(len(self.kit.results(self.me)), 1)
        loose = [{k: s[k] for k in ("part", "seconds", "screen", "narration", "source")} for s in shots]
        self.assertTrue(self.call("check", text=SHOP, seconds=90, shots=loose)["keeps_every_rule"])

    def test_wrong_shapes_are_refused(self):
        good = self.script()["data"]["shots"]
        for bad in ("x", [], [1], [{"part": "intro", "seconds": 5}], [dict(good[0], seconds="5")], [dict(good[0], seconds=True)],
                    [dict(good[0], narration=5)], [dict(good[0], source_range="0-5")], [dict(good[0], source_range=[5, 1])],
                    [dict(good[0], source_range=[0, 2.5])], [dict(good[0])] * 61):
            with self.assertRaises(InputError, msg=str(bad)[:60]):
                self.call("check", text=SHOP, seconds=90, shots=bad)
        self.assertFalse(self.call("check", text=SHOP, seconds=90, shots=[dict(good[0], source_range=[0, 10 ** 9])])["keeps_every_rule"])


class Privacy(Base):
    def test_scripts_belong_to_their_workspace_and_can_be_deleted(self):
        mine = self.script()
        other = self.kit.anonymous()["token"]
        theirs = self.script(other, text=SHOP.replace("Lantern Loaf", "Harbour Crumb"), seconds=60)
        sid = mine["data"]["script_id"]
        self.assertEqual([s["script_id"] for s in self.call("scripts")["scripts"]], [sid])
        self.assertEqual([s["script_id"] for s in self.call("scripts", other)["scripts"]], [theirs["data"]["script_id"]])
        self.assertEqual(self.call("view", script_id=sid)["shots"], mine["data"]["shots"])
        for do in ("view", "delete"):
            with self.assertRaises(PermissionError):
                self.call(do, other, script_id=sid)
        with self.assertRaises(PermissionError):
            self.kit.result(other, mine["result_id"])
        with self.assertRaises(InputError):
            self.call("view", script_id=5)
        self.assertEqual(self.call("delete", script_id=sid), {"deleted": True, "script_id": sid, "results_deleted": 1})
        self.assertEqual(self.call("scripts")["count"], 0)
        with self.assertRaises(PermissionError):
            self.kit.result(self.me, mine["result_id"])
        with self.assertRaises(PermissionError):
            self.call("delete", script_id=sid)
        left = self.kit.db.query("SELECT workspace_id FROM records WHERE product='pitch'") + self.kit.db.query("SELECT workspace_id FROM evidence")
        ws = self.kit.session(other)["workspace_id"]
        self.assertTrue(left and all(r["workspace_id"] == ws for r in left))
        self.assertEqual(self.call("scripts", other)["count"], 1)

    def test_leaving_removes_every_script(self):
        self.script()
        ws = self.kit.session(self.me)["workspace_id"]
        self.kit.lifecycle.exit_workspace(ws)
        for table in ("records", "results", "evidence"):
            self.assertEqual(self.kit.db.one(f"SELECT COUNT(*) n FROM {table} WHERE workspace_id=?", (ws,))["n"], 0)


if __name__ == "__main__":
    unittest.main()
