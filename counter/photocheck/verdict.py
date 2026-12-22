"""The one shape every check returns."""
from __future__ import annotations

from typing import Any

YES, NO, NOT_SURE = "YES", "NO", "NOT_SURE"
STRICT = {NO: 0, NOT_SURE: 1, YES: 2}       # lower is stricter


def verdict(kind: str | None, answer: str, reason: str, source: str | None = None, quote: str | None = None, what: str | None = None,
            **more: Any) -> dict[str, Any]:
    """`source` is the page the answer rests on; `more` carries what the service turns into evidence and questions:
    list (the registered source name), entry (the list row or name), ask (field, question)."""
    if answer not in STRICT:
        raise ValueError("answer must be YES, NO or NOT_SURE")
    return {"kind": kind, "answer": answer, "reason": reason, "source": source, "quote": quote, "what": what, **more}
