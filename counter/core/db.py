"""Relational storage.

A hosted deployment would use PostgreSQL. This build runs on the Python standard library only, so it uses
SQLite with a schema written in the portable subset of SQL both engines accept (TEXT, INTEGER,
primary keys, unique constraints, no engine-specific types). `docs/runbook.md` (section "PostgreSQL") lists
what changes for PostgreSQL. Business changes and the events they produce are written in one transaction
(transactional outbox).
"""
from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
import weakref
from pathlib import Path
from typing import Any, Iterator, Sequence

from .. import config

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS workspaces (
        workspace_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, plan TEXT NOT NULL DEFAULT 'free')""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token_digest TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, created_at TEXT NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS results (
        result_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, product TEXT NOT NULL, status TEXT NOT NULL,
        rule_version TEXT NOT NULL, checked_at TEXT NOT NULL, input_digest TEXT NOT NULL, input_json TEXT NOT NULL,
        body_json TEXT NOT NULL, supersedes TEXT, stale INTEGER NOT NULL DEFAULT 0, stale_reason TEXT,
        frozen INTEGER NOT NULL DEFAULT 0, dossier_id TEXT, solved INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS results_ws ON results (workspace_id, product)",
    """CREATE TABLE IF NOT EXISTS result_sources (
        result_id TEXT NOT NULL, source TEXT NOT NULL, source_version TEXT NOT NULL, workspace_id TEXT NOT NULL,
        PRIMARY KEY (result_id, source, source_version))""",
    """CREATE TABLE IF NOT EXISTS evidence (
        evidence_digest TEXT NOT NULL, result_id TEXT NOT NULL, workspace_id TEXT NOT NULL, body_json TEXT NOT NULL,
        PRIMARY KEY (result_id, evidence_digest))""",
    """CREATE TABLE IF NOT EXISTS records (
        record_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, product TEXT NOT NULL, kind TEXT NOT NULL,
        body_json TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL DEFAULT 'current',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, dedup_key TEXT,
        UNIQUE (workspace_id, product, kind, dedup_key))""",
    """CREATE TABLE IF NOT EXISTS blobs (
        blob_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, content_digest TEXT NOT NULL, media_type TEXT NOT NULL,
        name TEXT NOT NULL, size INTEGER NOT NULL, created_at TEXT NOT NULL, derived_from TEXT)""",
    """CREATE TABLE IF NOT EXISTS dossiers (
        dossier_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, title TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dossier_items (
        item_id TEXT PRIMARY KEY, dossier_id TEXT NOT NULL, workspace_id TEXT NOT NULL, product TEXT NOT NULL,
        role TEXT NOT NULL, result_id TEXT NOT NULL, linked_at TEXT NOT NULL, unlinked_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS handoffs (
        handoff_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, from_result TEXT NOT NULL, to_product TEXT NOT NULL,
        fields_json TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL, decided_at TEXT,
        dossier_id TEXT, unlinked_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS reminders (
        reminder_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, product TEXT NOT NULL, result_id TEXT NOT NULL,
        dedup_key TEXT NOT NULL, title TEXT NOT NULL, due_date TEXT NOT NULL, remind_on TEXT NOT NULL,
        certainty TEXT NOT NULL, state TEXT NOT NULL, link TEXT, created_at TEXT NOT NULL, note TEXT)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS reminders_live ON reminders (workspace_id, dedup_key)
        WHERE state IN ('scheduled', 'sent', 'in_app')""",
    """CREATE TABLE IF NOT EXISTS todos (
        todo_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, product TEXT NOT NULL, title TEXT NOT NULL,
        detail TEXT NOT NULL, action_label TEXT NOT NULL, action_link TEXT NOT NULL, state TEXT NOT NULL,
        dedup_key TEXT NOT NULL, result_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE (workspace_id, dedup_key))""",
    """CREATE TABLE IF NOT EXISTS events (
        event_id TEXT PRIMARY KEY, workspace_id TEXT, type TEXT NOT NULL, payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at TEXT NOT NULL,
        last_error TEXT)""",
    """CREATE TABLE IF NOT EXISTS processed_events (
        event_id TEXT NOT NULL, handler TEXT NOT NULL, processed_at TEXT NOT NULL, PRIMARY KEY (event_id, handler))""",
    """CREATE TABLE IF NOT EXISTS idempotency (
        workspace_id TEXT NOT NULL, idem_key TEXT NOT NULL, request_digest TEXT NOT NULL, response_json TEXT NOT NULL,
        created_at TEXT NOT NULL, PRIMARY KEY (workspace_id, idem_key))""",
    """CREATE TABLE IF NOT EXISTS meter (
        workspace_id TEXT NOT NULL, period TEXT NOT NULL, successful INTEGER NOT NULL DEFAULT 0,
        failed INTEGER NOT NULL DEFAULT 0, replays INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (workspace_id, period))""",
    """CREATE TABLE IF NOT EXISTS costs (
        cost_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, result_id TEXT, product TEXT NOT NULL, kind TEXT NOT NULL,
        units INTEGER NOT NULL, usd_micros INTEGER NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS metrics (
        metric_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, product TEXT NOT NULL, name TEXT NOT NULL,
        value_json TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS switches (
        target TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT NOT NULL, since TEXT NOT NULL, resume_json TEXT)""",
    """CREATE TABLE IF NOT EXISTS sources (
        source TEXT PRIMARY KEY, version TEXT NOT NULL, snapshot_at TEXT NOT NULL, max_age_days INTEGER NOT NULL,
        coverage TEXT NOT NULL, permitted_use TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS audit (
        audit_id TEXT PRIMARY KEY, workspace_id TEXT, actor TEXT NOT NULL, action TEXT NOT NULL, detail_json TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS search_index (
        workspace_id TEXT NOT NULL, result_id TEXT NOT NULL, product TEXT NOT NULL, text TEXT NOT NULL,
        PRIMARY KEY (workspace_id, result_id))""",
    """CREATE TABLE IF NOT EXISTS notices_sent (
        notice_key TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, created_at TEXT NOT NULL)""",
    # counter/core/outbound.py: what left this computer, and whether to ask first
    """CREATE TABLE IF NOT EXISTS outbound (
        outbound_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, created_at TEXT NOT NULL, product TEXT NOT NULL,
        kind TEXT NOT NULL, sent_to TEXT NOT NULL, task TEXT NOT NULL, sent_text TEXT NOT NULL, attachments_json TEXT NOT NULL,
        request_digest TEXT NOT NULL, state TEXT NOT NULL, reply_text TEXT, ms INTEGER, result_id TEXT)""",
    """CREATE TABLE IF NOT EXISTS outbound_settings (workspace_id TEXT PRIMARY KEY, ask_first INTEGER NOT NULL)""",
]

# Tables of earlier versions that had handle sign-in, open-on-device and households. This version has none of them.
REMOVED_TABLES = ("accounts", "households", "household_members", "household_invites", "household_shares")

# Column lists for the reads that run on every request or every round of the worker: a read names what it uses.
RESULT_VIEW_COLUMNS = "result_id, workspace_id, product, body_json, stale, stale_reason, frozen, dossier_id"
RECORD_COLUMNS = "record_id, workspace_id, product, kind, body_json, version, state, created_at, updated_at, dedup_key"
EVENT_COLUMNS = "event_id, workspace_id, type, payload_json, created_at, state, attempts, next_at, last_error"
OUTBOUND_COLUMNS = ("outbound_id, workspace_id, created_at, product, kind, sent_to, task, sent_text, attachments_json, "
                    "request_digest, state, reply_text, ms, result_id, input_tokens, cached_input_tokens, output_tokens")

RETENTION_DAYS = 30     # finished events, cached idempotent replies and handler marks older than this are purged


class SchemaTooNew(RuntimeError):
    """The database was written by a newer version of this program; this version does not open it."""


def migrate_removed_sign_in(c: sqlite3.Connection) -> None:
    """Upgrade a database written by a version with handle sign-in: a session token issued by sign-in or open-on-device
    (a `sessions` row with `account_id` set) no longer opens anything, and the account and household tables are dropped.
    Anonymous workspace tokens (no `account_id`) keep working. Changes nothing when run again."""
    if "account_id" in {row[1] for row in c.execute("PRAGMA table_info(sessions)")}:
        c.execute("DELETE FROM sessions WHERE account_id IS NOT NULL")
    for table in REMOVED_TABLES:
        c.execute(f"DROP TABLE IF EXISTS {table}")


def _base_schema(c: sqlite3.Connection) -> None:
    """Version 1: every shared table. A database from before versions were counted already has these tables (the
    statements then create nothing) and may still carry the removed sign-in tables, which go here."""
    for stmt in SCHEMA:
        c.execute(stmt)
    migrate_removed_sign_in(c)


INDEXES = (
    "CREATE INDEX IF NOT EXISTS events_due ON events (state, next_at)",                    # the worker's read, every round
    "CREATE INDEX IF NOT EXISTS outbound_ws_result ON outbound (workspace_id, result_id)",
    "CREATE INDEX IF NOT EXISTS reminders_due ON reminders (state, remind_on)",            # the worker's read, every round
    "CREATE INDEX IF NOT EXISTS costs_ws ON costs (workspace_id)",
    "CREATE INDEX IF NOT EXISTS metrics_ws ON metrics (workspace_id)",
    "CREATE INDEX IF NOT EXISTS handoffs_ws ON handoffs (workspace_id)",
    "CREATE INDEX IF NOT EXISTS dossier_items_ws ON dossier_items (workspace_id)",
    "CREATE INDEX IF NOT EXISTS blobs_ws ON blobs (workspace_id)",
)


def _indexes(c: sqlite3.Connection) -> None:
    """Version 2: indexes for the worker's reads and for the per-workspace reads and deletions."""
    for stmt in INDEXES:
        c.execute(stmt)


USAGE_COLUMNS = ("input_tokens", "cached_input_tokens", "output_tokens")


def _usage_columns(c: sqlite3.Connection) -> None:
    """Version 3: what a request to a reader cost, as the service reported it. Empty where it reported nothing."""
    have = {row[1] for row in c.execute("PRAGMA table_info(outbound)")}
    for name in USAGE_COLUMNS:
        if name not in have:
            c.execute(f"ALTER TABLE outbound ADD COLUMN {name} INTEGER")


# Ordered, append-only: (version, what it does, step). A step must be safe on a database that already has its change.
MIGRATIONS = (
    (1, "base schema; the removed sign-in tables go", _base_schema),
    (2, "indexes", _indexes),
    (3, "token usage on outbound rows", _usage_columns),
)
SCHEMA_VERSION = MIGRATIONS[-1][0]


def schema_version(c: sqlite3.Connection) -> int:
    return c.execute("PRAGMA user_version").fetchone()[0]


def migrate(c: sqlite3.Connection) -> list[int]:
    """Bring the database to SCHEMA_VERSION, one step after another, inside the caller's transaction. Returns the
    versions applied: [] for a database that is already there."""
    have, applied = schema_version(c), []
    if have > SCHEMA_VERSION:
        raise SchemaTooNew(f"this database is at schema version {have}; this program knows up to {SCHEMA_VERSION}")
    for version, _, step in MIGRATIONS:
        if version > have:
            step(c)
            c.execute(f"PRAGMA user_version={int(version)}")
            applied.append(version)
    return applied


# Deleted with the workspace (core/lifecycle.py). `audit` holds only rows that name a workspace in their own column;
# an operator's row (a switch, a stop condition) has none and stays, because a capability that was paused must keep the
# record of why after the workspace that set it off is gone. `processed_events` has no workspace column: its rows go
# with the events of the workspace (lifecycle.exit_workspace).
WORKSPACE_TABLES = (
    "results", "result_sources", "evidence", "records", "blobs", "dossiers", "dossier_items", "handoffs",
    "reminders", "todos", "events", "idempotency", "meter", "costs", "metrics", "notices_sent", "search_index", "sessions",
    "outbound", "outbound_settings", "audit",
)


def delete_workspace_rows(c: sqlite3.Connection, workspace_id: str) -> dict[str, int]:
    """Every shared-table row of one workspace, in the caller's transaction. Returns the rows deleted per table."""
    counts = {"processed_events": c.execute(
        "DELETE FROM processed_events WHERE event_id IN (SELECT event_id FROM events WHERE workspace_id=?)", (workspace_id,)).rowcount}
    for t in WORKSPACE_TABLES:
        counts[t] = c.execute(f"DELETE FROM {t} WHERE workspace_id=?", (workspace_id,)).rowcount
    return counts


def purge_old(db: Database, today_iso: str, days: int = RETENTION_DAYS) -> dict:
    """Retention: finished events, the handler marks of events that are gone or finished, and cached idempotent replies
    older than `days` are deleted. A dead or waiting event stays until an operator retries it or it finishes."""
    from datetime import datetime, timedelta
    cutoff = (datetime.fromisoformat(today_iso.replace("Z", "+00:00")) - timedelta(days=days)).replace(microsecond=0)
    cut = cutoff.isoformat().replace("+00:00", "Z")
    with db.tx() as c:
        marks = c.execute("DELETE FROM processed_events WHERE processed_at<? AND event_id NOT IN "
                          "(SELECT event_id FROM events WHERE state<>'done')", (cut,)).rowcount
        events = c.execute("DELETE FROM events WHERE state='done' AND created_at<?", (cut,)).rowcount
        replies = c.execute("DELETE FROM idempotency WHERE created_at<?", (cut,)).rowcount
    return {"events": events, "processed_events": marks, "idempotency": replies, "older_than": cut}


def data_home() -> Path:
    return config.home()


class _ConnectionOwner:
    """Keep the connection open only as long as its thread-local owner lives."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.close = weakref.finalize(self, conn.close)


class Database:
    """One SQLite file. A process-wide lock plus BEGIN IMMEDIATE serializes writers, so a budget
    check and the reservation that follows it can never interleave with another writer."""

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        if path is None:
            home = data_home()
            home.mkdir(parents=True, exist_ok=True)
            path = home / "toolkit.sqlite3"
        self.path = str(path)
        self._lock = threading.RLock()
        self._local = threading.local()
        with self.tx() as c:
            self.migrated = migrate(c)
        if self.path != ":memory:":
            for name in (self.path, self.path + "-wal", self.path + "-shm"):
                if os.path.exists(name):
                    os.chmod(name, 0o600)       # what people enter is readable by this user only

    def checkpoint(self) -> None:
        """After a deletion: fold the write-ahead file back, so deleted pages do not wait there."""
        if self.path != ":memory:":
            try:
                self._conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError:
                pass    # another connection is busy; the next deletion tries again

    def _conn(self) -> sqlite3.Connection:
        owner = getattr(self._local, "owner", None)
        if owner is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            owner = _ConnectionOwner(conn)
            conn.row_factory = sqlite3.Row
            # no PRAGMA foreign_keys: the schema declares no foreign key, so the pragma enforced nothing; rows are deleted by name (core/lifecycle.py)
            conn.execute("PRAGMA secure_delete=ON")   # deleted text is overwritten in the file, not only unlinked
            if self.path != ":memory:":
                conn.execute("PRAGMA journal_mode=WAL")
            self._local.owner = owner
        return owner.conn

    @contextlib.contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._conn()
        depth = getattr(self._local, "depth", 0)
        if depth:
            self._local.depth = depth + 1
            try:
                yield conn
            finally:
                self._local.depth = depth
            return
        with self._lock:
            conn.execute("BEGIN IMMEDIATE")
            self._local.depth = 1
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._local.depth = 0

    def query(self, sql: str, args: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return self._conn().execute(sql, args).fetchall()

    def one(self, sql: str, args: Sequence[Any] = ()) -> sqlite3.Row | None:
        rows = self.query(sql, args)
        return rows[0] if rows else None

    def close(self) -> None:
        owner = getattr(self._local, "owner", None)
        if owner is not None:
            owner.close()
            self._local.owner = None
