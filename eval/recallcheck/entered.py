"""Enter the fictional notices into a workspace, the way a buyer enters their own: through POST /recalls/notices."""
from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

if TYPE_CHECKING:
    from counter.core.kit import Toolkit

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SOURCES = ("cpsc_recalls", "nhtsa_recalls", "openfda_food_enforcement", "openfda_drug_enforcement")


def response(source: str) -> Any:
    """The fixture as the official interface would return it."""
    return json.loads((FIXTURES / f"{source}.json").read_text(encoding="utf-8"))["response"]


def records(source: str) -> list:
    body = response(source)
    return body if isinstance(body, list) else body["results"]


def record(number: str) -> dict:
    for s in SOURCES:
        for r in records(s):
            if number in (r.get("RecallNumber"), r.get("NHTSACampaignNumber"), r.get("recall_number")):
                return r
    raise KeyError(number)


def enter_all(kit: Toolkit, token: str, only: Sequence[str] = SOURCES) -> int:
    n = 0
    for s in only:
        out = kit.call(token, "POST", "/recalls/notices", {"json": response(s)}, purpose="add_recall_notices")
        assert not out["skipped"], out["skipped"]
        n += len(out["notices"])
    return n
