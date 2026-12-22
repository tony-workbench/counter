"""HTTP service: every part's interface, the shared platform endpoints and the web app.

Run: python3 -m counter serve [--port 8765]. Stdlib only. Every channel goes through Toolkit.call (the gateway).
Headers: Authorization: Bearer <token>; X-Purpose: <purpose> (or "purpose" in the body); Idempotency-Key: <key>.
"""
from __future__ import annotations

import collections
import json
import mimetypes
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qs, urlparse

from . import PRODUCTS, chat, config, router
from .core import controls, db as core_db, ledger, log, outbound
from .core.ids import new_id, now_iso
from .core.controls import Paused
from .core.dossier import HandoffError
from .core.handoff_file import HandoffFileError
from .core.kit import Conflict, InputError, Toolkit, boolean, check_fields, check_general, items, obj, text, whole
from .core.ledger import SavingError
from .core.model import ModelMalformed, ModelTimeout, Reader
from .core.money import MoneyError
from .core.reminders import ReminderError
from .core.workspaces import AuthError
from .agents.buyer import BuyerAgent
from .agents.shop import ShopAgent
from .deal.thread import DealError
from .haggle.engine import RuleError

SITE = Path(__file__).resolve().parent.parent / "site"
EVIDENCE = Path(__file__).resolve().parent.parent / "evidence"
MAX_BODY = 12 * 1024 * 1024

LOOPBACK = ("127.0.0.1", "localhost", "::1")
SAFE_MESSAGE = "unexpected error; your draft is kept in this browser"

# Every route that answers without a workspace token. Any other route, known or not, answers 401 without one
# (Platform.respond checks the token before it looks the route up; tests/test_public_routes.py tries each of them).
PUBLIC = frozenset({
    ("GET", "/health"),             # is the server up
    ("GET", "/status"),             # versions, switches and data sources: nothing of any workspace
    ("GET", "/reader"),             # is a reader switched on for this server
    ("GET", "/evidence/purchase"),  # the published measurement files
    ("POST", "/route"),             # which tool a pasted text is for; a caller's own stores are used only with a token
    ("POST", "/session/anonymous"), # where a token comes from; rate-limited
})
ANONYMOUS_PER_MINUTE = 30


class TooMany(RuntimeError):
    """More requests than a rate limit lets through. HTTP 429."""


class RemoteReaderRefused(RuntimeError):
    """A reader is on and the server would listen beyond this computer without the operator saying so."""


# Error classes written on purpose, with words meant for the caller: only these carry their own text. Anything else
# (a bug, a library's error) gets SAFE_MESSAGE, because its text can hold what a person typed or a path on this disk.
OWN_WORDS_400 = (InputError, outbound.BadAnswer, HandoffError, HandoffFileError, MoneyError, SavingError, ReminderError, DealError, RuleError)
ERRORS = [(OWN_WORDS_400, 400, "input_error"), (AuthError, 401, "auth_error"),
          (PermissionError, 403, "forbidden"), (LookupError, 404, "not_found"), (Conflict, 409, "conflict"),
          (TooMany, 429, "rate_limited"),
          (Paused, 503, "paused"), (ModelTimeout, 504, "model_timeout"), (ModelMalformed, 502, "model_malformed")]


def _deliberate(exc: Exception) -> bool:
    """Raised by this program for the caller to read, not by Python or the operating system on its own."""
    if isinstance(exc, PermissionError):
        return exc.errno is None                # a file the system refused to open has an errno; a refusal written here has none
    if isinstance(exc, LookupError):
        return type(exc) is LookupError         # a KeyError or IndexError is a bug, not "no such thing"
    return True


def error_body(exc: Exception) -> tuple[int, dict]:
    for cls, code, kind in ERRORS:
        if isinstance(exc, cls) and _deliberate(exc):
            body = {"error": kind, "message": str(exc)}
            if isinstance(exc, Paused):
                body.update(target=exc.target, reason=exc.reason)
            return code, body
    return 500, {"error": "internal", "message": SAFE_MESSAGE}


class RateLimit:
    """At most `limit` passes in any `seconds`, counted for the whole server."""

    def __init__(self, limit: int, seconds: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit, self.seconds, self.clock = limit, seconds, clock
        self._times, self._lock = collections.deque(), threading.Lock()

    def check(self, what: str) -> None:
        with self._lock:
            t = self.clock()
            while self._times and t - self._times[0] >= self.seconds:
                self._times.popleft()
            if len(self._times) >= self.limit:
                raise TooMany(f"too many {what} in a minute; wait and try again")
            self._times.append(t)


# What each platform and agent route takes in its body: type and upper bound per field, checked once before the route
# runs (the same check Toolkit.call makes for a tool's endpoint). A field left out of a spec gets the general caps only.
_ID = text(200)
_MAY_SEND = text(40)
BODY_FIELDS = {
    "/route": {"text": text(200_000), "filename": text(400)},
    "/dossiers": {"title": text(200)},
    "/handoffs/import": {"file": (obj(), text(400_000)), "dossier_id": _ID},
    "/links/propose": {"result_id": _ID, "to_product": text(40), "values": obj(), "dossier_id": _ID},
    "/search": {"text": text(2000)},
    "/chat": {"type": text(40), "call": text(400), "purpose": text(80), "payload": obj(),
              "result_id": _ID, "corrections": obj(), "text": text(200_000), "filename": text(400), "idempotency_key": text(200)},
    "/outbound/ask-first": {"on": boolean()},
    "/outbound/decide": {"outbound_id": _ID, "yes": boolean()},
    "/me/delete": {"confirm": text(40)},
    "/support": {"topic": text(40), "message": text(20_000), "result_id": _ID},
    "/agents/buyer/step": {"deal_id": _ID, "purchase_order": obj(), "may_send": _MAY_SEND, "want": (text(20_000), items(200))},
    "/agents/buyer/approve": {"deal_id": _ID, "evaluation_id": _ID, "confirm": boolean()},
    "/agents/buyer/send": {"deal_id": _ID, "draft": obj()},
    "/agents/buyer/pick": {"deal_id": _ID, "slot_ref": text(400), "note": text(2000)},
    "/agents/buyer/return": {"deal_id": _ID, "item": text(400), "reason": text(2000)},
    "/agents/buyer/claims": {"deal_id": _ID, "seq": whole(0, 10 ** 9), "sources": items(200)},
    "/agents/buyer/split": {"deal_id": _ID, "people": items(200), "who": obj(), "rest": (boolean(), items(200)),
                            "fixes": items(200), "bill": obj(), "currency": text(16)},
    "/agents/buyer/statement": {"deal_id": _ID, "statement": text(2_000_000), "rows": items(50_000), "paid_on": text(40),
                                "seller_name": text(200), "told_no_renewal": boolean(), "charges_are": text(40)},
    "/agents/buyer/remember": {"deal_id": _ID, "confirm": boolean(), "values": obj(), "text": text(20_000)},
    "/agents/buyer/recall": {"topics": items(50), "deal_id": _ID},
    "/agents/buyer/photo": {"deal_id": _ID, "shows": obj(), "photo_base64": text(12 * 1024 * 1024), "pets": (text(2000), items(100)),
                            "allergies": (text(2000), items(100)), "medicines": (text(2000), items(100)), "kind": text(40),
                            "label_text": text(200_000)},
    "/agents/shop/step": {"deal_id": _ID, "may_send": _MAY_SEND, "store": text(200), "channel": text(40), "valid_days": whole(1, 90),
                          "slots": obj()},
    "/agents/shop/send": {"deal_id": _ID, "draft": obj()},
    "/agents/shop/invoice": {"deal_id": _ID, "confirm": boolean()},
}
DYNAMIC_FIELDS = {"corrections": obj(), "reason": text(2000), "result_id": _ID, "role": text(40)}
# one route of the platform: (token, body, query) -> the JSON-ready answer
Route = Callable[[str, dict, dict], Any]


class Platform:
    """Shared endpoints that are not one product's business: sessions, results, to-dos, dossiers, status."""

    def __init__(self, kit: Toolkit) -> None:
        self.kit = kit
        self.new_sessions = RateLimit(ANONYMOUS_PER_MINUTE)
        self.routes = {**self._shared_routes(), **self._agent_routes(), **self._account_routes()}

    def _shared_routes(self) -> dict[tuple[str, str], Route]:
        """Sessions, results, to-dos, dossiers, links, search, status and what was sent out."""
        kit = self.kit
        return {
            ("POST", "/session/anonymous"): lambda t, b, q: self.anonymous(),
            ("GET", "/session"): lambda t, b, q: {"workspace_id": kit.session(t)["workspace_id"]},
            ("POST", "/route"): lambda t, b, q: router.classify(b.get("text", ""), b.get("filename", ""), chat.own_stores(kit, t)),
            ("GET", "/results"): lambda t, b, q: kit.results(t, q.get("product")),
            ("GET", "/todos"): lambda t, b, q: kit.todos(t),
            ("GET", "/dossiers"): lambda t, b, q: kit.dossiers(t),
            ("POST", "/dossiers"): lambda t, b, q: {"dossier_id": kit.new_dossier(t, _need(b, "title"))},
            ("POST", "/handoffs/import"): lambda t, b, q: kit.import_handoff(t, b.get("file"), b.get("dossier_id") or None),
            ("POST", "/links/propose"): lambda t, b, q: kit.propose_link(t, _need(b, "result_id"), _need(b, "to_product"), b.get("values", {}), b.get("dossier_id")),
            ("POST", "/search"): lambda t, b, q: kit.search(t, _need(b, "text")),
            ("POST", "/chat"): lambda t, b, q: chat.handle(kit, t, b),
            ("GET", "/status"): lambda t, b, q: self.status(),
            ("GET", "/health"): lambda t, b, q: {"ok": True},
            ("GET", "/usage"): lambda t, b, q: self.usage(t),
            ("GET", "/costs"): lambda t, b, q: ledger.cost_report(kit.db, kit.session(t)["workspace_id"]),
            ("GET", "/metrics"): lambda t, b, q: self.metrics(t),
            # what this workspace sent off this computer, word for word (core/outbound.py)
            ("GET", "/outbound"): lambda t, b, q: outbound.listing(kit.db, kit.session(t)["workspace_id"], q.get("result_id")),
            ("POST", "/outbound/ask-first"): lambda t, b, q: outbound.set_ask_first(kit.db, kit.session(t)["workspace_id"], b.get("on")),
            ("POST", "/outbound/decide"): lambda t, b, q: outbound.decide(kit.db, kit.session(t)["workspace_id"], _need(b, "outbound_id"), b.get("yes")),
            # read-only: is a reader switched on for this server, and the whole-purchase measurements as their files say them
            ("GET", "/reader"): lambda t, b, q: {"on": kit.model is not None, "sent_to": getattr(kit.model, "sent_to", None)},
            ("GET", "/evidence/purchase"): lambda t, b, q: purchase_evidence(),
        }

    def _agent_routes(self) -> dict[tuple[str, str], Route]:
        """The buyer's agent and the shop's agent."""
        kit = self.kit
        return {
            # the two agents: each acts with the caller's own token, through the same gateway as any other client
            ("POST", "/agents/buyer/step"): lambda t, b, q: BuyerAgent(kit, t).step(_need(b, "deal_id"), _need(b, "purchase_order"),
                                                                                   b.get("may_send", "nothing"), b.get("want")),
            ("POST", "/agents/buyer/approve"): lambda t, b, q: BuyerAgent(kit, t).approve(_need(b, "deal_id"), _need(b, "evaluation_id"), b.get("confirm")),
            ("POST", "/agents/buyer/send"): lambda t, b, q: BuyerAgent(kit, t).send_draft(_need(b, "deal_id"), _need(b, "draft")),
            ("POST", "/agents/buyer/pick"): lambda t, b, q: BuyerAgent(kit, t).pick_slot(_need(b, "deal_id"), _need(b, "slot_ref"), b.get("note")),
            ("POST", "/agents/buyer/return"): lambda t, b, q: BuyerAgent(kit, t).ask_return(_need(b, "deal_id"), _need(b, "item"), _need(b, "reason")),
            ("POST", "/agents/buyer/claims"): lambda t, b, q: BuyerAgent(kit, t).check_claims(_need(b, "deal_id"), _need(b, "seq"), _need(b, "sources")),
            ("POST", "/agents/buyer/split"): lambda t, b, q: BuyerAgent(kit, t).split_invoice(
                _need(b, "deal_id"), b.get("people"), b.get("who"), b.get("rest"), b.get("fixes"), b.get("bill"), b.get("currency")),
            ("POST", "/agents/buyer/statement"): lambda t, b, q: BuyerAgent(kit, t).match_statement(
                _need(b, "deal_id"), b.get("statement"), b.get("rows"), b.get("paid_on"), b.get("seller_name"), b.get("told_no_renewal"), b.get("charges_are")),
            ("POST", "/agents/buyer/remember"): lambda t, b, q: BuyerAgent(kit, t).remember(_need(b, "deal_id"), b.get("confirm"), b.get("values"), b.get("text")),
            ("POST", "/agents/buyer/recall"): lambda t, b, q: BuyerAgent(kit, t).recall(b.get("topics"), b.get("deal_id")),
            ("POST", "/agents/buyer/photo"): lambda t, b, q: BuyerAgent(kit, t).check_photo(
                _need(b, "deal_id"), b.get("shows"), b.get("photo_base64"), b.get("pets"), b.get("allergies"), b.get("medicines"),
                b.get("kind"), b.get("label_text")),
            ("POST", "/agents/shop/step"): lambda t, b, q: ShopAgent(kit, t).step(
                _need(b, "deal_id"), b.get("may_send", "nothing"), b.get("store"), b.get("channel", "counter"), b.get("valid_days", 7), b.get("slots")),
            ("POST", "/agents/shop/send"): lambda t, b, q: ShopAgent(kit, t).send_draft(_need(b, "deal_id"), _need(b, "draft")),
            ("POST", "/agents/shop/invoice"): lambda t, b, q: ShopAgent(kit, t).invoice(_need(b, "deal_id"), b.get("confirm")),
        }

    def _account_routes(self) -> dict[tuple[str, str], Route]:
        """Deleting the workspace, and support requests."""
        kit = self.kit
        return {
            ("POST", "/me/delete"): lambda t, b, q: self.exit(t, b),
            ("POST", "/support"): lambda t, b, q: self.support(t, b),
            ("GET", "/support"): lambda t, b, q: self.support_list(t),
        }

    def anonymous(self) -> dict:
        self.new_sessions.check("new workspaces")
        return self.kit.anonymous()

    def usage(self, token: str) -> dict:
        ws = self.kit.session(token)["workspace_id"]
        return {**ledger.quota(self.kit.db, ws), "costs": ledger.cost_report(self.kit.db, ws)}

    def metrics(self, token: str) -> dict:
        ws = self.kit.session(token)["workspace_id"]
        return {"products": ledger.metrics_report(self.kit.db, workspace_id=ws), "contribution": ledger.contribution_report(self.kit.db, ws),
                "savings_rule": "a saving counts only as a traceable same-spec price difference or a refund you confirmed"}

    def status(self) -> dict:
        switches = [dict(r) for r in self.kit.db.query("SELECT target, state, reason, since FROM switches ORDER BY target")]
        sources = [controls.source_status(self.kit.db, r["source"]) for r in self.kit.db.query("SELECT source FROM sources ORDER BY source")]
        from . import __version__
        versions = {n: getattr(pr, "rule_version", "") for n, pr in sorted(self.kit.products.items())}
        return {"service": "ok", "app_version": __version__, "rule_versions": versions,
                "products": sorted(self.kit.products), "switches": switches, "sources": sources,
                "live_sources": config.live_recalls()}

    def respond(self, method: str, target: str, token: str = "", raw: bytes | str = b"", purpose: str | None = None,
                idem_key: str | None = None) -> tuple[int, object]:
        """One API request to (status code, JSON-ready answer). The HTTP handler and the online version both call this."""
        url = urlparse(target)
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        path = url.path.rstrip("/") or "/"
        try:
            if (method, path) not in PUBLIC:
                self.kit.session(token)         # the one place a route is closed to callers without a token: 401
            body = _json_object(raw) if method == "POST" else {}
            if (method, path) in self.kit.routes:
                payload = dict(q) if method == "GET" else body
                return 200, self.kit.call(token, method, path, payload, purpose=purpose or payload.pop("purpose", None), idem_key=idem_key)
            check_general(body)
            if (method, path) in self.routes:
                check_fields(BODY_FIELDS.get(path), body)
                return 200, self.routes[(method, path)](token, body, q)
            check_fields(DYNAMIC_FIELDS, body)
            return 200, self.dynamic(method, path, token, body, q)
        except Exception as exc:  # noqa: BLE001 - the one boundary of a request: every error becomes a status code here
            code, err = error_body(exc)
            if code == 500:
                log.error(exc, self.route_name(method, path))
            return code, err

    def route_name(self, method: str, path: str) -> str:
        """The route as the program knows it, for the error line: a path that matched nothing is not repeated, and an
        id inside a path is left out, so the line never carries what a caller typed."""
        if (method, path) in self.kit.routes or (method, path) in self.routes:
            return f"{method} {path}"
        first = path.split("/")[1] if path.count("/") >= 1 else ""
        return f"{method} /{first}/..." if first in ("results", "dossiers", "links") else f"{method} (no route)"

    SUPPORT_TOPICS = ("wrong_result", "delete_my_data", "other")

    def support(self, token: str, body: dict) -> dict:
        """Support entry. Kept in this workspace only; a person answers in the app."""
        topic = body.get("topic")
        if topic not in self.SUPPORT_TOPICS:
            raise InputError("topic must be one of " + ", ".join(self.SUPPORT_TOPICS))
        message = str(body.get("message") or "").strip()
        if not message:
            raise InputError("missing input: message")
        ws = self.kit.session(token)["workspace_id"]
        rid = new_id("sup")
        rec = {"reference": rid, "topic": topic, "message": message[:4000], "result_id": body.get("result_id"), "state": "received"}
        with self.kit.db.tx() as c:
            c.execute("INSERT INTO records (record_id, workspace_id, product, kind, body_json, created_at, updated_at, dedup_key) "
                      "VALUES (?,?,?,?,?,?,?,?)", (rid, ws, "platform", "support", json.dumps(rec), now_iso(), now_iso(), rid))
        return {**rec, "note": "Received. It is kept in your workspace and deleted with it."}

    def support_list(self, token: str) -> dict:
        ws = self.kit.session(token)["workspace_id"]
        rows = self.kit.db.query("SELECT body_json, created_at FROM records WHERE workspace_id=? AND product='platform' AND kind='support' "
                                 "ORDER BY created_at DESC", (ws,))
        return {"requests": [{**json.loads(r["body_json"]), "created_at": r["created_at"]} for r in rows]}

    def exit(self, token: str, body: dict) -> dict:
        if body.get("confirm") != "delete everything":
            raise InputError("send confirm: 'delete everything' to delete this workspace")
        ws = self.kit.session(token)["workspace_id"]
        return self.kit.lifecycle.exit_workspace(ws)

    def dynamic(self, method: str, path: str, token: str, body: dict, q: dict) -> Any:
        parts = [p for p in path.split("/") if p]
        if method == "GET" and len(parts) == 2 and parts[0] == "results":
            return self.kit.result(token, parts[1])
        if method == "POST" and len(parts) == 3 and parts[0] == "results" and parts[2] == "correct":
            return self.kit.correct(token, parts[1], _need(body, "corrections"), body.get("reason", "user correction"))
        if method == "GET" and len(parts) == 2 and parts[0] == "dossiers":
            return self.kit.dossier(token, parts[1])
        if method == "POST" and len(parts) == 3 and parts[0] == "dossiers" and parts[2] == "attach":
            return {"item_id": self.kit.attach(token, parts[1], _need(body, "result_id"), body.get("role") or None)}
        if method == "POST" and len(parts) == 3 and parts[0] == "links" and parts[2] in ("accept", "decline"):
            return self.kit.decide_link(token, parts[1], parts[2] == "accept")
        if method == "GET" and len(parts) == 3 and parts[0] == "links" and parts[2] == "export":
            return self.kit.export_handoff(token, parts[1])
        if method == "POST" and len(parts) == 3 and parts[0] == "links" and parts[2] == "unlink":
            return self.kit.unlink(token, parts[1])
        raise LookupError(f"no route {method} {path}")


def purchase_evidence(folder: Path | None = None) -> dict:
    """The measurement files of the whole purchase (evidence/purchase/*.json), one per set, exactly as they are on disk."""
    sets = []
    for p in sorted((folder or EVIDENCE / "purchase").glob("*.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue                                    # a file being rewritten right now is left out of this answer
        if isinstance(doc, dict) and isinstance(doc.get("ways"), dict):
            sets.append({"name": p.stem, **doc})
    return {"sets": sets}


def _need(body: dict, key: str) -> Any:
    if body.get(key) in (None, ""):
        raise InputError(f"missing input: {key}")
    return body[key]


def _json_object(raw: bytes | str) -> dict:
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InputError(f"body is not JSON: {exc.msg}") from exc
    except ValueError as exc:  # bytes that are not UTF-8, or a number too long to read
        raise InputError("body is not JSON") from exc
    if not isinstance(body, dict):
        raise InputError("body must be a JSON object")
    return body


class _AnyHost:
    """No list of host names given (tests that call the handler directly): every host name is taken."""

    def __contains__(self, _: object) -> bool:
        return True


class _Handler(BaseHTTPRequestHandler):
    """The HTTP side of one server. `make_handler` gives a subclass its toolkit, its platform and its host names."""
    kit: Toolkit
    platform: Platform
    allowed_hosts: Any
    timeout = 30    # a connection that sends nothing is closed
    server_version = "counter"

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            # Each HTTP worker owns its thread-local SQLite connection.
            self.kit.db.close()

    def log_message(self, fmt: str, *args: Any) -> None:
        if config.http_log():
            super().log_message(fmt, *args)

    def _send(self, code: int, obj: Any = None, raw: bytes | None = None, ctype: str = "application/json") -> None:
        data = raw if raw is not None else json.dumps(obj, default=str, indent=1).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _token(self) -> str:
        auth = self.headers.get("Authorization", "")
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def _ours(self) -> bool:
        """A request must name this server as its host, and a page of another origin may not post to it: without this a
        hostile web page could reach a local server through a name it points at 127.0.0.1."""
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.allowed_hosts:
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        return not origin or origin.startswith("http://") and origin[7:] in self.allowed_hosts

    def _api(self, method: str) -> None:
        if not self._ours():
            return self._send(403, {"error": "forbidden", "message": "this server answers only its own pages"})
        raw = b""
        if method == "POST":
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(*error_body(InputError("Content-Length must be a number")))
            if n < 0 or n > MAX_BODY:
                return self._send(*error_body(InputError("request too large")))
            raw = self.rfile.read(n) if n else b""
        self._send(*self.platform.respond(method, self.path, self._token(), raw, self.headers.get("X-Purpose"), self.headers.get("Idempotency-Key")))

    def _static(self) -> bool:
        path = urlparse(self.path).path
        if path.endswith("/"):
            path += "index.html"
        target = (SITE / path.lstrip("/")).resolve()
        if SITE not in target.parents and target != SITE:
            return False
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return False
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, raw=target.read_bytes(), ctype=ctype)
        return True

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path.strip("/") in PRODUCTS and not path.endswith("/"):      # /haggle -> /haggle/, so relative links work
            q = urlparse(self.path).query
            self.send_response(302)
            self.send_header("Location", path + "/" + ("?" + q if q else ""))
            self.send_header("Content-Length", "0")
            return self.end_headers()
        if path.startswith("/api/") or path in ("/policies", "/health", "/status", "/todos", "/results", "/session", "/usage", "/costs",
                                                "/metrics") \
                or path.startswith(("/results/", "/dossiers/")) or path in ("/dossiers", "/support"):
            if path.startswith("/api/"):
                self.path = self.path[4:]
            return self._api("GET")
        if not self._static():
            self._send(404, {"error": "not_found", "message": path})

    def do_POST(self) -> None:
        if self.path.startswith("/api/"):
            self.path = self.path[4:]
        return self._api("POST")


class _V6Server(ThreadingHTTPServer):
    """The same server on an IPv6 address such as ::1."""
    address_family = socket.AF_INET6


def make_handler(kit: Toolkit, platform: Platform, hosts: Optional[Iterable[str]] = None) -> type[BaseHTTPRequestHandler]:
    allowed_hosts = _AnyHost() if hosts is None else {h.lower() for h in hosts}
    return type("Handler", (_Handler,), {"kit": kit, "platform": platform, "allowed_hosts": allowed_hosts})


def own_hosts(host: str, port: int) -> set[str]:
    """The Host values this server answers to: the address it listens on, and the names of this computer itself."""
    names = {host, "127.0.0.1", "localhost", "[::1]"} if host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "::") else {host}
    names |= {config.host_name()} - {""}
    return {f"{n}:{port}" for n in names} | ({n for n in names} if port == 80 else set())


def build(home: str | os.PathLike | None = None, model: Reader | None = None) -> tuple[Toolkit, Platform]:
    kit = Toolkit(home, model).register_all()
    return kit, Platform(kit)


def check_remote_reader(host: str, model: Reader | None, allow: bool = False) -> None:
    """A reader that is on answers anyone who can reach the server and get a token, at the operator's cost. So a server
    with a reader listens on this computer only, unless the operator says otherwise in so many words."""
    if model is not None and host not in LOOPBACK and not allow:
        raise RemoteReaderRefused(f"the reader is on and --host {host} is reachable from other computers: anyone who can reach it "
                                  "could use the reader. Listen on 127.0.0.1, or pass --allow-remote-reader to accept that.")


PURGE_EVERY_SECONDS = 3600.0


def background_round(kit: Toolkit, state: dict, clock: Callable[[], float] = time.monotonic) -> None:
    """One round of the background jobs: deliver outbox events and due reminders, and once an hour purge what is past
    its retention (core/db.purge_old). A job that fails is written to stderr as one line and tried again next round."""
    from .core import reminders
    from .core.ids import now
    for name, reason, job in (
            ("worker queue", "job_failed", kit.run_queue),
            ("worker reminders", "job_failed", lambda: reminders.deliver_due(kit.db, now().date().isoformat())),
            ("worker retention", "retention_failed", lambda: _purge(kit, state, clock))):
        try:
            job()
        except Exception as exc:  # noqa: BLE001 - the worker must outlive any one job; the failure is logged, never dropped
            log.error(exc, name, reason)


def _purge(kit: Toolkit, state: dict, clock: Callable[[], float]) -> None:
    if clock() >= state.get("next_purge", 0.0):
        core_db.purge_old(kit.db, now_iso())
        state["next_purge"] = clock() + PURGE_EVERY_SECONDS


def serve(host: str = "127.0.0.1", port: int = 8765, home: str | os.PathLike | None = None, model: Reader | None = None,
          allow_remote_reader: bool = False) -> None:
    check_remote_reader(host, model, allow_remote_reader)
    kit, platform = build(home, model)
    httpd = (_V6Server if ":" in host else ThreadingHTTPServer)((host, port), make_handler(kit, platform, own_hosts(host, port)))
    if model is not None and host not in LOOPBACK:
        print(f"warning: the reader is on and the server listens on {host}: anyone who can reach it can use the reader", flush=True)
    stop = threading.Event()

    def worker() -> None:
        state: dict = {}
        while not stop.wait(config.worker_seconds()):
            background_round(kit, state)
    threading.Thread(target=worker, name="dk-worker", daemon=True).start()
    print(f"counter serving http://{host}:{port}/  (data in {kit.home})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.server_close()
        kit.db.close()
