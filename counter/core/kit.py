"""The toolkit runtime: one modular service with a boundary around each tool.

Every channel (HTTP, the chat interface, the SDK, the Skill scripts) calls Toolkit.call(), which is
the gateway: workspace token, permission, purpose, input check, switch check and duplicate requests.
Products return a Result; the toolkit stores it, its evidence, its sources and its events in one
transaction.

Reads (result, results, search, todos, dossier views) check access twice: an ordinary check that refuses another
workspace's rows with 403 (never pausing anything), and a defensive check right before a row leaves the gateway. If
that second check ever sees a row of another workspace, the
`cross_workspace_read` stop condition pauses the product's capability (core/controls.py) and the read is refused.
"""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import controls, dossier, ledger, outbound, outbox, reminders, workspaces
from .blobs import BlobStore
from .controls import Paused
from .db import RECORD_COLUMNS, RESULT_VIEW_COLUMNS, Database, data_home
from .envelope import Result
from .ids import digest, new_id, now_iso
from .lifecycle import Lifecycle
from .model import ModelMalformed, ModelTimeout


class InputError(ValueError):
    """Bad or incomplete input. HTTP 400."""


class Conflict(RuntimeError):
    """Idempotency key reused with a different request. HTTP 409."""


class CrossWorkspaceRead(PermissionError):
    """A row of another workspace reached the egress check. The capability is paused. HTTP 403."""


# General caps on every payload, whatever the endpoint: the longest text (room for a base64 photo or sound file, which
# each tool then measures itself), how deep objects and lists may nest, and how long a name may be.
MAX_STRING = 48_000_000
MAX_DEPTH = 32
MAX_NAME = 200


@dataclass(frozen=True)
class Field:
    """What one input may be: its type and its upper bound. Built with text(), whole(), boolean(), items(), obj()."""
    kind: str                   # "text" | "whole" | "number" | "boolean" | "list" | "object"
    most: int | None = None     # text: characters; whole, number: largest value; list: items
    least: int | None = None    # whole, number: smallest value

    def problem(self, value: Any) -> str | None:
        """None when `value` fits, else what it must be."""
        if self.kind == "text":
            return None if isinstance(value, str) and len(value) <= self.most else f"text of at most {self.most} characters"
        if self.kind == "whole":
            ok = isinstance(value, int) and not isinstance(value, bool) and self.least <= value <= self.most
            return None if ok else f"a whole number from {self.least} to {self.most}"
        if self.kind == "number":
            ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and self.least <= value <= self.most
            return None if ok else f"a number from {self.least} to {self.most}"
        if self.kind == "boolean":
            return None if value is True or value is False else "true or false"
        if self.kind == "list":
            return None if isinstance(value, list) and len(value) <= self.most else f"a list of at most {self.most} items"
        return None if isinstance(value, dict) else "an object"


def text(most: int = 2000) -> Field:
    return Field("text", most)


def whole(least: int = 0, most: int = 10 ** 9) -> Field:
    return Field("whole", most, least)


def number(least: int = 0, most: int = 10 ** 9) -> Field:
    return Field("number", most, least)


def boolean() -> Field:
    return Field("boolean")


def items(most: int = 200) -> Field:
    return Field("list", most)


def obj() -> Field:
    return Field("object")


def check_general(value: Any, name: str = "the payload", depth: int = 0) -> None:
    """The caps every payload meets. InputError names the top-level field the trouble is in."""
    if isinstance(value, str):
        if len(value) > MAX_STRING:
            raise InputError(f"{name}: text is longer than {MAX_STRING} characters")
        return
    if not isinstance(value, (dict, list)):
        return
    if depth >= MAX_DEPTH:
        raise InputError(f"{name}: nested more than {MAX_DEPTH} levels deep")
    if isinstance(value, list):
        for v in value:
            check_general(v, name, depth + 1)
        return
    for k, v in value.items():
        if not isinstance(k, str) or len(k) > MAX_NAME:
            raise InputError(f"{name}: a name is not text or is longer than {MAX_NAME} characters")
        check_general(v, k if depth == 0 else name, depth + 1)


def check_fields(fields: dict | None, payload: dict) -> None:
    """Check a payload against an endpoint's field spec ({name: Field, or a tuple of Fields when more than one type is
    taken}). A field that is left out or null is not checked here (`required` says which must be there); a field the
    spec does not name gets the general caps only. InputError names the field."""
    for name, spec in (fields or {}).items():
        value = payload.get(name)
        if value is None:
            continue
        options = spec if isinstance(spec, tuple) else (spec,)
        problems = [f.problem(value) for f in options]
        if all(problems):
            raise InputError(f"{name} must be {', or '.join(problems)}")


@dataclass
class Endpoint:
    method: str
    path: str
    handler: Callable
    purpose: str
    required: tuple = ()
    public_doc: str = ""
    returns_result: bool = True
    fields: dict = field(default_factory=dict)      # {name: Field | (Field, ...)}: type and upper bound, checked in Toolkit.call


@dataclass
class Product:
    name: str
    title: str
    rule_version: str
    endpoints: list = field(default_factory=list)
    setup: Callable | None = None
    on_superseded: Callable | None = None   # fn(ctx, conn, old_result_dict, new_result): expire approvals, adjust reminders
    event_handlers: dict = field(default_factory=dict)  # event type -> [(name, fn(db, ev))]
    on_workspace_exit: Callable | None = None   # fn(conn, workspace_id): delete what this product keeps outside the shared tables
    on_items_delete: Callable | None = None     # fn(conn, workspace_id, keys): delete rows of its own tables named by a deletion's keys
    keeps_sent_words: bool = True               # False: the outbound log keeps the size and digest of what this tool sent, not the words


class Context:
    """What a product handler sees for one call."""

    def __init__(self, kit: "Toolkit", session: dict, product: Product, endpoint: Endpoint | None) -> None:
        self.kit = kit
        self.db = kit.db
        self.blobs = kit.blobs
        self.workspace_id = session["workspace_id"]
        self.product = product
        self.endpoint = endpoint
        self.sent = []        # ids of the outbound rows this call wrote (core/outbound.py)
        self.waiting = 0      # requests of this call that wait for the person's yes (two readings of one thing wait as one)
        self.waits = []       # ids of the outbound rows that wait for that yes
        self.model = outbound.Logged(kit.model, self) if kit.model is not None else None
        self._after = []      # callbacks run inside the persist transaction: fn(conn, result)
        self._costs = []      # (kind, units)
        self.supersedes: str | None = None

    # gating
    def enabled(self, target: str) -> bool:
        return controls.enabled(self.db, target)

    def require(self, target: str) -> None:
        controls.require(self.db, target)

    def source(self, name: str) -> dict:
        return controls.source_status(self.db, name)

    def stop(self, capability: str, condition: str, detail: dict) -> dict[str, Any]:
        return controls.stop(self.db, capability, condition, {**detail, "workspace_id": self.workspace_id})

    # side effects bound to the result transaction
    def cost(self, kind: str, units: int = 1) -> None:
        self._costs.append((kind, units))

    def after(self, fn: Callable) -> None:
        self._after.append(fn)

    def emit(self, etype: str, payload: dict) -> None:
        self.after(lambda conn, res: outbox.emit(conn, self.workspace_id, etype, {**payload, "result_id": res.result_id if res else None}))

    def reminder(self, dedup_key: str, title: str, due_date: str, remind_on: str, certainty: str, link: str = "", note: str = "",
                 label: str | None = None) -> dict[str, Any]:
        """Schedule a reminder tied to the result being produced."""
        box = {}

        def _do(conn: sqlite3.Connection, res: Result) -> None:
            box.update(reminders.schedule(conn, self.workspace_id, self.product.name, res.result_id, dedup_key,
                                          title, due_date, remind_on, certainty, link, note, label))
        self.after(_do)
        return box

    def todo(self, dedup_key: str, title: str, detail: str, action_label: str, action_link: str, state: str = "today") -> None:
        self.after(lambda conn, res: reminders.upsert_todo(conn, self.workspace_id, self.product.name, dedup_key, title,
                                                           detail, action_label, action_link, state, res.result_id if res else None))

    def metric(self, name: str, value: dict) -> None:
        """Record a product metric in the result's transaction: completion, next_use, payment, refund, saving."""
        self.after(lambda conn, res: ledger.metric(conn, self.workspace_id, self.product.name, name,
                                                   {**value, **({"result_id": res.result_id} if res is not None else {})}))

    def handoff_fields(self, handoff_id: str) -> dict:
        """Fields of a hand-off the user accepted for this product (core/dossier.accepted_fields). Raises
        PermissionError when the hand-off is not in this workspace, not accepted or meant for another product.
        A result produced in this call with payload["handoff_id"] joins the hand-off's purchase record."""
        return dossier.accepted_fields(self.db, self.workspace_id, handoff_id, self.product.name)

    def records(self, kind: str) -> list[dict]:
        rows = self.db.query(f"SELECT {RECORD_COLUMNS} FROM records WHERE workspace_id=? AND product=? AND kind=? AND state='current' ORDER BY created_at",
                             (self.workspace_id, self.product.name, kind))
        return [{**dict(r), "body": json.loads(r["body_json"])} for r in rows]

    def save_record(self, conn: sqlite3.Connection, kind: str, body: dict, dedup_key: str | None = None) -> tuple[str, bool]:
        """Insert or update a record. Returns (record_id, created)."""
        if dedup_key:
            row = conn.execute("SELECT record_id, version FROM records WHERE workspace_id=? AND product=? AND kind=? AND dedup_key=?",
                               (self.workspace_id, self.product.name, kind, dedup_key)).fetchone()
            if row:
                conn.execute("UPDATE records SET body_json=?, version=version+1, updated_at=?, state='current' WHERE record_id=?",
                             (json.dumps(body, sort_keys=True, default=str), now_iso(), row["record_id"]))
                return row["record_id"], False
        rid = new_id("rec")
        conn.execute("INSERT INTO records VALUES (?,?,?,?,?,1,'current',?,?,?)",
                     (rid, self.workspace_id, self.product.name, kind, json.dumps(body, sort_keys=True, default=str),
                      now_iso(), now_iso(), dedup_key))
        return rid, True


class Toolkit:
    def __init__(self, home: str | os.PathLike | None = None, model: Any = None) -> None:
        self.home = Path(home) if home else data_home()
        self.home.mkdir(parents=True, exist_ok=True)
        self.db = Database(self.home / "toolkit.sqlite3")
        self.blobs = BlobStore(self.home / "blobs")
        self.lifecycle = Lifecycle(self)
        self.products: dict[str, Product] = {}
        self.routes: dict[tuple, tuple] = {}
        self.event_handlers: dict = {}
        self.model = model      # None: every sentence is written by the program (core/model.py)

    # registration
    def register(self, product: Product) -> Toolkit:
        self.products[product.name] = product
        for ep in product.endpoints:
            key = (ep.method.upper(), ep.path)
            if key in self.routes:
                raise ValueError(f"route {key} registered twice")
            self.routes[key] = (product, ep)
        for etype, handlers in product.event_handlers.items():
            self.event_handlers.setdefault(etype, []).extend(handlers)
        if product.setup:
            product.setup(self)
        return self

    def register_all(self) -> Toolkit:
        from importlib import import_module
        from counter import PRODUCTS, SERVICES
        for name in PRODUCTS + SERVICES:
            mod = import_module(f"counter.{name}.service")
            self.register(mod.PRODUCT)
        return self

    # sessions
    def anonymous(self) -> dict:
        """A new empty workspace and the random token that opens it."""
        return workspaces.start(self.db)

    def session(self, token: str) -> dict:
        return workspaces.resolve(self.db, token)

    # the gateway
    def call(self, token: str, method: str, path: str, payload: dict | None = None, purpose: str | None = None,
             idem_key: str | None = None) -> dict:
        if payload is not None and not isinstance(payload, dict):
            raise InputError("the payload must be a JSON object")
        payload = copy.deepcopy(payload or {})
        session = self.session(token)
        ws = session["workspace_id"]
        route = self.routes.get((method.upper(), path))
        if route is None:
            raise LookupError(f"no route {method} {path}")
        product, ep = route
        self._check_input(ep, method, path, payload, purpose)
        controls.require(self.db, f"capability:{product.name}")
        req_digest = digest({"m": method.upper(), "p": path, "b": payload})
        replayed = self._replay(ws, idem_key, req_digest)
        if replayed is not None:
            return replayed
        ctx = Context(self, session, product, ep)
        started = time.monotonic()
        try:
            res = ep.handler(ctx, payload)
        except (InputError, Paused, PermissionError, ModelTimeout, ModelMalformed, ValueError, Conflict):
            with self.db.tx() as c:
                ledger.meter(c, ws, "failure")
            raise
        out = self._persist(ctx, product, ep, payload, res) if isinstance(res, Result) else res
        if isinstance(res, Result):
            out["route"] = self._route(ctx, res, started)
        if isinstance(res, Result) or not isinstance(res, dict) or not res.get("_no_meter"):
            with self.db.tx() as c:
                ledger.meter(c, ws, "success")
                if idem_key:
                    c.execute("INSERT INTO idempotency (workspace_id, idem_key, request_digest, response_json, created_at) VALUES (?,?,?,?,?)", (ws, idem_key, req_digest, json.dumps(out, default=str), now_iso()))
        return out

    def _check_input(self, ep: Endpoint, method: str, path: str, payload: dict, purpose: str | None) -> None:
        """The checks every payload meets before its handler runs. The purpose may also come in the payload, where it
        is taken out. InputError says what is wrong."""
        purpose = purpose or payload.pop("purpose", None)
        if purpose != ep.purpose:
            raise InputError(f"purpose must be '{ep.purpose}' for {method} {path}")
        missing = [k for k in ep.required if k not in payload or payload[k] in (None, "")]
        if missing:
            raise InputError(f"missing input: {', '.join(missing)}")
        wrong = [k for k, v in payload.items() if k.endswith(("_id", "_ref")) and v is not None and not isinstance(v, str)]
        if wrong:
            raise InputError(f"must be text: {', '.join(sorted(wrong))}")
        check_general(payload)
        check_fields(ep.fields, payload)

    def _replay(self, ws: str, idem_key: str | None, req_digest: str) -> dict | None:
        """The stored reply to a request already made under this idempotency key, marked as replayed and metered as a
        replay; None when there is no key or the key is new. The same key with another request is a Conflict."""
        if not idem_key:
            return None
        row = self.db.one("SELECT request_digest, response_json FROM idempotency WHERE workspace_id=? AND idem_key=?", (ws, idem_key))
        if row is None:
            return None
        if row["request_digest"] != req_digest:
            raise Conflict("this idempotency key was used for a different request")
        with self.db.tx() as c:
            ledger.meter(c, ws, "replay")
        out = json.loads(row["response_json"])
        out["_replayed"] = True
        return out

    def _route(self, ctx: Context, res: Result, started: float) -> dict:
        """How this answer was made: by the rules alone, or with a reader whose reading the rules then checked. Every
        request the call wrote down, sent or still waiting for the person's yes, is tied to the result here; a first
        answer and a correction go through this same step."""
        rows = [*ctx.sent, *ctx.waits]
        if rows:
            with self.db.tx() as c:
                c.executemany("UPDATE outbound SET result_id=? WHERE outbound_id=? AND workspace_id=?",
                              [(res.result_id, o, ctx.workspace_id) for o in rows])
        read = 0
        if ctx.sent:    # a web look-up is a request too, but it is not a reading
            marks = ",".join("?" * len(ctx.sent))
            read = self.db.one(f"SELECT COUNT(*) n FROM outbound WHERE outbound_id IN ({marks}) AND kind<>'web'", tuple(ctx.sent))["n"]
        return {"by": "reader_checked_by_rules" if read else "rules", "requests_sent": len(ctx.sent), "web_lookups": len(ctx.sent) - read,
                "waiting_for_your_yes": ctx.waiting, "ms": int((time.monotonic() - started) * 1000)}

    def _persist(self, ctx: Context, product: Product, ep: Endpoint, payload: dict, res: Result) -> dict:
        res.supersedes = res.supersedes or ctx.supersedes
        res.finalize(payload)
        body = res.to_dict()
        with self.db.tx() as c:
            c.execute("INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,0,NULL,0,NULL,?)",
                      (res.result_id, ctx.workspace_id, product.name, res.status, res.rule_version, res.checked_at,
                       res.input_digest, json.dumps({"route": [ep.method.upper(), ep.path], "payload": payload}, default=str),
                       json.dumps(body, default=str), res.supersedes, 1 if res.solved else 0))
            body_before = json.dumps(body, sort_keys=True, default=str)
            for e in res.evidence:
                c.execute("INSERT INTO evidence VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                          (e.digest, res.result_id, ctx.workspace_id, json.dumps(e.to_dict(), default=str)))
            for name, version in res.sources:
                c.execute("INSERT INTO result_sources VALUES (?,?,?,?) ON CONFLICT DO NOTHING", (res.result_id, name, version, ctx.workspace_id))
            c.execute("INSERT INTO search_index VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                      (ctx.workspace_id, res.result_id, product.name, _index_text(body)))
            for kind, units in ctx._costs:
                ledger.record_cost(c, ctx.workspace_id, product.name, kind, units, res.result_id)
            ledger.record_cost(c, ctx.workspace_id, product.name, "storage", max(1, len(json.dumps(body, default=str)) // 1024), res.result_id)
            for fn in ctx._after:
                fn(c, res)
            if isinstance(payload.get("handoff_id"), str):
                dossier.attach_received(c, ctx.workspace_id, payload["handoff_id"], product.name, res.result_id)
            # callbacks may add to the result (e.g. revoked reminders, expired approvals): store what they added
            body = res.to_dict()
            if json.dumps(body, sort_keys=True, default=str) != body_before:
                c.execute("UPDATE results SET body_json=?, status=? WHERE result_id=?", (json.dumps(body, default=str), res.status, res.result_id))
            outbox.emit(c, ctx.workspace_id, "result.created", {"result_id": res.result_id, "product": product.name, "status": res.status})
        return body

    # corrections: a correction makes a new result; the old one goes stale
    def correct(self, token: str, result_id: str, corrections: dict, reason: str = "user correction") -> dict:
        session = self.session(token)
        if not isinstance(corrections, dict) or not corrections:
            raise InputError("corrections must be an object of field paths and new values")
        row = self.db.one("SELECT workspace_id, stale, input_json, body_json, dossier_id FROM results WHERE result_id=?", (result_id,))
        self._access(session, row)
        if row["stale"]:
            raise InputError("this result was already replaced; correct the newest one")
        stored = json.loads(row["input_json"])
        method, path = stored["route"]
        payload = copy.deepcopy(stored["payload"])
        for dotted, value in corrections.items():
            try:
                _set_path(payload, dotted, value)
            except (ValueError, IndexError, AttributeError, TypeError):
                raise InputError(f"{str(dotted)[:80]} is not a field of what was sent") from None
        product, ep = self.routes[(method, path)]
        check_general(payload)
        check_fields(ep.fields, payload)
        ctx = Context(self, session, product, ep)
        ctx.supersedes = result_id
        controls.require(self.db, f"capability:{product.name}")
        started = time.monotonic()
        new = ep.handler(ctx, payload)
        if not isinstance(new, Result):
            raise InputError("this endpoint does not produce a result to correct")
        old_body = json.loads(row["body_json"])

        def _expire(conn: sqlite3.Connection, res: Result) -> None:
            conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=?", (f"{reason}; replaced by {res.result_id}", result_id))
            revoked = reminders.revoke_for_result(conn, session["workspace_id"], result_id, f"replaced by {res.result_id}")
            res.data.setdefault("_correction", {})["revoked_reminders"] = revoked
            if product.on_superseded:
                product.on_superseded(ctx, conn, old_body, res)
            if row["dossier_id"]:
                conn.execute("UPDATE results SET dossier_id=? WHERE result_id=?", (row["dossier_id"], res.result_id))
        ctx._after.insert(0, _expire)
        new_body = self._persist(ctx, product, ep, payload, new)
        new_body["route"] = self._route(ctx, new, started)
        return {"result": new_body, "replaced": result_id, "changes": diff(old_body.get("data", {}), new_body.get("data", {})),
                "old_status": old_body.get("status"), "new_status": new_body.get("status")}

    # access checks
    def _access(self, session: dict, row: sqlite3.Row | None) -> None:
        """Ordinary check: only the session's own rows. Refuses with PermissionError (HTTP 403) and never says whether
        the row exists elsewhere; a refusal never pauses anything."""
        if row is None or row["workspace_id"] != session["workspace_id"]:
            raise PermissionError("no such result in this workspace")

    def _guard_egress(self, session: dict, workspace_id: str, product: str | None, result_id: str | None = None,
                      what: str = "result") -> None:
        """Defensive check right before a row leaves the gateway. A row of another workspace means the ordinary
        checks failed: the `cross_workspace_read` stop condition pauses the capability and the read is refused."""
        if workspace_id == session["workspace_id"]:
            return
        controls.stop(self.db, product if product in self.products else "platform", "cross_workspace_read",
                      {"what": what, "result_id": result_id, "session_workspace": session["workspace_id"], "row_workspace": workspace_id})
        raise CrossWorkspaceRead(f"blocked: a {what} of another workspace reached the output; {product or 'platform'} is paused for review")

    def _body(self, session: dict, row: sqlite3.Row) -> dict:
        self._guard_egress(session, row["workspace_id"], row["product"], row["result_id"])
        body = json.loads(row["body_json"])
        body["stale"] = bool(row["stale"])
        body["stale_reason"] = row["stale_reason"]
        body["frozen"] = bool(row["frozen"])
        body["dossier_id"] = row["dossier_id"]
        return body

    def _own_result_rows(self, workspace_id: str, product: str | None = None) -> list[sqlite3.Row]:
        q = f"SELECT {RESULT_VIEW_COLUMNS} FROM results WHERE workspace_id=?" + (" AND product=?" if product else "") + " ORDER BY checked_at, result_id"
        return self.db.query(q, (workspace_id, product) if product else (workspace_id,))

    # reading
    def result(self, token: str, result_id: str) -> dict:
        session = self.session(token)
        row = self.db.one(f"SELECT {RESULT_VIEW_COLUMNS} FROM results WHERE result_id=?", (result_id,))
        self._access(session, row)
        return self._body(session, row)

    def results(self, token: str, product: str | None = None) -> list[dict]:
        session = self.session(token)
        return [self._body(session, r) for r in self._own_result_rows(session["workspace_id"], product)]

    def todos(self, token: str) -> dict:
        return reminders.todos(self.db, self.session(token)["workspace_id"])

    def run_queue(self) -> dict:
        return outbox.run_pending(self.db, self.event_handlers)

    def index_drop(self, workspace_id: str) -> None:
        with self.db.tx() as c:
            c.execute("DELETE FROM search_index WHERE workspace_id=?", (workspace_id,))

    def search(self, token: str, text: str) -> list[dict]:
        session = self.session(token)
        ws = session["workspace_id"]
        if not isinstance(text, str):
            raise InputError("text must be a string")
        like = "%" + text.replace("%", "").replace("_", "")[:80] + "%"
        rows = [dict(r) for r in self.db.query("SELECT workspace_id, result_id, product FROM search_index WHERE workspace_id=? AND text LIKE ? "
                                                "ORDER BY result_id", (ws, like))]
        for r in rows:
            self._guard_egress(session, r["workspace_id"], r["product"], r["result_id"], what="search hit")
        return [{"result_id": r["result_id"], "product": r["product"]} for r in rows]

    # dossiers
    def new_dossier(self, token: str, title: str) -> str:
        return dossier.create(self.db, self.session(token)["workspace_id"], title)

    def attach(self, token: str, dossier_id: str, result_id: str, role: str | None = None) -> str:
        """Put one of your saved results into a purchase record. Without a role, the product's usual role is used."""
        ws = self.session(token)["workspace_id"]
        r = self.db.one("SELECT product, workspace_id FROM results WHERE result_id=?", (result_id,))
        if r is None or r["workspace_id"] != ws:
            raise PermissionError("no such result in this workspace")
        with self.db.tx() as c:
            return dossier.attach(c, ws, dossier_id, r["product"], role, result_id)

    def propose_link(self, token: str, result_id: str, to_product: str, values: dict, dossier_id: str | None = None) -> dict:
        res = self.result(token, result_id)
        return dossier.propose(self.db, self.session(token)["workspace_id"], res, to_product, values, dossier_id)

    def decide_link(self, token: str, handoff_id: str, accept: bool) -> dict:
        return dossier.decide(self.db, self.session(token)["workspace_id"], handoff_id, accept)

    def unlink(self, token: str, handoff_id: str) -> dict:
        return dossier.unlink(self.db, self.session(token)["workspace_id"], handoff_id)

    def dossiers(self, token: str) -> dict:
        return dossier.list_all(self.db, self.session(token)["workspace_id"])

    def dossier(self, token: str, dossier_id: str) -> dict:
        session = self.session(token)
        view = dossier.view(self.db, session["workspace_id"], dossier_id)
        self._guard_egress(session, view["dossier"]["workspace_id"], None, None, what="purchase record")
        for i in view["items"]:
            self._guard_egress(session, i["workspace_id"], i["product"], i["result_id"], what="purchase record item")
        for h in view["handoffs"]:
            self._guard_egress(session, h["workspace_id"], h.get("to_product"), h.get("from_result"), what="hand-off")
        return view

    def accepted_fields(self, token: str, handoff_id: str, to_product: str) -> dict:
        return dossier.accepted_fields(self.db, self.session(token)["workspace_id"], handoff_id, to_product)

    def export_handoff(self, token: str, handoff_id: str) -> dict:
        """An accepted hand-off as a file for another Counter install (core/handoff_file.py)."""
        from . import handoff_file
        return handoff_file.export(self.db, self.session(token)["workspace_id"], handoff_id)

    def import_handoff(self, token: str, doc: Any, dossier_id: str | None = None) -> dict:
        """A hand-off file from another Counter install: stored as a source record and proposed again here. With
        `dossier_id` (a purchase of this workspace) the record joins that purchase instead of a new one."""
        from counter import PRODUCTS
        from . import handoff_file
        session = self.session(token)
        if dossier_id is not None:
            self.dossier(token, dossier_id)        # must be this workspace's purchase
        return handoff_file.import_file(self.db, session["workspace_id"], doc, PRODUCTS, dossier_id)


def _index_text(body: dict) -> str:
    data = body.get("data", {})
    words = [body.get("product", ""), body.get("status", "")]
    for k in ("title", "item_title", "merchant", "merchant_name", "seller_name", "document_title", "model", "summary"):
        v = data.get(k)
        if isinstance(v, str):
            words.append(v)
    return " ".join(words)[:500]


def _set_path(obj: Any, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cur = obj
    for p in parts[:-1]:
        if isinstance(cur, list):
            cur = cur[int(p)]
        else:
            cur = cur.setdefault(p, {})
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def diff(old: Any, new: Any, prefix: str = "") -> list[dict]:
    """Flat list of changed values between two result data dicts (for "what changed")."""
    out = []
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(set(old) | set(new)):
            if k.startswith("_"):
                continue
            out += diff(old.get(k), new.get(k), f"{prefix}{k}.")
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for i, (a, b) in enumerate(zip(old, new)):
            out += diff(a, b, f"{prefix}{i}.")
    elif old != new:
        out.append({"field": prefix.rstrip("."), "before": old, "after": new})
    return out
