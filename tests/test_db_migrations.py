"""The database: a schema version with ordered migrations, the indexes, how long rows are kept, what goes with a
deleted workspace, and reads that name their columns."""
import re
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from counter import server
from counter.core import controls, db as core_db, outbox
from counter.core.db import Database
from counter.core.ids import pin_clock
from test_old_database_upgrade import OLD_SCHEMA, REMOVED

ROOT = Path(__file__).resolve().parent.parent
NOW = "2026-12-20T12:00:00Z"
INDEXES = {"events_due": ("events", ["state", "next_at"]), "outbound_ws_result": ("outbound", ["workspace_id", "result_id"]),
           "reminders_due": ("reminders", ["state", "remind_on"]), "costs_ws": ("costs", ["workspace_id"]),
           "metrics_ws": ("metrics", ["workspace_id"]), "handoffs_ws": ("handoffs", ["workspace_id"]),
           "dossier_items_ws": ("dossier_items", ["workspace_id"]), "blobs_ws": ("blobs", ["workspace_id"])}


def dump(path) -> list:
    conn = sqlite3.connect(str(path))
    try:
        return [conn.execute("PRAGMA user_version").fetchone()[0],
                conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()]
    finally:
        conn.close()


class Migrations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dk-migrate-")
        self.path = Path(self.tmp) / "toolkit.sqlite3"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def open(self) -> Database:
        db = Database(self.path)
        self.addCleanup(db.close)
        return db

    def check_latest(self, db):
        self.assertEqual(db.one("PRAGMA user_version")[0], core_db.SCHEMA_VERSION)
        for name, (table, columns) in INDEXES.items():
            row = db.one("SELECT tbl_name FROM sqlite_master WHERE type='index' AND name=?", (name,))
            self.assertIsNotNone(row, name)
            self.assertEqual(row["tbl_name"], table)
            self.assertEqual([r["name"] for r in db.query(f"PRAGMA index_info({name})")], columns)
        outbound = [r["name"] for r in db.query("PRAGMA table_info(outbound)")]
        self.assertEqual(outbound[-3:], ["input_tokens", "cached_input_tokens", "output_tokens"])
        self.assertEqual(outbound, [c.strip() for c in core_db.OUTBOUND_COLUMNS.split(",")])

    def test_the_versions_are_in_order_and_the_latest_is_the_last(self):
        versions = [v for v, _, _ in core_db.MIGRATIONS]
        self.assertEqual(versions, list(range(1, len(versions) + 1)))
        self.assertEqual(core_db.SCHEMA_VERSION, versions[-1])
        self.assertGreaterEqual(core_db.SCHEMA_VERSION, 3)

    def test_an_empty_database_goes_to_the_latest_version(self):
        db = self.open()
        self.assertEqual(db.migrated, [1, 2, 3])
        self.check_latest(db)

    def test_running_again_changes_nothing(self):
        self.open().close()
        before = dump(self.path)
        again = self.open()
        self.assertEqual(again.migrated, [])
        again.close()
        self.assertEqual(dump(self.path), before)
        with again.tx() as c:                       # and each step alone is safe on a database that already has it
            for _, _, step in core_db.MIGRATIONS:
                step(c)
        again.close()
        self.assertEqual(dump(self.path), before)

    def test_an_old_database_with_sign_in_goes_to_the_latest_version(self):
        old = sqlite3.connect(str(self.path))
        with old:
            for stmt in OLD_SCHEMA:
                old.execute(stmt)
            old.execute("INSERT INTO workspaces VALUES ('ws_anon', NULL, ?, 'anonymous', 'free')", (NOW,))
            old.execute("INSERT INTO sessions VALUES ('digest-a', 'ws_anon', NULL, ?, 0)", (NOW,))
            old.execute("INSERT INTO sessions VALUES ('digest-b', 'ws_acct', 'acct_1', ?, 0)", (NOW,))
        old.close()
        db = self.open()
        self.assertEqual(db.migrated, [1, 2, 3])
        self.check_latest(db)
        tables = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertFalse(tables & set(REMOVED))
        self.assertEqual([r["token_digest"] for r in db.query("SELECT token_digest FROM sessions")], ["digest-a"])
        self.assertEqual(db.one("SELECT COUNT(*) n FROM workspaces")["n"], 1)

    def test_a_database_from_before_versions_were_counted_keeps_its_rows(self):
        """Version 0 with every table of version 1 already there, and rows in the tables later steps change."""
        old = sqlite3.connect(str(self.path))
        with old:
            for stmt in core_db.SCHEMA:
                old.execute(stmt)
            old.execute("INSERT INTO outbound VALUES ('out_1','ws_1',?,'quotedesk','reader','a reader','task','words','[]','d','sent','{}',12,'res_1')", (NOW,))
            old.execute("INSERT INTO events (event_id, workspace_id, type, payload_json, created_at, state, attempts, next_at) "
                        "VALUES ('evt_1','ws_1','t','{}',?,'pending',0,?)", (NOW, NOW))
        self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 0)
        old.close()
        db = self.open()
        self.assertEqual(db.migrated, [1, 2, 3])
        self.check_latest(db)
        row = db.one(f"SELECT {core_db.OUTBOUND_COLUMNS} FROM outbound WHERE outbound_id='out_1'")
        self.assertEqual((row["sent_text"], row["ms"], row["result_id"], row["input_tokens"], row["output_tokens"]), ("words", 12, "res_1", None, None))
        self.assertEqual(db.one("SELECT COUNT(*) n FROM events")["n"], 1)

    def test_a_database_of_a_newer_program_is_not_opened(self):
        self.open().close()
        conn = sqlite3.connect(str(self.path))
        conn.execute(f"PRAGMA user_version={core_db.SCHEMA_VERSION + 1}")
        conn.commit()
        conn.close()
        with self.assertRaises(core_db.SchemaTooNew):
            Database(self.path)

    def test_no_foreign_key_is_declared_and_none_is_enforced(self):
        """The choice: no declared foreign keys. Rows are deleted by name (core/lifecycle.py), and a reminder of a deleted
        result is kept as revoked, which a cascade would remove."""
        db = self.open()
        self.assertEqual(db.one("PRAGMA foreign_keys")[0], 0)
        self.assertFalse([r["name"] for r in db.query("SELECT name, sql FROM sqlite_master WHERE sql LIKE '%REFERENCES%'")])
        self.assertNotIn('execute("PRAGMA foreign_keys', (ROOT / "counter" / "core" / "db.py").read_text(encoding="utf-8"))


class Retention(unittest.TestCase):
    def setUp(self):
        pin_clock(NOW)
        self.home = tempfile.mkdtemp(prefix="dk-retention-")
        self.kit, self.platform = server.build(self.home)

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def fill(self):
        old, new = "2026-11-19T11:59:59Z", "2026-11-21T12:00:00Z"          # 31 days and 29 days before NOW
        with self.kit.db.tx() as c:
            for eid, state, at in (("e_old_done", "done", old), ("e_new_done", "done", new), ("e_old_pending", "pending", old),
                                   ("e_old_dead", "dead", old)):
                c.execute("INSERT INTO events (event_id, workspace_id, type, payload_json, created_at, state, attempts, next_at) "
                          "VALUES (?,?,?,?,?,?,0,?)", (eid, "ws_1", "t", "{}", at, state, at))
                c.execute("INSERT INTO processed_events VALUES (?,?,?)", (eid, "h", at))
            c.execute("INSERT INTO processed_events VALUES ('e_gone','h',?)", (old,))
            for key, at in (("k_old", old), ("k_new", new)):
                c.execute("INSERT INTO idempotency (workspace_id, idem_key, request_digest, response_json, created_at) VALUES ('ws_1',?,?,?,?)",
                          (key, "d", "{}", at))

    def left(self):
        q = self.kit.db.query
        return (sorted(r["event_id"] for r in q("SELECT event_id FROM events WHERE event_id LIKE 'e_%'")),
                sorted(r["event_id"] for r in q("SELECT event_id FROM processed_events")),
                sorted(r["idem_key"] for r in q("SELECT idem_key FROM idempotency")))

    def test_finished_rows_older_than_thirty_days_are_purged_and_the_rest_stay(self):
        self.assertEqual(core_db.RETENTION_DAYS, 30)
        self.fill()
        out = core_db.purge_old(self.kit.db, NOW)
        self.assertEqual((out["events"], out["processed_events"], out["idempotency"]), (1, 2, 1))
        self.assertEqual(self.left(), (["e_new_done", "e_old_dead", "e_old_pending"],
                                       ["e_new_done", "e_old_dead", "e_old_pending"], ["k_new"]))
        self.assertEqual(core_db.purge_old(self.kit.db, NOW)["events"], 0)

    def test_the_background_worker_purges_once_an_hour(self):
        self.fill()
        t, state = [50.0], {}
        server.background_round(self.kit, state, clock=lambda: t[0])
        self.assertEqual(self.left()[2], ["k_new"])
        self.assertNotIn("e_old_done", self.left()[0])
        with self.kit.db.tx() as c:
            c.execute("INSERT INTO idempotency (workspace_id, idem_key, request_digest, response_json, created_at) VALUES ('ws_1','k_old2','d','{}','2026-01-01T00:00:00Z')")
        t[0] += server.PURGE_EVERY_SECONDS - 1
        server.background_round(self.kit, state, clock=lambda: t[0])
        self.assertIn("k_old2", self.left()[2])
        t[0] += 2
        server.background_round(self.kit, state, clock=lambda: t[0])
        self.assertNotIn("k_old2", self.left()[2])


class WorkspaceDeletion(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-exit-")
        self.kit, self.platform = server.build(self.home)
        self.mine, self.other = (self.kit.session(self.kit.anonymous()["token"])["workspace_id"] for _ in range(2))

    def tearDown(self):
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def test_audit_rows_and_handler_marks_of_the_workspace_go_with_it(self):
        with self.kit.db.tx() as c:
            for ws in (self.mine, self.other):
                eid = outbox.emit(c, ws, "result.created", {"result_id": "res_" + ws})
                c.execute("INSERT INTO processed_events VALUES (?,?,?)", (eid, "h", NOW))
                controls.audit(c, "user", "exported", {"what": "a file"}, workspace_id=ws)
            controls.audit(c, "operator", "switch_off", {"target": "rule:x", "reason": "testing"})
        out = self.kit.lifecycle.exit_workspace(self.mine)
        self.assertEqual((out["deleted_rows"]["audit"], out["deleted_rows"]["processed_events"], out["deleted_rows"]["events"]), (1, 1, 1))
        q = self.kit.db.query
        self.assertEqual([r["workspace_id"] for r in q("SELECT workspace_id FROM audit ORDER BY workspace_id IS NULL, workspace_id")],
                         [self.other, None])          # the operator's row names no workspace and stays: it is the record of a switch
        self.assertEqual([r["workspace_id"] for r in q("SELECT workspace_id FROM events")], [self.other])
        self.assertEqual(self.kit.db.one("SELECT COUNT(*) n FROM processed_events")["n"], 1)
        tables = [r["name"] for r in q("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            if "workspace_id" in {r["name"] for r in q(f"PRAGMA table_info({table})")}:
                self.assertEqual(self.kit.db.one(f"SELECT COUNT(*) n FROM {table} WHERE workspace_id=?", (self.mine,))["n"], 0, table)

    def test_every_shared_table_with_a_workspace_column_is_on_the_deletion_list(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        with_ws = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")
                   if "workspace_id" in {c["name"] for c in db.query(f"PRAGMA table_info({r['name']})")}}
        self.assertEqual(with_ws - set(core_db.WORKSPACE_TABLES), {"workspaces"})

    def test_a_restored_backup_deletes_them_again(self):
        with self.kit.db.tx() as c:
            eid = outbox.emit(c, self.mine, "result.created", {"result_id": "res_1"})
            c.execute("INSERT INTO processed_events VALUES (?,?,?)", (eid, "h", NOW))
            controls.audit(c, "user", "exported", {"what": "a file"}, workspace_id=self.mine)
        backup = self.kit.lifecycle.backup(str(Path(self.home) / "backup"))
        self.kit.lifecycle.exit_workspace(self.mine)
        self.kit.lifecycle.restore(backup)
        for table in ("audit", "events", "processed_events"):
            self.assertEqual(self.kit.db.one(f"SELECT COUNT(*) n FROM {table}")["n"], 0, table)


class NamedColumns(unittest.TestCase):
    def test_the_hot_paths_read_named_columns(self):
        for rel in ("counter/core/outbox.py", "counter/core/kit.py", "counter/core/outbound.py", "counter/core/reminders.py", "counter/core/controls.py"):
            self.assertNotRegex((ROOT / rel).read_text(encoding="utf-8"), r"SELECT\s+\*", rel)

    def test_the_column_lists_name_real_columns(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        for table, columns in (("results", core_db.RESULT_VIEW_COLUMNS), ("records", core_db.RECORD_COLUMNS), ("events", core_db.EVENT_COLUMNS),
                               ("outbound", core_db.OUTBOUND_COLUMNS)):
            have = {r["name"] for r in db.query(f"PRAGMA table_info({table})")}
            names = [c.strip() for c in columns.split(",")]
            self.assertEqual([n for n in names if n not in have], [], table)
            db.query(f"SELECT {columns} FROM {table}")
        self.assertEqual(set(c.strip() for c in core_db.RECORD_COLUMNS.split(",")), {r["name"] for r in db.query("PRAGMA table_info(records)")})

    def test_no_insert_counts_on_the_order_of_outbound_columns(self):
        text = (ROOT / "counter" / "core" / "outbound.py").read_text(encoding="utf-8")
        self.assertFalse(re.findall(r"INSERT INTO outbound VALUES", text))


if __name__ == "__main__":
    unittest.main()
