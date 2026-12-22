"""Listing records, kept per workspace in the shared `records` table so user exit and restore cover them.

Kind:
  kit   one row per product (dedup "<kit_id>"): the fact card, the three channels, the token and the state

Every function takes a workspace id and reads or writes that workspace only.
"""
from __future__ import annotations

import json
from sqlite3 import Connection, Row
from typing import Any, Union

from counter.core.db import Database
from counter.core.ids import new_id, now_iso

PRODUCT = "listing"
Source = Union[Database, Connection]      # the database, or an open transaction


def _rows(src: Source, sql: str, args: tuple) -> list[Row]:
    return src.query(sql, args) if hasattr(src, "query") else src.execute(sql, args).fetchall()


def all_of(src: Source, workspace_id: str, kind: str) -> list[dict[str, Any]]:
    """Bodies of one kind, oldest first, each with its `_record_id`. `src` is the database or an open transaction."""
    rows = _rows(src, "SELECT record_id, body_json FROM records WHERE workspace_id=? AND product=? AND kind=? AND state='current' "
                      "ORDER BY created_at, record_id", (workspace_id, PRODUCT, kind))
    return [{**json.loads(r["body_json"]), "_record_id": r["record_id"]} for r in rows]


def get(src: Source, workspace_id: str, kind: str, dedup_key: str) -> dict[str, Any] | None:
    rows = _rows(src, "SELECT record_id, body_json FROM records WHERE workspace_id=? AND product=? AND kind=? AND dedup_key=? "
                      "AND state='current'", (workspace_id, PRODUCT, kind, str(dedup_key)))
    return {**json.loads(rows[0]["body_json"]), "_record_id": rows[0]["record_id"]} if rows else None


def put(conn: Connection, workspace_id: str, kind: str, dedup_key: str, body: dict[str, Any]) -> str:
    """Insert or replace the body for (kind, dedup_key) inside an open transaction."""
    data = json.dumps({k: v for k, v in body.items() if not k.startswith("_")}, sort_keys=True, default=str)
    row = conn.execute("SELECT record_id FROM records WHERE workspace_id=? AND product=? AND kind=? AND dedup_key=?",
                       (workspace_id, PRODUCT, kind, dedup_key)).fetchone()
    if row:
        conn.execute("UPDATE records SET body_json=?, version=version+1, updated_at=?, state='current' WHERE record_id=?",
                     (data, now_iso(), row["record_id"]))
        return row["record_id"]
    rid = new_id("rec")
    conn.execute("INSERT INTO records VALUES (?,?,?,?,?,1,'current',?,?,?)",
                 (rid, workspace_id, PRODUCT, kind, data, now_iso(), now_iso(), dedup_key))
    return rid
