"""Saved labels and alerts: an alert when a notice is added or changed, deduplication, background sources,
unsubscribe, corrections and deletion (with results, alerts and to-dos)."""
from __future__ import annotations

import shutil
import tempfile
import unittest

from sample_recallcheck import NOTICE, entered, fixture_specs

import build_fixtures
import counter.recallcheck.service as svc
from counter.core import reminders
from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit

UPD = {u["key"]: u for u in fixture_specs.INGEST_UPDATES}
LABEL = {"brand": "Pebblecart", "model": "PB-310"}


class Subs(unittest.TestCase):
    def setUp(self):
        pin_clock(fixture_specs.DEMO_CLOCK)
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp)
        self.kit.register(svc.PRODUCT)
        self.tok = self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.tok)["workspace_id"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, method, path, payload, purpose, token=None):
        return self.kit.call(token or self.tok, method, path, payload, purpose=purpose)

    def save(self, ids, alerts, category="child_product", **extra):
        return self.call("POST", "/recalls/items", {"category": category, "identifiers": ids, "alerts": alerts, **extra}, "save_recall_item")

    def add(self, record, token=None):
        return self.call("POST", "/recalls/notices", {"json": record}, "add_recall_notices", token)

    def items(self, token=None):
        return self.call("GET", "/recalls/items", {}, "list_recall_items", token)["items"]

    def alert_todos(self):
        return [t for t in reminders.todos(self.kit.db, self.ws)["today"] if t["dedup_key"].startswith("recallcheck:alert:")]

    def test_wrong_shapes_are_bad_input_not_a_crash(self):
        for ids in ("x", 3, [1], True):
            with self.assertRaises(InputError):
                self.save(ids, [])
        item = self.save(LABEL, [])["item_id"]
        with self.assertRaises(InputError):
            self.call("POST", "/recalls/items/correct", {"item_id": item, "identifiers": "x"}, "correct_recall_item")
        for bad_id in ([item], {"id": item}, 3):
            with self.assertRaises(InputError):
                self.call("POST", "/recalls/alerts", {"item_id": bad_id, "alerts": []}, "set_recall_alerts")
        doc = {"format": "recallcheck-data/1", "notices": [{"form": NOTICE}],
               "saved_labels": [{"category": "child_product", "identifiers": "x", "alerts": []}]}
        out = self.add(doc)
        self.assertEqual((out["labels"], [x.get("label") for x in out["skipped"]]), (0, [1]))

    def test_alert_choice_is_explicit(self):
        with self.assertRaises(InputError):
            self.call("POST", "/recalls/items", {"category": "child_product", "identifiers": LABEL}, "save_recall_item")
        with self.assertRaises(InputError):
            self.save(LABEL, ["everything"])

    def test_a_changed_notice_alerts_once(self):
        self.add(entered.record("FICT-CPSC-26C-001"))
        item = self.save({**LABEL, "lot": "2313"}, ["notice_update"])          # outside the first range, inside the new one
        _, rec = build_fixtures.update_record(UPD["U1"])
        first = self.add(rec)
        self.assertEqual((first["notices"][0]["state"], first["alerts"]), ("updated", 1))
        again = self.add(rec)
        self.assertEqual((again["notices"][0]["state"], again["alerts"]), ("unchanged", 0))
        hist = self.items()[0]["alert_history"]
        self.assertEqual([(a["action"], a["notice_id"]) for a in hist], [("update", first["notices"][0]["notice_id"])])
        self.assertEqual([t["action_link"] for t in self.alert_todos()], [f"/recallcheck/?item={item['item_id']}"])

    def test_a_new_notice_alerts_only_the_labels_it_fits(self):
        self.save({**LABEL, "lot": "2309"}, ["new_notice"], nickname="inside")
        self.save({**LABEL, "lot": "2399"}, ["new_notice"], nickname="outside")
        self.save({**LABEL, "lot": "2309"}, ["notice_update"], nickname="did not ask")
        self.assertEqual(self.add(entered.record("FICT-CPSC-26C-001"))["alerts"], 1)
        self.assertEqual({i["nickname"]: len(i["alert_history"]) for i in self.items()}, {"inside": 1, "outside": 0, "did not ask": 0})

    def test_background_source_never_alerts(self):
        self.save({"brand": "Hollow Creek", "product_name": "Oat Bites", "lot": "26021"}, ["new_notice", "notice_update"], category="food")
        self.assertEqual(self.add(entered.response("openfda_food_enforcement"))["alerts"], 0)

    def test_unsubscribe(self):
        item = self.save({**LABEL, "lot": "2309"}, ["new_notice"])
        off = self.call("POST", "/recalls/alerts", {"item_id": item["item_id"], "alerts": []}, "set_recall_alerts")
        self.assertFalse(off["subscribed"])
        self.assertEqual(self.add(entered.record("FICT-CPSC-26C-001"))["alerts"], 0)

    def test_correction_keeps_history(self):
        item = self.save({**LABEL, "lot": "2399"}, ["new_notice"])
        out = self.call("POST", "/recalls/items/correct", {"item_id": item["item_id"], "identifiers": {"lot": "2309"}}, "correct_recall_item")
        self.assertEqual(out["changes"], [{"field": "lot", "before": "2399", "after": "2309"}])
        self.assertEqual(self.add(entered.record("FICT-CPSC-26C-001"))["alerts"], 1)
        self.assertEqual(len(self.items()[0]["history"]), 1)

    def test_delete_removes_results_alerts_and_todos(self):
        self.add(entered.record("FICT-CPSC-26C-001"))
        res = self.call("POST", "/recalls/check", {"category": "child_product", "identifiers": {**LABEL, "lot": "2309"}}, "check_recalls")
        item = self.save({**LABEL, "lot": "2309"}, ["notice_update"], result_id=res["result_id"])
        self.call("POST", "/recalls/notices", {"form": {**NOTICE, "number": "FICT-CPSC-26C-001"}}, "add_recall_notices")
        self.assertEqual(len(self.alert_todos()), 1)
        out = self.call("POST", "/recalls/items/delete", {"item_id": item["item_id"]}, "delete_recall_item")
        self.assertEqual((out["deleted"], out["results"]), (True, [res["result_id"]]))
        self.assertEqual(self.items(), [])
        for table in ("results", "evidence", "todos", "search_index"):
            self.assertEqual(self.kit.db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE workspace_id=?", (self.ws,))["n"], 0, table)
        with self.assertRaises(PermissionError):
            self.call("POST", "/recalls/items/delete", {"item_id": item["item_id"]}, "delete_recall_item")

    def test_other_workspace_is_isolated(self):
        item = self.save({**LABEL, "lot": "2309"}, ["new_notice"])
        other = self.kit.anonymous()["token"]
        with self.assertRaises(PermissionError):
            self.call("POST", "/recalls/items/delete", {"item_id": item["item_id"]}, "delete_recall_item", token=other)
        self.assertEqual(self.add(entered.record("FICT-CPSC-26C-001"), token=other)["alerts"], 0)
        self.assertEqual(self.items()[0]["alert_history"], [])


if __name__ == "__main__":
    unittest.main()
