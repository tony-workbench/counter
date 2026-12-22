"""Slot arithmetic: the grid in local time across daylight-saving changes in two zones, fitting, overlap and buffers."""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta

from counter.slots import engine

NEW_YORK = engine.zone("America/New_York")
LONDON = engine.zone("Europe/London")


def grid(tz, day, opens, closes, slot=30, duration=30):
    hours = engine.clean_hours({d: [[opens, closes]] for d in engine.DAYS})
    return list(engine.candidates(hours, tz, slot, day, duration))


def walls(cands, code=None):
    return [(c["wall"].strftime("%H:%M"), c["occurrence"]) for c in cands if c["code"] == code]


class ClocksGoForward(unittest.TestCase):
    def test_new_york_skips_the_hour_that_does_not_exist(self):
        cands = grid(NEW_YORK, date(2027, 3, 14), "01:00", "04:00")
        self.assertEqual(walls(cands), [("01:00", None), ("01:30", None), ("03:00", None), ("03:30", None)])
        self.assertEqual(walls(cands, "local_time_does_not_exist"), [("02:00", None), ("02:30", None)])
        self.assertTrue(all(c["utc"] is None for c in cands if c["code"]))
        utc = {c["wall"].strftime("%H:%M"): engine.iso(c["utc"]) for c in cands if c["utc"]}
        self.assertEqual((utc["01:30"], utc["03:00"]), ("2027-03-14T06:30:00Z", "2027-03-14T07:00:00Z"))

    def test_london_skips_its_own_hour_on_its_own_date(self):
        cands = grid(LONDON, date(2027, 3, 28), "00:00", "03:00")
        self.assertEqual(walls(cands, "local_time_does_not_exist"), [("01:00", None), ("01:30", None)])
        self.assertEqual([engine.iso(c["utc"]) for c in cands if c["utc"]],
                         ["2027-03-28T00:00:00Z", "2027-03-28T00:30:00Z", "2027-03-28T01:00:00Z", "2027-03-28T01:30:00Z"])
        # the day New York changes is an ordinary day in London
        self.assertEqual(walls(grid(LONDON, date(2027, 3, 14), "00:00", "03:00"), "local_time_does_not_exist"), [])

    def test_a_job_over_the_skipped_hour_is_measured_in_real_minutes(self):
        fits = grid(NEW_YORK, date(2027, 3, 14), "01:00", "04:00", duration=60)
        by_wall = {c["wall"].strftime("%H:%M"): c for c in fits if c["utc"]}
        self.assertIsNone(by_wall["01:30"]["code"])      # ends at 03:30 local, sixty real minutes later
        self.assertEqual(by_wall["03:30"]["code"], "does_not_fit_before_closing")


class ClocksGoBack(unittest.TestCase):
    def test_new_york_offers_the_repeated_hour_twice_and_says_which(self):
        cands = grid(NEW_YORK, date(2027, 11, 7), "00:30", "03:00")
        self.assertEqual(walls(cands), [("00:30", None), ("01:00", "first"), ("01:00", "second"), ("01:30", "first"), ("01:30", "second"),
                                        ("02:00", None), ("02:30", None)])
        twice = [c for c in cands if c["wall"].strftime("%H:%M") == "01:00"]
        self.assertEqual([engine.iso(c["utc"]) for c in twice], ["2027-11-07T05:00:00Z", "2027-11-07T06:00:00Z"])
        self.assertEqual([engine.local_text(c["utc"], NEW_YORK) for c in twice], ["2027-11-07T01:00:00-04:00", "2027-11-07T01:00:00-05:00"])
        instants = [c["utc"] for c in cands]
        self.assertEqual(len(set(instants)), len(instants))

    def test_london_repeats_its_own_hour(self):
        cands = grid(LONDON, date(2027, 10, 31), "00:30", "02:30")
        self.assertEqual(walls(cands), [("00:30", None), ("01:00", "first"), ("01:00", "second"), ("01:30", "first"), ("01:30", "second"), ("02:00", None)])
        self.assertEqual([engine.local_text(c["utc"], LONDON) for c in cands if c["occurrence"]],
                         ["2027-10-31T01:00:00+01:00", "2027-10-31T01:00:00+00:00",
                          "2027-10-31T01:30:00+01:00", "2027-10-31T01:30:00+00:00"])

    def test_resolve_local_counts_the_readings_of_a_wall_time(self):
        self.assertEqual(len(engine.resolve_local(datetime(2027, 11, 7, 1, 30), NEW_YORK)), 2)
        self.assertEqual(len(engine.resolve_local(datetime(2027, 3, 14, 2, 30), NEW_YORK)), 0)
        self.assertEqual(len(engine.resolve_local(datetime(2027, 7, 1, 2, 30), NEW_YORK)), 1)
        self.assertEqual(len(engine.resolve_local(datetime(2027, 10, 31, 1, 0), LONDON)), 2)
        self.assertEqual(len(engine.resolve_local(datetime(2027, 3, 28, 1, 0), LONDON)), 0)


class GridAndHours(unittest.TestCase):
    def test_an_ordinary_day_follows_the_slot_length_and_closing_time(self):
        cands = grid(LONDON, date(2027, 1, 5), "09:00", "11:00", slot=30, duration=45)
        self.assertEqual(walls(cands), [("09:00", None), ("09:30", None), ("10:00", None)])
        self.assertEqual(walls(cands, "does_not_fit_before_closing"), [("10:30", None)])

    def test_a_closed_day_has_no_slots_and_two_windows_keep_their_gap(self):
        hours = engine.clean_hours({"tue": [["13:00", "14:00"], ["09:00", "10:00"]]})
        self.assertEqual(hours["tue"], [["09:00", "10:00"], ["13:00", "14:00"]])
        self.assertEqual(list(engine.candidates(hours, LONDON, 30, date(2027, 1, 4), 30)), [])      # a Monday
        tue = list(engine.candidates(hours, LONDON, 30, date(2027, 1, 5), 30))
        self.assertEqual([c["wall"].strftime("%H:%M") for c in tue], ["09:00", "09:30", "13:00", "13:30"])

    def test_within_hours_uses_each_resource_s_own_local_time(self):
        hours = engine.clean_hours({d: [["09:00", "17:00"]] for d in engine.DAYS})
        start = engine.parse_utc("2027-01-05T14:00:00Z")           # 14:00 in London, 09:00 in New York
        self.assertTrue(engine.within_hours(hours, LONDON, start, start + timedelta(hours=1)))
        self.assertTrue(engine.within_hours(hours, NEW_YORK, start, start + timedelta(hours=1)))
        early = engine.parse_utc("2027-01-05T10:00:00Z")           # 05:00 in New York
        self.assertFalse(engine.within_hours(hours, NEW_YORK, early, early + timedelta(hours=1)))
        late = engine.parse_utc("2027-01-05T16:30:00Z")
        self.assertFalse(engine.within_hours(hours, LONDON, late, late + timedelta(hours=1)))

    def test_bad_inputs_are_refused(self):
        for bad in ({"mon": [["9:00", "17:00"]]}, {"mon": [["17:00", "09:00"]]}, {"monday": []}, {}, [],
                    {"mon": [["09:00", "12:00"], ["11:00", "13:00"]]}, {"mon": [["09:00", "24:30"]]}, {"mon": "09:00-17:00"}):
            with self.assertRaises(engine.SlotInputError):
                engine.clean_hours(bad)
        self.assertEqual(engine.minutes_of("24:00"), 1440)
        for bad in ("Nowhere/Place", "", None, 5):
            with self.assertRaises(engine.SlotInputError):
                engine.zone(bad)
        for bad in (True, 0, "30", 2.5, 99999):
            with self.assertRaises(engine.SlotInputError):
                engine.whole(bad, "slot_minutes", 5, 1440)
        with self.assertRaises(engine.SlotInputError):
            engine.days(date(2027, 1, 5), date(2027, 1, 4))
        with self.assertRaises(engine.SlotInputError):
            engine.days(date(2027, 1, 1), date(2027, 3, 1))
        self.assertEqual(len(engine.days(date(2027, 1, 1), date(2027, 1, 31))), 31)


class OverlapAndBuffer(unittest.TestCase):
    def test_half_open_ranges_touch_without_overlapping(self):
        t = engine.parse_utc("2027-01-05T10:00:00Z")
        h = timedelta(hours=1)
        self.assertFalse(engine.overlaps(t, t + h, t + h, t + 2 * h))
        self.assertFalse(engine.overlaps(t + h, t + 2 * h, t, t + h))
        self.assertTrue(engine.overlaps(t, t + h, t + h - timedelta(seconds=1), t + 2 * h))
        self.assertTrue(engine.overlaps(t, t + 3 * h, t + h, t + 2 * h))

    def test_the_buffer_extends_the_busy_range_only_after_the_job(self):
        end = engine.parse_utc("2027-01-05T11:00:00Z")
        self.assertEqual(engine.iso(engine.busy_until(end, 15)), "2027-01-05T11:15:00Z")
        self.assertEqual(engine.busy_until(end, 0), end)

    def test_text_order_is_time_order_and_a_slot_key_ignores_resource_order(self):
        a, b = engine.iso(engine.parse_utc("2027-01-05T09:59:59Z")), engine.iso(engine.parse_utc("2027-01-05T10:00:00Z"))
        self.assertLess(a, b)
        self.assertEqual(engine.slot_key(["r2", "r1"], a, b), engine.slot_key(["r1", "r2"], a, b))
        self.assertNotEqual(engine.slot_key(["r1"], a, b), engine.slot_key(["r1", "r2"], a, b))


if __name__ == "__main__":
    unittest.main()
