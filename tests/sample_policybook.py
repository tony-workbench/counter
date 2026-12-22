"""One saving call of this tool, for the shared platform tests (workspaces, egress, switches, HTTP). It saves the
made-up store of fixture_store.py in the caller's own workspace first, then looks it up."""
import json

import fixture_store
from counter import PRODUCTS

PRODUCT = "policybook"
ADD = ("POST", "/policies/save", fixture_store.ENTRY, "save_policy")


def request(n: int = 0):
    """(method, path, payload, purpose) of the n-th lookup; the workspace needs the store (prepare) first."""
    return "GET", "/policies", {"merchant": fixture_store.NAME, "date": f"2026-04-{n + 1:02d}"}, "look_up_policy"


def prepare(kit, token):
    if not kit.call(token, "GET", "/policies/stores", {}, purpose="list_stores")["count"]:
        method, path, payload, purpose = ADD
        kit.call(token, method, path, payload, purpose=purpose)


def save(kit, token, n: int = 0) -> dict:
    prepare(kit, token)
    method, path, payload, purpose = request(n)
    return kit.call(token, method, path, payload, purpose=purpose)


def local_result(kit, ws, product, data=None):
    """A stored result row of `product` in workspace `ws`, as an imported hand-off file stores one."""
    from counter.core.ids import new_id, now_iso
    rid = new_id("res")
    body = {"result_id": rid, "product": product, "status": "complete", "data": data or {"item_title": "Test kettle"}}
    with kit.db.tx() as c:
        c.execute("INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,0,NULL,0,NULL,?)",
                  (rid, ws, product, "complete", "test", now_iso(), "d", "{}", json.dumps(body), None, 0))
    return rid


LINK_VALUES = {"merchant_id": "corner-goods-test-store", "policy_version": "2026-03-01", "channel": "online"}


def link_source(kit, token):
    """(result_id, from, to, values) for a hand-off of this tool's own result."""
    return save(kit, token, 0)["result_id"], PRODUCT, "returnby", dict(LINK_VALUES)
