"""The notices a buyer enters: the short form, official JSON, export, editing, deletion, privacy between workspaces, the
answer when nothing is entered, and gaps in a notice that must never clear or confirm a label."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest

from sample_recallcheck import CHECKS, NOTICE, entered

import counter.recallcheck.service as svc
from counter.core.kit import InputError, Toolkit

LABEL = CHECKS[1]
TABLES = ("results", "evidence", "todos", "records", "search_index", "idempotency")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp)
        self.kit.register(svc.PRODUCT)
        self.tok = self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.tok)["workspace_id"]

    def tearDown(self):
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, method, path, payload, purpose, token=None, **kw):
        return self.kit.call(token or self.tok, method, path, payload, purpose=purpose, **kw)

    def form(self, token=None, **change):
        return self.call("POST", "/recalls/notices", {"form": {**NOTICE, **change}}, "add_recall_notices", token)

    def json(self, doc, token=None):
        return self.call("POST", "/recalls/notices", {"json": doc}, "add_recall_notices", token)

    def check(self, payload=None, token=None, **kw):
        return self.call("POST", "/recalls/check", payload or LABEL, "check_recalls", token, **kw)

    def list(self, token=None):
        return self.call("GET", "/recalls/notices", {}, "list_recall_notices", token)

    def count(self, ws=None):
        return {t: self.kit.db.one(f"SELECT COUNT(*) AS n FROM {t} WHERE workspace_id=?", (ws or self.ws,))["n"] for t in TABLES}


class NothingEntered(Base):
    def test_every_covered_category_says_there_is_nothing_to_compare_with(self):
        labels = {"child_product": {"brand": "A", "model": "B"}, "consumer_product": {"brand": "A", "model": "B"},
                  "vehicle": {"make": "A", "model": "B", "model_year": "2024"}, "child_car_seat": {"brand": "A", "model": "B"},
                  "food": {"brand": "A", "lot": "1"}, "drug": {"brand": "A", "lot": "1"}}
        for category, ids in labels.items():
            r = self.check({"category": category, "identifiers": ids})
            text = json.dumps(r).lower()
            self.assertEqual((r["status"], r["data"]["status_text"]), ("needs_input", "No notices to compare with yet"), category)
            self.assertTrue(any(m["field"] == "notices" and m["blocking"] and "https://" in m["ask"] for m in r["missing"]), category)
            self.assertTrue(r["data"]["referrals"], category)
            for wrong in ("no match", "not recalled", "no recall"):
                self.assertNotIn(wrong, text, category)

    def test_a_notice_about_another_kind_of_product_does_not_count(self):
        self.json(entered.response("openfda_food_enforcement"))
        self.assertEqual(self.check()["status"], "needs_input")

    def test_batch_says_the_same(self):
        out = self.call("POST", "/recalls/batch", {"items": [{"ref": "a", **LABEL}]}, "check_recalls_batch")
        self.assertEqual((out["items"][0]["status"], out["items"][0]["status_text"]), ("needs_input", "No notices to compare with yet"))

    def test_the_list_is_empty_and_links_to_the_official_pages(self):
        out = self.list()
        self.assertEqual(out["notices"], [])
        self.assertTrue(all(p["url"].startswith("https://") and ".gov" in p["url"] for p in out["official_pages"]))


class Form(Base):
    def test_a_form_is_stored_quoted_and_matched(self):
        n = self.form()["notices"][0]
        self.assertEqual((n["state"], n["number"], n["entered"], n["gaps"]), ("added", NOTICE["number"], "form", []))
        r = self.check()
        self.assertEqual(r["status"], "matches")
        c = r["data"]["candidates"][0]
        self.assertEqual((c["notice_id"], c["remedy_quote"]), (n["notice_id"], NOTICE["remedy"]))
        lot = next(e for e in r["evidence"] if e["kind"] == "notice" and e["locator"]["condition"] == "lot")
        self.assertIn(lot["quote"], NOTICE["affected"])
        self.assertEqual((lot["note"], lot["permitted_use"]), ("notice text entered by you", "user_private"))
        self.assertIn("1 notice you entered", r["data"]["snapshot_notice"])

    def test_no_match_covers_only_the_entered_notices(self):
        self.form()
        r = self.check({"category": "child_product", "identifiers": {"brand": "Pebblecart", "model": "PB-310", "lot": "2401"}})
        self.assertEqual((r["status"], r["data"]["status_text"]), ("no_match", "No match in the notices you entered"))
        self.assertIn("the 1 notice you entered", r["data"]["summary"])
        self.assertIn("covers only those notices", r["data"]["summary"])

    def test_required_parts_and_bad_values(self):
        for change in ({"category": "boat"}, {"brand": ""}, {"link": "javascript:alert(1)"}, {"number": "<b>"}):
            with self.subTest(change=change), self.assertRaises(InputError):
                self.form(**change)
        with self.assertRaises(InputError):
            self.call("POST", "/recalls/notices", {}, "add_recall_notices")
        self.assertEqual(self.list()["notices"], [])

    def test_a_vehicle_notice_gives_one_entry_per_year(self):
        out = self.form(category="vehicle", make="Fictora", model="Vela", model_year="2023-2025")
        self.assertEqual([n["record"]["ModelYear"] for n in out["notices"]], ["2023", "2024", "2025"])
        r = self.check({"category": "vehicle", "identifiers": {"make": "Fictora", "model": "Vela", "model_year": "2024"}})
        self.assertEqual([(c["notice_number"], c["verdict"]) for c in r["data"]["candidates"]], [(NOTICE["number"], "possible")])

    def test_words_of_a_notice_are_not_taken_for_ours(self):
        self.form(title="Not safe for children", affected="Recalled units have lot codes 2307 through 2312.")
        self.assertEqual(self.check()["status"], "matches")


class OfficialJson(Base):
    def test_each_official_layout_is_read(self):
        for source in entered.SOURCES:
            out = self.json(json.dumps(entered.response(source)))
            self.assertEqual((len(out["notices"]), out["skipped"]), (len(entered.records(source)), []), source)
            self.assertEqual({n["source"] for n in out["notices"]}, {source})
        one = entered.records("cpsc_recalls")[0]
        self.assertEqual(self.json(one)["notices"][0]["state"], "unchanged")

    def test_unreadable_rows_are_named_and_the_rest_kept(self):
        out = self.json([entered.records("cpsc_recalls")[0], {"hello": 1}])
        self.assertEqual((len(out["notices"]), [s["position"] for s in out["skipped"]]), (1, [2]))
        for bad in ("{", "[]", {"x": 1}, {"format": "recallcheck-data/9", "notices": []}):
            with self.subTest(bad=bad), self.assertRaises(InputError):
                self.json(bad)

    def test_export_reads_back_the_same(self):
        self.form()
        self.json(entered.response("nhtsa_recalls"))
        doc = self.call("GET", "/recalls/notices/export", {}, "export_recall_notices")
        other = self.kit.anonymous()["token"]
        self.json(json.dumps(doc), token=other)
        strip = lambda t: [(n["number"], n["record"], n["form"], n["reads"]) for n in self.list(t)["notices"]]  # noqa: E731
        self.assertEqual(sorted(map(str, strip(None))), sorted(map(str, strip(other))))


class GapsNeverDecide(Base):
    """What a notice entry leaves out, or words differently, is an open question: never a match, never a clean answer."""

    def status(self, ids=None, **change):
        self.call("POST", "/recalls/notices/delete", {"all": True}, "delete_recall_notice")
        self.form(**change)
        return self.check({"category": "child_product", "identifiers": ids or LABEL["identifiers"]})["status"]

    def test_gaps(self):
        self.assertEqual(self.status(models=""), "possible")
        self.assertEqual(self.status(affected=""), "possible")
        self.assertEqual(self.status(affected="Sold online from January to May."), "possible")
        self.assertEqual(self.status(affected="Recalled units have lot codes 2307-2312."), "possible")
        self.assertEqual(self.status(affected="Lot codes 2401 through 2409 and 2307 through 2312."), "possible")
        self.assertEqual(self.status(brand="Pebblecart Goods Inc."), "matches")
        self.assertEqual(self.status(models="PB-300 through PB-320"), "possible")
        self.assertEqual(self.status(ids={"brand": "Another", "model": "ZZ-1", "lot": "2309"}), "no_match")


class EditAndDelete(Base):
    def test_a_changed_notice_puts_its_results_out_of_date(self):
        n = self.form()["notices"][0]
        r = self.check()
        out = self.call("POST", "/recalls/notices/update", {"notice_id": n["notice_id"], "form": {**NOTICE, "affected": "Lot codes 2401 through 2409"}},
                        "update_recall_notice")
        self.assertEqual(out["results_out_of_date"], [r["result_id"]])
        self.assertTrue(self.kit.result(self.tok, r["result_id"])["stale"])
        self.assertEqual(self.check()["status"], "no_match")
        self.assertEqual(len(self.list()["notices"]), 1)

    def test_deleting_a_notice_removes_everything_derived_from_it(self):
        self.call("POST", "/recalls/items", {**LABEL, "alerts": ["new_notice"]}, "save_recall_item")
        n = self.form()["notices"][0]
        self.check(idem_key="once")
        before = self.count()
        self.assertTrue(all(before.values()), before)
        backup = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, backup, True)
        self.kit.lifecycle.backup(backup)
        out = self.call("POST", "/recalls/notices/delete", {"notice_id": n["notice_id"]}, "delete_recall_notice")
        self.assertEqual((out["deleted"], out["results"], out["alerts"], out["total"]), (1, 1, 1, 0))
        want = {**dict.fromkeys(TABLES, 0), "records": 1}                    # the saved label is the user's own
        self.assertEqual(self.count(), want)
        self.kit.lifecycle.restore(backup)
        self.assertEqual(self.count(), want)
        self.assertEqual(self.check()["status"], "needs_input")

    def test_results_that_did_not_use_the_notice_stay(self):
        first = self.form()["notices"][0]
        self.check()
        food = self.json(entered.response("openfda_food_enforcement"))["notices"][0]
        self.call("POST", "/recalls/notices/delete", {"notice_id": food["notice_id"]}, "delete_recall_notice")
        self.assertEqual(self.count()["results"], 1)
        self.call("POST", "/recalls/notices/delete", {"notice_id": first["notice_id"]}, "delete_recall_notice")
        self.assertEqual(self.count()["results"], 0)

    def test_deleting_a_check_removes_its_versions(self):
        self.form()
        r = self.check(CHECKS[0])
        new = self.kit.correct(self.tok, r["result_id"], {"identifiers.lot": "2309"})
        self.assertEqual(new["new_status"], "matches")
        out = self.call("POST", "/recalls/results/delete", {"result_id": r["result_id"]}, "delete_recall_result")
        self.assertEqual(len(out["results"]), 2)
        self.assertEqual({k: v for k, v in self.count().items() if v}, {"records": 1})


class Private(Base):
    def test_another_workspace_never_sees_or_touches_a_notice(self):
        n = self.form()["notices"][0]
        r = self.check()
        other = self.kit.anonymous()["token"]
        self.assertEqual(self.list(other)["notices"], [])
        self.assertEqual(self.call("GET", "/recalls/notices/export", {}, "export_recall_notices", other)["notices"], [])
        self.assertEqual(self.check(token=other)["status"], "needs_input")
        with self.assertRaises(PermissionError):
            self.call("POST", "/recalls/notices/update", {"notice_id": n["notice_id"], "form": NOTICE}, "update_recall_notice", other)
        with self.assertRaises(PermissionError):
            self.call("POST", "/recalls/notices/delete", {"notice_id": n["notice_id"]}, "delete_recall_notice", other)
        with self.assertRaises(PermissionError):
            self.call("POST", "/recalls/results/delete", {"result_id": r["result_id"]}, "delete_recall_result", other)
        self.form(token=other, affected="Lot codes 1 through 2")             # the same number elsewhere is another notice
        self.call("POST", "/recalls/notices/delete", {"all": True}, "delete_recall_notice", other)
        self.assertEqual(len(self.list()["notices"]), 1)
        self.assertEqual(self.check()["status"], "matches")


if __name__ == "__main__":
    unittest.main()
