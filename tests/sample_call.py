"""Shared by the tests: the made-up purchase orders and quotes of tests/fixtures entered the way a person enters them,
one saving call for the shared platform tests (workspaces, switches, HTTP), and hand-off values."""
from __future__ import annotations

import copy
import json
import unittest

from counter import PRODUCTS, installed
from counter.core.dossier import HANDOFF_FIELDS
from counter.core.ids import new_id, now_iso
from fixtures import quotes as fx

PRODUCT = PRODUCTS[0]


def payload(n: int = 0) -> dict:
    """The n-th check: 0 is the first quote for the coffee machine, 1 a second purchase with its own quote."""
    body = fx.evaluate_payload(1)
    if n == 1:
        body["purchase_order"].update(po_id="po-desk-lamp", title="Desk lamp", budget="$60.00", must_haves=[])
        body["quote"].update(quote_id="Q-2001", thread_id="Q-2001")
    return copy.deepcopy(body)


def request(n: int = 0):
    """(method, path, payload, purpose) of the n-th check."""
    return "POST", "/quotes/evaluate", payload(n), "evaluate_quote"


def save(kit, token, n: int = 0) -> dict:
    """The n-th quote checked in a workspace."""
    method, path, body, purpose = request(n)
    return kit.call(token, method, path, body, purpose=purpose)


def tools():
    """(product, its sample module) for every installed tool, this file's tool first. Each module has request(n) and
    save(kit, token, n), which first enters what the call needs (a store's rules, a recall notice)."""
    import importlib
    import sys
    return [(p, sys.modules[__name__] if p == PRODUCT else importlib.import_module(f"sample_{p}")) for p in PRODUCTS if installed(p)]


def requests_for_every_installed_tool():
    """Both sample calls of every installed tool, with the tool's name first."""
    return [(p, *mod.request(n)) for p, mod in tools() for n in (0, 1)]


def local_result(kit, ws, product, data=None):
    """A stored result row of `product` in workspace `ws`, as an imported hand-off file stores one."""
    rid = new_id("res")
    body = {"result_id": rid, "product": product, "status": "complete",
            "data": data or {"item_title": "Brewlane CM-4410 coffee machine"}}
    with kit.db.tx() as c:
        c.execute("INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,0,NULL,0,NULL,?)",
                  (rid, ws, product, "complete", "test", now_iso(), "d", "{}", json.dumps(body), None, 0))
    return rid


_VALUES = {"seller_id": "harbor-pine", "seller_name": "Harbor & Pine", "item_title": "Brewlane CM-4410 coffee machine",
           "quote_version": "v3", "contract_ref": "C-1", "final_total": "189.00", "order_date": "2026-11-20",
           "channel": "online", "merchant_id": "loop-market", "document_ref": "doc-1", "renewal_clause_page": "4",
           "cancel_notice_days": "30", "document_version": "1", "notice_method": "email", "policy_version": "2026-09-01",
           "brand": "Brewlane", "model": "CM-4410", "product_name": "Coffee machine"}


def link_source(kit, token):
    """(result_id, to_product, candidate values) for a hand-off pair that works in this repository: one of this
    tool's own results handed on, or, for a tool that hands nothing on, a stored result handed to it."""
    ws = kit.session(token)["workspace_id"]
    out = [(f, t) for (f, t) in HANDOFF_FIELDS if f == PRODUCT]
    if out:
        rid = save(kit, token, 0)["result_id"]
        frm, to = out[0]
    else:
        frm, to = [(f, t) for (f, t) in HANDOFF_FIELDS if t == PRODUCT][0]
        rid = local_result(kit, ws, frm)
    values = {k: _VALUES[k] for k in HANDOFF_FIELDS[(frm, to)]}
    return rid, frm, to, values


def no_pair_target(from_product):
    for p in ("haggle", "recallcheck", "fineprint", "policybook", "returnby"):
        if (from_product, p) not in HANDOFF_FIELDS and p != from_product:
            return p


def needs(*products):
    """Skip a check that needs several tools in one database. It runs in the toolkit, where all five are installed;
    in a single-tool repository the same hand-off is checked through a hand-off file (tests/test_handoff_file.py)."""
    return unittest.skipUnless(all(installed(p) for p in products),
                               "needs " + " + ".join(products) + " in one database: runs in the combined toolkit")
