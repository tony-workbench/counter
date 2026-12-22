"""Python SDK. Works in-process (no server) or over HTTP; both reach the same business layer.

    from counter.sdk import Client
    c = Client()                      # in-process, data in COUNTER_HOME or ./.counter-data
    c = Client("http://127.0.0.1:8765")  # over HTTP
    c = Client(remember=True)         # in-process, and the same workspace again next time
    r = c.evaluate_quote({"purchase_order": {"title": "<what you need>", "currency": "USD", "quantity": 1, "budget": "<your budget>"},
                          "quote": {"text": "<the seller's quote, pasted>", "seller": {"seller_id": "<id>", "display_name": "<name>"}}})
    h = c.propose_link(r["result_id"], "returnby", {"seller_name": "<name>", "item_title": "<what you bought>"})
    c.decide_link(h["handoff_id"], True)    # nothing crosses until you say yes
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Optional
from urllib.parse import urlencode
from .core import loopback

PURPOSES = {
    ("POST", "/quotes/evaluate"): "evaluate_quote",
    ("POST", "/clauses/review"): "review_clauses",
    ("GET", "/policies"): "look_up_policy",
    ("POST", "/returns/resolve"): "resolve_returns",
    ("POST", "/recalls/check"): "check_recalls",
}


class ApiError(RuntimeError):
    def __init__(self, status: int, body: dict) -> None:
        super().__init__(f"{status} {body.get('error')}: {body.get('message')}")
        self.status, self.body = status, body


class Client:
    def __init__(self, base_url: str | None = None, home: str | os.PathLike | None = None, token: str | None = None,
                 remember: bool = False) -> None:
        self.base_url = base_url.rstrip("/") if base_url else None
        self.kit = None
        if not self.base_url:
            from .core.kit import Toolkit
            self.kit = Toolkit(home).register_all()
        self.token = token or (self._remembered() if remember and self.kit else self._anon())

    def _remembered(self) -> str:
        """The workspace of this data folder, its token kept in a file only its owner can read, so saved data is there next time."""
        from .core.workspaces import AuthError
        path = self.kit.home / "session.token"
        if path.is_file():
            token = path.read_text(encoding="utf-8").strip()
            try:
                self.kit.session(token)
                return token
            except AuthError:
                pass                      # the workspace was deleted: start an empty one
        token = self.kit.anonymous()["token"]
        path.unlink(missing_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
        return token

    # transport
    def _http(self, method: str, path: str, body: dict | None = None, headers: dict | None = None, query: dict | None = None) -> Any:
        url = self.base_url + "/api" + path + (("?" + urlencode(query)) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
        if getattr(self, "token", None):
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with loopback.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                raise ApiError(exc.code, json.loads(exc.read() or b"{}")) from None

    def _anon(self) -> str:
        if self.kit:
            return self.kit.anonymous()["token"]
        self.token = None
        return self._http("POST", "/session/anonymous", {})["token"]

    def call(self, method: str, path: str, payload: dict, idem_key: str | None = None, purpose: str | None = None) -> dict:
        """purpose: required by the gateway; defaults for the five main interfaces, otherwise the route's own purpose."""
        purpose = purpose or payload.get("purpose") or PURPOSES.get((method, path)) or self._route_purpose(method, path)
        payload = {k: v for k, v in payload.items() if k != "purpose"}
        if self.kit:
            return self.kit.call(self.token, method, path, payload, purpose=purpose, idem_key=idem_key)
        headers = {"X-Purpose": purpose or ""}
        if idem_key:
            headers["Idempotency-Key"] = idem_key
        if method == "GET":
            return self._http("GET", path, None, headers, payload)
        return self._http("POST", path, payload, headers)

    def _route_purpose(self, method: str, path: str) -> Optional[str]:
        if self.kit:
            route = self.kit.routes.get((method.upper(), path))
            return route[1].purpose if route else None
        if not hasattr(self, "_described"):
            self._described = {c["call"]: c["purpose"] for c in self._http("POST", "/chat", {"type": "describe"})["calls"]}
        return self._described.get(f"{method.upper()} {path}")

    # the five main interfaces
    def evaluate_quote(self, payload: dict, idem_key: str | None = None) -> dict:
        return self.call("POST", "/quotes/evaluate", payload, idem_key)

    def review_clauses(self, payload: dict) -> dict:
        return self.call("POST", "/clauses/review", payload)

    def policies(self, **query: Any) -> dict:
        return self.call("GET", "/policies", query)

    def resolve_returns(self, payload: dict) -> dict:
        return self.call("POST", "/returns/resolve", payload)

    # Haggle: your purchase orders and quotes, deleting one, and one JSON document with all of them
    def compare_quotes(self, payload: dict) -> dict:
        return self.call("POST", "/haggle/quotes/compare", payload)

    def purchases(self) -> list:
        return self.call("GET", "/haggle/purchases", {})["purchases"]

    def delete_purchase(self, po_id: str | None = None, thread_id: str | None = None) -> dict:
        return self.call("POST", "/haggle/purchases/delete", {k: v for k, v in (("po_id", po_id), ("thread_id", thread_id)) if v})

    def export_haggle(self) -> dict:
        return self.call("GET", "/haggle/data/export", {})

    def import_haggle(self, data: dict) -> dict:
        return self.call("POST", "/haggle/data/import", {"data": data})

    # Fine Print: your documents, deleting one, and one JSON document with all of them
    def documents(self) -> list:
        return self.call("GET", "/fineprint/documents", {})["documents"]

    def compare_versions(self, a: dict, b: dict) -> dict:
        """a and b: {"document_ref": ...} of a stored document, or {"text": ...} pasted."""
        return self.call("POST", "/fineprint/compare", {"a": a, "b": b})

    def delete_document(self, document_ref: str) -> dict:
        return self.call("POST", "/fineprint/purge", {"document_ref": document_ref, "confirm": "purge"})

    def export_fineprint(self) -> dict:
        return self.call("GET", "/fineprint/data/export", {})

    def import_fineprint(self, data: dict) -> dict:
        return self.call("POST", "/fineprint/data/import", {"data": data})

    # Store Policy Book: the stores and policy versions you add
    def read_policy(self, **entry: Any) -> dict:
        """Propose values from a pasted policy text: name, text, and optionally url, effective_date, channel. Saves nothing."""
        return self.call("POST", "/policies/read", entry)

    def save_policy(self, **entry: Any) -> dict:
        """Save a version: name, text and/or fields, and optionally url, effective_date, channel, warranty, version_id (edit)."""
        return self.call("POST", "/policies/save", entry)

    def delete_policy(self, **which: Any) -> dict:
        """Delete one version (version_id) or a store (merchant) and everything derived from it."""
        return self.call("POST", "/policies/delete", which)

    # Return By: your stores' rules, your orders, and one JSON document with both
    def stores(self) -> list:
        return self.call("GET", "/returns/stores", {})["stores"]

    def add_store(self, store: str, policy_text: str | None = None, **rules: Any) -> dict:
        """Add a store's return rules: the pasted policy text, typed values (days=30, start_event="delivery", ...), or both."""
        return self.call("POST", "/returns/stores", {"store": store, **({"policy_text": policy_text} if policy_text else {}), **rules})

    def delete_store(self, rule_id: str) -> dict:
        return self.call("POST", "/returns/stores/delete", {"rule_id": rule_id})

    def orders(self) -> list:
        return self.call("GET", "/returns/orders", {})["orders"]

    def delete_order(self, order_key: str) -> dict:
        return self.call("POST", "/returns/orders/delete", {"order_key": order_key})

    def export_returns(self) -> dict:
        return self.call("GET", "/returns/data/export", {})

    def import_returns(self, data: dict) -> dict:
        return self.call("POST", "/returns/data/import", {"data": data})

    # Recall Check: the recall notices you enter, and checks against them
    def check_recalls(self, payload: dict) -> dict:
        return self.call("POST", "/recalls/check", payload)

    def check_recalls_batch(self, payload: dict) -> dict:
        return self.call("POST", "/recalls/batch", payload)

    def add_notices(self, form: dict | None = None, json: Any = None) -> dict:
        """Enter recall notices: the short form, or a CPSC, NHTSA or openFDA record or response (text or object)."""
        return self.call("POST", "/recalls/notices", {"form": form} if form else {"json": json})

    def notices(self) -> list:
        return self.call("GET", "/recalls/notices", {})["notices"]

    def update_notice(self, notice_id: str, form: dict | None = None, json: Any = None) -> dict:
        return self.call("POST", "/recalls/notices/update", {"notice_id": notice_id, **({"form": form} if form else {"json": json})})

    def delete_notice(self, notice_id: str) -> dict:
        return self.call("POST", "/recalls/notices/delete", {"notice_id": notice_id})

    def export_notices(self) -> dict:
        return self.call("GET", "/recalls/notices/export", {})

    def delete_result(self, result_id: str) -> dict:
        return self.call("POST", "/recalls/results/delete", {"result_id": result_id})

    # links between tools: a result proposes values to another tool; they cross only after you accept
    def propose_link(self, result_id: str, to_product: str, values: dict, dossier_id: str | None = None) -> dict:
        if self.kit:
            return self.kit.propose_link(self.token, result_id, to_product, values, dossier_id)
        return self._http("POST", "/links/propose", {"result_id": result_id, "to_product": to_product, "values": values,
                                                     **({"dossier_id": dossier_id} if dossier_id else {})})

    def decide_link(self, handoff_id: str, accept: bool) -> dict:
        if self.kit:
            return self.kit.decide_link(self.token, handoff_id, accept)
        return self._http("POST", f"/links/{handoff_id}/{'accept' if accept else 'decline'}", {})

    def dossier(self, dossier_id: str) -> dict:
        return self.kit.dossier(self.token, dossier_id) if self.kit else self._http("GET", f"/dossiers/{dossier_id}")

    # shared
    def correct(self, result_id: str, corrections: dict) -> dict:
        if self.kit:
            return self.kit.correct(self.token, result_id, corrections)
        return self._http("POST", f"/results/{result_id}/correct", {"corrections": corrections})

    def todos(self) -> dict:
        return self.kit.todos(self.token) if self.kit else self._http("GET", "/todos")

    def result(self, result_id: str) -> dict:
        return self.kit.result(self.token, result_id) if self.kit else self._http("GET", f"/results/{result_id}")

    def results(self, product: str | None = None) -> list:
        if self.kit:
            return self.kit.results(self.token, product)
        return self._http("GET", "/results", query={"product": product} if product else None)

    def accepted_fields(self, handoff_id: str, to_product: str) -> dict:
        if self.kit:
            return self.kit.accepted_fields(self.token, handoff_id, to_product)
        raise ApiError(400, {"error": "input_error", "message": "accepted_fields is read inside a product call; pass handoff_id in the payload"})
