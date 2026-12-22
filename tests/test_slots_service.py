"""Slots through the gateway: resources, offers, holds, bookings, the waitlist, manual checks, races and privacy.
Every shop, resource, person and date here is made up for the tests."""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from counter.core.envelope import check_envelope
from counter.core.ids import pin_clock
from counter.core.kit import Conflict, InputError, Toolkit
from counter.slots.service import PRODUCT

PURPOSE = {"resources": "set_slot_resource", "offer": "offer_slots", "hold": "hold_slot", "confirm": "confirm_slot", "cancel": "cancel_slot",
           "waitlist/join": "join_slot_waitlist", "waitlist/answer": "answer_slot_offer", "waitlist/remove": "leave_slot_waitlist",
           "tick": "advance_slot_clock", "hold_for_check": "hold_slot_for_check", "resume": "resume_slot_check", "list": "list_slots",
           "jobs/delete": "delete_slot_job", "customer/book": "book_slot_as_customer"}
WEEK = {d: [["09:00", "17:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
START = "2027-01-04T12:00:00Z"       # a Monday
DAY = "2027-01-05"


def call(kit, token, do, **payload):
    return kit.call(token, "GET" if do == "list" else "POST", "/slots/" + do, payload, purpose=PURPOSE[do])


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock(START)
        self.tmp = tempfile.mkdtemp(prefix="slots-")
        self.kit = Toolkit(self.tmp).register(PRODUCT)
        shop = self.kit.anonymous()
        self.shop, self.ws = shop["token"], shop["workspace_id"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, _do, token=None, **payload):
        return call(self.kit, token or self.shop, _do, **payload)

    def resource(self, name="Van 1", zone="Europe/London", slot=60, buffer=0, hours=None, token=None, **more):
        return self.call("resources", token, name=name, zone=zone, slot_minutes=slot, buffer_minutes=buffer, hours=hours or WEEK, **more)

    def offer(self, job="job-1", resources=("Van 1",), minutes=60, day=DAY, token=None, **more):
        payload = {"job_ref": job, "resources": list(resources), "duration_minutes": minutes, "date_from": day, "date_to": day, **more}
        return self.call("offer", token, **{k: v for k, v in payload.items() if v is not None})

    def slot(self, job="job-1", at="10:00", **kw):
        """The slot reference of one local start, offered or not."""
        data = self.offer(job, **kw)["data"]
        for s in data["slots"] + data["not_offered"]:
            if s["local_start"][11:16] == at and s.get("slot_ref"):
                return s["slot_ref"]
        raise AssertionError(f"no slot at {at}")

    def booked(self, job="job-1", key="k-1", at="10:00", **kw):
        ref = self.slot(job, at, **kw)
        self.assertEqual(self.call("hold", slot_ref=ref, hold_key=key)["status"], "ok")
        self.assertEqual(self.call("confirm", hold_key=key)["status"], "ok")
        return ref

    def events(self, etype=None, ws=None):
        rows = self.kit.db.query("SELECT type, payload_json FROM events WHERE workspace_id=? AND type LIKE 'slots.%' ORDER BY created_at, event_id",
                                 (ws or self.ws,))
        return [json.loads(r["payload_json"]) for r in rows if etype in (None, r["type"])]

    def count(self, table, where="1=1", args=()):
        return self.kit.db.one(f"SELECT COUNT(*) n FROM {table} WHERE {where}", args)["n"]

    def listing(self, token=None, **q):
        return self.call("list", token, **q)

    def entry(self, entry_id):
        return next(e for e in self.listing()["waitlists"] if e["entry_id"] == entry_id)

    def waiters(self, people, at="10:00"):
        """Each person joins the waitlist of the same taken slot with a job of their own. Returns {person: entry_id}."""
        out = {}
        for person in people:
            r = self.call("waitlist/join", slot_ref=self.slot("job-" + person, at), person=person)
            self.assertEqual((r["status"], r["data"]["why"]["code"]), ("ok", "joined"))
            out[person] = r["data"]["entry"]["entry_id"]
        return out


class Resources(Base):
    def test_add_change_and_list(self):
        r = self.resource(buffer=15)
        self.assertTrue(r["created"])
        self.assertEqual((r["resource"]["zone"], r["resource"]["hold_minutes"], r["time_limits"]["hold_minutes"]), ("Europe/London", 10, "rule default"))
        again = self.resource(name="van 1", buffer=20, hold_minutes=5)
        self.assertFalse(again["created"])
        self.assertEqual((again["resource"]["resource_id"], again["resource"]["buffer_minutes"], again["resource"]["hold_minutes"]),
                         (r["resource"]["resource_id"], 20, 5))
        self.assertEqual(self.listing()["counts"], {"bookings": 0, "waitlists": 0, "resources": 1})

    def test_bad_resources_are_refused(self):
        for bad in ({"zone": "Mars/Base"}, {"slot": 0}, {"buffer": -1}, {"hours": {"mon": [["9", "17"]]}}, {"hold_minutes": 0}):
            with self.assertRaises(InputError):
                self.resource(**bad)
        with self.assertRaises(InputError):
            self.call("resources", name="Van 1", zone="Europe/London")


class Offer(Base):
    def test_free_slots_carry_local_time_utc_time_and_resources(self):
        self.resource(zone="America/New_York")
        r = self.offer()
        self.assertEqual(check_envelope(r), [])
        self.assertEqual((r["status"], r["data"]["counts"]["offered"], r["data"]["why"]["code"]), ("ok", 8, "slots_found"))
        s = r["data"]["slots"][0]
        self.assertEqual((s["local_start"], s["utc_start"], s["utc_end"], s["zone"]),
                         ("2027-01-05T09:00:00-05:00", "2027-01-05T14:00:00Z", "2027-01-05T15:00:00Z", "America/New_York"))
        self.assertEqual((s["resources"][0]["name"], s["why"]["code"], s["local_time_happens_twice"]), ("Van 1", "free", False))
        self.assertEqual([e["kind"] for e in r["evidence"]], ["user_input"])
        self.assertEqual(self.offer()["data"]["slots"][0]["slot_ref"], s["slot_ref"])            # the same slot keeps its reference
        self.assertNotEqual(self.offer("job-2")["data"]["slots"][0]["slot_ref"], s["slot_ref"])  # another job gets its own

    def test_unknown_is_a_question_not_a_guess(self):
        self.resource()
        r = self.offer(minutes=None)
        self.assertEqual((r["status"], r["missing"][0]["field"], r["data"]["slots"]), ("needs_input", "duration_minutes", []))
        r = self.offer(resources=("Van 1", "Van 9"))
        self.assertEqual((r["status"], r["missing"][0]["field"]), ("needs_input", "resources"))
        self.assertIn("Van 9", r["missing"][0]["reason"])
        r = self.call("offer", job_ref="job-1", resources=["Van 1"], duration_minutes=60)
        self.assertEqual((r["status"], r["missing"][0]["field"]), ("needs_input", "date_from"))
        r = self.call("offer", job_ref="job-1")
        self.assertEqual({m["field"] for m in r["missing"]}, {"resources", "duration_minutes", "date_from"})
        with self.assertRaises(InputError):
            self.offer(day="next week")
        with self.assertRaises(InputError):
            self.call("offer", job_ref="job-1", resources=["Van 1"], duration_minutes=60, date_from="2027-01-05", date_to="2027-06-01")

    def test_the_past_and_the_limit_are_explained(self):
        self.resource()
        r = self.offer(day="2027-01-04")           # today, noon: the morning is gone
        self.assertEqual([s["local_start"][11:16] for s in r["data"]["slots"]], ["13:00", "14:00", "15:00", "16:00"])
        self.assertEqual({s["why"]["code"] for s in r["data"]["not_offered"]}, {"in_the_past"})
        r = self.offer(limit=3)
        self.assertEqual((len(r["data"]["slots"]), r["data"]["truncated"]), (3, True))

    def test_a_skipped_local_hour_is_not_offered(self):
        self.resource(zone="America/New_York", slot=30, hours={"sun": [["01:00", "04:00"]]})
        r = self.offer(minutes=30, day="2027-03-14")
        self.assertEqual([s["local_start"][11:16] for s in r["data"]["slots"]], ["01:00", "01:30", "03:00", "03:30"])
        gone = [s for s in r["data"]["not_offered"] if s["why"]["code"] == "local_time_does_not_exist"]
        self.assertEqual([(s["local_start"], s["utc_start"], s.get("slot_ref")) for s in gone],
                         [("2027-03-14T02:00", None, None), ("2027-03-14T02:30", None, None)])
        asked = self.call("offer", job_ref="job-1", resources=["Van 1"], duration_minutes=30, at="2027-03-14T02:30")
        self.assertEqual((asked["data"]["slots"], asked["data"]["not_offered"][0]["why"]["code"]), ([], "local_time_does_not_exist"))

    def test_a_repeated_local_hour_is_told_apart_explicitly(self):
        self.resource(zone="Europe/London", slot=30, hours={"sun": [["00:30", "02:30"]]})
        r = self.offer(minutes=30, day="2027-10-31")
        twice = [s for s in r["data"]["slots"] if s["local_time_happens_twice"]]
        self.assertEqual([(s["local_start"], s["occurrence"], s["utc_start"]) for s in twice],
                         [("2027-10-31T01:00:00+01:00", "first", "2027-10-31T00:00:00Z"), ("2027-10-31T01:00:00+00:00", "second", "2027-10-31T01:00:00Z"),
                          ("2027-10-31T01:30:00+01:00", "first", "2027-10-31T00:30:00Z"), ("2027-10-31T01:30:00+00:00", "second", "2027-10-31T01:30:00Z")])
        self.assertEqual(len({s["slot_ref"] for s in r["data"]["slots"]}), 6)
        asked = self.call("offer", job_ref="job-1", resources=["Van 1"], duration_minutes=30, at="2027-10-31T01:30")
        self.assertEqual((asked["status"], asked["missing"][0]["field"], asked["data"]["slots"]), ("needs_input", "at", []))
        self.assertEqual(asked["data"]["choices"], ["2027-10-31T01:30:00+01:00", "2027-10-31T01:30:00+00:00"])
        exact = self.call("offer", job_ref="job-1", resources=["Van 1"], duration_minutes=30, at=asked["data"]["choices"][1])
        self.assertEqual([(s["utc_start"], s["occurrence"]) for s in exact["data"]["slots"]], [("2027-10-31T01:30:00Z", "second")])
        off = self.call("offer", job_ref="job-1", resources=["Van 1"], duration_minutes=30, at="2027-10-31T01:10")
        self.assertEqual(off["data"]["not_offered"][0]["why"]["code"], "not_a_slot_start_in_opening_hours")

    def test_a_job_needs_every_resource_open_in_its_own_zone(self):
        self.resource("Room", zone="Europe/London")
        self.resource("Tech", zone="America/New_York")       # 09:00-17:00 there is 14:00-22:00 in London
        r = self.offer(resources=("Room", "Tech"))
        self.assertEqual([s["local_start"][11:16] for s in r["data"]["slots"]], ["14:00", "15:00", "16:00"])
        self.assertEqual(r["data"]["slots"][0]["resources"][1]["local_start"], "2027-01-05T09:00:00-05:00")
        closed = [s for s in r["data"]["not_offered"] if s["why"]["code"] == "resource_closed"]
        self.assertEqual((len(closed), closed[0]["why"]["resources"]), (5, ["Tech"]))

    def test_overlap_counts_the_buffer_and_touching_is_allowed(self):
        self.resource(slot=15, buffer=15)
        self.booked(at="10:00")                              # busy 10:00-11:15
        data = self.offer("job-2")["data"]
        free = [s["local_start"][11:16] for s in data["slots"]]
        taken = {s["local_start"][11:16]: s for s in data["not_offered"] if s["why"]["code"] == "booked"}
        self.assertEqual((free[0], "09:00" in free, "11:00" in free, "11:15" in free), ("11:15", False, False, True))
        self.assertEqual(sorted(taken), ["09:00", "09:15", "09:30", "09:45", "10:00", "10:15", "10:30", "10:45", "11:00"])
        self.assertEqual((taken["11:00"]["why"]["blocked_by"], taken["11:00"]["can_join_waitlist"]), ([{"resource": "Van 1", "state": "booked"}], True))
        self.assertEqual({s["why"]["code"] for s in data["not_offered"]}, {"booked", "does_not_fit_before_closing"})
        short = self.offer("job-3", minutes=45)["data"]       # 45 minutes from 09:00 are busy until 10:00 exactly: touching is fine
        self.assertEqual(short["slots"][0]["local_start"][11:16], "09:00")
        self.assertEqual(self.call("hold", slot_ref=short["slots"][0]["slot_ref"], hold_key="k-3")["status"], "ok")


class HoldConfirmCancel(Base):
    def setUp(self):
        super().setUp()
        self.resource()
        self.ref = self.slot()

    def test_hold_then_confirm(self):
        r = self.call("hold", slot_ref=self.ref, hold_key="k-1")
        self.assertEqual(check_envelope(r), [])
        b = r["data"]["booking"]
        self.assertEqual((r["status"], b["state"], b["held_until"], b["local_start"], r["data"]["why"]["hold_minutes"]),
                         ("ok", "held", "2027-01-04T12:10:00Z", "2027-01-05T10:00:00+00:00", 10))
        c = self.call("confirm", hold_key="k-1")
        self.assertEqual((c["status"], c["data"]["booking"]["state"], c["data"]["booking"]["held_until"], c["data"]["changed"]),
                         ("ok", "confirmed", None, True))
        self.assertEqual([e["booking_id"] for e in self.events("slots.booking.confirmed")], [b["booking_id"]])

    def test_every_step_repeats_without_a_second_effect(self):
        first = self.call("hold", slot_ref=self.ref, hold_key="k-1")
        again = self.call("hold", slot_ref=self.ref, hold_key="k-1")
        self.assertEqual((again["status"], again["data"]["why"]["code"], again["data"]["changed"]), ("ok", "repeat", False))
        self.assertEqual(again["data"]["booking"]["booking_id"], first["data"]["booking"]["booking_id"])
        for _ in range(3):
            c = self.call("confirm", hold_key="k-1")
        self.assertEqual((c["status"], c["data"]["why"]["code"], c["data"]["changed"]), ("ok", "repeat", False))
        for _ in range(3):
            x = self.call("cancel", hold_key="k-1")
        self.assertEqual((x["status"], x["data"]["why"]["code"], x["data"]["booking"]["state"]), ("ok", "repeat", "cancelled"))
        self.assertEqual([len(self.events(t)) for t in ("slots.hold.created", "slots.booking.confirmed", "slots.booking.cancelled")], [1, 1, 1])
        self.assertEqual((self.count("slots_bookings"), self.count("slots_busy")), (1, 0))

    def test_a_taken_slot_and_a_reused_key_are_refused(self):
        self.call("hold", slot_ref=self.ref, hold_key="k-1")
        r = self.call("hold", slot_ref=self.slot("job-2"), hold_key="k-2")
        self.assertEqual((r["status"], r["data"]["why"]["code"], r["data"]["why"]["blocked_by"][0]["state"], r["data"]["booking"]),
                         ("refused", "slot_taken", "held", None))
        with self.assertRaises(Conflict):
            self.call("hold", slot_ref=self.slot(at="11:00"), hold_key="k-1")
        for bad in ("waitlist:x", "customer:x"):
            with self.assertRaises(InputError):
                self.call("hold", slot_ref=self.ref, hold_key=bad)
        self.assertEqual(self.call("hold", slot_ref="slot_nothing", hold_key="k-3")["data"]["why"]["code"], "unknown_slot_ref")

    def test_a_hold_runs_out_and_cannot_be_confirmed(self):
        self.call("hold", slot_ref=self.ref, hold_key="k-1")
        pin_clock("2027-01-04T12:09:59Z")
        self.assertFalse(self.listing()["bookings"][0]["past_its_time"])
        pin_clock("2027-01-04T12:10:00Z")
        self.assertTrue(self.listing()["bookings"][0]["past_its_time"])
        r = self.call("confirm", hold_key="k-1")
        self.assertEqual((r["status"], r["data"]["why"]["code"], r["data"]["booking"]["state"]), ("refused", "hold_expired", "expired"))
        self.assertEqual(r["data"]["clock_changes"]["expired_holds"][0]["hold_key"], "k-1")
        self.assertEqual((self.count("slots_busy"), len(self.events("slots.hold.expired")), len(self.events("slots.booking.confirmed"))), (0, 1, 0))
        self.assertEqual(self.call("hold", slot_ref=self.ref, hold_key="k-1")["data"]["why"], {"code": "repeat", "ok": False, "state": "expired"})
        self.assertEqual(self.call("hold", slot_ref=self.slot("job-2"), hold_key="k-2")["status"], "ok")     # the slot is free again
        self.assertEqual(self.call("cancel", hold_key="k-1")["data"]["why"]["code"], "already_expired")

    def test_the_tick_expires_holds_and_the_hold_length_can_be_set(self):
        r = self.call("hold", slot_ref=self.ref, hold_key="k-1", hold_minutes=3)
        self.assertEqual(r["data"]["booking"]["held_until"], "2027-01-04T12:03:00Z")
        self.assertEqual(self.call("tick")["data"]["why"]["code"], "nothing_was_due")
        pin_clock("2027-01-04T12:03:00Z")
        t = self.call("tick")
        self.assertEqual((t["data"]["changed"], [h["hold_key"] for h in t["data"]["expired_holds"]]), (True, ["k-1"]))
        self.assertEqual(self.listing()["bookings"][0]["state"], "expired")
        self.assertFalse(self.call("tick")["data"]["changed"])

    def test_a_hold_never_outlasts_the_start_and_a_started_slot_is_refused(self):
        pin_clock("2027-01-05T09:55:00Z")
        r = self.call("hold", slot_ref=self.ref, hold_key="k-1")
        self.assertEqual(r["data"]["booking"]["held_until"], "2027-01-05T10:00:00Z")
        pin_clock("2027-01-05T10:00:00Z")
        self.assertEqual(self.call("hold", slot_ref=self.ref, hold_key="k-2")["data"]["why"]["code"], "slot_in_the_past")

    def test_the_other_refusals(self):
        self.assertEqual(self.call("confirm", hold_key="nope")["data"]["why"]["code"], "unknown_hold_key")
        self.assertEqual(self.call("cancel", hold_key="nope")["data"]["why"]["code"], "unknown_hold_key")
        self.call("hold", slot_ref=self.ref, hold_key="k-1")
        self.call("cancel", hold_key="k-1")
        r = self.call("confirm", hold_key="k-1")
        self.assertEqual((r["status"], r["data"]["why"]["code"]), ("refused", "hold_cancelled"))
        with self.assertRaises(InputError):
            self.call("confirm", hold_key="waitlist:x")
        with self.assertRaises(InputError):
            self.call("hold", slot_ref=self.ref)


class Races(Base):
    def test_many_threads_one_slot_one_booking(self):
        self.resource()
        refs = [self.slot(f"job-{i}") for i in range(24)]
        gate = threading.Barrier(24)

        def grab(i):
            gate.wait()
            r = self.call("hold", slot_ref=refs[i], hold_key=f"k-{i}")
            return r["status"] if r["status"] != "ok" else self.call("confirm", hold_key=f"k-{i}")["status"]

        with ThreadPoolExecutor(24) as pool:
            got = sorted(pool.map(grab, range(24)))
        self.assertEqual(got, ["ok"] + ["refused"] * 23)
        self.assertEqual((self.count("slots_busy"), self.count("slots_bookings", "state='confirmed'"), len(self.events("slots.booking.confirmed"))),
                         (1, 1, 1))

    def test_separate_connections_and_overlapping_lengths_never_double_book(self):
        self.resource(slot=15, buffer=15)
        lengths = [30, 45, 60, 75, 90, 105, 120, 135]
        refs = [self.slot(f"job-{i}", "10:00", minutes=m) for i, m in enumerate(lengths)] + \
               [self.slot(f"job-b{i}", "10:30", minutes=m) for i, m in enumerate(lengths)]
        gate = threading.Barrier(len(refs))

        def grab(i):
            kit = Toolkit(self.tmp).register(PRODUCT)           # its own database object, lock and connection
            try:
                gate.wait()
                return call(kit, self.shop, "hold", slot_ref=refs[i], hold_key=f"k-{i}")["status"]
            finally:
                kit.db.close()

        with ThreadPoolExecutor(len(refs)) as pool:
            got = sorted(pool.map(grab, range(len(refs))))
        self.assertEqual(got, ["ok"] + ["refused"] * 15)
        self.assertEqual(self.count("slots_busy"), 1)

    def test_paired_races_on_a_shared_room(self):
        self.resource("Room", slot=15)
        self.resource("Tech A", slot=15)
        self.resource("Tech B", slot=15)
        a = self.offer("job-a", ("Room", "Tech A"), 15)["data"]["slots"]
        b = self.offer("job-b", ("Room", "Tech B"), 15)["data"]["slots"]
        pairs = 24
        with ThreadPoolExecutor(2) as pool:
            for i in range(pairs):
                gate = threading.Barrier(2)

                def grab(ref, key):
                    gate.wait()
                    return self.call("hold", slot_ref=ref, hold_key=key)["status"]

                tasks = [pool.submit(grab, a[i]["slot_ref"], f"a-{i}"), pool.submit(grab, b[i]["slot_ref"], f"b-{i}")]
                self.assertEqual(sorted(t.result() for t in tasks), ["ok", "refused"])
        room = self.listing()["resources"][0]["resource_id"]
        self.assertEqual((self.count("slots_busy", "resource_id=?", (room,)), self.count("slots_bookings", "state='held'")), (pairs, pairs))

    def test_the_table_itself_refuses_an_overlap(self):
        self.resource(buffer=15)
        self.booked()
        row = dict(self.kit.db.one("SELECT * FROM slots_busy"))
        for start, until in (("2027-01-05T10:30:00Z", "2027-01-05T11:30:00Z"), ("2027-01-05T09:00:00Z", "2027-01-05T10:00:01Z"),
                             ("2027-01-05T11:14:59Z", "2027-01-05T12:00:00Z")):
            with self.assertRaises(sqlite3.IntegrityError):
                with self.kit.db.tx() as c:
                    c.execute("INSERT INTO slots_busy VALUES (?,?,?,?,?)", (self.ws, row["resource_id"], start, until, "other"))
        with self.kit.db.tx() as c:          # touching ranges, and another workspace, are fine
            c.execute("INSERT INTO slots_busy VALUES (?,?,?,?,?)", (self.ws, row["resource_id"], "2027-01-05T11:15:00Z", "2027-01-05T12:00:00Z", "x"))
            c.execute("INSERT INTO slots_busy VALUES (?,?,?,?,?)", (self.ws, row["resource_id"], "2027-01-05T09:00:00Z", "2027-01-05T10:00:00Z", "x"))
            c.execute("INSERT INTO slots_busy VALUES (?,?,?,?,?)", ("ws_other", row["resource_id"], "2027-01-05T10:00:00Z", "2027-01-05T11:00:00Z", "x"))
        with self.assertRaises(sqlite3.IntegrityError):
            with self.kit.db.tx() as c:
                c.execute("UPDATE slots_busy SET busy_until_utc='2027-01-06T00:00:00Z' WHERE booking_id='x'")


class Waitlist(Base):
    def setUp(self):
        super().setUp()
        self.resource()
        self.ref = self.booked("job-a", "k-a")

    def token(self, entry_id):
        return self.entry(entry_id)["offer_token"]

    def test_a_cancelled_booking_goes_down_the_list_one_person_at_a_time(self):
        w = self.waiters(["ana", "ben", "cy", "dee"])
        self.assertEqual([self.entry(e)["position"] for e in w.values()], [1, 2, 3, 4])
        self.assertEqual(self.call("waitlist/remove", entry_id=w["ben"])["data"]["why"]["code"], "removed")
        x = self.call("cancel", hold_key="k-a")
        offers = x["data"]["waitlist_offers"]
        self.assertEqual([(o["person"], o["offer_until"], o["why"]["code"]) for o in offers],
                         [("ana", "2027-01-04T12:10:00Z", "first_waiting_person_of_a_freed_slot")])
        self.assertNotIn("offer_token", json.dumps(x))
        self.assertEqual([self.entry(e)["state"] for e in w.values()], ["offered", "removed", "waiting", "waiting"])
        note = self.events("slots.waitlist.offered")
        self.assertEqual([(n["to"], n["offer_token"] == self.token(w["ana"]), n["notification"]) for n in note], [("ana", True, True)])
        # nobody else can take the slot while it is on offer
        r = self.call("hold", slot_ref=self.slot("job-z"), hold_key="k-z")
        self.assertEqual((r["status"], r["data"]["why"]["blocked_by"][0]["state"]), ("refused", "offered_to_waitlist"))
        # ana declines: cy is next (ben left)
        d = self.call("waitlist/answer", entry_id=w["ana"], answer="decline", offer_token=self.token(w["ana"]))
        self.assertEqual((d["data"]["why"]["code"], [o["person"] for o in d["data"]["waitlist_offers"]]), ("declined", ["cy"]))
        # cy lets the offer run out: dee is next
        pin_clock("2027-01-04T12:10:00Z")
        t = self.call("tick")
        self.assertEqual(([o["person"] for o in t["data"]["expired_offers"]], [o["person"] for o in t["data"]["waitlist_offers"]]), (["cy"], ["dee"]))
        late = self.call("waitlist/answer", entry_id=w["cy"], answer="accept", offer_token=next(n["offer_token"] for n in self.events("slots.waitlist.offered") if n["to"] == "cy"))
        self.assertEqual((late["status"], late["data"]["why"]["code"]), ("refused", "offer_expired"))
        # dee accepts and has the booking, for her own job
        a = self.call("waitlist/answer", entry_id=w["dee"], answer="accept", offer_token=self.token(w["dee"]))
        self.assertEqual((a["status"], a["data"]["why"]["code"], a["data"]["entry"]["state"]), ("ok", "accepted", "accepted"))
        self.assertEqual((a["data"]["booking"]["state"], a["data"]["booking"]["job_ref"], a["data"]["booking"]["via"]), ("confirmed", "job-dee", "waitlist"))
        self.assertEqual([self.entry(e)["state"] for e in w.values()], ["declined", "removed", "expired", "accepted"])
        self.assertEqual((self.count("slots_bookings", "state='confirmed'"), self.count("slots_busy")), (1, 1))
        self.assertEqual([len(self.events(t)) for t in ("slots.waitlist.offered", "slots.waitlist.declined", "slots.waitlist.expired",
                                                        "slots.waitlist.accepted", "slots.waitlist.removed")], [3, 1, 1, 1, 1])

    def test_answers_repeat_and_wrong_answers_are_refused(self):
        w = self.waiters(["ana", "ben"])
        r = self.call("waitlist/answer", entry_id=w["ana"], answer="accept", offer_token="x" * 40)
        self.assertEqual((r["status"], r["data"]["why"]["code"]), ("refused", "no_offer_yet"))
        self.call("cancel", hold_key="k-a")
        tok = self.token(w["ana"])
        r = self.call("waitlist/answer", entry_id=w["ana"], answer="accept", offer_token="x" * 40)
        self.assertEqual((r["status"], r["data"]["why"]["code"], self.entry(w["ana"])["state"]), ("refused", "wrong_offer_token", "offered"))
        self.assertEqual(self.call("waitlist/answer", entry_id="wle_none", answer="accept", offer_token=tok)["data"]["why"]["code"], "unknown_entry")
        with self.assertRaises(InputError):
            self.call("waitlist/answer", entry_id=w["ana"], answer="maybe", offer_token=tok)
        for _ in range(3):
            a = self.call("waitlist/answer", entry_id=w["ana"], answer="accept", offer_token=tok)
        self.assertEqual((a["status"], a["data"]["why"]["code"], a["data"]["changed"]), ("ok", "repeat", False))
        self.assertEqual(self.call("waitlist/answer", entry_id=w["ana"], answer="decline", offer_token=tok)["data"]["why"]["code"], "already_accepted")
        self.assertEqual(self.call("waitlist/remove", entry_id=w["ana"])["data"]["why"]["code"], "already_accepted")
        self.assertEqual((len(self.events("slots.waitlist.accepted")), len(self.events("slots.booking.confirmed")), self.entry(w["ben"])["state"]),
                         (1, 2, "waiting"))

    def test_joining_rules(self):
        free = self.call("waitlist/join", slot_ref=self.slot("job-x", "11:00"), person="ana")
        self.assertEqual((free["status"], free["data"]["why"]["code"]), ("refused", "slot_is_free"))
        ref = self.slot("job-ana")
        one = self.call("waitlist/join", slot_ref=ref, person="ana")
        two = self.call("waitlist/join", slot_ref=ref, person="ana")
        self.assertEqual((two["data"]["why"]["code"], two["data"]["entry"]["entry_id"]), ("repeat", one["data"]["entry"]["entry_id"]))
        self.assertEqual(self.call("waitlist/join", slot_ref="slot_nothing", person="ana")["data"]["why"]["code"], "unknown_slot_ref")
        ben = self.waiters(["ben"])["ben"]
        # ana leaves and comes back: she is now behind ben
        self.call("waitlist/remove", entry_id=one["data"]["entry"]["entry_id"])
        self.assertEqual(self.call("waitlist/remove", entry_id=one["data"]["entry"]["entry_id"])["data"]["why"]["code"], "repeat")
        back = self.call("waitlist/join", slot_ref=ref, person="ana")
        self.assertEqual((back["data"]["why"]["code"], back["data"]["entry"]["position"], self.entry(ben)["position"]), ("joined", 2, 1))

    def test_removing_the_offered_person_moves_on_and_a_started_slot_closes_the_list(self):
        w = self.waiters(["ana", "ben", "cy"])
        self.call("cancel", hold_key="k-a")
        r = self.call("waitlist/remove", entry_id=w["ana"])
        self.assertEqual((r["data"]["why"]["was"], [o["person"] for o in r["data"]["waitlist_offers"]]), ("offered", ["ben"]))
        with self.assertRaises(InputError):
            self.call("cancel", hold_key=next(b["hold_key"] for b in self.listing()["bookings"] if b["via"] == "waitlist" and b["state"] == "held"))
        pin_clock("2027-01-05T10:00:00Z")
        t = self.call("tick")["data"]
        self.assertEqual(([o["person"] for o in t["expired_offers"]], [o["person"] for o in t["closed_entries"]], t["waitlist_offers"]),
                         (["ben"], ["cy"], []))
        self.assertEqual(self.count("slots_busy"), 0)

    def test_an_expired_hold_also_frees_the_slot_for_the_list(self):
        ref = self.slot("job-b", "11:00")
        self.call("hold", slot_ref=ref, hold_key="k-b")
        w = self.call("waitlist/join", slot_ref=self.slot("job-ana", "11:00"), person="ana")["data"]["entry"]["entry_id"]
        pin_clock("2027-01-04T12:10:00Z")
        t = self.call("tick")["data"]
        self.assertEqual(([h["hold_key"] for h in t["expired_holds"]], [o["person"] for o in t["waitlist_offers"]]), (["k-b"], ["ana"]))
        self.assertEqual(self.entry(w)["offer_until"], "2027-01-04T12:20:00Z")

    def test_exactly_one_winner_under_a_race(self):
        people = [f"p{i}" for i in range(6)]
        w = self.waiters(people)
        outsiders = [self.slot(f"job-o{i}") for i in range(6)]
        gate = threading.Barrier(4)

        def cancel(_):
            gate.wait()
            return len(self.call("cancel", hold_key="k-a")["data"]["waitlist_offers"]) + len(self.call("tick")["data"]["waitlist_offers"])

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(cancel, range(4))), 1)
        self.assertEqual([self.entry(e)["state"] for e in w.values()], ["offered"] + ["waiting"] * 5)
        tokens = {p: self.token(e) or "0" * 40 for p, e in w.items()}
        gate = threading.Barrier(24)

        def rush(i):
            gate.wait()
            if i < 12:
                p = people[i % 6]
                return self.call("waitlist/answer", entry_id=w[p], answer="accept", offer_token=tokens[p])["data"]["why"]["code"]
            j = i - 12
            r = self.call("hold", slot_ref=outsiders[j % 6], hold_key=f"o-{j % 6}")
            return "outsider_" + r["status"]

        with ThreadPoolExecutor(24) as pool:
            got = list(pool.map(rush, range(24)))
        self.assertEqual((got.count("accepted"), got.count("repeat"), got.count("no_offer_yet"), got.count("outsider_refused")), (1, 1, 10, 12))
        self.assertEqual((self.count("slots_bookings", "state='confirmed'"), self.count("slots_busy"), len(self.events("slots.waitlist.accepted"))),
                         (1, 1, 1))
        self.assertEqual(self.listing(job_ref="job-p0")["bookings"][0]["state"], "confirmed")


class ManualCheck(Base):
    def setUp(self):
        super().setUp()
        self.resource()
        self.ref = self.slot()
        self.call("hold", slot_ref=self.ref, hold_key="k-1")

    def test_a_slot_held_for_a_check_waits_for_the_operator(self):
        r = self.call("hold_for_check", hold_key="k-1", note="the other system timed out")
        self.assertEqual((r["status"], r["data"]["why"]["code"], r["data"]["booking"]["state"], r["data"]["booking"]["held_until"]),
                         ("ok", "held_for_check", "check", None))
        self.assertEqual(self.call("hold_for_check", hold_key="k-1")["data"]["why"]["code"], "repeat")
        pin_clock("2027-01-04T18:00:00Z")
        self.assertFalse(self.call("tick")["data"]["changed"])
        for step in ("confirm", "cancel"):
            x = self.call(step, hold_key="k-1")
            self.assertEqual((x["status"], x["data"]["why"]["code"], x["data"]["booking"]["state"]), ("refused", "held_for_check", "check"))
        self.assertEqual(self.call("hold", slot_ref=self.slot("job-2"), hold_key="k-2")["data"]["why"]["blocked_by"][0]["state"], "held_for_check")
        ask = self.call("resume", hold_key="k-1")
        self.assertEqual((ask["status"], [m["field"] for m in ask["missing"]], ask["data"]["booking"]["state"]),
                         ("needs_input", ["outcome", "receipt_ref"], "check"))
        ask = self.call("resume", hold_key="k-1", outcome="confirm")
        self.assertEqual((ask["status"], [m["field"] for m in ask["missing"]], ask["data"]["booking"]["state"]), ("needs_input", ["receipt_ref"], "check"))
        with self.assertRaises(InputError):
            self.call("resume", hold_key="k-1", outcome="maybe", receipt_ref="R-1")
        done = self.call("resume", hold_key="k-1", outcome="confirm", receipt_ref="R-1")
        self.assertEqual((done["status"], done["data"]["why"]["code"], done["data"]["booking"]["state"], done["data"]["booking"]["receipt_ref"]),
                         ("ok", "confirmed_after_check", "confirmed", "R-1"))
        self.assertEqual(self.call("resume", hold_key="k-1", outcome="confirm", receipt_ref="R-1")["data"]["why"]["code"], "repeat")
        self.assertEqual(self.call("resume", hold_key="k-1", outcome="release", receipt_ref="R-2")["data"]["why"]["code"], "not_held_for_check")
        self.assertEqual([len(self.events(t)) for t in ("slots.check.started", "slots.check.confirmed")], [1, 1])

    def test_a_release_needs_a_receipt_and_frees_the_slot_for_the_list(self):
        self.call("hold_for_check", hold_key="k-1")
        ana = self.call("waitlist/join", slot_ref=self.slot("job-ana"), person="ana")["data"]["entry"]["entry_id"]
        self.assertEqual(self.call("resume", hold_key="k-1", outcome="release")["status"], "needs_input")
        self.assertEqual(self.count("slots_busy"), 1)
        r = self.call("resume", hold_key="k-1", outcome="release", receipt_ref="no booking found, checked by phone")
        self.assertEqual((r["data"]["why"]["code"], r["data"]["booking"]["state"], [o["person"] for o in r["data"]["waitlist_offers"]]),
                         ("released_after_check", "released", ["ana"]))
        self.assertEqual(self.call("resume", hold_key="k-1", outcome="release", receipt_ref="no booking found, checked by phone")["data"]["why"]["code"],
                         "repeat")
        self.assertEqual((self.entry(ana)["state"], self.call("confirm", hold_key="k-1")["data"]["why"]["code"]), ("offered", "hold_released"))

    def test_a_check_can_start_without_a_hold_and_only_from_a_live_one(self):
        ref = self.slot(at="11:00")
        self.assertEqual(self.call("hold_for_check", hold_key="k-9")["data"]["why"]["code"], "unknown_hold_key")
        r = self.call("hold_for_check", hold_key="k-9", slot_ref=ref)
        self.assertEqual((r["status"], r["data"]["booking"]["state"], r["data"]["booking"]["held_until"]), ("ok", "check", None))
        self.assertEqual(self.call("hold_for_check", hold_key="k-8", slot_ref=self.ref)["data"]["why"]["code"], "slot_taken")
        self.call("confirm", hold_key="k-1")
        late = self.call("hold_for_check", hold_key="k-1")
        self.assertEqual((late["status"], late["data"]["why"]["code"]), ("refused", "not_a_live_hold"))
        self.assertEqual(self.call("resume", hold_key="nope", outcome="confirm", receipt_ref="R")["data"]["why"]["code"], "unknown_hold_key")

    def test_a_waitlist_offer_held_for_a_check(self):
        self.call("confirm", hold_key="k-1")
        w = self.waiters(["ana", "ben"])
        self.call("cancel", hold_key="k-1")
        key = next(b["hold_key"] for b in self.listing()["bookings"] if b["via"] == "waitlist")
        self.assertEqual(self.call("hold_for_check", hold_key=key)["status"], "ok")
        pin_clock("2027-01-04T13:00:00Z")
        self.call("tick")
        self.assertEqual((self.entry(w["ana"])["state"], self.entry(w["ben"])["state"]), ("checking", "waiting"))
        r = self.call("resume", hold_key=key, outcome="release", receipt_ref="R-7")
        self.assertEqual(([o["person"] for o in r["data"]["waitlist_offers"]], self.entry(w["ana"])["state"]), (["ben"], "released"))


class Privacy(Base):
    def setUp(self):
        super().setUp()
        self.resource(buffer=15)
        self.ref = self.slot()
        other = self.kit.anonymous()
        self.other, self.other_ws = other["token"], other["workspace_id"]

    def customer(self, step="hold", key="buyer-key-1", ref=None, token=None):
        return self.call("customer/book", token or self.other, slot_ref=ref or self.ref, hold_key=key, step=step)

    def test_a_second_workspace_sees_and_books_nothing(self):
        self.call("hold", slot_ref=self.ref, hold_key="k-1")
        self.assertEqual(self.listing(self.other), {"bookings": [], "waitlists": [], "resources": [], "counts": {"bookings": 0, "waitlists": 0, "resources": 0}})
        r = self.offer(token=self.other)
        self.assertEqual((r["status"], r["missing"][0]["field"], "pick from" in r["missing"][0]["ask"]), ("needs_input", "resources", False))
        rid = self.listing()["resources"][0]["resource_id"]
        self.assertEqual(self.offer(resources=(rid,), token=self.other)["status"], "needs_input")
        for do, payload in (("hold", {"slot_ref": self.slot(at="11:00"), "hold_key": "k-2"}), ("waitlist/join", {"slot_ref": self.ref, "person": "eve"}),
                            ("hold_for_check", {"slot_ref": self.slot(at="11:00"), "hold_key": "k-3"})):
            self.assertEqual(self.call(do, self.other, **payload)["data"]["why"]["code"], "unknown_slot_ref")
        for do in ("confirm", "cancel", "hold_for_check"):
            self.assertEqual(self.call(do, self.other, hold_key="k-1")["data"]["why"]["code"], "unknown_hold_key")
        entry = self.call("waitlist/join", slot_ref=self.slot("job-ana"), person="ana")["data"]["entry"]["entry_id"]
        self.assertEqual(self.call("waitlist/remove", self.other, entry_id=entry)["data"]["why"]["code"], "unknown_entry")
        self.assertEqual(self.call("jobs/delete", self.other, job_ref="job-1")["bookings_deleted"], 0)
        self.assertEqual((self.listing()["bookings"][0]["state"], self.count("slots_bookings"), self.events(ws=self.other_ws)), ("held", 1, []))
        # the same resource name in the second workspace is its own resource with its own calendar
        self.resource(token=self.other)
        mine = self.offer("job-9", token=self.other)["data"]
        self.assertEqual((mine["counts"]["offered"], mine["resources"][0]["resource_id"] != rid), (8, True))

    def test_the_customer_call_books_one_slot_and_shows_nothing_else(self):
        r = self.customer()
        self.assertEqual(check_envelope(r), [])
        self.assertEqual((r["status"], sorted(r["data"])), ("ok", ["action", "held_until", "slot", "state", "why"]))
        self.assertEqual(r["data"], {"action": "customer_hold", "state": "held", "held_until": "2027-01-04T12:10:00Z", "why": {"code": "held", "ok": True},
                                     "slot": {"local_start": "2027-01-05T10:00:00+00:00", "local_end": "2027-01-05T11:00:00+00:00",
                                              "utc_start": "2027-01-05T10:00:00Z", "utc_end": "2027-01-05T11:00:00Z"}})
        seen = json.dumps(self.kit.results(self.other))
        for secret in ("Van 1", "job-1", self.ws, "bkg_", "rsc_"):
            self.assertNotIn(secret, seen)
        self.assertEqual(self.customer()["data"]["why"], {"code": "repeat", "ok": True})
        self.assertEqual(self.customer("view")["data"]["state"], "held")
        c = self.customer("confirm")
        self.assertEqual((c["status"], c["data"]["state"], c["data"]["why"]["code"]), ("ok", "confirmed", "confirmed"))
        b = self.listing()["bookings"][0]
        self.assertEqual((b["via"], b["state"], b["hold_key"], b["job_ref"]), ("customer", "confirmed", "customer:buyer-key-1", "job-1"))
        self.assertEqual((len(self.events("slots.booking.confirmed")), self.events(ws=self.other_ws)), (1, []))
        x = self.customer("cancel")
        self.assertEqual((x["data"]["state"], self.count("slots_busy")), ("cancelled", 0))

    def test_the_customer_call_refuses_without_explaining_the_shop(self):
        self.call("hold", slot_ref=self.ref, hold_key="shop-key-1")
        taken = self.customer()
        self.assertEqual((taken["status"], taken["data"]["state"], taken["data"]["why"]), ("refused", None, {"code": "slot_taken", "ok": False}))
        for step in ("confirm", "cancel", "view"):       # the shop's own key, with or without the prefix, is out of reach
            for key in ("shop-key-1", "customer:shop-key-1"):
                self.assertEqual(self.customer(step, key)["data"]["why"]["code"], "unknown_hold_key")
        self.assertEqual(self.listing()["bookings"][0]["state"], "held")
        gone = self.customer(ref="slot_" + "a" * 24)
        self.assertEqual((gone["status"], gone["data"]["slot"], gone["data"]["why"]["code"]), ("refused", None, "unknown_slot_ref"))
        with self.assertRaises(InputError):
            self.customer(key="short")
        with self.assertRaises(InputError):
            self.customer("resume")
        # one customer key cannot be moved to another slot, and a third workspace needs the key
        self.call("cancel", hold_key="shop-key-1")
        self.assertEqual(self.customer()["status"], "ok")
        self.assertEqual(self.customer(ref=self.slot(at="12:00"))["data"]["why"]["code"], "unknown_hold_key")
        third = self.kit.anonymous()["token"]
        self.assertEqual(self.customer("cancel", "another-key", token=third)["data"]["why"]["code"], "unknown_hold_key")
        pin_clock("2027-01-04T12:30:00Z")
        late = self.customer("confirm")
        self.assertEqual((late["status"], late["data"]["state"], late["data"]["why"]["code"]), ("refused", "expired", "hold_expired"))

    def test_leaving_removes_the_workspace_s_slot_rows(self):
        self.call("hold", slot_ref=self.ref, hold_key="k-1")
        self.resource(token=self.other)
        self.kit.lifecycle.exit_workspace(self.ws)
        for table in ("slots_resources", "slots_refs", "slots_bookings", "slots_busy", "slots_waitlist"):
            self.assertEqual(self.count(table, "workspace_id=?", (self.ws,)), 0, table)
        self.assertEqual(self.count("slots_resources", "workspace_id=?", (self.other_ws,)), 1)


class ListAndDelete(Base):
    def test_listing_and_deleting_a_job(self):
        self.resource()
        self.booked("job-a", "k-a")
        self.call("hold", slot_ref=self.slot("job-a", "13:00"), hold_key="k-a2")
        w = self.waiters(["ana", "ben"])
        self.assertEqual(self.listing()["counts"], {"bookings": 2, "waitlists": 2, "resources": 1})
        self.assertEqual((len(self.listing(job_ref="job-a")["bookings"]), len(self.listing(job_ref="job-ana")["waitlists"])), (2, 1))
        before = len(self.kit.results(self.shop, "slots"))
        gone = self.call("jobs/delete", job_ref="job-a")
        self.assertEqual((gone["bookings_deleted"], gone["waitlist_entries_deleted"], [o["person"] for o in gone["waitlist_offers"]]), (2, 0, ["ana"]))
        self.assertGreater(gone["results_deleted"], 3)
        left = self.kit.results(self.shop, "slots")
        self.assertEqual(len(left), before - gone["results_deleted"])
        self.assertNotIn("job-a\"", json.dumps(left))
        self.assertEqual([e for e in self.events() if e.get("job_ref") == "job-a"], [])
        self.assertEqual((self.count("slots_bookings", "job_ref='job-a'"), self.count("slots_refs", "job_ref='job-a'")), (0, 0))
        self.assertEqual((self.entry(w["ana"])["state"], self.entry(w["ben"])["state"], self.count("slots_busy")), ("offered", "waiting", 1))
        # deleting the offered person's job passes the offer on
        again = self.call("jobs/delete", job_ref="job-ana")
        self.assertEqual((again["waitlist_entries_deleted"], [o["person"] for o in again["waitlist_offers"]]), (1, ["ben"]))
        self.assertEqual(self.call("jobs/delete", job_ref="job-a")["bookings_deleted"], 0)

    def test_notifications_are_outbox_rows_and_nothing_else(self):
        self.resource()
        self.booked()
        notes = self.events()
        self.assertEqual([(n["to"], n["notification"], n["job_ref"]) for n in notes], [("shop", True, "job-1")] * 2)
        self.assertEqual(self.kit.run_queue()["dead"], 0)

    def test_no_made_up_data_ships_in_the_package(self):
        from pathlib import Path
        import re
        for f in sorted((Path(__file__).resolve().parents[1] / "counter" / "slots").glob("*.py")):
            text = f.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"\b20\d\d-\d\d-\d\d\b", text.replace("2026.12.1", "")), f.name)
            self.assertIsNone(re.search(r"[^\x00-\x7f]", text), f.name)
            for word in ("Van 1", "Europe/London", "America/New_York", "ana"):
                self.assertIsNone(re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", text), f"{f.name}: {word}")


if __name__ == "__main__":
    unittest.main()
