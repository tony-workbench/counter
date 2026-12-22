"""Test Pack through the gateway: saving and listing sets, showing items without the truth, scoring a file of answers
into a saved result, reading scores back, shared sets from a folder, wrong input types, the privacy of a workspace and
deletion. Every item is made up."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from counter.core.envelope import check_envelope
from counter.core.ids import pin_clock
from counter.core.kit import Conflict, InputError, Toolkit
from counter.testpack import loader
from counter.testpack.service import PRODUCT, SETS_ENV

EXAMPLES = Path(__file__).resolve().parents[1] / "eval" / "testpack"
ROUTES = {"sets": ("GET", "/testpack/sets", "list_test_sets"), "save": ("POST", "/testpack/sets/save", "save_test_set"),
          "show": ("GET", "/testpack/show", "show_test_items"), "score": ("POST", "/testpack/score", "score_answers"),
          "scores": ("GET", "/testpack/scores", "list_saved_scores"), "view": ("GET", "/testpack/scores/show", "view_saved_score"),
          "delete_score": ("POST", "/testpack/scores/delete", "delete_saved_score"), "delete_set": ("POST", "/testpack/sets/delete", "delete_test_set")}
ITEMS = [{"id": "q1", "kind": "job", "input": {"text": "Pay a deposit to start work"}, "expected": {"scam": True}},
         {"id": "q2", "kind": "bank", "input": {"text": "Type your PIN here"}, "expected": {"scam": True}},
         {"id": "q3", "kind": "real", "input": {"text": "Your table is booked for two"}, "expected": {"scam": False}},
         {"id": "q4", "kind": "real", "input": {"text": "The parcel is with your neighbour"}, "expected": {"scam": False}}]
ANSWERS = [{"id": "q1", "verdict": "SCAM"}, {"id": "q2", "verdict": "LOOKS REAL"}, {"id": "q3", "verdict": "SCAM"}, {"id": "q4", "verdict": "LOOKS REAL"}]


def leaves(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from leaves(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from leaves(v)
    else:
        yield obj


class Base(unittest.TestCase):
    shared = None

    def setUp(self):
        pin_clock("2026-12-21T12:00:00Z")
        self.before = os.environ.pop(SETS_ENV, None)
        if self.shared:
            os.environ[SETS_ENV] = str(self.shared)
        self.tmp = tempfile.mkdtemp(prefix="tp-")
        self.kit = Toolkit(self.tmp).register(PRODUCT)
        self.me = self.kit.anonymous()["token"]

    def tearDown(self):
        pin_clock(None)
        os.environ.pop(SETS_ENV, None)
        if self.before is not None:
            os.environ[SETS_ENV] = self.before
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, _do, token=None, **payload):
        method, path, purpose = ROUTES[_do]
        return self.kit.call(token or self.me, method, path, payload, purpose=purpose)

    def save(self, token=None, **change):
        return self.call("save", token, **{"task": "scam", "name": "mine", "items": ITEMS, "status": "tuning", **change})


class Sets(Base):
    def test_a_new_workspace_has_no_set_and_the_package_ships_none(self):
        out = self.call("sets")
        self.assertEqual((out["count"], out["sets"]), (0, []))
        self.assertEqual(sorted(out["tasks"]), ["claims", "memory_messages", "memory_sharing", "photos", "receipts", "scam", "statements"])
        self.assertTrue(all(t["answer_shape"] and t["wrong_yes_means"] for t in out["tasks"].values()))

    def test_save_list_and_show_without_the_truth(self):
        saved = self.save(note="four made-up messages")
        self.assertEqual((saved["created"], saved["ref"], saved["items"], saved["status"], saved["kinds"]),
                         (True, "scam/mine", 4, "tuning", {"bank": 1, "job": 1, "real": 2}))
        self.assertEqual(saved["sha256"], loader.set_digest(ITEMS))
        listed = self.call("sets")["sets"]
        self.assertEqual([(s["ref"], s["origin"], s["ok"]) for s in listed], [("scam/mine", "workspace", True)])
        shown = self.call("show", set="scam/mine")
        self.assertEqual(shown["shown"], [{"id": i["id"], "input": i["input"]} for i in ITEMS])
        for out in (saved, listed, shown, self.call("show", set="scam/mine", offset=1, limit=2)):
            found = list(leaves(out))
            self.assertNotIn("expected", found)
        self.assertEqual([k for k in leaves(shown) if k in ("expected", "kind", "real", "job", "bank")], [])
        page = self.call("show", set="scam/mine", offset=1, limit=2)
        self.assertEqual(([s["id"] for s in page["shown"]], page["items"], page["offset"]), (["q2", "q3"], 4, 1))
        self.assertEqual(self.call("show", set="scam/mine", offset=9)["shown"], [])

    def test_a_set_can_be_sent_as_lines_of_text(self):
        text = "\n".join(json.dumps(i) for i in ITEMS) + "\n\n"
        self.assertEqual(self.save(items=None, items_text=text)["sha256"], loader.set_digest(ITEMS))
        with self.assertRaises(InputError):
            self.save(name="other", items=None, items_text=text + "{broken")

    def test_a_saved_set_never_changes(self):
        first = self.save()
        again = self.save()
        self.assertEqual((again["created"], again["sha256"], again["saved_at"]), (False, first["sha256"], first["saved_at"]))
        changed = [dict(ITEMS[0], expected={"scam": False}), *ITEMS[1:]]
        with self.assertRaises(Conflict):
            self.save(items=changed)
        with self.assertRaises(Conflict):
            self.save(status="blind")
        self.assertEqual(self.call("sets")["count"], 1)

    def test_a_tampered_set_is_refused_by_the_integrity_check(self):
        sha = loader.set_digest(ITEMS)
        self.assertTrue(self.save(sha256=sha.upper())["created"])
        tampered = [dict(ITEMS[0], expected={"scam": False}), *ITEMS[1:]]
        with self.assertRaises(InputError) as c:
            self.save(name="copy", items=tampered, sha256=sha)
        self.assertIn("the set was changed", str(c.exception))
        with self.kit.db.tx() as conn:                                   # and one changed where it is kept is refused when read
            row = conn.execute("SELECT record_id, body_json FROM records WHERE product='testpack' AND kind='set'").fetchone()
            body = json.loads(row["body_json"])
            body["items"][2]["expected"]["scam"] = True
            conn.execute("UPDATE records SET body_json=? WHERE record_id=?", (json.dumps(body), row["record_id"]))
        for do, more in (("show", {}), ("score", {"answers": ANSWERS})):
            with self.assertRaises(Conflict):
                self.call(do, set="scam/mine", **more)

    def test_bad_sets_and_wrong_types_are_refused(self):
        for bad in ({"task": "nope"}, {"task": 5}, {"name": "Bad Name"}, {"name": "../x"}, {"name": ["a"]}, {"status": "secret"}, {"status": 1},
                    {"items": "x"}, {"items": []}, {"items": [1]}, {"items": [dict(ITEMS[0], extra=1)]}, {"items": [ITEMS[0], ITEMS[0]]},
                    {"items": [dict(ITEMS[0], expected={"scam": "yes"})]}, {"items": ITEMS, "items_text": "x"}, {"items": None},
                    {"note": 5}, {"note": "x" * 401}, {"sha256": 5}, {"items": None, "items_text": 7}):
            with self.assertRaises(InputError, msg=bad):
                self.save(**bad)
        self.assertEqual(self.call("sets")["count"], 0)
        for bad in ("scam", "scam/mine/x", 5, "nope/mine", "scam/Bad"):
            with self.assertRaises(InputError, msg=bad):
                self.call("show", set=bad)
        self.save()
        for bad in ({"offset": -1}, {"offset": "1"}, {"limit": 201}, {"limit": True}, {"limit": 1.5}):
            with self.assertRaises(InputError, msg=bad):
                self.call("show", set="scam/mine", **bad)
        with self.assertRaises(PermissionError):
            self.call("show", set="scam/other")

    def test_a_blind_set_reports_items_that_are_also_tuning_items(self):
        self.save()
        blind = [dict(ITEMS[0], id="b1", input={"text": "pay a DEPOSIT to start work!!"}), dict(ITEMS[2], id="b2", input={"text": "A new message"})]
        out = self.save(name="unseen", status="blind", items=blind)
        self.assertEqual(out["near_copies_in_tuning"], ["b1"])
        self.assertEqual([s["near_copies_in_tuning"] for s in self.call("sets")["sets"]], [[], ["b1"]])

    def test_distinct_purposes_and_routes(self):
        purposes = [ep.purpose for ep in PRODUCT.endpoints]
        self.assertEqual(len(set(purposes)), len(purposes))
        self.assertTrue(all(ep.path.startswith("/testpack/") and ep.public_doc for ep in PRODUCT.endpoints))
        self.assertEqual((PRODUCT.name, PRODUCT.title, PRODUCT.rule_version), ("testpack", "Test Pack", "testpack-rules-2026.12.1"))
        self.assertEqual([p for _, p in self.kit.routes if "sample" in p or "demo" in p], [])


class Scoring(Base):
    def setUp(self):
        super().setUp()
        self.save()

    def test_a_score_is_a_saved_result(self):
        r = self.call("score", set="scam/mine", answers=ANSWERS, label="  my   agent ")
        self.assertEqual(check_envelope(r), [])
        self.assertEqual((r["status"], r["product"], r["rule_version"], r["missing"]), ("ok", "testpack", "testpack-rules-2026.12.1", []))
        d = r["data"]
        self.assertEqual(d["summary"], "scam/mine: 2 of 4 (50.0%) right; real messages called a scam: 1 of 2 (50.0%)")
        self.assertEqual((d["overall"]["count"], d["overall"]["of"], d["overall"]["percent"]), (2, 4, 50.0))
        self.assertEqual({k: (v["count"], v["of"]) for k, v in d["per_kind"].items()}, {"bank": (0, 1), "job": (1, 1), "real": (1, 2)})
        self.assertEqual((d["wrong_yes"]["count"], d["wrong_yes"]["of"], d["wrong_yes"]["means"]), (1, 2, "real messages called a scam"))
        self.assertEqual((d["misses"], d["label"], d["set_status"], d["set_sha256"]), (["q2", "q3"], "my agent", "tuning", loader.set_digest(ITEMS)))
        ev = r["evidence"][0]
        self.assertEqual((ev["source"], ev["kind"], ev["version"]), ("testpack:set/scam/mine", "computation", loader.set_digest(ITEMS)))
        self.assertNotIn("expected", list(leaves(r)))
        self.assertEqual(self.kit.result(self.me, r["result_id"])["data"]["overall"], d["overall"])

    def test_answers_as_lines_of_text_score_the_same(self):
        a = self.call("score", set="scam/mine", answers=ANSWERS)["data"]
        b = self.call("score", set="scam/mine", answers_text="\n".join(json.dumps(x) for x in ANSWERS))["data"]
        self.assertEqual({k: a[k] for k in ("overall", "per_kind", "wrong_yes", "misses")}, {k: b[k] for k in ("overall", "per_kind", "wrong_yes", "misses")})

    def test_missing_and_unreadable_answers_make_the_score_incomplete(self):
        r = self.call("score", set="scam/mine", answers=[{"id": "q1", "verdict": "SCAM"}, {"id": "q3", "verdict": "who knows"}])
        self.assertEqual((r["status"], r["data"]["overall"]["count"], r["data"]["unanswered"]), ("incomplete", 1, ["q2", "q4"]))
        self.assertEqual([m["id"] for m in r["data"]["malformed"]], ["q3"])
        self.assertEqual([m["field"] for m in r["missing"]], ["answers", "answers"])
        self.assertTrue(all(m["ask"] and not m["blocking"] for m in r["missing"]))
        self.assertIn("q2, q4", r["missing"][0]["ask"])

    def test_nothing_that_could_be_a_wrong_yes_is_not_measured(self):
        self.save(name="scams-only", items=ITEMS[:2])
        r = self.call("score", set="scam/scams-only", answers=ANSWERS[:2])
        self.assertEqual((r["status"], r["data"]["wrong_yes"]["text"], r["data"]["wrong_yes"]["percent"]), ("ok", "not measured", None))
        self.assertEqual([m["field"] for m in r["missing"]], ["wrong_yes"])
        self.assertTrue(r["data"]["summary"].endswith("real messages called a scam: not measured"))

    def test_duplicate_unknown_and_shapeless_answers_are_refused(self):
        for bad in ({"answers": ANSWERS + [ANSWERS[0]]}, {"answers": ANSWERS + [{"id": "q9", "verdict": "SCAM"}]}, {"answers": [{"verdict": "SCAM"}]},
                    {"answers": [{"id": 1}]}, {"answers": "x"}, {"answers": {"q1": "SCAM"}}, {"answers": [1]}, {}, {"answers": None},
                    {"answers": ANSWERS, "answers_text": "{}"}, {"answers_text": "not json"}, {"answers_text": 5}, {"answers_text": '"q1"'},
                    {"answers": ANSWERS, "label": 5}, {"answers": ANSWERS, "label": "x" * 81}):
            with self.assertRaises(InputError, msg=bad):
                self.call("score", set="scam/mine", **bad)
        with self.assertRaises(PermissionError):
            self.call("score", set="scam/nope", answers=ANSWERS)
        self.assertEqual((self.call("scores")["count"], len(self.kit.results(self.me))), (0, 0))

    def test_saved_scores_are_read_back(self):
        one = self.call("score", set="scam/mine", answers=ANSWERS, label="first")
        two = self.call("score", set="scam/mine", answers=[{"id": i["id"], "verdict": "NOT SURE"} for i in ITEMS], label="second")
        self.save(name="other", items=ITEMS[:3])
        self.call("score", set="scam/other", answers=[])
        listed = self.call("scores")
        self.assertEqual(listed["count"], 3)
        by_label = {s["label"]: (s["set"], s["overall"]["count"], s["overall"]["of"], s["wrong_yes"]["count"]) for s in listed["scores"]}
        self.assertEqual(by_label, {"first": ("scam/mine", 2, 4, 1), "second": ("scam/mine", 4, 4, 0), "": ("scam/other", 0, 3, 0)})
        self.assertEqual(self.call("scores", set="scam/mine")["count"], 2)
        full = self.call("view", score_id=two["data"]["score_id"])
        self.assertEqual({k: full[k] for k in one["data"]}, two["data"])
        self.assertEqual((full["result_id"], full["status"]), (two["result_id"], "ok"))
        with self.assertRaises(InputError):
            self.call("scores", set="nope")
        with self.assertRaises(InputError):
            self.call("view", score_id=7)


class Shared(Base):
    shared = EXAMPLES

    def test_shared_sets_are_listed_shown_and_scored_but_not_owned(self):
        listed = self.call("sets")["sets"]
        self.assertEqual([(s["ref"], s["origin"], s["status"], s["ok"]) for s in listed], [("scam/example", "shared", "example", True)])
        shown = self.call("show", set="scam/example", limit=200)
        self.assertEqual((len(shown["shown"]), shown["origin"]), (12, "shared"))
        self.assertEqual([k for k in leaves(shown) if k in ("expected", "kind")], [])
        answers = [{"id": s["id"], "verdict": "NOT SURE"} for s in shown["shown"]]
        r = self.call("score", set="scam/example", answers=answers)
        self.assertEqual((r["status"], r["data"]["overall"]["text"], r["data"]["wrong_yes"]["text"]), ("ok", "12 of 12 (100.0%)", "0 of 6 (0.0%)"))
        self.assertEqual(r["data"]["set_origin"], "shared")
        with self.assertRaises(Conflict):
            self.save(name="example")
        with self.assertRaises(PermissionError):
            self.call("delete_set", set="scam/example")
        self.save()
        self.assertEqual([s["origin"] for s in self.call("sets")["sets"]], ["shared", "workspace"])

    def test_a_tampered_shared_set_is_refused(self):
        folder = Path(self.tmp) / "sets"
        shutil.copytree(EXAMPLES, folder)
        os.environ[SETS_ENV] = str(folder)
        path = folder / "scam" / "example.jsonl"
        path.write_text(path.read_text(encoding="utf-8").replace('"scam": false', '"scam": true', 1), encoding="utf-8")
        self.assertEqual([(s["ok"], s["kinds"]) for s in self.call("sets")["sets"]], [(False, {})])
        for do, more in (("show", {}), ("score", {"answers": []})):
            with self.assertRaises(Conflict) as c:
                self.call(do, set="scam/example", **more)
            self.assertIn("integrity check", str(c.exception))
        os.environ[SETS_ENV] = str(folder / "missing")
        self.assertEqual(self.call("sets")["count"], 0)


class Privacy(Base):
    def test_sets_and_scores_belong_to_their_workspace(self):
        self.save()
        mine = self.call("score", set="scam/mine", answers=ANSWERS)
        other = self.kit.anonymous()["token"]
        self.assertEqual((self.call("sets", other)["count"], self.call("scores", other)["count"]), (0, 0))
        for do, payload in (("show", {"set": "scam/mine"}), ("score", {"set": "scam/mine", "answers": ANSWERS}), ("delete_set", {"set": "scam/mine"}),
                            ("view", {"score_id": mine["data"]["score_id"]}), ("delete_score", {"score_id": mine["data"]["score_id"]})):
            with self.assertRaises(PermissionError, msg=do):
                self.call(do, other, **payload)
        with self.assertRaises(PermissionError):
            self.kit.result(other, mine["result_id"])
        theirs = self.save(other, items=ITEMS[:2])                       # the same name in another workspace is another set
        self.assertEqual((theirs["created"], theirs["items"]), (True, 2))
        self.assertEqual(self.call("show", set="scam/mine")["items"], 4)

    def test_delete_a_score_then_a_set_with_its_scores(self):
        self.save()
        a = self.call("score", set="scam/mine", answers=ANSWERS)
        b = self.call("score", set="scam/mine", answers=ANSWERS[:1])
        self.save(name="keep", items=ITEMS[:2])
        kept = self.call("score", set="scam/keep", answers=[])
        self.assertEqual(self.call("delete_score", score_id=a["data"]["score_id"]), {"deleted": True, "score_id": a["data"]["score_id"], "results_deleted": 1})
        with self.assertRaises(PermissionError):
            self.kit.result(self.me, a["result_id"])
        with self.assertRaises(PermissionError):
            self.call("delete_score", score_id=a["data"]["score_id"])
        self.assertEqual(self.call("delete_set", set="scam/mine"), {"deleted": True, "set": "scam/mine", "scores_deleted": 1})
        with self.assertRaises(PermissionError):
            self.kit.result(self.me, b["result_id"])
        self.assertEqual(([s["ref"] for s in self.call("sets")["sets"]], [s["score_id"] for s in self.call("scores")["scores"]]),
                         (["scam/keep"], [kept["data"]["score_id"]]))
        with self.assertRaises(PermissionError):
            self.call("show", set="scam/mine")
        self.assertTrue(self.save()["created"])                          # the name is free again

    def test_leaving_removes_every_set_and_score(self):
        self.save()
        self.call("score", set="scam/mine", answers=ANSWERS)
        ws = self.kit.session(self.me)["workspace_id"]
        self.kit.lifecycle.exit_workspace(ws)
        for table in ("records", "results", "evidence"):
            self.assertEqual(self.kit.db.one(f"SELECT COUNT(*) n FROM {table} WHERE workspace_id=?", (ws,))["n"], 0)


if __name__ == "__main__":
    unittest.main()
