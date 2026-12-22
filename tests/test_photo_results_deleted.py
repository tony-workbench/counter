"""Bill Split and Photo Check keep the photo they read. Deleting a result deletes the photo, every result made from it
and what was sent out for them, for this workspace only, and a restored backup does not bring any of it back."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import test_billsplit_two_readings as bills
import test_photocheck_two_readings as photos
from counter.billsplit.service import PRODUCT as BILLSPLIT
from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit
from counter.photocheck.service import PRODUCT as PHOTOCHECK


TYPED_BILL = {"currency": "USD", "lines": [{"item": "Soup", "price": "8.00"}, {"item": "Bread", "price": "4.00"}], "subtotal": "12.00",
              "tax": "1.00", "total": "13.00"}


class Base(unittest.TestCase):
    product = path = purpose = name = None

    def setUp(self):
        pin_clock("2026-12-21T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="photo-del-")
        self.kit = Toolkit(self.tmp + "/home", model=self.reader()).register(self.product)
        self.me, self.other = self.kit.anonymous()["token"], self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.me)["workspace_id"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def count(self, table, ws=None):
        return self.kit.db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE workspace_id=?", (ws or self.ws,))["n"]

    def files(self, ws=None):
        folder = os.path.join(self.tmp, "home", "blobs", ws or self.ws)
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def left(self, ws=None):
        return (self.count("results", ws), self.count("blobs", ws), self.count("outbound", ws), self.count("evidence", ws), len(self.files(ws)))

    def delete(self, result_id, token=None):
        return self.kit.call(token or self.me, "POST", self.path, {"result_id": result_id}, purpose=self.purpose)

    def test_the_result_its_photo_and_what_was_sent_are_gone_and_stay_gone_after_a_restore(self):
        first = self.read(self.me)
        ref = first["data"]["photo"]["photo_ref"]
        again = self.read_again(first)                                    # a second result from the same kept photo
        self.assertEqual(again["data"]["photo"]["photo_ref"], ref)
        theirs = self.read(self.other)
        their_ws = self.kit.session(self.other)["workspace_id"]
        results, blobs, sent, _, files = self.left()
        self.assertEqual((results, blobs, files, sent >= 4), (2, 1, 1, True))
        before_theirs = self.left(their_ws)
        self.kit.lifecycle.backup(self.tmp + "/backup")

        with self.assertRaises(InputError):
            self.delete(first["result_id"], self.other)                   # another workspace's result is not there to delete
        self.assertEqual(self.left()[:3], (2, 1, sent))
        out = self.delete(first["result_id"])
        self.assertEqual((out["deleted"], out["results_deleted"], out["photos_deleted"]), (True, 2, 1))
        self.assertEqual(self.left(), (0, 0, 0, 0, 0))
        self.assertEqual(self.left(their_ws), before_theirs)
        self.assertEqual(self.kit.db.query("SELECT 1 FROM idempotency WHERE workspace_id=? AND response_json LIKE ?", (self.ws, f"%{ref}%")), [])
        with self.assertRaises(PermissionError):
            self.kit.blobs.get(self.kit.db, self.ws, ref)
        with self.assertRaises(InputError):
            self.delete(first["result_id"])                               # already gone

        self.kit.lifecycle.restore(self.tmp + "/backup")
        self.assertEqual(self.left(), (0, 0, 0, 0, 0))
        self.assertEqual(self.left(their_ws), before_theirs)
        self.assertEqual(self.kit.result(self.other, theirs["result_id"])["result_id"], theirs["result_id"])

    def test_a_result_typed_in_has_no_photo_and_is_deleted_alone(self):
        typed, kept = self.typed(), self.read(self.me)
        out = self.delete(typed["result_id"])
        self.assertEqual((out["results_deleted"], out["photos_deleted"]), (1, 0))
        self.assertEqual(self.left()[:2], (1, 1))
        self.assertEqual(self.kit.result(self.me, kept["result_id"])["result_id"], kept["result_id"])

    def test_what_to_delete_must_be_named(self):
        for bad in ({}, {"result_id": ""}, {"result_id": 7}, {"result_id": "res_nothing"}):
            with self.assertRaises(InputError, msg=bad):
                self.kit.call(self.me, "POST", self.path, bad, purpose=self.purpose)


class BillSplitDelete(Base):
    product, path, purpose = BILLSPLIT, "/billsplit/delete", "delete_split"

    def reader(self):
        return bills.Twice(bills.COPIED, bills.COPIED)

    def read(self, token):
        return self.kit.call(token, "POST", "/billsplit/split", {"photo_base64": bills.PHOTO, "who": bills.WHO}, purpose="split_bill")

    def read_again(self, first):
        return self.kit.call(self.me, "POST", "/billsplit/split", {"photo_ref": first["data"]["photo"]["photo_ref"], "who": {"Ana": [1, 2, 3]}},
                             purpose="split_bill")

    def typed(self):
        return self.kit.call(self.me, "POST", "/billsplit/split", {"bill": TYPED_BILL, "who": {"Ana": [1], "Ben": [2]}},
                             purpose="split_bill")


class PhotoCheckDelete(Base):
    product, path, purpose = PHOTOCHECK, "/photocheck/delete", "delete_check"

    def reader(self):
        return photos.Twice(photos.LILY, photos.LILY)

    def read(self, token):
        return self.kit.call(token, "POST", "/photocheck/check", {"photo_base64": photos.PHOTO, **photos.MINE}, purpose="check_product_safety")

    def read_again(self, first):
        return self.kit.call(self.me, "POST", "/photocheck/check", {"photo_ref": first["data"]["photo"]["photo_ref"], "pet": "dog"},
                             purpose="check_product_safety")

    def typed(self):
        return self.kit.call(self.me, "POST", "/photocheck/check", {**photos.MINE, "shows": {"plant": "Easter lily"}}, purpose="check_product_safety")


del Base

if __name__ == "__main__":
    unittest.main()
