"""A database written by an earlier version with handle sign-in, open-on-device and households: opened by this version,
a session token those features issued is refused (401), an anonymous workspace token still opens its workspace, and
the account and household tables are gone."""
import json
import secrets
import shutil
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from counter import server
from counter.core import loopback
from counter.core.ids import digest

OLD_SCHEMA = [   # the tables of the earlier version that this one changes or removes
    "CREATE TABLE accounts (account_id TEXT PRIMARY KEY, handle TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)",
    "CREATE TABLE workspaces (workspace_id TEXT PRIMARY KEY, account_id TEXT, created_at TEXT NOT NULL, kind TEXT NOT NULL, "
    "plan TEXT NOT NULL DEFAULT 'free')",
    "CREATE TABLE sessions (token_digest TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, account_id TEXT, created_at TEXT NOT NULL, "
    "revoked INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE households (household_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, name TEXT NOT NULL, owner_account TEXT NOT NULL, "
    "plan TEXT NOT NULL, created_at TEXT NOT NULL)",
    "CREATE TABLE household_members (household_id TEXT NOT NULL, account_id TEXT NOT NULL, role TEXT NOT NULL, joined_at TEXT NOT NULL, "
    "left_at TEXT, PRIMARY KEY (household_id, account_id))",
    "CREATE TABLE household_invites (code_digest TEXT PRIMARY KEY, household_id TEXT NOT NULL, role TEXT NOT NULL, created_by TEXT NOT NULL, "
    "created_at TEXT NOT NULL, used_by TEXT, used_at TEXT)",
    "CREATE TABLE household_shares (share_id TEXT PRIMARY KEY, household_id TEXT NOT NULL, workspace_id TEXT NOT NULL, kind TEXT NOT NULL, "
    "ref TEXT NOT NULL, shared_by TEXT NOT NULL, created_at TEXT NOT NULL, revoked_at TEXT)",
    "CREATE INDEX shares_hh ON household_shares (household_id, revoked_at)",
]
REMOVED = ("accounts", "households", "household_members", "household_invites", "household_shares")
NOW = "2026-11-01T00:00:00Z"


class OldDatabaseUpgrade(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-old-db-")
        self.signed_in = "sess-" + secrets.token_urlsafe(24)     # issued by the removed handle sign-in
        self.on_device = "sess-" + secrets.token_urlsafe(24)     # issued by the removed open-on-device
        self.anonymous = "anon-" + secrets.token_urlsafe(24)
        old = sqlite3.connect(str(Path(self.home) / "toolkit.sqlite3"))
        with old:
            for stmt in OLD_SCHEMA:
                old.execute(stmt)
            old.execute("INSERT INTO accounts VALUES ('acct_1', 'buyer', ?)", (NOW,))
            old.execute("INSERT INTO workspaces VALUES ('ws_acct', 'acct_1', ?, 'account', 'free')", (NOW,))
            old.execute("INSERT INTO workspaces VALUES ('ws_anon', NULL, ?, 'anonymous', 'free')", (NOW,))
            old.execute("INSERT INTO households VALUES ('hh_1', 'ws_acct', 'Home', 'acct_1', 'free', ?)", (NOW,))
            for token, ws, account in ((self.signed_in, "ws_acct", "acct_1"), (self.on_device, "ws_acct", "acct_1"),
                                       (self.anonymous, "ws_anon", None)):
                old.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, 0)", (digest(token), ws, account, NOW))
        old.close()
        self.kit, platform = server.build(self.home)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.kit, platform))
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def status(self, token):
        r = urllib.request.Request(self.base + "/api/session", method="GET")
        r.add_header("Authorization", "Bearer " + token)
        try:
            with loopback.urlopen(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, None

    def test_sign_in_tokens_are_refused_and_anonymous_tokens_still_work(self):
        self.assertEqual(self.status(self.signed_in)[0], 401)
        self.assertEqual(self.status(self.on_device)[0], 401)
        code, body = self.status(self.anonymous)
        self.assertEqual(code, 200)
        self.assertEqual(body["workspace_id"], "ws_anon")

    def test_old_rows_and_tables_are_gone(self):
        self.assertEqual([r["workspace_id"] for r in self.kit.db.query("SELECT workspace_id FROM sessions")], ["ws_anon"])
        tables = {r["name"] for r in self.kit.db.query("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertFalse(tables & set(REMOVED))

    def test_opening_again_changes_nothing_more(self):
        self.kit.db.close()
        self.kit, _ = server.build(self.home)
        self.assertEqual(self.kit.session(self.anonymous)["workspace_id"], "ws_anon")
        self.assertEqual(len(self.kit.db.query("SELECT * FROM sessions")), 1)


if __name__ == "__main__":
    unittest.main()
