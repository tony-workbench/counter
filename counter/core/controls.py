"""Switches, data-source freshness and stop conditions.

- Any rule, data source or capability can be switched off on its own (`rule:...`, `source:...`,
  `capability:...`).
- A stale data source freezes the automatic conclusions that rely on it; history is kept and the
  affected results are listed.
- A stop condition (another workspace's data read, an unauthorized transaction, a product called
  safe, a forged quote, an unknown rule shown as a firm deadline) pauses that capability. Resuming
  needs an impact review, a fix, an independent retest and, where needed, a user correction.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .db import Database
from .ids import now, now_iso

STOP_CONDITIONS = ("cross_workspace_read", "unauthorized_transaction", "false_safety_claim", "forged_quote",
                   "unknown_rule_as_deadline")
RESUME_STEPS = ("impact_review", "fix", "independent_retest", "user_correction")


class Paused(RuntimeError):
    """Raised when a call reaches a capability, rule or source that is switched off or paused."""

    def __init__(self, target: str, reason: str) -> None:
        super().__init__(f"{target} is off: {reason}")
        self.target = target
        self.reason = reason


def state(db: Database, target: str) -> dict | None:
    row = db.one("SELECT target, state, reason, since, resume_json FROM switches WHERE target=?", (target,))
    return dict(row) if row else None


def enabled(db: Database, target: str) -> bool:
    row = state(db, target)
    return row is None or row["state"] == "on"


def require(db: Database, target: str) -> None:
    row = state(db, target)
    if row is not None and row["state"] != "on":
        raise Paused(target, row["reason"])


def switch_off(db: Database, target: str, reason: str, actor: str = "operator") -> None:
    with db.tx() as c:
        c.execute("INSERT INTO switches VALUES (?,?,?,?,NULL) ON CONFLICT (target) DO UPDATE SET state='off', reason=excluded.reason, since=excluded.since",
                  (target, "off", reason, now_iso()))
        _audit(c, actor, "switch_off", {"target": target, "reason": reason})


def switch_on(db: Database, target: str, actor: str = "operator") -> dict:
    """Switch a target back on. A data source (`source:NAME`) that was off emits `source.restored` {source: NAME} in the
    same transaction, so subscribers (Return By rematches saved orders) catch up through the outbox."""
    from . import outbox
    row = state(db, target)
    if row and row["state"] == "paused":
        raise Paused(target, "paused by a stop condition: use resume() with every step")
    emitted = None
    with db.tx() as c:
        c.execute("DELETE FROM switches WHERE target=?", (target,))
        _audit(c, actor, "switch_on", {"target": target})
        if row is not None and target.startswith("source:"):
            emitted = outbox.emit(c, None, "source.restored", {"source": target.split(":", 1)[1], "reason": "switched back on"})
    return {"target": target, "state": "on", "source_restored_event": emitted}


def source_restored(db: Database, source: str, reason: str = "source back up") -> str:
    """Emit `source.restored` for a data source that recovered without its switch (e.g. a health check)."""
    from . import outbox
    with db.tx() as c:
        _audit(c, "system", "source_restored", {"source": source, "reason": reason})
        return outbox.emit(c, None, "source.restored", {"source": source, "reason": reason})


def stop(db: Database, capability: str, condition: str, detail: dict[str, Any]) -> dict[str, Any]:
    """Pause a capability after a stop condition. Returns the switch row."""
    if condition not in STOP_CONDITIONS:
        raise ValueError(f"unknown stop condition {condition}")
    target = capability if capability.startswith("capability:") else f"capability:{capability}"
    with db.tx() as c:
        c.execute("INSERT INTO switches VALUES (?,?,?,?,NULL) ON CONFLICT (target) DO UPDATE SET state='paused', reason=excluded.reason, since=excluded.since",
                  (target, "paused", condition, now_iso()))
        _audit(c, "system", "stop_condition", {"target": target, "condition": condition, "detail": detail})
    return state(db, target)


def resume(db: Database, target: str, steps: dict[str, Any], actor: str = "operator") -> dict:
    """Resume a paused capability. Every step in RESUME_STEPS needs a non-empty reference.
    `user_correction` may be "not_needed" with a reason."""
    row = state(db, target)
    if row is None or row["state"] != "paused":
        raise ValueError(f"{target} is not paused")
    missing = [s for s in RESUME_STEPS if not str(steps.get(s, "")).strip()]
    if missing:
        raise ValueError(f"cannot resume {target}: missing {', '.join(missing)}")
    with db.tx() as c:
        c.execute("DELETE FROM switches WHERE target=?", (target,))
        _audit(c, actor, "resume", {"target": target, "steps": steps})
    return {"target": target, "state": "on", "steps": steps}


def register_source(db: Database, source: str, version: str, snapshot_at: str, max_age_days: int, coverage: str, permitted_use: str) -> None:
    with db.tx() as c:
        c.execute("INSERT INTO sources VALUES (?,?,?,?,?,?) ON CONFLICT (source) DO UPDATE SET version=excluded.version, "
                  "snapshot_at=excluded.snapshot_at, max_age_days=excluded.max_age_days, coverage=excluded.coverage, "
                  "permitted_use=excluded.permitted_use",
                  (source, version, snapshot_at, max_age_days, coverage, permitted_use))


def source_status(db: Database, source: str) -> dict:
    row = db.one("SELECT source, version, snapshot_at, max_age_days, coverage, permitted_use FROM sources WHERE source=?", (source,))
    if row is None:
        return {"source": source, "state": "unknown", "usable": False}
    snap = datetime.fromisoformat(row["snapshot_at"].replace("Z", "+00:00"))
    if snap.tzinfo is None:
        snap = snap.replace(tzinfo=timezone.utc)
    age = now() - snap
    stale = age > timedelta(days=row["max_age_days"])
    off = not enabled(db, f"source:{source}")
    st = "off" if off else ("stale" if stale else "fresh")
    return {**dict(row), "state": st, "usable": st == "fresh", "age_days": round(age.total_seconds() / 86400, 1)}


def freeze_stale(db: Database, source: str) -> dict:
    """Stale-source drill: freeze every live automatic result that relied on `source` and list them."""
    rows = db.query("SELECT DISTINCT r.result_id, r.workspace_id, r.product, r.dossier_id FROM results r "
                    "JOIN result_sources s ON s.result_id=r.result_id WHERE s.source=? AND r.stale=0 AND r.frozen=0", (source,))
    with db.tx() as c:
        for r in rows:
            c.execute("UPDATE results SET frozen=1, stale_reason=? WHERE result_id=?", (f"source {source} is stale or off", r["result_id"]))
        _audit(c, "system", "freeze_stale", {"source": source, "count": len(rows)})
    return {"source": source, "frozen": [dict(r) for r in rows]}


def _audit(conn: sqlite3.Connection, actor: str, action: str, detail: dict[str, Any], workspace_id: str | None = None) -> None:
    from .ids import new_id
    conn.execute("INSERT INTO audit VALUES (?,?,?,?,?,?)",
                 (new_id("aud"), workspace_id, actor, action, json.dumps(detail, sort_keys=True, default=str), now_iso()))


audit = _audit
