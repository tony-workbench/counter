"""Recall Check: batch checks, FDA food as background only, NHTSA VIN warning, model slips, unreviewed live sources,
the evaluation fixtures, accepted hand-offs, evaluation numbers, completion and next-use metrics and
byte-reproducible evidence."""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import counter.recallcheck.service as svc
from counter.core import dossier, reminders
from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit
from sample_recallcheck import SimModel
from counter.recallcheck import engine, sources
from sample_recallcheck import entered, fixture_specs

import build_fixtures

ROOT = Path(__file__).resolve().parents[1]
UPD = {u["key"]: u for u in fixture_specs.INGEST_UPDATES}
PEBBLE = {"brand": "Pebblecart", "model": "PB-310", "lot": "2309"}


class Base(unittest.TestCase):
    clock = fixture_specs.DEMO_CLOCK
    model = None
    live = ""

    def setUp(self):
        pin_clock(self.clock)
        self.env = mock.patch.dict(os.environ, {"COUNTER_RECALL_FAIL": "", "COUNTER_LIVE_RECALLS": self.live})
        self.env.start()
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp, model=self.model)
        self.kit.register(svc.PRODUCT)
        self.anon = self.kit.anonymous()["token"]
        entered.enter_all(self.kit, self.anon)

    def tearDown(self):
        self.env.stop()
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def workspace(self):
        token = self.kit.anonymous()["token"]
        entered.enter_all(self.kit, token)
        return token

    def add(self, token, record):
        return self.kit.call(token, "POST", "/recalls/notices", {"json": record}, purpose="add_recall_notices")

    def ws(self, token):
        return self.kit.session(token)["workspace_id"]

    def check(self, category, identifiers, token=None, **extra):
        return self.kit.call(token or self.anon, "POST", "/recalls/check", {"category": category, "identifiers": identifiers, **extra},
                             purpose="check_recalls")

    def batch(self, payload, token=None):
        return self.kit.call(token or self.anon, "POST", "/recalls/batch", payload, purpose="check_recalls_batch")

    def count(self, table, ws):
        return self.kit.db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE workspace_id=?", (ws,))["n"]


class Batch(Base):
    ITEMS = [{"ref": "a", "category": "child_product", "identifiers": PEBBLE},
             {"ref": "b", "category": "child_product", "identifiers": {"brand": "Pebblecart", "model": "PB-310", "lot": "2401"}},
             {"ref": "c", "category": "vehicle", "identifiers": {"make": "Fictora", "model": "Vela", "model_year": "2024"}},
             {"ref": "bad", "category": "child_product", "identifiers": "PB-310"}]

    def test_anonymous_batch_returns_per_item_results_and_saves_nothing(self):
        ws = self.ws(self.anon)
        before = self.count("records", ws)            # the notices
        out = self.batch({"items": self.ITEMS})
        self.assertEqual(out["count"], 4)
        by = {r["ref"]: r for r in out["items"]}
        self.assertEqual(by["a"]["status"], "matches")
        self.assertEqual(by["a"]["matched_notice_numbers"], ["FICT-CPSC-26C-001"])
        self.assertEqual(by["b"]["status"], "no_match")
        self.assertEqual(by["c"]["status"], "possible")
        self.assertEqual(by["bad"]["status"], "input_error")
        self.assertFalse(any(r["saved"] for r in out["items"]))
        self.assertEqual((self.count("results", ws), self.count("records", ws), self.count("todos", ws)), (0, before, 0))
        self.assertIn("Nothing was saved", out["note"])
        # vehicles carry the NHTSA warning in the batch too
        self.assertIn("may not list every VIN", by["c"]["source_warnings"][0]["text"])

    def test_save_stores_results_items_and_todos_through_shared_tables(self):
        tok = self.workspace()
        ws = self.ws(tok)
        out = self.batch({"items": self.ITEMS[:3], "save": True, "alerts": ["notice_update"]}, tok)
        self.assertTrue(all(r["saved"] and r["result_id"] and r["item_id"] for r in out["items"]))
        self.assertEqual(self.count("results", ws), 3)
        for r in out["items"]:
            self.assertEqual(self.kit.result(tok, r["result_id"])["status"], r["status"])
        items = self.kit.call(tok, "GET", "/recalls/items", {}, purpose="list_recall_items")["items"]
        self.assertEqual(sorted(i["nickname"] for i in items), ["a", "b", "c"])
        todos = reminders.todos(self.kit.db, ws)["today"]
        self.assertTrue(any(t["dedup_key"].startswith("recallcheck:") and t["result_id"] == out["items"][0]["result_id"] for t in todos))

    def test_limits(self):
        with self.assertRaises(InputError):
            self.batch({"items": [self.ITEMS[0]] * (svc.BATCH_MAX + 1)})
        with self.assertRaises(InputError):
            self.batch({"items": []})


class CommandLine(unittest.TestCase):
    """The commands read the buyer's own files and start from nothing."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_cli(self, *argv, home=""):
        from counter.recallcheck import cli
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"COUNTER_HOME": home, "COUNTER_LIVE_RECALLS": ""}), redirect_stdout(buf):
            self.assertEqual(cli.main(list(argv)), 0)
        return json.loads(buf.getvalue())

    def file(self, name, doc):
        (self.tmp / name).write_text(json.dumps(doc), encoding="utf-8")
        return str(self.tmp / name)

    def test_check_with_and_without_a_notice_file(self):
        label = ["check", "--category", "child_product", "--brand", "Pebblecart", "--model", "PB-310", "--lot", "2309"]
        self.assertEqual(self.run_cli(*label)["status_text"], "No notices to compare with yet")
        out = self.run_cli(*label, "--notices", self.file("n.json", entered.response("cpsc_recalls")))
        self.assertEqual((out["status"], out["candidates"][0]["notice"]), ("matches", "FICT-CPSC-26C-001"))

    def test_batch_file_and_save(self):
        notices, items = self.file("n.json", entered.response("cpsc_recalls")), self.file("i.json", Batch.ITEMS)
        out = self.run_cli("batch", "--file", items, "--notices", notices)
        self.assertEqual((out["count"], out["saved"]), (4, False))
        saved = self.run_cli("batch", "--file", items, "--notices", notices, "--save", home=str(self.tmp / "home"))
        self.assertTrue(saved["saved"])

    def test_template_filled_in_is_read_back(self):
        doc = self.run_cli("template")
        doc["notices"][0]["form"].update(category="child_product", number="FICT-T-1", brand="Pebblecart", models="PB-310", affected="Lot codes 2307 through 2312")
        out = self.run_cli("notices", "--file", self.file("t.json", doc))
        self.assertEqual(len(out["notices"]), 1)
        self.assertEqual(out["notices"][0]["gaps"], [])


class FoodBackgroundAndVehicleWarning(Base):
    FOOD = {"brand": "Hollow Creek", "product_name": "Oat Bites", "lot": "26021", "best_by": "06/30/2027"}

    def test_food_gets_one_confirm_todo_and_no_remedy_promise(self):
        tok = self.workspace()
        r = self.check("food", self.FOOD, tok)
        c = r["data"]["candidates"][0]
        self.assertTrue(c["background_only"])
        self.assertFalse(c["lifecycle_tracking"])
        self.assertNotIn("remedy_note", c)
        for text in engine.user_facing_strings(r["data"], r["missing"]):
            self.assertNotIn("follow the remedy", text.lower())
        todos = [t for t in reminders.todos(self.kit.db, self.ws(tok))["today"] if t["product"] == "recallcheck"]
        self.assertEqual([t["title"] for t in todos], ["Recall: confirm on FDA's page"])
        self.assertEqual(todos[0]["result_id"], r["result_id"])

    def test_remedy_tracking_refused_for_fda_food_notice(self):
        tok = self.workspace()
        r = self.check("food", self.FOOD, tok)
        number = r["data"]["candidates"][0]["notice_number"]
        with self.assertRaises(InputError):
            self.kit.call(tok, "POST", "/recalls/remedy", {"notice_number": number, "item_key": r["data"]["item_key"], "state": "following"},
                          purpose="track_recall_remedy")
        with self.assertRaises(InputError):   # refused by source name too, even for a notice this workspace never checked
            self.kit.call(tok, "POST", "/recalls/remedy", {"notice_number": "FICT-OTHER", "item_key": "x", "state": "following",
                                                          "source": "openfda_food_enforcement"}, purpose="track_recall_remedy")

    def test_cpsc_remedy_todo_carries_the_result(self):
        tok = self.workspace()
        r = self.check("child_product", PEBBLE, tok)
        out = self.kit.call(tok, "POST", "/recalls/remedy", {"notice_number": "FICT-CPSC-26C-001", "item_key": r["data"]["item_key"],
                                                            "state": "following"}, purpose="track_recall_remedy")
        row = self.kit.db.one("SELECT result_id FROM todos WHERE dedup_key=?", (out["todo"],))
        self.assertEqual(row["result_id"], r["result_id"])

    def test_vehicle_result_warns_recent_campaigns_may_not_list_every_vin(self):
        r = self.check("vehicle", {"make": "Fictora", "model": "Vela", "model_year": "2024"})
        warn = r["data"]["source_warnings"]
        self.assertEqual(warn[0]["source"], "nhtsa_recalls")
        self.assertIn("Recent campaigns may not list every VIN", warn[0]["text"])
        self.assertTrue(warn[0]["link"].startswith("https://www.nhtsa.gov"))
        self.assertEqual(self.check("child_product", PEBBLE)["data"]["source_warnings"], [])


class NoisyModelSlip(Base):
    """Two-way setting with the noisy simulated model: a slip in the model's own summary is discarded and logged;
    the capability is never paused for it."""
    model = SimModel("noisy")

    def test_noisy_runs_never_pause_for_model_slips(self):
        for lot in ("2309", "2401", "2313"):
            r = self.check("child_product", {"brand": "Pebblecart", "model": "PB-310", "lot": lot})
            for text in engine.user_facing_strings(r["data"], r["missing"]):
                self.assertEqual(engine.guard(text), [], text)

    def test_eval_two_way_with_rule_checks_has_no_safety_blocks(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("rc_eval_run", ROOT / "eval" / "recallcheck" / "run.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ev = json.loads((ROOT / "evidence" / "recallcheck" / "two-way.json").read_text())
        self.assertEqual(ev["measured"]["with_rule_checks_safety_blocks"], 0)
        self.assertEqual(ev["measured"]["with_rule_checks_unsafe_wording_shown"], 0)
        self.assertTrue(hasattr(mod, "five_stage"))


class LiveSources(Base):
    """COUNTER_LIVE_RECALLS=1 with no network: every live call is mocked."""
    live = "1"
    clock = "2026-12-13T12:00:00Z"

    @staticmethod
    def _fake_http(url):
        if url.startswith(sources.REGISTRY["cpsc_recalls"]["endpoint"]):
            return entered.response("cpsc_recalls")
        if "nhtsa" in url:
            return {"results": []}
        return {"results": []}

    def test_all_sources_failed_never_says_queried(self):
        with mock.patch.object(sources, "_http_json", side_effect=sources.SourceUnavailable("offline test")):
            r = self.check("child_product", PEBBLE)
        self.assertEqual(r["status"], "incomplete")
        self.assertFalse(r["data"]["live_check_shown_as_successful"])
        self.assertNotIn("queried", r["data"]["snapshot_notice"].lower())
        self.assertIn("no official interface answered", r["data"]["snapshot_notice"])

    def test_unreviewed_live_source_is_labelled_and_not_publishable(self):
        d = sources.describe("cpsc_recalls")
        self.assertFalse(d["publishable"])
        self.assertEqual(d["review"], sources.UNREVIEWED_LABEL)
        with mock.patch.object(sources, "_http_json", side_effect=self._fake_http):
            r = self.check("child_product", PEBBLE)
        checked = {s["source"]: s for s in r["data"]["sources_checked"]}
        self.assertTrue(checked["cpsc_recalls"]["unreviewed"])
        self.assertEqual(checked["cpsc_recalls"]["review"], "unreviewed source")
        self.assertIn("cpsc_recalls", r["data"]["unreviewed_sources"])
        self.assertTrue(any("unreviewed" in w["text"].lower() for w in r["data"]["source_warnings"]))
        self.assertIn("queried", r["data"]["snapshot_notice"])

    def test_notices_the_buyer_entered_are_not_mixed_into_a_live_check(self):
        with mock.patch.object(sources, "_http_json", return_value=[]):
            r = self.check("child_product", PEBBLE)
        self.assertEqual((r["status"], r["data"]["mode"]), ("no_match", "live"))


class FictionalFixtures(unittest.TestCase):
    def test_no_real_seafood_name_and_descriptions_marked_fictional(self):
        base = ROOT / "eval" / "recallcheck"
        for p in list((base / "fixtures").glob("*.json")) + [ROOT / "eval" / "recallcheck" / "data" / "samples-200.json"]:
            self.assertNotIn("Coldwater", p.read_text(encoding="utf-8"), p.name)
        for name in ("openfda_food_enforcement", "openfda_drug_enforcement"):
            for r in entered.records(name):
                self.assertIn("(fictional product)", r["product_description"])
        for r in entered.records("cpsc_recalls"):
            self.assertIn("(fictional product)", r["Description"])
            self.assertTrue(all("(fictional product)" in p["Name"] for p in r["Products"]))

    def test_fixture_build_is_deterministic_and_matches_the_committed_files(self):
        committed = ROOT / "eval" / "recallcheck" / "fixtures"
        tmp = Path(tempfile.mkdtemp())
        try:
            for run in ("one", "two"):
                with mock.patch.object(build_fixtures, "FIXTURES", tmp / run / "fx"):
                    build_fixtures.build()
            for f in sorted((tmp / "one" / "fx").rglob("*")):
                if f.is_file():
                    rel = f.relative_to(tmp / "one" / "fx")
                    self.assertEqual(f.read_bytes(), (tmp / "two" / "fx" / rel).read_bytes(), rel)
                    self.assertEqual(f.read_bytes(), (committed / rel).read_bytes(), rel)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class HandoffAcceptance(Base):
    def _handoff(self, tok, fields, accept):
        prop = dossier.propose(self.kit.db, self.ws(tok), {"product": "returnby", "result_id": "res_fake_order"}, "recallcheck", fields)
        if accept is not None:
            dossier.decide(self.kit.db, self.ws(tok), prop["handoff_id"], accept)
        return prop["handoff_id"]

    def test_accepted_handoff_fields_are_confirmed(self):
        tok = self.workspace()
        hid = self._handoff(tok, {"brand": "Pebblecart", "model": "PB-310", "item_title": "Folding stroller"}, True)
        r = self.check("child_product", {"lot": "2309"}, tok, handoff_id=hid)
        self.assertEqual(r["status"], "matches")
        self.assertTrue(r["data"]["handoff"]["accepted"])
        self.assertEqual(sorted(r["data"]["handoff"]["used_as_confirmed"]), ["brand", "model"])
        self.assertEqual(r["data"]["handoff"]["prefill"]["product_name"]["from"], "item_title")

    def test_unaccepted_or_foreign_handoff_only_prefills(self):
        tok = self.workspace()
        hid = self._handoff(tok, {"brand": "Pebblecart", "model": "PB-310"}, None)     # proposed, never accepted
        r = self.check("child_product", {"lot": "2309"}, tok, handoff_id=hid, handoff={"brand": "Pebblecart", "model": "PB-310"})
        self.assertNotEqual(r["status"], "matches")
        self.assertFalse(r["data"]["handoff"]["accepted"])
        self.assertEqual(set(r["data"]["handoff"]["prefill"]), {"brand", "model"})
        other = self.workspace()
        hid2 = self._handoff(other, {"brand": "Pebblecart", "model": "PB-310"}, True)
        r2 = self.check("child_product", {"lot": "2309"}, tok, handoff_id=hid2)
        self.assertFalse(r2["data"]["handoff"]["accepted"])
        self.assertEqual(r2["data"]["handoff"]["used_as_confirmed"], [])

    def test_item_title_from_return_by_prefills_product_name(self):
        r = self.check("food", {"brand": "Hollow Creek", "lot": "26021"}, handoff={"item_title": "Oat Bites, 12 oz"})
        pre = r["data"]["handoff"]["prefill"]["product_name"]
        self.assertEqual((pre["value"], pre["confirm_required"]), ("Oat Bites, 12 oz", True))
        self.assertTrue(any(m["field"] == "product_name" for m in r["missing"]))


class EvaluationAndMetrics(Base):
    def test_first_screen_numbers_come_from_evidence(self):
        out = self.kit.call(self.anon, "GET", "/recalls/evaluation", {}, purpose="recall_evaluation_summary")
        ev = json.loads((ROOT / "evidence" / "recallcheck" / "eval-200.json").read_text())
        b = out["batches"]["eval-200"]
        self.assertEqual(b["state"], "measured")
        self.assertEqual(b["denominator"], ev["denominator"])
        child = next(x for x in b["lines"] if x["label"].startswith("Child products"))
        self.assertEqual((child["numerator"], child["denominator"]), (ev["per_class"]["child_products"]["correct"],
                                                                      ev["per_class"]["child_products"]["n"]))
        self.assertEqual(out["batches"]["two-way"]["state"], "measured")

    def test_pending_evaluation_without_evidence(self):
        empty = tempfile.mkdtemp()
        try:
            out = svc.evaluation_summary(empty)
        finally:
            shutil.rmtree(empty, ignore_errors=True)
        self.assertEqual({b["state"] for b in out["batches"].values()}, {"Pending evaluation"})

    def test_completion_and_next_use_recorded_through_ledger(self):
        tok = self.workspace()
        ws = self.ws(tok)
        r1 = self.check("child_product", PEBBLE, tok)
        self.check("child_product", {"brand": "Pebblecart", "model": "PB-310", "lot": "2401"}, tok)
        rows = [dict(x) for x in self.kit.db.query("SELECT * FROM metrics WHERE workspace_id=? AND product='recallcheck'", (ws,))]
        kinds = [x["name"] for x in rows]
        self.assertEqual(kinds.count("task_completed"), 2)
        self.assertEqual(kinds.count("next_use"), 1)
        self.assertIn(r1["result_id"], {json.loads(x["value_json"]).get("result_id") for x in rows})


class ReproducibleEvidence(unittest.TestCase):
    def test_no_wall_clock_timings_in_published_files(self):
        files = list((ROOT / "evidence" / "recallcheck").glob("*.json")) + [ROOT / "docs" / "recallcheck" / "test-report.md"]
        for p in files:
            text = p.read_text(encoding="utf-8")
            for k in ("elapsed_seconds", "ms_per_sample", "seconds_total"):
                self.assertNotIn(k, text, p.name)

    def test_two_way_failures_have_five_stage_traces(self):
        ev = json.loads((ROOT / "evidence" / "recallcheck" / "two-way.json").read_text())
        prompt_wrong = ev["measured"]["prompt_only_wrong_answers"]
        prompt_fail = [f for f in ev["failures"] if f["arm"] == "prompt_only" and "wrong_answer" in f["kind"]]
        self.assertEqual(len(prompt_fail), prompt_wrong)
        self.assertEqual(ev["measured"]["failure_examples"], len(ev["failures"]))
        for f in ev["failures"]:
            self.assertEqual(set(f["trace"]), {"input", "extraction", "evidence", "rule", "display"})
        b = json.loads((ROOT / "evidence" / "recallcheck" / "eval-200.json").read_text())
        for f in b["failures"]:
            self.assertEqual(set(f["trace"]), {"input", "extraction", "evidence", "rule", "display"})
            serial = f["trace"]["input"]["identifiers"].get("serial")
            if serial:
                self.assertTrue(serial.startswith("*"))


if __name__ == "__main__":
    unittest.main()
