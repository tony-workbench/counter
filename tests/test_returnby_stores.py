"""What a buyer enters: rules typed or pasted, each store matched or asked for, kept in their workspace only, edited,
deleted with everything made from it, saved to and loaded from one JSON file, and reachable from the command line."""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest

from counter.core.envelope import check_envelope
from counter.core.ids import pin_clock
from counter.core.kit import InputError
from counter.returnby import cli
from counter.sdk import Client

POLICY = ("Returns\n\nMost items can be returned within 30 calendar days of delivery. The day after delivery is day 1. "
          "Request the return on your order page before the last day.\n"
          "Electronics must be shipped back within 15 calendar days of delivery.\nFinal sale items cannot be returned.\n")
ORDER = ("From: Pear Tree Goods <orders@peartreegoods.test>\nDate: Wed, 02 Dec 2026 09:00:00 -0800\nSubject: Delivered\n\nPear Tree Goods\n"
         "Order #PT-100\nOrder date: November 25, 2026\nShip to: Oakland, CA 94607, United States\n\nDelivered Tuesday, December 1, 2026\n"
         "  1 x Canvas bag (bags) - $40.00\n  1 x Desk radio (electronics) - $60.00\n")
TABLES = ("results", "records", "reminders", "todos", "evidence", "search_index", "result_sources")


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-02T18:00:00Z")
        self.home = tempfile.mkdtemp(prefix="dk-stores-")
        self.c = Client(home=self.home)
        self.kit = self.c.kit

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def other(self):
        c = Client.__new__(Client)
        c.base_url, c.kit, c.token = None, self.kit, self.kit.anonymous()["token"]
        return c

    def paste(self, text=ORDER, c=None, **extra):
        r = (c or self.c).resolve_returns({"source": {"kind": "paste", "text": text}, **extra})
        self.assertEqual(check_envelope(r), [])
        return r

    def dates(self, r):
        return {i["title"]: i["last_date"] for i in r["data"]["items"]}

    def rows(self, c):
        ws = self.kit.session(c.token)["workspace_id"]
        return {t: self.kit.db.one(f"SELECT COUNT(*) n FROM {t} WHERE workspace_id=?", (ws,))["n"] for t in TABLES}


class NothingEntered(Base):
    def test_no_rules_means_no_date_and_says_what_to_add(self):
        r = self.paste()
        self.assertEqual((r["status"], r["data"]["store"]["state"]), ("needs_input", "no_rules"))
        for i in r["data"]["items"]:
            self.assertEqual((i["status"], i["last_date"], i["check_date"]), ("to_confirm", None, None))
        asks = [m for m in r["missing"] if m["field"].endswith(".policy")]
        self.assertTrue(asks)
        self.assertEqual(asks[0]["reason"], "nothing to compare with yet")
        self.assertIn("Pear Tree Goods", asks[0]["ask"])
        self.assertFalse(any(a["answer"].startswith("Yes") for a in r["data"]["answers"]))

    def test_the_date_appears_once_the_rules_are_added(self):
        r = self.paste()
        out = self.c.add_store("Pear Tree Goods", policy_text=POLICY)
        self.assertEqual(len(out["orders_checked"]), 1)
        new = self.c.result(self.c.orders()[0]["last_result_id"])
        self.assertEqual(self.dates(new), {"Canvas bag": "2026-12-31", "Desk radio": "2026-12-16"})
        self.assertTrue(self.c.result(r["result_id"])["stale"])

    def test_empty_or_wrongly_shaped_input_is_refused_with_a_reason(self):
        bodies = [{}, {"text": ""}, {"text": "   "}, {"order": None}, {"order": "x"}, {"order": []}, {"order": {"items": []}},
                  {"order": {"store": "", "items": [{}]}}, {"order": {"store": "A", "items": [None]}},
                  {"order": {"store": 5, "items": [{"title": 5, "price": "abc"}]}}, {"order": {"store": "A", "items": "x"}},
                  {"data": None}, {"data": "x"}, {"data": {"records": [None]}}, {"data": {"stores": [None]}},
                  {"name": ""}, {"name": "A", "days": "abc"}, {"name": "A", "days": -3}, {"orders": [None]}, {"result_id": "nope"},
                  {"store_id": "x"}, {"order_key": "x", "kind": "seller_note", "text": ""}]
        tok = self.c.token
        for (method, path), (_, ep) in self.kit.routes.items():
            for body in bodies:
                with self.subTest(route=path, body=body):
                    try:
                        self.kit.call(tok, method, path, dict(body), purpose=ep.purpose)
                    except (InputError, LookupError, PermissionError, ValueError):
                        pass


class Rules(Base):
    def test_pasted_rules_quote_the_text_and_typed_rules_say_entered_by_you(self):
        self.c.add_store("Pear Tree Goods", policy_text=POLICY)
        r = self.paste()
        self.assertEqual(self.dates(r), {"Canvas bag": "2026-12-31", "Desk radio": "2026-12-16"})
        # the general window does not say what must be done by the last day; the electronics rule does
        self.assertEqual([i["certainty"] for i in r["data"]["items"]], ["conservative", "confirmed"])
        quotes = [e for e in r["evidence"] if e["source"].startswith("store-rules:")]
        self.assertTrue(quotes)
        for e in quotes:
            self.assertIn(e["quote"], POLICY)
            self.assertEqual((e["kind"], e["note"]), ("policy_snapshot", e["note"]))
            self.assertNotEqual(e["note"], "entered by you")
        c = self.other()
        c.add_store("Pear Tree Goods", days=30, start_event="delivery", first_day_counts=False, day_type="calendar", final_action="request",
                    categories=[{"category": "electronics", "days": 15}])
        r = self.paste(c=c)
        self.assertEqual(self.dates(r)["Canvas bag"], "2026-12-31")
        typed = [e for e in r["evidence"] if e["source"].startswith("store-rules:")]
        self.assertTrue(typed)
        self.assertEqual({(e["kind"], e["note"]) for e in typed}, {("user_input", "entered by you")})
        self.assertEqual({i["rule_basis"] for i in r["data"]["items"]}, {"entered by you"})

    def test_unstated_parts_use_the_earlier_date(self):
        self.c.add_store("Pear Tree Goods", days=30, start_event="delivery")
        bag = self.paste()["data"]["items"][0]
        self.assertEqual((bag["certainty"], bag["last_date"]), ("conservative", "2026-12-30"))

    def test_an_item_whose_kind_is_not_known_gets_the_earliest_date_never_a_confirmed_one(self):
        self.c.add_store("Pear Tree Goods", policy_text="You must ship returns back within 30 calendar days of delivery. The day after delivery is day 1.\n"
                         "Electronics must be shipped back within 15 calendar days of delivery.\nDownloadable software cannot be returned.\n")
        order = {"store": "Pear Tree Goods", "order_date": "2026-11-25", "items": [
            {"title": "Nimbus X200", "delivered_on": "2026-12-01"}, {"title": "Photo editor", "category": "software", "delivered_on": "2026-12-01"},
            {"title": "Wool hat", "category": "apparel", "delivered_on": "2026-12-01"}]}
        r = self.c.resolve_returns({"order": order})
        nimbus, editor, hat = r["data"]["items"]
        self.assertEqual((nimbus["last_date"], nimbus["certainty"]), ("2026-12-16", "conservative"))
        self.assertEqual(editor["certainty"], "conservative")          # it may be the software that cannot be returned
        self.assertEqual((hat["last_date"], hat["certainty"]), ("2026-12-31", "confirmed"))
        self.assertTrue(any("own rule for electronics" in m["reason"] for m in nimbus["missing"]))
        self.assertIsNone(r["data"]["items"][0].get("category"))
        fixed = self.c.correct(r["result_id"], {f"overrides.items.{nimbus['line_key']}.category": "toys"})["result"]["data"]["items"][0]
        self.assertEqual((fixed["last_date"], fixed["certainty"]), ("2026-12-31", "confirmed"))

    def test_final_sale_holiday_and_start_date(self):
        self.c.add_store("Pear Tree Goods", days=30, start_event="delivery", final_sale=True, effective_from="2026-11-01",
                         holiday={"purchase_from": "11-01", "purchase_to": "12-24", "fixed_deadline": "01-31"})
        order = {"store": "Pear Tree Goods", "order_date": "2026-11-25", "items": [
            {"title": "Canvas bag", "delivered_on": "2026-12-01"}, {"title": "Scarf", "delivered_on": "2026-12-01", "final_sale": True}]}
        bag, scarf = self.c.resolve_returns({"order": order})["data"]["items"]
        self.assertIn("2027-01-31", {x["date"] for x in bag["readings"]})
        self.assertEqual(scarf["status"], "non_returnable")
        early = self.c.resolve_returns({"order": {**order, "order_date": "2026-10-01"}})
        self.assertEqual([i["last_date"] for i in early["data"]["items"]][0], None)     # ordered before these rules began
        self.assertEqual(early["data"]["store"]["state"], "no_rules_for_order")

    def test_nothing_readable_is_refused_with_what_to_do(self):
        for kw in ({}, {"policy_text": "We love our customers."}):
            with self.subTest(kw=kw), self.assertRaises(InputError):
                self.c.add_store("Pear Tree Goods", **kw)


class StoreMatch(Base):
    def test_another_stores_rules_are_never_used_silently(self):
        self.c.add_store("Quiet Harbor Books", days=30, start_event="delivery")
        r = self.paste()
        self.assertEqual((r["status"], r["data"]["store"]["state"]), ("needs_input", "ask"))
        self.assertTrue(r["data"]["store"]["question"])
        self.assertEqual(set(self.dates(r).values()), {None})
        chosen = self.c.stores()[0]["merchant_id"]
        fixed = self.c.correct(r["result_id"], {"overrides.merchant_id": chosen})["result"]
        self.assertEqual(fixed["data"]["store"]["state"], "matched")
        self.assertTrue(self.dates(fixed)["Canvas bag"])

    def test_one_name_is_one_store_however_its_rules_came_in(self):
        from sample_returnby import fx
        rec = fx.policy_records()[0]
        self.c.import_returns({"records": [rec]})
        self.c.add_store(rec["merchant_name"], days=20, effective_from="2026-12-01")
        self.assertEqual({s["merchant_id"] for s in self.c.stores()}, {rec["merchant_id"]})


class Private(Base):
    def test_another_workspace_sees_and_changes_nothing(self):
        rule = self.c.add_store("Pear Tree Goods", policy_text=POLICY)["saved"]
        r = self.paste()
        key = r["data"]["order_key"]
        o = self.other()
        self.assertEqual((o.stores(), o.orders(), o.results()), ([], [], []))
        self.assertEqual(o.export_returns(), {"format": "return-by/1", "stores": [], "orders": []})
        self.assertEqual(set(self.dates(self.paste(c=o)).values()), {None})      # the first buyer's rules are not used
        for call in (lambda: o.result(r["result_id"]), lambda: o.delete_store(rule["rule_id"]), lambda: o.correct(r["result_id"], {}),
                     lambda: o.add_store("Pear Tree Goods", days=1, rule_id=rule["rule_id"])):
            with self.assertRaises((InputError, PermissionError)):
                call()
        o.delete_order(o.orders()[0]["order_key"])
        self.assertEqual([x["order_key"] for x in self.c.orders()], [key])
        self.assertEqual(len(self.c.stores()), 1)

    def test_edit_replaces_the_dates(self):
        rule = self.c.add_store("Pear Tree Goods", days=30, start_event="delivery")["saved"]
        old = self.paste()
        self.c.add_store("Pear Tree Goods", days=10, start_event="delivery", rule_id=rule["rule_id"])
        self.assertEqual(len(self.c.stores()), 1)
        new = self.c.result(self.c.orders()[0]["last_result_id"])
        self.assertEqual(self.dates(new)["Canvas bag"], "2026-12-10")
        self.assertNotEqual(new["data"]["items"][0]["policy_version"], old["data"]["items"][0]["policy_version"])

    def test_deleting_rules_deletes_every_date_made_from_them(self):
        rule = self.c.add_store("Pear Tree Goods", policy_text=POLICY)["saved"]
        r = self.paste(remind=True)
        self.assertEqual(len(r["data"]["reminders"]), 2)
        self.assertGreater(self.c.delete_store(rule["rule_id"])["results_deleted"], 0)
        with self.assertRaises(PermissionError):
            self.c.result(r["result_id"])
        self.assertEqual(self.rows(self.c)["reminders"], 0)
        order = self.c.orders()[0]
        self.assertIsNone(order["next"])
        self.assertEqual(set(self.dates(self.c.result(order["last_result_id"])).values()), {None})
        ws = self.kit.session(self.c.token)["workspace_id"]
        for t, col in (("results", "body_json"), ("records", "body_json"), ("evidence", "body_json")):
            for row in self.kit.db.query(f"SELECT {col} AS x FROM {t} WHERE workspace_id=?", (ws,)):
                self.assertNotIn("Most items can be returned", row["x"], t)

    def test_deleting_the_order_and_the_store_leaves_nothing(self):
        rule = self.c.add_store("Pear Tree Goods", policy_text=POLICY)["saved"]
        r = self.paste(remind=True)
        self.c.correct(r["result_id"], {"overrides.delivered_on": "2026-12-02"})
        self.c.delete_order(self.c.orders()[0]["order_key"])
        self.assertEqual({k: v for k, v in self.rows(self.c).items() if v}, {"records": 1})      # the store's rules only
        self.c.delete_store(rule["rule_id"])
        self.assertEqual(set(self.rows(self.c).values()), {0})


class File(Base):
    def test_export_then_import_gives_the_same_dates_elsewhere(self):
        self.c.add_store("Pear Tree Goods", policy_text=POLICY)
        self.c.add_store("Quiet Harbor Books", days=14, start_event="purchase")
        r = self.paste()
        doc = json.loads(json.dumps(self.c.export_returns()))
        o = self.other()
        out = o.import_returns(doc)
        self.assertEqual((out["problems"], len(out["stores_added"]), len(out["orders_added"])), ([], 2, 1))
        self.assertEqual(self.dates(o.result(o.orders()[0]["last_result_id"])), self.dates(r))
        self.assertEqual(o.export_returns(), doc)

    def test_a_bad_entry_is_named_and_the_rest_is_kept(self):
        out = self.c.import_returns({"stores": [{"store": "", "days": 3}, {"store": "Pear Tree Goods", "days": 30}], "orders": ["x"]})
        self.assertEqual(out["stores_added"], ["Pear Tree Goods"])
        self.assertEqual([p["what"] for p in out["problems"]], ["store 1", "order 1"])
        with self.assertRaises(InputError):
            self.c.import_returns({"other": 1})


class CommandLine(Base):
    def run_cli(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        import unittest.mock as mock
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch("sys.stdin", io.StringIO(stdin)):
            code = cli.main([*argv, "--home", self.home, "--today", "2026-12-02"])
        return code, out.getvalue(), err.getvalue()

    def test_store_order_fix_export_delete(self):
        code, text, _ = self.run_cli("order", "-", stdin=ORDER)
        self.assertEqual(code, 0)
        self.assertIn("nothing to compare with yet", text)
        code, text, err = self.run_cli("store", "add", "Pear Tree Goods", "--policy", "-", stdin=POLICY)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 saved order(s) checked again", text)
        code, text, _ = self.run_cli("order", "-", "--json", stdin=ORDER)
        a = json.loads(text)
        self.assertEqual({i["title"]: i["last_date"] for i in a["items"]}, {"Canvas bag": "2026-12-31", "Desk radio": "2026-12-16"})
        self.assertTrue(all(q["from"] == "policy text" for i in a["items"] for q in i["rules_used"]))
        code, text, _ = self.run_cli("fix", a["result_id"], "--line", "canvas-bag", "--delivered", "2026-12-02")
        self.assertIn("last_date 2026-12-31 -> 2027-01-01", text)
        code, text, _ = self.run_cli("export")
        self.assertEqual(len(json.loads(text)["orders"]), 1)
        code, text, _ = self.run_cli("orders", "delete", a["order_key"])
        self.assertEqual(code, 0)
        rule = json.loads(self.run_cli("store", "list", "--json")[1])["stores"][0]["rule_id"]
        self.assertEqual(self.run_cli("store", "delete", rule)[0], 0)
        self.assertIn("No stores yet", self.run_cli("store", "list")[1])

    def test_typed_order_and_refund(self):
        self.run_cli("store", "add", "Pear Tree Goods", "--days", "30", "--from", "delivery", "--exception", "electronics=15", "--final-sale")
        code, text, err = self.run_cli("order", "--store", "Pear Tree Goods", "--ordered", "2026-11-25", "--json",
                                       "--item", "Radio; delivered 2026-12-01; electronics", "--item", "Scarf; delivered 2026-12-01; final sale")
        self.assertEqual((code, err), (0, ""))
        a = json.loads(text)
        self.assertEqual([i["status"] for i in a["items"]], ["open", "non_returnable"])
        code, text, err = self.run_cli("refund", a["order_key"], "radio", "shipped_back", "--tracking", "T-1")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("shipped_back", text)

    def test_bad_input_is_explained(self):
        for argv in (("order",), ("fix", "res_x"), ("store", "add", "Pear Tree Goods"), ("import", "/no/such/file")):
            code, _, err = self.run_cli(*argv)
            self.assertEqual(code, 2, argv)
            self.assertTrue(err.startswith("error: "))


if __name__ == "__main__":
    unittest.main()
