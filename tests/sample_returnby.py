"""Shared by the tests: the made-up stores and orders of tests/fixtures entered the way a person enters them, one saving
call for the shared platform tests (workspaces, switches, HTTP), and hand-off values."""
from __future__ import annotations

import json
import unittest

from counter import PRODUCTS, installed
from counter.core.dossier import HANDOFF_FIELDS
from counter.core.ids import new_id, now_iso
from fixtures import orders as fx

PRODUCT = "returnby"
ORDERS = ({"order": {"store": "Harbor & Pine Home Goods", "order_number": "HP-70001", "order_date": "2026-11-20", "ship_to_state": "CA",
                     "items": [{"title": "Trail running shoes", "category": "shoes", "price": "120.00", "delivered_on": "2026-12-01"}]}},
          {"order": {"store": "Harbor & Pine Home Goods", "order_number": "HP-70002", "order_date": "2026-11-22", "ship_to_state": "CA",
                     "items": [{"title": "Desk lamp", "category": "home", "price": "40.00", "delivered_on": "2026-12-02"}]}})


def add_rules(kit, token, records=None):
    """Enter the fixture stores' rules in this workspace through the import call; returns the token."""
    out = kit.call(token, "POST", "/returns/data/import", {"data": {"records": fx.policy_records() if records is None else records}},
                   purpose="import_return_data")
    assert not out["problems"], out["problems"]
    return token


def request(n: int = 0):
    """(method, path, payload, purpose) of the n-th order."""
    return "POST", "/returns/resolve", json.loads(json.dumps(ORDERS[n])), "resolve_returns"


def save(kit, token, n: int = 0) -> dict:
    """The n-th order entered in a workspace that has the store's rules."""
    if not kit.call(token, "GET", "/returns/stores", {}, purpose="list_store_rules")["stores"]:
        add_rules(kit, token)
    method, path, payload, purpose = request(n)
    return kit.call(token, method, path, payload, purpose=purpose)


def requests_for_every_installed_tool():
    """Both orders, with the tool's name first."""
    return [(PRODUCT, *request(n)) for n in (0, 1)]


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
