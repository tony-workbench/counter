"""Leaving and deleting.

User exit deletes originals, extractions, reminders and search index entries for the workspace.
Every deletion is also written to an append-only tombstone log kept outside the database, and
restore() re-applies the log, so restoring an older backup never brings deleted data back.

The tombstone log travels with every backup (backup/tombstones.log). restore() merges the logs it can find (the
home's own log, the backup's log and any newer logs passed in `tombstones`). It refuses when no log exists at all,
and, in a fresh home (no log of its own), unless a newer log is passed in `tombstones` or the operator states that
this backup is the newest one (newest=True): a fresh home cannot know about deletions made after an older backup.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from .db import delete_workspace_rows
from .ids import now_iso

if TYPE_CHECKING:
    from .kit import Context, Toolkit


class RestoreRefused(RuntimeError):
    pass


def _log_lines(path: Path) -> list[str]:
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()] if path.is_file() else []


def delete_photo_result(ctx: Context, product: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Delete one result of a tool that keeps the photo it read: the result, the photo, every other result of that
    tool made from the same photo or by correcting this one, and what was sent out for them. One tombstoned deletion
    (purge_items), so a restored backup does not bring any of it back."""
    from .kit import InputError
    rid, ws = payload.get("result_id"), ctx.workspace_id
    if not isinstance(rid, str) or not rid:
        raise InputError("give the result_id of the result to delete")
    rows = {r["result_id"]: r for r in ctx.db.query(
        "SELECT result_id, supersedes, body_json FROM results WHERE workspace_id=? AND product=?", (ws, product))}
    if rid not in rows:
        raise InputError(f"no {product} result with that result_id in this workspace")

    def photos_of(row: sqlite3.Row) -> set[str]:
        photo = (json.loads(row["body_json"]).get("data") or {}).get("photo")
        ref = photo.get("photo_ref") if isinstance(photo, dict) else None
        return {ref} if isinstance(ref, str) and ref else set()

    ids, photos, grew = {rid}, set(), True
    while grew:         # the corrections before and after it, and every result read from the same kept photo
        before = (len(ids), len(photos))
        for i in list(ids):
            photos |= photos_of(rows[i])
            if rows[i]["supersedes"] in rows:
                ids.add(rows[i]["supersedes"])
        for i, r in rows.items():
            if r["supersedes"] in ids or photos_of(r) & photos:
                ids.add(i)
        grew = (len(ids), len(photos)) != before
    gone = ctx.kit.lifecycle.purge_items(ws, blob_ids=sorted(photos), result_ids=sorted(ids), drop_reminders=True)
    return {"deleted": True, "result_id": rid, "results_deleted": len(gone["results"]), "photos_deleted": len(gone["blobs"])}


class Lifecycle:
    def __init__(self, kit: Toolkit) -> None:
        self.kit = kit
        self.log = Path(kit.home) / "tombstones.log"

    def _tomb(self, entry: dict[str, Any]) -> None:
        entry = {**entry, "at": now_iso()}
        with open(self.log, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")

    def _product_exits(self, c: sqlite3.Connection, workspace_id: str) -> None:
        """Products that keep rows outside the shared workspace tables delete them here, in the same transaction."""
        for product in self.kit.products.values():
            if product.on_workspace_exit:
                product.on_workspace_exit(c, workspace_id)

    def exit_workspace(self, workspace_id: str) -> dict:
        db = self.kit.db
        with db.tx() as c:
            counts = delete_workspace_rows(c, workspace_id)
            self._product_exits(c, workspace_id)
            c.execute("DELETE FROM workspaces WHERE workspace_id=?", (workspace_id,))
        self.kit.blobs.purge_workspace(workspace_id)
        self.kit.index_drop(workspace_id)
        self._tomb({"scope": "workspace", "workspace_id": workspace_id})
        self.kit.db.checkpoint()
        return {"workspace_id": workspace_id, "deleted_rows": counts, "blobs": "purged", "index": "dropped"}

    def _delete_items(self, c: sqlite3.Connection, ws: str, e: dict[str, Any]) -> None:
        """The one deletion used both live and when a tombstone is re-applied after a restore, so both remove the same rows."""
        for r in e.get("result_ids", []):
            for t in ("results", "evidence", "result_sources", "todos", "dossier_items", "search_index"):
                c.execute(f"DELETE FROM {t} WHERE result_id=? AND workspace_id=?", (r, ws))
            c.execute("DELETE FROM outbound WHERE result_id=? AND workspace_id=?", (r, ws))   # what was sent for it goes with it
            if e.get("drop_reminders"):
                c.execute("DELETE FROM reminders WHERE result_id=? AND workspace_id=?", (r, ws))
            else:
                c.execute("UPDATE reminders SET state='revoked', note='deleted by the user' WHERE result_id=? AND workspace_id=?", (r, ws))
            c.execute("DELETE FROM handoffs WHERE from_result=? AND workspace_id=?", (r, ws))
        for rec in e.get("record_ids", []):
            c.execute("DELETE FROM records WHERE record_id=? AND workspace_id=?", (rec, ws))
        for h in e.get("handoff_ids", []):
            c.execute("DELETE FROM handoffs WHERE handoff_id=? AND workspace_id=?", (h, ws))
        for d in e.get("dossier_ids", []):
            c.execute("DELETE FROM dossier_items WHERE dossier_id=? AND workspace_id=?", (d, ws))
            c.execute("DELETE FROM dossiers WHERE dossier_id=? AND workspace_id=?", (d, ws))
        # ids or document references whose copies live in cached replies, events and to-dos
        for needle in [*e.get("result_ids", []), *e.get("refs", [])]:
            like = "%" + needle + "%"
            c.execute("DELETE FROM idempotency WHERE workspace_id=? AND response_json LIKE ?", (ws, like))
            c.execute("DELETE FROM events WHERE workspace_id=? AND payload_json LIKE ?", (ws, like))
            c.execute("DELETE FROM metrics WHERE workspace_id=? AND value_json LIKE ?", (ws, like))
        for ref in e.get("refs", []):
            c.execute("DELETE FROM todos WHERE workspace_id=? AND (dedup_key LIKE ? OR action_link LIKE ?)", (ws, f"%{ref}%", f"%{ref}%"))
        # rows a product keeps in tables of its own, named by keys only that product understands
        for name, keys in (e.get("product_rows") or {}).items():
            product = self.kit.products.get(name)
            if product and product.on_items_delete:
                product.on_items_delete(c, ws, keys)

    def purge_items(self, workspace_id: str, blob_ids: Iterable[str] = (), result_ids: Iterable[str] = (),
                    record_ids: Iterable[str] = (), handoff_ids: Iterable[str] = (), refs: Iterable[str] = (),
                    drop_reminders: bool = False, product_rows: dict[str, Any] | None = None) -> dict[str, list[str]]:
        """Delete one document (or item) and everything derived from it, and write the same deletion to the tombstone log."""
        db = self.kit.db
        gone_blobs = []
        for b in blob_ids:
            gone_blobs += self.kit.blobs.delete(db, workspace_id, b)
        entry = {"scope": "items", "workspace_id": workspace_id, "blob_ids": gone_blobs,
                 "result_ids": list(result_ids), "record_ids": list(record_ids)}
        if handoff_ids:
            entry["handoff_ids"] = list(handoff_ids)
        if refs:
            entry["refs"] = list(refs)
        if drop_reminders:
            entry["drop_reminders"] = True
        if product_rows:
            entry["product_rows"] = product_rows
        with db.tx() as c:
            self._delete_items(c, workspace_id, entry)
        self._tomb(entry)
        self.kit.db.checkpoint()
        return {"blobs": gone_blobs, "results": list(result_ids), "records": list(record_ids)}

    def forget_dossiers(self, workspace_id: str, dossier_ids: Iterable[str | None]) -> int:
        """Delete purchase records (their titles can come from a deleted document) and tombstone them, so a restored
        backup does not bring them back."""
        ids = [d for d in dossier_ids if d]
        if not ids:
            return 0
        n = 0
        with self.kit.db.tx() as c:
            for d in ids:
                c.execute("DELETE FROM dossier_items WHERE dossier_id=? AND workspace_id=?", (d, workspace_id))
                n += c.execute("DELETE FROM dossiers WHERE dossier_id=? AND workspace_id=?", (d, workspace_id)).rowcount
        self._tomb({"scope": "items", "workspace_id": workspace_id, "dossier_ids": ids})
        return n

    def backup(self, dest: str) -> str:
        dest_p = Path(dest)
        dest_p.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(self.kit.db.path)
        dst = sqlite3.connect(str(dest_p / "toolkit.sqlite3"))
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        if (dest_p / "blobs").exists():
            shutil.rmtree(dest_p / "blobs")
        shutil.copytree(self.kit.blobs.root, dest_p / "blobs")
        # the tombstone log goes with the backup (an empty log when nothing was deleted yet); a home that has made a
        # backup always keeps a log, so a later restore here is never mistaken for a fresh home
        self.log.touch(exist_ok=True)
        (dest_p / "tombstones.log").write_text("".join(ln + "\n" for ln in _log_lines(self.log)), encoding="utf-8")
        return str(dest_p)

    def restore(self, src: str, tombstones: str | Path | Iterable[str | Path] = (), newest: bool = False) -> dict[str, Any]:
        """Restore a backup, then re-apply every known deletion. `tombstones`: extra tombstone logs or backup folders
        (for example the newest backup) whose deletions must also hold."""
        src_p = Path(src)
        extra = [tombstones] if isinstance(tombstones, (str, Path)) else list(tombstones or ())
        if not self.log.is_file() and not extra and not newest:
            raise RestoreRefused("this home has no tombstone log: pass the newest backup or the old home's tombstones.log as "
                                 "tombstones, or newest=True if this is the newest backup, so deleted data cannot come back")
        sources = [self.log, src_p / "tombstones.log"]
        for t in extra:
            tp = Path(t)
            sources.append(tp / "tombstones.log" if tp.is_dir() else tp)
        if not any(p.is_file() for p in sources):
            raise RestoreRefused("no tombstone log in this home, in the backup or given: restoring could bring deleted data back; "
                                 "pass the newest backup or the old home's tombstones.log")
        merged, seen = [], set()
        for p in sources:
            for ln in _log_lines(p):
                if ln not in seen:
                    seen.add(ln)
                    merged.append(ln)
        self.kit.db.close()
        shutil.copyfile(src_p / "toolkit.sqlite3", self.kit.db.path)
        for suffix in ("-wal", "-shm"):
            Path(self.kit.db.path + suffix).unlink(missing_ok=True)
        shutil.rmtree(self.kit.blobs.root, ignore_errors=True)
        shutil.copytree(src_p / "blobs", self.kit.blobs.root)
        self.log.write_text("".join(ln + "\n" for ln in merged), encoding="utf-8")
        reapplied = self.reapply()
        return {"restored_from": str(src_p), "tombstones_reapplied": reapplied}

    def reapply(self) -> int:
        if not self.log.exists():
            return 0
        n = 0
        for line in self.log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            e = json.loads(line)
            if e["scope"] == "workspace":
                db = self.kit.db
                with db.tx() as c:
                    delete_workspace_rows(c, e["workspace_id"])
                    self._product_exits(c, e["workspace_id"])
                    c.execute("DELETE FROM workspaces WHERE workspace_id=?", (e["workspace_id"],))
                self.kit.blobs.purge_workspace(e["workspace_id"])
                self.kit.index_drop(e["workspace_id"])
            else:
                ws = e["workspace_id"]
                for b in e.get("blob_ids", []):
                    p = Path(self.kit.blobs.root) / ws / b
                    p.unlink(missing_ok=True)
                with self.kit.db.tx() as c:
                    for b in e.get("blob_ids", []):
                        c.execute("DELETE FROM blobs WHERE blob_id=? AND workspace_id=?", (b, ws))
                    self._delete_items(c, ws, e)
            n += 1
        return n
