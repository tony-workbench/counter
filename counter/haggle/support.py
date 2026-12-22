"""What every Haggle endpoint module uses: the sandbox label, how long an approval lives, the display guard for
evidence, to-do follow-ups, and the purchase order as it is shown.
"""
from __future__ import annotations

from ..core import reminders
from ..core.controls import Paused
from ..core.envelope import Evidence, verify_quote
from ..core.kit import Context
from . import engine, transactions

APPROVAL_TTL_HOURS = 24
SANDBOX = transactions.SANDBOX_LABEL


def _public_po(po: dict) -> dict:
    out = {k: v for k, v in po.items() if not k.startswith("_")}
    if po.get("budget_minor") is not None and po.get("currency"):
        out["budget"] = engine.money(po["budget_minor"], po["currency"])
    return out


def guard_evidence(ctx: Context, evidence: list[Evidence], sources: dict[str, str]) -> None:
    """Final display guard: every quote must be exactly the text at its range. A failure is a forged quote:
    the capability is paused (stop condition) and nothing is shown."""
    for ev in evidence:
        if ev.text_range is None:
            continue
        text = sources.get(ev.source)
        if text is None or not verify_quote(ev, text):
            ctx.stop("haggle", "forged_quote", {"source": ev.source, "text_range": ev.text_range})
            raise Paused("capability:haggle", "forged_quote: a quote could not be found at its stated range; Haggle is paused")


def _todo_after(ctx: Context, key: str, title: str, detail: str, label: str, state: str) -> None:
    ctx.after(lambda conn, res: reminders.upsert_todo(conn, ctx.workspace_id, "haggle", key, title, detail, label,
                                                      f"/?result={res.result_id}", state, res.result_id))
