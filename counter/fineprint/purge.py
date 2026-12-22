"""Fine Print purge: one action deletes a document and everything derived from it.

Finds what is stored for a document (blobs, results, records, links to a subscription record with their notice
proofs, hand-offs, purchase folders), deletes it through the lifecycle so the deletion is tombstoned, and counts
what is left. Links the user chose to keep are listed, and a later purge of the same document removes them.
"""
from __future__ import annotations

import json
import sqlite3

from ..core.db import Database
from ..core.kit import Context, InputError
from . import store

NAME = store.NAME


def _doc_result_ids(ctx: Context, ref: str) -> list:
    like = f"%{ref}%"
    rows = ctx.db.query("SELECT result_id FROM results WHERE workspace_id=? AND product=? AND (input_json LIKE ? OR body_json LIKE ?)",
                        (ctx.workspace_id, NAME, like, like))
    return [r["result_id"] for r in rows]


LINKED_KINDS = ("subscription_link", "notice_proof")
LINK_CONTRACT_FIELDS = ("document_ref", "document_version", "contract_version_kept", "document_title", "notice_method",
                        "cancel_notice_days", "notice_proofs")


def _linked(ctx: Context, ref: str) -> list:
    """Records linking this contract to a subscription record, with the notice-proof files they hold."""
    rows = ctx.db.query("SELECT record_id, kind, body_json FROM records WHERE workspace_id=? AND product=? AND kind IN (?, ?) "
                        "AND (dedup_key LIKE ? OR body_json LIKE ?)", (ctx.workspace_id, NAME, *LINKED_KINDS, f"link:{ref}:%", f"%{ref}%"))
    out = []
    for r in rows:
        body = json.loads(r["body_json"])
        proofs = [p["blob_id"] for p in body.get("notice_proofs", []) if p.get("blob_id")]
        if body.get("blob_id"):
            proofs.append(body["blob_id"])
        out.append({"record_id": r["record_id"], "kind": r["kind"], "subscription_record_id": body.get("subscription_record_id"),
                    "handoff_id": body.get("handoff_id"), "dossier_id": body.get("dossier_id"), "notice_proof_blobs": proofs,
                    "contract_fields": sorted(k for k in LINK_CONTRACT_FIELDS if body.get(k) not in (None, "", []))})
    return out


def _purge_targets(ctx: Context, ref: str, body: dict | None, linked: list) -> dict:
    """Everything stored for one document: its blobs, results, records, and the links, proofs, hand-offs and folders beside them."""
    ws = ctx.workspace_id
    blob_ids = [v["original_blob"] for v in body["versions"]] if body else []
    result_ids = _doc_result_ids(ctx, ref)
    rec_rows = ctx.db.query("SELECT record_id, kind FROM records WHERE workspace_id=? AND product=? AND (dedup_key LIKE ? OR body_json LIKE ?)",
                            (ws, NAME, f"{ref}%", f"%{ref}%"))
    linked_ids = {x["record_id"] for x in linked}
    record_ids = [r["record_id"] for r in rec_rows if r["record_id"] not in linked_ids and r["kind"] not in LINKED_KINDS]
    proof_blobs = [b for x in linked for b in x["notice_proof_blobs"]]
    handoff_ids = [x["handoff_id"] for x in linked if x["handoff_id"]]
    q = ",".join("?" * len(result_ids)) or "''"
    hq = ",".join("?" * len(handoff_ids)) or "''"
    dossier_ids = sorted({r["dossier_id"] for r in ctx.db.query(
        f"SELECT dossier_id FROM handoffs WHERE workspace_id=? AND dossier_id IS NOT NULL AND (from_result IN ({q}) OR handoff_id IN ({hq}))",
        (ws, *result_ids, *handoff_ids))} | {x["dossier_id"] for x in linked if x["dossier_id"]})
    return {"blob_ids": blob_ids, "result_ids": result_ids, "record_ids": record_ids, "linked_ids": linked_ids,
            "proof_blobs": proof_blobs, "handoff_ids": handoff_ids, "dossier_ids": dossier_ids}


def _keep_folder_on_link(c: sqlite3.Connection, ws: str, x: dict) -> None:
    """Copy the purchase folder id from a link's hand-off row onto the kept link record."""
    h = c.execute("SELECT dossier_id FROM handoffs WHERE handoff_id=? AND workspace_id=?", (x["handoff_id"], ws)).fetchone()
    if h and h["dossier_id"]:
        row = c.execute("SELECT body_json FROM records WHERE record_id=?", (x["record_id"],)).fetchone()
        b2 = json.loads(row["body_json"])
        b2["dossier_id"] = h["dossier_id"]
        c.execute("UPDATE records SET body_json=? WHERE record_id=?", (json.dumps(b2, sort_keys=True), x["record_id"]))


def _counts_before_purge(ctx: Context, ref: str, refs: list, result_ids: list, gone_handoffs: list) -> dict:
    """Counted before deleting; the deletion itself goes through the lifecycle (tombstoned)."""
    ws = ctx.workspace_id
    q = ",".join("?" * len(result_ids)) or "''"
    extra = {}
    with ctx.db.tx() as c:
        extra["search_index"] = c.execute(f"SELECT COUNT(*) FROM search_index WHERE workspace_id=? AND result_id IN ({q})", (ws, *result_ids)).fetchone()[0]
        extra["reminders"] = c.execute(f"SELECT COUNT(*) FROM reminders WHERE workspace_id=? AND result_id IN ({q})", (ws, *result_ids)).fetchone()[0]
        qh = ",".join("?" * len(gone_handoffs)) or "''"
        extra["handoffs"] = c.execute(f"SELECT COUNT(*) FROM handoffs WHERE workspace_id=? AND (from_result IN ({q}) OR handoff_id IN ({qh}))",
                                      (ws, *result_ids, *gone_handoffs)).fetchone()[0]
        extra["todos"] = c.execute(f"SELECT COUNT(*) FROM todos WHERE workspace_id=? AND (result_id IN ({q}) OR dedup_key LIKE ? OR action_link LIKE ?)",
                                   (ws, *result_ids, f"%{ref}%", f"%{ref}%")).fetchone()[0]
        extra["idempotency"] = c.execute("SELECT COUNT(*) FROM idempotency WHERE workspace_id=? AND response_json LIKE ?", (ws, f"%{ref}%")).fetchone()[0]
        extra["events"] = sum(c.execute("SELECT COUNT(*) FROM events WHERE workspace_id=? AND payload_json LIKE ?", (ws, f"%{n}%")).fetchone()[0]
                              for n in [*refs, *result_ids])
    return extra


def _kept_links(linked: list, dossier_ids: list, remaining: dict) -> list:
    """The link records the user chose to keep, with what each still holds."""
    kept = []
    for x in linked:
        kept.append({"record_id": x["record_id"], "kind": x["kind"], "contract_fields": x["contract_fields"],
                     "notice_proof_files": x["notice_proof_blobs"], "purchase_folders": [d for d in dossier_ids if remaining["dossiers"]],
                     "why": "You chose to keep the link to your subscription record. It still holds these fields copied from this "
                            "contract and the notice-proof files you added. Purge this document again to delete them."})
    return kept


def _not_from_contract(ctx: Context, linked: list) -> list:
    """Subscription records the user imported: they were never taken from the contract, so a purge leaves them."""
    not_contract = []
    for sid in sorted({x["subscription_record_id"] for x in linked if x["subscription_record_id"]}):
        if ctx.db.one("SELECT 1 FROM records WHERE record_id=? AND workspace_id=?", (sid, ctx.workspace_id)):
            not_contract.append({"record_id": sid, "kind": "subscription_record",
                                 "why": "Imported by you from the subscription record format, not taken from this contract; delete it from "
                                        "the subscription record itself if you no longer want it."})
    return not_contract


def _purge_report(ref: str, keep_linked: bool, t: dict, blobs_deleted: int, extra: dict, kept: list, not_contract: list, remaining: dict) -> dict:
    complete = all(v == 0 for v in remaining.values())
    if complete:
        note = "Deleted everything taken from this contract, including links and notice proofs."
    else:
        note = "Deleted the contract and its results. Kept, as you chose: " + ", ".join(
            f"{k['kind']} {k['record_id']} ({len(k['notice_proof_files'])} notice-proof file(s))" for k in kept) + ". Purge again to delete them."
    return {"document_ref": ref, "deleted": {"blobs": blobs_deleted, "results": len(t["result_ids"]), "records": len(t["record_ids"]),
                                             "linked_records": 0 if keep_linked else len(t["linked_ids"]),
                                             "notice_proof_files": 0 if keep_linked else len(t["proof_blobs"]), **extra},
            "kept_linked_records": kept, "kept_not_from_contract": not_contract, "remaining_traces": remaining, "complete": complete,
            "summary": note,
            "note": "Deleted from this workspace. The deletion is also written to the tombstone log so a restored backup does not bring it back."}


def h_purge(ctx: Context, payload: dict) -> dict:
    """One action removes the original and every derived snippet: blobs, results, evidence, cache, index, links, notice proofs.
    keep_linked: true keeps the subscription link records and their notice-proof files; they are then listed, counted in
    remaining_traces, and complete stays false until a later purge of the same document_ref removes them."""
    if payload.get("confirm") != "purge":
        raise InputError("send confirm: 'purge' to delete this document and everything derived from it")
    ref = payload["document_ref"]
    keep_linked = bool(payload.get("keep_linked")) and not payload.get("include_linked")
    ws = ctx.workspace_id
    try:
        body = store.load_record(ctx, ref)["body"]
    except PermissionError:
        body = None
    linked = _linked(ctx, ref)
    if body is None and not linked:
        raise PermissionError("no such document in this workspace")
    t = _purge_targets(ctx, ref, body, linked)
    if keep_linked:
        with ctx.db.tx() as c:   # the hand-off rows go with the results; keep the folder id on the kept link for a later purge
            for x in linked:
                if not x["dossier_id"] and x["handoff_id"]:
                    _keep_folder_on_link(c, ws, x)
    else:
        t["record_ids"] += sorted(t["linked_ids"])
        t["blob_ids"] += t["proof_blobs"]
    gone_handoffs = [] if keep_linked else list(t["handoff_ids"])
    refs = [ref, *([] if keep_linked else sorted(t["linked_ids"]))]
    extra = _counts_before_purge(ctx, ref, refs, t["result_ids"], gone_handoffs)
    report = ctx.kit.lifecycle.purge_items(ws, blob_ids=t["blob_ids"], result_ids=t["result_ids"], record_ids=t["record_ids"],
                                           handoff_ids=gone_handoffs, refs=refs, drop_reminders=True)
    # a purchase folder made for this contract's link, now empty: its title came from the contract
    empty_folders = [] if keep_linked else [d for d in t["dossier_ids"]
                                            if ctx.db.one("SELECT 1 FROM dossier_items WHERE dossier_id=? AND workspace_id=?", (d, ws)) is None]
    # deleted through the lifecycle so the deletion is tombstoned and a restored backup does not bring the folder back
    extra["dossiers"] = ctx.kit.lifecycle.forget_dossiers(ws, empty_folders)
    remaining = remaining_traces(ctx.db, ws, ref, t["result_ids"], t["blob_ids"], t["proof_blobs"], t["dossier_ids"])
    kept = _kept_links(linked, t["dossier_ids"], remaining) if keep_linked else []
    return _purge_report(ref, keep_linked, t, len(report["blobs"]), extra, kept, _not_from_contract(ctx, linked), remaining)


def remaining_traces(db: Database, ws: str, ref: str, result_ids: list, blob_ids: list, proof_blobs: list | tuple = (),
                     dossier_ids: list | tuple = ()) -> dict:
    like = f"%{ref}%"
    q = ",".join("?" * len(result_ids)) or "''"
    allb = list(blob_ids) + [b for b in proof_blobs if b not in blob_ids]
    qb = ",".join("?" * len(allb)) or "''"
    qp = ",".join("?" * len(proof_blobs)) or "''"
    qd = ",".join("?" * len(dossier_ids)) or "''"
    return {
        "blobs": db.one(f"SELECT COUNT(*) n FROM blobs WHERE workspace_id=? AND (blob_id IN ({qb}) OR derived_from IN ({qb})) AND blob_id NOT IN ({qp})",
                        (ws, *allb, *allb, *proof_blobs))["n"],
        "results": db.one(f"SELECT COUNT(*) n FROM results WHERE workspace_id=? AND (result_id IN ({q}) OR body_json LIKE ? OR input_json LIKE ?)", (ws, *result_ids, like, like))["n"],
        "evidence": db.one(f"SELECT COUNT(*) n FROM evidence WHERE workspace_id=? AND (result_id IN ({q}) OR body_json LIKE ?)", (ws, *result_ids, like))["n"],
        "search_index": db.one(f"SELECT COUNT(*) n FROM search_index WHERE workspace_id=? AND result_id IN ({q})", (ws, *result_ids))["n"],
        "records": db.one("SELECT COUNT(*) n FROM records WHERE workspace_id=? AND product=? AND kind NOT IN ('subscription_link','notice_proof') AND (dedup_key LIKE ? OR body_json LIKE ?)",
                          (ws, NAME, f"{ref}%", like))["n"],
        "linked_records": db.one("SELECT COUNT(*) n FROM records WHERE workspace_id=? AND product=? AND kind IN ('subscription_link','notice_proof') AND (dedup_key LIKE ? OR body_json LIKE ?)",
                                 (ws, NAME, f"link:{ref}:%", like))["n"],
        "notice_proof_files": db.one(f"SELECT COUNT(*) n FROM blobs WHERE workspace_id=? AND blob_id IN ({qp})", (ws, *proof_blobs))["n"],
        "dossiers": db.one(f"SELECT COUNT(*) n FROM dossiers d WHERE d.workspace_id=? AND d.dossier_id IN ({qd}) AND NOT EXISTS "
                           f"(SELECT 1 FROM dossier_items i WHERE i.dossier_id=d.dossier_id)", (ws, *dossier_ids))["n"],
        "todos": db.one("SELECT COUNT(*) n FROM todos WHERE workspace_id=? AND (dedup_key LIKE ? OR action_link LIKE ?)", (ws, f"fp:{ref}%", like))["n"],
    }
