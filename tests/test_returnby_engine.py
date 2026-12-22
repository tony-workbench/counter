"""Pure rules: dates, parsing and the per-item decision."""
from __future__ import annotations

import copy
import unittest
from datetime import date

from counter.returnby import dates, engine, parse
from fixtures import orders as fx
from counter.shared.policies import PolicyIndex


def harbor(version):
    return next(r for r in fx.policy_records() if r["merchant_id"] == "harbor-and-pine" and r["version"] == version)


def order(**kw):
    o = {"merchant_id": "harbor-and-pine", "order_date": "2026-11-20", "channel": "online", "membership": None, "items": []}
    o.update(kw)
    return o


def item(title, category=None, delivered="2026-12-01", **kw):
    i = {"line_id": "L1", "line_key": parse.slug(title), "title": title, "category": category, "delivered_on": delivered,
         "seller": "first_party", "final_sale": False, "evidence": {}}
    i.update(kw)
    return i


class Dates(unittest.TestCase):
    def test_worked_example_arithmetic(self):
        self.assertEqual(dates.add_days(date(2026, 12, 1), 15), date(2026, 12, 16))
        self.assertEqual(dates.add_days(date(2026, 12, 1), 30), date(2026, 12, 31))

    def test_cross_year(self):
        self.assertEqual(dates.add_days(date(2026, 12, 20), 30), date(2027, 1, 19))
        d, how = dates.resolve_year(12, 20, None, None, date(2027, 1, 2))
        self.assertEqual(d, date(2026, 12, 20))
        self.assertIn("2026", how)

    def test_business_days_skip_weekend_and_holidays(self):
        self.assertEqual(dates.add_days(date(2026, 11, 25), 10, "business"), date(2026, 12, 10))  # Thanksgiving Nov 26
        self.assertIn(date(2026, 7, 3), dates.us_federal_holidays(2026))                          # July 4 on a Saturday

    def test_time_zone_conversion(self):
        d, how = dates.local_date("2026-12-02T07:40:00Z", "America/Los_Angeles")
        self.assertEqual(d, date(2026, 12, 1))
        self.assertIn("converted", how)
        d2, _ = dates.stamp_to_local(date(2026, 12, 1), {"hour": 23, "minute": 30, "tz": "EST"}, "America/Los_Angeles")
        self.assertEqual(d2, date(2026, 12, 1))
        d3, _ = dates.stamp_to_local(date(2026, 12, 1), {"hour": 22, "minute": 30, "tz": "PST"}, "America/New_York")
        self.assertEqual(d3, date(2026, 12, 2))


class Parsing(unittest.TestCase):
    def setUp(self):
        self.dir = parse.directory_from_index(PolicyIndex(fx.policy_records()))

    def test_worked_example_email(self):
        o = parse.parse_order(fx.HARBOR_ORDER, self.dir)
        self.assertEqual(o["merchant_id"], "harbor-and-pine")
        self.assertEqual(o["order_date"], "2026-11-20")
        self.assertEqual([i["title"] for i in o["items"]], ["Studio wireless headphones", "Trail running shoes", "Wool coat"])
        self.assertEqual({i["delivered_on"] for i in o["items"]}, {"2026-12-01"})
        self.assertTrue(o["items"][2]["final_sale"])
        self.assertEqual(o["items"][2]["package"], 2)
        for i in o["items"]:
            for f, (a, b) in i["evidence"].items():
                self.assertTrue(fx.HARBOR_ORDER[a:b].strip(), f)

    def test_third_party_seller(self):
        o = parse.parse_order(fx.LOOP_THIRD_PARTY, self.dir)
        self.assertEqual(o["items"][0]["seller"], "third_party")
        self.assertEqual(o["items"][0]["seller_name"], "Brightwater Resale")

    def test_quoted_older_date_ignored(self):
        o = parse.parse_order(fx.FORWARDED_QUOTED, self.dir)
        self.assertEqual(o["items"][0]["delivered_on"], "2026-12-03")
        self.assertEqual(len(o["items"]), 1)
        self.assertTrue(any("quoted" in w for w in o["warnings"]))

    def test_eml_and_receipt_text(self):
        got = parse.read_source(fx.source("forwarded"))
        o = parse.parse_order(got["text"], self.dir)
        self.assertEqual(o["order_number"], "HP-21004")
        o = parse.parse_order(fx.RECEIPT_TEXT, self.dir)
        self.assertEqual(o["items"][0]["category"], "electronics")

    def test_expected_delivery_is_not_delivery(self):
        o = parse.parse_order(fx.SPLIT_FIRST, self.dir)
        spk = o["items"][1]
        self.assertNotIn("delivered_on", spk)
        self.assertEqual(spk["expected_on"], "2026-12-09")

    def test_year_from_email_date(self):
        txt = ("From: Harbor & Pine Orders <orders@harbor-and-pine.example>\nDate: Sat, 02 Jan 2027 10:00:00 -0800\n\n"
               "Order #HP-1\nOrder date: Dec 14\nShip to: Oakland, CA 94607\nDelivered Dec 20\n  1 x Trail running shoes (shoes) - $90.00\n")
        o = parse.parse_order(txt, self.dir)
        self.assertEqual(o["items"][0]["delivered_on"], "2026-12-20")
        self.assertEqual(o["order_date"], "2026-12-14")


class Decisions(unittest.TestCase):
    today = date(2026, 12, 2)

    def decide(self, it, o=None, rec=None, terms=None, settings=None):
        rec = rec if rec is not None else harbor("2026-11-15")
        return engine.decide_item(it, o or order(), {"service": "ok", "status": "found", "record": rec}, terms or [], self.today, settings)

    def test_p62_headphones_shoes_coat(self):
        h = self.decide(item("Studio wireless headphones", "electronics"))
        self.assertEqual((h["final_action"], h["last_date"], h["certainty"]), ("ship", "2026-12-16", "confirmed"))
        s = self.decide(item("Trail running shoes", "shoes"))
        self.assertEqual((s["final_action"], s["last_date"], s["certainty"]), ("request", "2026-12-31", "confirmed"))
        c = self.decide(item("Wool coat", "clearance outerwear", final_sale=True))
        self.assertEqual(c["status"], "non_returnable")
        self.assertTrue(any("final sale" in r.get("quote", "") for r in c["refs"]))
        self.assertTrue(c["rule_path"][1].startswith("exclusion checked first"))

    def test_older_version_is_conservative_not_confirmed(self):
        h = self.decide(item("Studio wireless headphones", "electronics"), order(order_date="2026-11-10"), harbor("2026-01-10"))
        self.assertEqual(h["certainty"], "conservative")
        self.assertEqual(h["last_date"], "2026-12-30")
        self.assertGreater(len(h["readings"]), 1)

    def test_missing_delivery_gives_check_date_not_default(self):
        x = self.decide(item("Trail running shoes", "shoes", delivered=None))
        self.assertEqual(x["certainty"], "to_confirm")
        self.assertIsNone(x["last_date"])
        self.assertEqual(x["check_date"], "2026-12-02")    # order date + 7 is before today, so today
        self.assertEqual(x["reminder_plan"]["certainty"], "to_confirm")

    def test_final_sale_without_clause_is_to_confirm(self):
        rec = copy.deepcopy(harbor("2026-11-15"))
        rec["fields"]["non_returnable"] = {"status": "not_stated", "value": None, "evidence": []}
        x = self.decide(item("Wool coat", "outerwear", final_sale=True), rec=rec)
        self.assertEqual(x["status"], "to_confirm")

    def test_no_policy_asks_for_receipt(self):
        x = engine.decide_item(item("Mug"), order(merchant_id="unknown"), {"service": "ok", "status": "no_merchant", "record": None}, [],
                               self.today)
        self.assertEqual(x["certainty"], "to_confirm")
        self.assertIn("receipt", x["missing"][0]["ask"])

    def test_order_terms_conflict_side_by_side(self):
        t = "Return note: request a return within 10 calendar days, counted from the day after delivery."
        terms = [{"text": t, "span": [0, len(t)], "source": "x", "parsed": engine.parse_terms(t)}]
        x = self.decide(item("Trail running shoes", "shoes"), terms=terms)
        self.assertEqual(x["certainty"], "conservative")
        self.assertEqual(x["last_date"], "2026-12-11")
        self.assertEqual(x["conflicts"][0]["kind"], "order_terms_vs_policy")

    def test_deliver_action_lists_buffer(self):
        rec = copy.deepcopy(harbor("2026-11-15"))
        rec["fields"]["return_window"]["value"]["final_action"] = "deliver"
        x = self.decide(item("Trail running shoes", "shoes"), rec=rec)
        self.assertEqual(x["ship_by_estimate"]["date"], "2026-12-26")
        self.assertIn("estimate", x["ship_by_estimate"]["note"].lower())

    def test_reminder_days_before_default_and_change(self):
        x = self.decide(item("Trail running shoes", "shoes"))
        self.assertEqual(x["reminder_plan"]["remind_on"], "2026-12-28")
        y = self.decide(item("Trail running shoes", "shoes"), settings={"days_before": 7})
        self.assertEqual(y["reminder_plan"]["remind_on"], "2026-12-24")

    def test_service_down_never_guesses(self):
        x = engine.decide_item(item("Shoes"), order(), {"service": "down"}, [], self.today)
        self.assertEqual(x["certainty"], "to_confirm")
        self.assertEqual(x["policy_state"], "service_unavailable")

    def test_parse_terms(self):
        p = engine.parse_terms(fx.CASE_A_SELLER_NOTE)
        self.assertEqual((p["days"], p["day_type"], p["start_event"], p["first_day_counts"], p["final_action"]),
                         (15, "calendar", "delivery", False, "request"))


if __name__ == "__main__":
    unittest.main()
