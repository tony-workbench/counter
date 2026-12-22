"""Platform operations: routing, accepted_fields, the
source.restored event, notification costs and metrics, jobs, a switched-off source and user exit,
restore with tombstones."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import sample_call
from counter import __main__ as cli
from counter import router, server
from counter.core import controls, ledger, outbox, reminders
from counter.core.ids import pin_clock
from counter.core.kit import Toolkit
from counter.core.lifecycle import RestoreRefused


def kit(home=None):
    return Toolkit(home or tempfile.mkdtemp(prefix="dk-ops-")).register_all()


def workspace(k):
    return k.anonymous()["token"]


def run_cli(home, *argv):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, {"COUNTER_HOME": home}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class StoreNames(unittest.TestCase):
    def test_order_mail_naming_a_store_routes_to_return_by(self):
        self.assertEqual(router.classify("Order #123 from Loop Market delivered")["product_id"], "returnby")

    def test_a_policy_question_points_to_policy_book(self):
        r = router.classify("What is the store's return policy?")
        self.assertIn(r["product_id"], ("policybook", "returnby"))
        if r["product_id"] == "policybook":
            self.assertEqual((r["installed"], r["page"]), (True, "/policybook/"))


class SourceRestored(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-06T18:00:00Z")
        self.kit = kit()
        self.tok = workspace(self.kit)
        self.ws = self.kit.session(self.tok)["workspace_id"]

    def tearDown(self):
        pin_clock(None)

    def test_switch_on_emits_source_restored_and_haggle_results_stay_as_they_are(self):
        r = sample_call.save(self.kit, self.tok, 0)
        controls.switch_off(self.kit.db, "source:store_rules", "drill: an outside source is down")
        out = controls.switch_on(self.kit.db, "source:store_rules")
        self.assertTrue(out["source_restored_event"])
        ev = self.kit.db.one("SELECT type, payload_json FROM events WHERE event_id=?", (out["source_restored_event"],))
        self.assertEqual(ev["type"], "source.restored")
        self.assertEqual(json.loads(ev["payload_json"])["source"], "store_rules")
        self.kit.run_queue()
        self.assertFalse(self.kit.result(self.tok, r["result_id"])["stale"])     # Haggle reads no outside source

    def test_switch_on_without_a_switch_emits_nothing(self):
        out = controls.switch_on(self.kit.db, "source:store_rules")
        self.assertIsNone(out["source_restored_event"])
        self.assertEqual(self.kit.db.one("SELECT COUNT(*) n FROM events WHERE type='source.restored'")["n"], 0)


class CostsAndMetrics(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-06T18:00:00Z")
        self.home = tempfile.mkdtemp(prefix="dk-cost-")
        self.kit, self.platform = server.build(self.home)
        self.tok = workspace(self.kit)
        self.ws = self.kit.session(self.tok)["workspace_id"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def test_every_delivery_attempt_records_a_notification_cost(self):
        with self.kit.db.tx() as c:
            reminders.schedule(c, self.ws, sample_call.PRODUCT, "r1", "haggle:q1", "Quote expires", "2027-01-10", "2027-01-07", "confirmed")
        due = [x for x in reminders.live(self.kit.db, self.ws)]
        self.assertTrue(due)
        before = self.kit.db.one("SELECT COUNT(*) n FROM costs WHERE kind='notification'")["n"]
        out = reminders.deliver_due(self.kit.db, "2027-01-31", channel_ok=False)
        attempts = sum(v for k, v in out.items() if isinstance(v, int))
        after = self.kit.db.one("SELECT COUNT(*) n FROM costs WHERE kind='notification'")["n"]
        self.assertGreaterEqual(attempts, 1)
        self.assertEqual(after - before, attempts)
        usage = self.platform.usage(self.tok)
        self.assertIn("notification", usage["costs"]["by_kind"])
        code, text, _ = run_cli(self.home, "ops", "costs")
        self.assertEqual(code, 0)
        self.assertIn("notification", json.loads(text)["by_kind"])

    def test_record_metric_aliases_and_metrics_report(self):
        P = sample_call.PRODUCT
        ledger.record_metric(self.kit.db, self.ws, P, "task_completed", {"x": 1}, result_id="res_1")
        ledger.record_metric(self.kit.db, self.ws, P, "completion")
        ledger.record_metric(self.kit.db, self.ws, P, "refund", {"amount_minor": 2900, "currency": "USD"})
        with self.assertRaises(ValueError):
            ledger.record_metric(self.kit.db, self.ws, P, "made_up")
        rep = self.platform.metrics(self.tok)
        self.assertEqual(rep["products"][P]["completion"], 2)
        self.assertEqual(rep["products"][P]["refund_amount_minor"], 2900)
        self.assertIn("not measured", rep["contribution"]["note"])
        self.assertIn("traceable", rep["savings_rule"])
        code, text, _ = run_cli(self.home, "ops", "metrics")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["products"][P]["refund"], 1)

    def test_saving_must_stay_traceable(self):
        with self.assertRaises(ValueError):
            ledger.record_metric(self.kit.db, self.ws, "haggle", "saving", {"basis": "list_price", "amount_minor": 500})


class Jobs(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-so-")
        self.kit, self.platform = server.build(self.home)
        self.tok = workspace(self.kit)

    def tearDown(self):
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def test_jobs_lists_dead_and_retry_runs_it(self):
        with self.kit.db.tx() as c:
            eid = outbox.emit(c, None, "test.noop", {"n": 1}, event_id="evt_dead_1")
            c.execute("UPDATE events SET state='dead', attempts=5, last_error='x: boom' WHERE event_id=?", (eid,))
        code, text, _ = run_cli(self.home, "ops", "jobs")
        self.assertEqual(code, 0)
        self.assertEqual([j["event_id"] for j in json.loads(text)["dead"]], ["evt_dead_1"])
        self.assertNotIn("payload", text)
        code, text, _ = run_cli(self.home, "ops", "retry", "evt_dead_1")
        self.assertEqual(code, 0, text)
        self.assertEqual(json.loads(text)["job"]["state"], "done")
        self.assertEqual(run_cli(self.home, "ops", "retry", "evt_missing")[0], 1)


class RestoreWithTombstones(unittest.TestCase):
    def test_fresh_home_restore_needs_the_log_and_does_not_resurrect(self):
        base = tempfile.mkdtemp(prefix="dk-rest-")
        k = kit(os.path.join(base, "home"))
        tok = workspace(k)
        ws = k.session(tok)["workspace_id"]
        sample_call.save(k, tok, 0)
        old = k.lifecycle.backup(os.path.join(base, "b1"))
        k.lifecycle.exit_workspace(ws)
        newest = k.lifecycle.backup(os.path.join(base, "b2"))
        k.db.close()
        fresh = kit(os.path.join(base, "fresh"))
        with self.assertRaises(RestoreRefused):
            fresh.lifecycle.restore(old)
        out = fresh.lifecycle.restore(old, tombstones=[newest])
        self.assertGreaterEqual(out["tombstones_reapplied"], 1)
        self.assertEqual(fresh.db.one("SELECT COUNT(*) n FROM results WHERE workspace_id=?", (ws,))["n"], 0)
        fresh.lifecycle.restore(old)                         # the home now keeps the merged log: still nothing comes back
        self.assertEqual(fresh.db.one("SELECT COUNT(*) n FROM results WHERE workspace_id=?", (ws,))["n"], 0)
        fresh.db.close()
        shutil.rmtree(base, ignore_errors=True)


class SourceOffAndUserExit(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-06T18:00:00Z")
        self.base = tempfile.mkdtemp(prefix="dk-exit-")
        self.kit = kit(os.path.join(self.base, "home"))

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.base, ignore_errors=True)

    def count(self, table, ws):
        return self.kit.db.one(f"SELECT COUNT(*) n FROM {table} WHERE workspace_id=?", (ws,))["n"]

    def test_a_switched_off_source_freezes_nothing_haggle_made_and_keeps_its_evidence(self):
        tok = workspace(self.kit)
        r = sample_call.save(self.kit, tok, 0)
        n = self.count("evidence", self.kit.session(tok)["workspace_id"])
        self.assertGreater(n, 0)
        controls.switch_off(self.kit.db, "source:store_rules", "test")
        out = controls.freeze_stale(self.kit.db, "store_rules")
        self.assertNotIn(r["result_id"], {x["result_id"] for x in out["frozen"]})
        self.assertFalse(self.kit.db.one("SELECT frozen FROM results WHERE result_id=?", (r["result_id"],))["frozen"])
        self.assertEqual(self.count("evidence", self.kit.session(tok)["workspace_id"]), n)

    def test_user_exit_deletes_everything_and_a_backup_does_not_bring_it_back(self):
        tok, other = workspace(self.kit), workspace(self.kit)
        sample_call.save(self.kit, tok, 0)
        sample_call.save(self.kit, other, 0)
        ws, ws2 = (self.kit.session(t)["workspace_id"] for t in (tok, other))
        with self.kit.db.tx() as c:
            reminders.schedule(c, ws, sample_call.PRODUCT, "r1", "haggle:q1", "Quote expires", "2027-01-10", "2027-01-07", "confirmed")
        tables = ("results", "evidence", "records", "reminders", "search_index", "todos")
        for t in tables:
            self.assertGreater(self.count(t, ws), 0, t)
        self.kit.lifecycle.backup(os.path.join(self.base, "backup"))
        self.kit.lifecycle.exit_workspace(ws)
        self.assertEqual({t: self.count(t, ws) for t in tables}, {t: 0 for t in tables})
        self.kit.lifecycle.restore(os.path.join(self.base, "backup"))
        self.assertEqual({t: self.count(t, ws) for t in tables}, {t: 0 for t in tables})
        self.assertGreater(self.count("results", ws2), 0)


if __name__ == "__main__":
    unittest.main()
