"""A restored backup must not bring back what was deleted since: a deleted booking job and a deal a side left."""
from __future__ import annotations

import shutil
import tempfile
import unittest

from counter.core.ids import pin_clock
from counter.core.kit import Toolkit

CREW = {"name": "Crew A", "zone": "America/New_York", "slot_minutes": 120, "buffer_minutes": 30, "hours": {"mon": [["09:00", "17:00"]]}}
WHEN = {"resources": ["Crew A"], "duration_minutes": 120, "date_from": "2026-12-14", "date_to": "2026-12-14"}


class RestoreKeepsDeletions(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="restore-")
        self.kit = Toolkit(self.tmp + "/home").register_all()
        self.shop, self.buyer = self.kit.anonymous()["token"], self.kit.anonymous()["token"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, token, method, path, payload, purpose):
        return self.kit.call(token, method, path, payload, purpose=purpose)

    def count(self, table, where="1=1", args=()):
        return self.kit.db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", args)["n"]

    def test_a_deleted_booking_job_stays_deleted(self):
        self.call(self.shop, "POST", "/slots/resources", CREW, "set_slot_resource")
        for job in ("job-kept", "job-gone"):
            slot = self.call(self.shop, "POST", "/slots/offer", {"job_ref": job, **WHEN}, "offer_slots")["data"]["slots"][0]
            self.call(self.shop, "POST", "/slots/hold", {"slot_ref": slot["slot_ref"], "hold_key": job}, "hold_slot")
            self.call(self.shop, "POST", "/slots/confirm", {"hold_key": job}, "confirm_slot")
        self.assertEqual((self.count("slots_bookings"), self.count("slots_busy")), (2, 2))
        self.kit.lifecycle.backup(self.tmp + "/backup")
        self.call(self.shop, "POST", "/slots/jobs/delete", {"job_ref": "job-gone"}, "delete_slot_job")
        self.assertEqual(self.count("slots_bookings"), 1)
        self.kit.lifecycle.restore(self.tmp + "/backup")
        self.assertEqual([r["job_ref"] for r in self.kit.db.query("SELECT job_ref FROM slots_bookings")], ["job-kept"])
        self.assertEqual((self.count("slots_busy"), self.count("slots_refs", "job_ref=?", ("job-gone",))), (1, 0))
        self.assertEqual(self.count("results", "body_json LIKE '%job-gone%'"), 0)

    def test_messages_erased_by_leaving_stay_erased(self):
        code = self.call(self.shop, "POST", "/deal/counters/open", {"title": "Desk"}, "open_counter")["code"]
        deal = self.call(self.buyer, "POST", "/deal/start", {"code": code, "subject": "Lamp"}, "start_deal")["deal_id"]
        self.call(self.buyer, "POST", "/deal/send", {"deal_id": deal, "kind": "ask", "fields": {"text": "My flat number is 12B. Do you deliver?"}}, "send_message")
        self.kit.lifecycle.backup(self.tmp + "/backup")
        self.call(self.buyer, "POST", "/deal/leave", {"deal_id": deal, "confirm": True}, "leave_deal")
        self.kit.lifecycle.restore(self.tmp + "/backup")
        t = self.call(self.shop, "GET", "/deal/thread", {"deal_id": deal}, "view_deal")
        self.assertEqual([(m["erased"], m["fields"]) for m in t["messages"]], [(True, {})])
        self.assertEqual(t["state"], "closed")
        self.assertEqual(self.count("deal_messages", "fields_json LIKE '%12B%'"), 0)


if __name__ == "__main__":
    unittest.main()
