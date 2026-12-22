"""Pitch records, kept per workspace in the shared `records` table so user exit and restore cover them.

Kind:
  script   one row per saved script (dedup "<script_id>"): the result's data and the id of its result

Every function takes a workspace id and reads or writes that workspace only.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional, Union

from counter.core.db import Database
from counter.core.ids import new_id, now_iso

PRODUCT = "pitch"


def _rows(src: Union[Database, sqlite3.Connection], sql: str, args: tuple[Any, ...]) -> list[Any]:
    return src.query(sql, args) if hasattr(src, "query") else src.execute(sql, args).fetchall()


def all_of(src: Union[Database, sqlite3.Connection], workspace_id: str, kind: str) -> list[dict[str, Any]]:
    rows = _rows(src, "SELECT record_id, body_json FROM records WHERE workspace_id=? AND product=? AND kind=? AND state='current' "
                      "ORDER BY created_at, record_id", (workspace_id, PRODUCT, kind))
    return [{**json.loads(r["body_json"]), "_record_id": r["record_id"]} for r in rows]


def get(src: Union[Database, sqlite3.Connection], workspace_id: str, kind: str, dedup_key: str) -> Optional[dict[str, Any]]:
    rows = _rows(src, "SELECT record_id, body_json FROM records WHERE workspace_id=? AND product=? AND kind=? AND dedup_key=? "
                      "AND state='current'", (workspace_id, PRODUCT, kind, str(dedup_key)))
    return {**json.loads(rows[0]["body_json"]), "_record_id": rows[0]["record_id"]} if rows else None


def put(conn: sqlite3.Connection, workspace_id: str, kind: str, dedup_key: str, body: dict[str, Any]) -> str:
    """Insert the body for (kind, dedup_key) inside an open transaction."""
    data = json.dumps({k: v for k, v in body.items() if not k.startswith("_")}, sort_keys=True, default=str)
    rid = new_id("rec")
    conn.execute("INSERT INTO records VALUES (?,?,?,?,?,1,'current',?,?,?)",
                 (rid, workspace_id, PRODUCT, kind, data, now_iso(), now_iso(), dedup_key))
    return rid
