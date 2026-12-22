"""Saving calls of this tool with made-up values, for the shared platform tests (workspaces, egress,
switches, HTTP), and the fictional notices of the evaluation, entered the way a buyer enters their own."""
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "eval" / "recallcheck") not in sys.path:
    sys.path.insert(0, str(ROOT / "eval" / "recallcheck"))

import entered  # noqa: E402,F401  (used by the tests)
import fixture_specs  # noqa: E402,F401
from simmodel import SimModel  # noqa: E402,F401  (the scripted model of the evaluation)

PRODUCT = "recallcheck"
NOTICE = {"category": "child_product", "number": "FICT-T-1", "title": "Pebblecart strollers", "brand": "Pebblecart", "product_name": "stroller",
          "models": "PB-310", "affected": "Recalled units have lot codes 2307 through 2312.", "remedy": "Stop using it and ask for a repair kit.",
          "link": "https://www.cpsc.gov/Recalls"}
CHECKS = [{"category": "child_product", "identifiers": {"brand": "Pebblecart", "model": "PB-310"}},
          {"category": "child_product", "identifiers": {"brand": "Pebblecart", "model": "PB-310", "lot": "2309"}}]


def request(n: int = 0):
    """(method, path, payload, purpose) of the n-th check."""
    return "POST", "/recalls/check", copy.deepcopy(CHECKS[n % 2]), "check_recalls"


def add_notice(kit, token, **change) -> dict:
    return kit.call(token, "POST", "/recalls/notices", {"form": {**NOTICE, **change}}, purpose="add_recall_notices")["notices"][0]


def save(kit, token, n: int = 0) -> dict:
    """Enter the notice, then check label n against it."""
    add_notice(kit, token)
    method, path, payload, purpose = request(n)
    return kit.call(token, method, path, payload, purpose=purpose)


def local_result(kit, ws, product, data=None):
    """A stored result row of `product` in workspace `ws`, as an imported hand-off file stores one."""
    import json
    from counter.core.ids import new_id, now_iso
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
    from counter.core.dossier import HANDOFF_FIELDS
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
    from counter.core.dossier import HANDOFF_FIELDS
    for p in ("haggle", "recallcheck", "fineprint", "policybook", "returnby"):
        if (from_product, p) not in HANDOFF_FIELDS and p != from_product:
            return p


