"""A buyer's own book through the gateway: empty book, adding, values entered by hand, newer texts, lookups, files, the
privacy of a workspace, and deletion with everything derived from a store."""
from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import fixture_store as fx
from counter.core.envelope import check_envelope
from counter.core.ids import pin_clock
from counter.core.kit import Conflict, InputError, Toolkit
from counter.policybook import engine

ROOT = Path(__file__).resolve().parents[1]
PURPOSE = {"read": "read_policy_text", "save": "save_policy", "stores": "list_stores", "version": "view_policy_version",
           "versions": "list_policy_versions", "diff": "compare_policy_versions", "search": "search_stores", "warranty": "view_warranty",
           "export": "export_policies", "import": "import_policies", "schemaorg": "export_schema_org", "validate": "validate_policy_records",
           "delete": "delete_policy", "affected": "explain_policy_change", "seller-note": "apply_seller_note"}
POSTS = ("read", "save", "import", "validate", "delete", "affected", "seller-note")


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="pb-")
        self.kit = Toolkit(self.tmp).register_all()
        self.me = self.kit.anonymous()["token"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, _do, token=None, **payload):
        return self.kit.call(token or self.me, "POST" if _do in POSTS else "GET", "/policies/" + _do, payload, purpose=PURPOSE[_do])

    def lookup(self, merchant=fx.NAME, token=None, **q):
        return self.kit.call(token or self.me, "GET", "/policies", {"merchant": merchant, **q}, purpose="look_up_policy")

    def save(self, entry=None, token=None, **more):
        return self.call("save", token, **{**(entry or fx.ENTRY), **more})

    def field(self, r, group):
        return next(f for f in (r.get("data") or r)["fields"] if f["group"] == group)


class EmptyBook(Base):
    def test_nothing_entered_is_nothing_to_compare_with(self):
        self.assertEqual(self.call("stores")["stores"], [])
        r = self.lookup("Anything")
        self.assertEqual((r["status"], r["data"]["lookup"], r["data"]["status_text"]), ("needs_input", "empty_book", "Nothing to compare with yet"))
        self.assertEqual((r["data"]["fields"], r["evidence"]), ([], []))
        self.assertIn("Add the store", r["missing"][0]["ask"])
        self.assertEqual(json.loads(self.call("export")["content"])["records"], [])

    def test_a_store_that_was_not_added_is_named_for_the_form(self):
        self.save()
        r = self.lookup("Unknown Shop")
        self.assertEqual((r["status"], r["data"]["lookup"], r["data"]["add_store"]), ("needs_input", "not_in_book", "Unknown Shop"))
        with self.assertRaises(InputError):
            self.call("versions", merchant="Unknown Shop")


class AddAndLookUp(Base):
    def test_reading_saves_nothing(self):
        r = self.call("read", **fx.ENTRY)
        self.assertFalse(r["saved"])
        self.assertEqual(r["effective"]["date"], "2026-03-01")
        self.assertIn("category_exceptions", r["to_fill"])
        self.assertEqual(self.call("stores")["count"], 0)

    def test_every_value_from_the_text_is_tied_to_its_sentence(self):
        self.save()
        r = self.lookup()
        self.assertEqual(check_envelope(r), [])
        rw = self.field(r, "return_window")
        self.assertEqual((rw["value"]["days"], rw["source_text"]), (30, "from your text"))
        for f in r["data"]["fields"]:
            self.assertTrue(f["status_text"])
            self.assertEqual(f["status"] == "stated", bool(f["value"]))
            for e in f["evidence"]:
                a, b = e["text_range"]
                self.assertEqual(fx.ENTRY["text"][a:b], e["quote"])
            if f["status"] == "stated":
                self.assertTrue(f["evidence"])

    def test_a_sentence_the_reader_does_not_know_goes_to_the_buyer(self):
        self.save()
        r = self.lookup()
        f = self.field(r, "category_exceptions")
        self.assertEqual((f["status"], f["value"]), ("needs_reading", None))
        self.assertIn("Opened items may be refused after 10 days.", [e["quote"] for e in f["evidence"]])
        self.assertEqual(r["status"], "to_confirm")

    def test_a_value_typed_by_hand_is_marked_and_never_quoted(self):
        self.save(fields={"category_exceptions": fx.EXCEPTION, "refund_method": {"status": "stated", "value": {"methods": ["store_credit"]}}})
        r = self.lookup()
        for g in ("category_exceptions", "refund_method"):
            f = self.field(r, g)
            self.assertEqual((f["source_text"], f["evidence"]), ("entered by you", []))
            self.assertTrue(f["passages"])
        self.assertNotIn("Refunds go to the original payment method.", [e["quote"] for e in r["evidence"]])

    def test_the_caller_cannot_claim_a_typed_value_comes_from_the_text(self):
        claimed = {"status": "stated", "source": "text", "value": {"days": 99, "start_event": "delivery"},
                   "evidence": [{"quote": "You can request a return within 30 days of delivery.", "text_range": [0, 5]}]}
        v = self.save(fields={"return_window": claimed})
        f = self.field(v, "return_window")
        self.assertEqual((f["value"]["days"], f["source"], f["evidence"]), (99, "you", []))

    def test_values_alone_make_a_version(self):
        self.save({"name": fx.NAME, "effective_date": "2026-05-01", "channel": "online"},
                  fields={"return_window": {"status": "stated", "value": {"days": 20, "start_event": "purchase"}}})
        r = self.lookup(channel="online")
        self.assertEqual(self.field(r, "return_window")["source_text"], "entered by you")
        self.assertEqual(self.field(r, "price_adjustment")["status"], "not_entered")
        self.assertEqual(self.lookup(channel="store")["data"]["lookup"], "no_scope")
        with self.assertRaises(InputError):
            self.save({"name": "Nothing entered"})

    def test_bad_input_is_refused_and_saves_nothing(self):
        bad = [{"name": ""}, {"name": fx.NAME, "channel": "phone"}, {"name": fx.NAME, "url": "javascript:alert(1)"},
               {"name": fx.NAME, "effective_date": "13/12/2026"}, {"name": fx.NAME, "fields": {"return_window": {"status": "stated", "value": {"days": "30"}}}},
               {"name": fx.NAME, "fields": {"made_up": {"status": "stated", "value": 1}}}, {"name": fx.NAME, "fields": {"return_window": {"status": "wonderful"}}}]
        for more in bad:
            with self.subTest(more=more), self.assertRaises(InputError):
                self.save({**fx.ENTRY, **more})
        self.assertEqual(self.call("stores")["count"], 0)
        for q in ({"channel": "phone"}, {"date": "13/12/2026"}, {"seller": "x"}, {"region": "FR"}):
            with self.subTest(q=q), self.assertRaises(InputError):
                self.lookup(**q)

    def test_without_a_date_the_day_added_never_stands_in(self):
        self.save({**fx.ENTRY, "text": fx.ENTRY["text"].replace("Effective March 1, 2026.", "")})
        r = self.lookup()
        self.assertEqual((r["data"]["effective_from"], r["data"]["effective_from_basis"], r["status"]), (None, "unknown", "to_confirm"))
        self.assertIn("effective_from", [m["field"] for m in r["missing"]])

    def test_a_typed_date_is_marked_as_the_buyers(self):
        v = self.save(effective_date="2026-04-01")
        self.assertEqual((v["effective_from"], v["effective_from_basis"], v["effective_quote"]), ("2026-04-01", "entered_by_you", None))

    def test_independent_seller_needs_the_sellers_note(self):
        self.save()
        r = self.lookup(seller="third_party")
        self.assertEqual((r["data"]["lookup"], r["data"]["fields"]), ("no_seller_terms", []), "the store's own 30 days are not given as the seller's")
        self.save(version_id=self.call("versions", merchant=fx.NAME)["versions"][0]["version_id"],
                  fields={"category_exceptions": {"status": "stated", "value": [{"category": "marketplace items", "seller": "third_party", "rule": "seller_terms"}]}})
        r = self.lookup(seller="third_party")
        self.assertEqual((r["status"], self.field(r, "return_window")["value"]), ("to_confirm", None))
        note = self.call("seller-note", merchant=fx.NAME, note_text=fx.SELLER_NOTE, order_ref="A-1")
        self.assertEqual((note["status"], note["data"]["order_specific"]["value"]["days"]), ("ok", 14))
        self.assertIn(fx.SELLER_NOTE, [e["quote"] for e in note["evidence"] if e["kind"] == "seller_claim"])

    def test_an_old_version_says_how_old_it_is(self):
        self.save()
        pin_clock("2027-03-01T12:00:00Z")
        self.assertIn("policy_text", [m["field"] for m in self.lookup()["missing"]])


class Versions(Base):
    def setUp(self):
        super().setUp()
        self.old, self.new = self.save()["version_id"], self.save(fx.NEWER)["version_id"]

    def test_a_newer_text_is_a_new_version_and_each_date_gets_its_own(self):
        self.assertEqual(self.call("stores")["stores"][0]["versions"], 2)
        before, after = self.lookup(date="2026-08-31"), self.lookup(date="2026-09-01")
        self.assertEqual([self.field(r, "return_window")["value"]["days"] for r in (before, after)], [30, 15])
        self.assertEqual(before["data"]["effective_to"], "2026-08-31")
        self.assertEqual(self.lookup(date="2026-02-28")["data"]["lookup"], "no_version")

    def test_diff_names_what_changed_and_what_cannot_be_compared(self):
        d = self.call("diff", merchant=fx.NAME)
        self.assertEqual(d["changed_fields"], ["return_window"])
        self.assertIn("30 days", d["changes"][0]["before_summary"])
        self.assertIn("15 days", d["changes"][0]["after_summary"])
        self.assertEqual([c["field"] for c in d["not_comparable"]], ["category_exceptions"])

    def test_the_same_start_date_is_refused_and_editing_works(self):
        with self.assertRaises(Conflict):
            self.save()
        r = self.lookup(date="2026-04-01")
        v = self.save(version_id=self.old, fields={"category_exceptions": fx.EXCEPTION})
        self.assertEqual((v["version_id"], v["versions"]), (self.old, 2))
        self.assertTrue(self.kit.result(self.me, r["result_id"])["stale"], "an answer from before the edit is marked")
        self.assertEqual(self.field(self.lookup(date="2026-04-01"), "category_exceptions")["source"], "you")

    def test_deleting_a_version_joins_the_dates_again(self):
        self.call("delete", version_id=self.new)
        r = self.lookup()
        self.assertEqual((r["data"]["version_id"], r["data"]["effective_to"]), (self.old, None))

    def test_affected_orders(self):
        r = self.call("affected", merchant=fx.NAME, previous_version="2026-03-01", new_version="2026-09-01",
                      orders=[{"order_id": "a", "purchase_date": "2026-09-10", "delivery_date": "2026-09-12"},
                              {"order_id": "b", "purchase_date": "2026-08-01", "delivery_date": "2026-08-03"}])
        self.assertEqual({o["order_id"]: o["affected"] for o in r["data"]["orders"]}, {"a": True, "b": False})


class Files(Base):
    def test_export_and_import_give_the_same_book(self):
        self.save(fields={"category_exceptions": fx.EXCEPTION})
        self.save(fx.NEWER)
        self.save({"name": fx.OTHER, "effective_date": "2026-05-01"}, fields={"warranty": {"status": "stated", "value": {"responsible": "manufacturer"}}})
        doc = json.loads(self.call("export")["content"])
        other = self.kit.anonymous()["token"]
        self.assertEqual(self.call("import", other, file=doc), {"added": 3, "already_there": 0, "stores": 2})
        self.assertEqual(json.loads(self.call("export", other)["content"]), doc)
        self.assertEqual(self.call("import", other, file=doc)["already_there"], 3)
        self.assertTrue(self.call("validate", records=doc)["valid"])

    def test_a_plain_hand_written_file_works(self):
        self.call("import", file=[{"name": fx.NAME, "text": fx.ENTRY["text"], "channel": "online"}])
        self.assertEqual(self.field(self.lookup(), "return_window")["source"], "text")

    def test_an_edited_file_cannot_pass_a_value_off_as_quoted(self):
        self.save()
        doc = json.loads(self.call("export")["content"])
        doc["records"][0]["fields"]["return_window"]["value"]["days"] = 999
        self.assertFalse(self.call("validate", records=doc)["valid"])
        other = self.kit.anonymous()["token"]
        self.call("import", other, file=doc)
        self.assertEqual(self.field(self.lookup(token=other), "return_window")["source_text"], "entered by you")

    def test_one_bad_record_stops_the_whole_file(self):
        with self.assertRaises(InputError) as cm:
            self.call("import", file={"records": [fx.ENTRY, {"name": ""}]})
        self.assertIn("record 2", str(cm.exception))
        self.assertEqual(self.call("stores")["count"], 0)
        for bad in ({}, {"records": []}, "x", {"records": [1]}):
            with self.subTest(bad=bad), self.assertRaises(InputError):
                self.call("import", file=bad)

    def test_csv_and_schema_org(self):
        self.save({**fx.ENTRY, "name": "=SUM(A1) Shop"}, fields={"category_exceptions": fx.EXCEPTION})
        rows = list(csv.DictReader(io.StringIO(self.call("export", format="csv")["content"])))
        self.assertEqual(len(rows), 9)
        self.assertEqual({r["value_from"] for r in rows if r["field"] == "category_exceptions"}, {"entered by you"})
        self.assertFalse(any(v.startswith(("=", "+", "@")) for r in rows for v in r.values()), "a name cannot become a formula")
        doc = self.call("schemaorg", merchant="=SUM(A1) Shop")["documents"][0]
        self.assertEqual((doc["@type"], doc["merchantReturnDays"]), ("MerchantReturnPolicy", 30))

    def test_search_and_warranty(self):
        self.save(fields={"warranty": {"status": "stated", "value": {"responsible": "store_then_manufacturer", "store_days": 30}}})
        self.assertEqual(self.call("search", q="corner")["count"], 1)
        self.assertEqual(self.call("search", q=fx.ENTRY["url"])["count"], 1)
        self.assertEqual(self.call("search", q="zzz")["count"], 0)
        row = self.call("warranty", merchant=fx.NAME)["rows"][0]
        self.assertEqual((row["value"]["store_days"], row["source_text"]), (30, "entered by you"))


class Private(Base):
    """What a buyer enters stays in their workspace, and deleting it removes everything made from it."""

    def test_another_workspace_sees_nothing(self):
        vid = self.save()["version_id"]
        rid = self.lookup()["result_id"]
        for other in [self.kit.anonymous()["token"]]:
            self.assertEqual(self.call("stores", other)["count"], 0)
            self.assertEqual(self.lookup(token=other)["data"]["lookup"], "empty_book")
            self.assertEqual(self.call("search", other, q="corner")["count"], 0)
            self.assertEqual(self.call("warranty", other)["count"], 0)
            for fmt in ("json", "csv", "jsonld"):
                self.assertNotIn(fx.NAME, self.call("export", other, format=fmt)["content"])
            self.assertEqual([r for r in self.kit.search(other, "corner")], [])
            for go in (lambda: self.call("version", other, version_id=vid), lambda: self.call("delete", other, version_id=vid),
                       lambda: self.save(token=other, version_id=vid), lambda: self.kit.result(other, rid)):
                with self.assertRaises(PermissionError):
                    go()
            with self.assertRaises(InputError):
                self.call("delete", other, merchant=fx.NAME)
        self.assertEqual(self.call("stores")["count"], 1)

    def rows_naming(self, *words):
        """Every table cell that still holds one of the words."""
        found = []
        with self.kit.db.tx() as c:
            for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                for row in c.execute(f"SELECT * FROM {t}").fetchall():
                    if any(w.lower() in str(v).lower() for v in tuple(row) for w in words):
                        found.append((t, tuple(row)))
        return found

    def test_deleting_a_store_removes_everything_made_from_it(self):
        tok = self.me
        vid = self.save(token=tok)["version_id"]
        self.save(fx.NEWER, token=tok)
        self.save({"name": fx.OTHER, "effective_date": "2026-05-01"}, token=tok, fields={"return_window": {"status": "stated", "value": {"days": 20}}})
        kept = self.lookup(fx.OTHER, tok)["result_id"]
        r = self.lookup(token=tok)
        self.lookup("corner goods", tok)
        self.kit.call(tok, "POST", "/policies/seller-note", {"merchant": fx.NAME, "note_text": fx.SELLER_NOTE}, purpose="apply_seller_note", idem_key="k")
        self.kit.call(tok, "POST", "/policies/save", {**fx.ENTRY, "version_id": vid}, purpose="save_policy", idem_key="k2")
        h = self.kit.propose_link(tok, r["result_id"], "returnby", {"merchant_id": r["data"]["merchant_id"], "channel": "online"})
        self.kit.decide_link(tok, h["handoff_id"], True)
        backup = self.kit.lifecycle.backup(os.path.join(self.tmp, "before"))
        out = self.call("delete", tok, merchant=fx.NAME)
        self.assertEqual((out["versions_deleted"], out["store_gone"]), (2, True))
        left = self.rows_naming("corner goods", "corner-goods", "You can request a return", vid)
        self.assertEqual([x for x in left if x[0] != "tombstones"], [])
        self.assertFalse([x for x in left if "corner" in str(x).lower()], "the deletion log names no store")
        self.assertEqual(self.kit.result(tok, kept)["result_id"], kept)
        self.assertEqual([s["name"] for s in self.call("stores", tok)["stores"]], [fx.OTHER])
        self.kit.lifecycle.restore(backup)
        self.assertEqual([s["name"] for s in self.call("stores", tok)["stores"]], [fx.OTHER], "an old backup does not bring it back")
        self.assertEqual([x for x in self.rows_naming("corner goods", "corner-goods", "You can request a return") if x[0] != "tombstones"], [])

    def test_deleting_the_workspace_removes_the_book(self):
        self.save()
        self.kit.lifecycle.exit_workspace(self.kit.session(self.me)["workspace_id"])
        self.assertEqual([x for x in self.rows_naming("corner") if x[0] != "tombstones"], [])


class Commands(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="pb-cli-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        (self.home / "p.txt").write_text(fx.ENTRY["text"])

    def run_py(self, *args):
        env = dict(os.environ, COUNTER_HOME=str(self.home / "data"), PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
        out = subprocess.run([sys.executable, *args], cwd=self.home, env=env, capture_output=True, text=True, timeout=60)
        self.assertNotIn("Traceback", out.stderr)
        return out.returncode, json.loads(out.stdout) if out.stdout.startswith(("{", "[")) else out.stdout

    def cli(self, *args):
        return self.run_py("-m", "counter.policybook", *args)

    def skill(self, name, *args):
        return self.run_py(str(ROOT / "skills" / "policybook" / "scripts" / name), *args)

    def test_command_line_keeps_the_book_between_commands(self):
        self.assertEqual(self.cli("stores")[1]["count"], 0)
        self.assertEqual(self.cli("lookup", fx.NAME)[1]["data"]["lookup"], "empty_book")
        self.assertTrue(self.cli("add", fx.NAME, "--text-file", "p.txt", "--set", "category_exceptions=none")[1]["saved"])
        self.assertEqual(self.cli("lookup", fx.NAME)[1]["status"], "ok")
        self.assertEqual((self.home / "data" / "session.token").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.cli("export", "--out", "book.json")[1]["count"], 1)
        self.assertEqual(self.cli("validate", "book.json")[0], 0)
        doc = json.loads((self.home / "book.json").read_text())
        doc["records"][0]["fields"]["return_window"]["evidence"] = []
        (self.home / "bad.json").write_text(json.dumps(doc))
        (self.home / "empty.json").write_text('{"records": []}')
        self.assertEqual([self.cli("validate", f)[0] for f in ("bad.json", "empty.json")], [1, 1])
        self.assertTrue(self.cli("delete", fx.NAME)[1]["store_gone"])
        self.assertEqual(self.cli("import", "book.json")[1]["added"], 1)
        self.assertEqual(self.cli("add", fx.NAME, "--set", "return_window")[0], 2)

    def test_skill_scripts_share_the_same_book(self):
        self.assertFalse(self.skill("add_store.py", fx.NAME, "--text-file", "p.txt")[1]["saved"])
        self.assertEqual(self.skill("lookup.py")[1]["count"], 0)
        self.skill("add_store.py", fx.NAME, "--text-file", "p.txt", "--save")
        (self.home / "p2.txt").write_text(fx.NEWER["text"])
        self.skill("add_store.py", fx.NAME, "--text-file", "p2.txt", "--save")
        r = self.skill("lookup.py", fx.NAME)[1]
        self.assertEqual(r["fields"][0]["value"]["days"], 15)
        self.assertTrue(r["fields"][0]["quotes"])
        self.assertEqual(self.skill("versions.py", fx.NAME, "--diff")[1]["changed_fields"], ["return_window"])
        (self.home / "o.json").write_text(json.dumps([{"order_id": "a", "purchase_date": "2026-09-10", "delivery_date": "2026-09-12"}]))
        self.assertTrue(self.skill("affected.py", fx.NAME, "2026-03-01", "2026-09-01", "o.json")[1]["orders"][0]["affected"])
        self.assertEqual(self.skill("seller_note.py", fx.NAME, fx.SELLER_NOTE)[1]["order_specific"]["value"]["days"], 14)
        self.assertEqual(self.cli("stores")[1]["count"], 1)
        self.assertTrue(self.skill("book_file.py", "delete", fx.NAME)[1]["store_gone"])


if __name__ == "__main__":
    unittest.main()
