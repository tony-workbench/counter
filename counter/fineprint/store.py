"""Private document storage for Fine Print: the text you pasted and its page text layers in core.blobs.

Each document has one record (kind "document") listing its versions. The first upload's bundle is the root blob;
later uploads (for example a missing page) and every page text layer are stored as blobs derived from it, so
deleting the root deletes everything derived from the document (core.blobs delete cascade).
"""
from __future__ import annotations

import base64
import json
import re

from ..core.ids import digest, new_id, now_iso
from ..core.db import RECORD_COLUMNS
from ..core.kit import Context, InputError
from . import textdoc

PAGE_BREAK = re.compile(r"^[ \t]*-{3,}[ \t]*page[ \t]*break[ \t]*-{3,}[ \t]*$", re.I | re.M)   # a line you type between pages

MAX_PAGES = 500
NAME = "fineprint"
KIND = "document"


def _page_inputs(payload: dict) -> list:
    """Normalize what the user sent into page entries: text or missing. Images are not read."""
    pages = payload.get("pages")
    if pages is None and payload.get("file_base64"):
        try:
            data = base64.b64decode(payload["file_base64"], validate=True)
        except (ValueError, TypeError):     # binascii.Error is a ValueError; a value that is not text is a TypeError
            raise InputError("file data is not valid base64") from None
        name = (payload.get("filename") or "").lower()
        if data.startswith((b"\x89PNG", b"\xff\xd8", b"%PDF")) or name.endswith((".png", ".jpg", ".jpeg", ".pdf")):
            raise InputError("Fine Print reads text only: copy the contract's text and paste it")
        text = data.decode("utf-8", "replace")
        if name.endswith((".md", ".html", ".htm")):
            text = textdoc.plain_text_from_markup(text)
        payload = {**payload, "text": text}
    if payload.get("text") is not None and not isinstance(payload["text"], str):
        raise InputError("the contract text must be text")
    if pages is None and payload.get("text"):
        text = PAGE_BREAK.sub("\f", payload["text"])
        if "\f" in text:
            pages = [{"page": i + 1, "kind": "text", "text": t.strip("\n")} for i, t in enumerate(text.split("\f"))]
        else:
            pages = textdoc.paginate(text, int(payload.get("chars_per_page") or 3000))
    if not pages:
        raise InputError("paste the contract text")
    if not isinstance(pages, list):
        raise InputError("pages must be a list of pages")
    if len(pages) > MAX_PAGES:
        raise InputError(f"at most {MAX_PAGES} pages per upload")
    out = []
    for i, p in enumerate(pages):
        if not isinstance(p, dict):
            raise InputError("each page must be an object")
        try:
            n = int(p.get("page") or i + 1)
        except (TypeError, ValueError):
            raise InputError("page numbers must be whole numbers") from None
        if not isinstance(p.get("text") or "", str):
            raise InputError(f"page {n}: the text must be text")
        kind = p.get("kind") or ("text" if p.get("text") else "missing")
        if kind == "scan" or p.get("png_base64"):
            raise InputError(f"page {n}: Fine Print reads text only; paste the text of this page")
        if kind not in ("text", "missing"):
            raise InputError("page kind must be text or missing")
        out.append({"page": n, "kind": kind, "text": p.get("text") or "", "note": p.get("note", "")})
    nums = [p["page"] for p in out]
    if len(set(nums)) != len(nums):
        raise InputError("two pages have the same number")
    return out, payload


def _read(page: dict) -> dict:
    return {"text": page["text"], "read": page["kind"] == "text" and bool(page["text"].strip()), "note": page.get("note", "")}


def register(ctx: Context, payload: dict) -> dict:
    """Store a new document, or a new version of an existing one with added or replaced pages."""
    pages, payload = _page_inputs(payload)
    ws = ctx.workspace_id
    existing = None
    if payload.get("document_ref"):
        existing = load_record(ctx, payload["document_ref"])
    if existing is None and not any(_read(p)["read"] for p in pages):
        raise InputError("paste the contract text")   # blank text or only page breaks: nothing to read yet
    bundle = json.dumps({"title": payload.get("title"), "pages": pages, "uploaded_at": now_iso()}, sort_keys=True).encode()
    root = existing["body"]["versions"][0]["original_blob"] if existing else None
    orig = ctx.blobs.put(ctx.db, ws, bundle, (payload.get("title") or "document")[:80] + ".bundle.json", "application/json", derived_from=root)
    prev_pages = {p["page"]: p for p in existing["body"]["versions"][-1]["pages"]} if existing else {}
    new_pages = dict(prev_pages)
    for p in pages:
        r = _read(p)
        text_blob = None
        if r["read"]:
            text_blob = ctx.blobs.put(ctx.db, ws, r["text"].encode("utf-8"), f"page-{p['page']}.txt", "text/plain", derived_from=orig)
        new_pages[p["page"]] = {"page": p["page"], "kind": p["kind"], "read": r["read"], "chars": len(r["text"]),
                                "note": r["note"], "text_blob": text_blob, "digest": digest(r["text"]) if r["read"] else None}
    total = payload.get("total_pages")
    if total:
        for n in range(1, int(total) + 1):
            new_pages.setdefault(n, {"page": n, "kind": "missing", "read": False, "chars": 0,
                                     "note": "not supplied", "text_blob": None, "digest": None})
    plist = [new_pages[k] for k in sorted(new_pages)]
    if plist:
        for n in range(1, max(p["page"] for p in plist) + 1):
            if n not in new_pages:
                plist.append({"page": n, "kind": "missing", "read": False, "chars": 0, "note": "not supplied",
                              "text_blob": None, "digest": None})
        plist.sort(key=lambda p: p["page"])
    vdigest = digest([p["digest"] for p in plist])
    ref = existing["body"]["document_ref"] if existing else new_id("doc")
    version = {"version": (len(existing["body"]["versions"]) + 1) if existing else 1, "label": payload.get("version_label") or "",
               "digest": vdigest, "created_at": now_iso(), "pages": plist, "original_blob": orig}
    body = existing["body"] if existing else {"document_ref": ref, "title": (payload.get("title") or "Untitled document")[:160],
                                              "doc_type": payload.get("doc_type") or "contract", "permitted_use": "user_private",
                                              "versions": []}
    body["versions"].append(version)
    with ctx.db.tx() as c:
        rid, _ = ctx.save_record(c, KIND, body, dedup_key=ref)
    return view(body, rid)


def view(body: dict, record_id: str | None = None) -> dict:
    v = body["versions"][-1]
    reg = [{k: p[k] for k in ("page", "kind", "read", "chars", "note")} for p in v["pages"]]
    return {"document_ref": body["document_ref"], "record_id": record_id, "title": body["title"], "version": v["version"],
            "version_id": f"{body['document_ref']}@v{v['version']}", "version_digest": v["digest"], "page_count": len(reg),
            "page_register": reg, "unread_pages": [p["page"] for p in reg if not p["read"]], "doc_type": body.get("doc_type"),
            "versions": len(body["versions"]), "created_at": body["versions"][0]["created_at"], "updated_at": v["created_at"]}


def load_record(ctx: Context, ref: str) -> dict:
    row = ctx.db.one(f"SELECT {RECORD_COLUMNS} FROM records WHERE workspace_id=? AND product=? AND kind=? AND dedup_key=?",
                     (ctx.workspace_id, ctx.product.name, KIND, ref))
    if row is None:
        raise PermissionError("no such document in this workspace")
    return {**dict(row), "body": json.loads(row["body_json"])}


def load_doc(ctx: Context, ref: str, version: int | None = None, text_overrides: dict | None = None) -> tuple:
    """(record, version entry, textdoc.Doc). text_overrides: {page: corrected text} from a user correction."""
    rec = load_record(ctx, ref)
    versions = rec["body"]["versions"]
    v = versions[-1] if not version else next((x for x in versions if x["version"] == int(version)), None)
    if v is None:
        raise InputError(f"document {ref} has no version {version}")
    pages = []
    for p in v["pages"]:
        text = ""
        if p.get("text_blob"):
            text = ctx.blobs.get(ctx.db, ctx.workspace_id, p["text_blob"]).decode("utf-8")
        over = (text_overrides or {}).get(str(p["page"])) if text_overrides else None
        if over is not None:
            pages.append({"page": p["page"], "kind": p["kind"], "text": over, "read": bool(over.strip()), "note": "text corrected by you"})
        else:
            pages.append({"page": p["page"], "kind": p["kind"], "text": text, "read": p["read"], "note": p["note"]})
    return rec, v, textdoc.build(pages)
