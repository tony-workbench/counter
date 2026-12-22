"""Writing down a web look-up a tool makes by itself.

Three tools can ask the web a question when the person running Counter switches that on: Scam Check (where a short
link points, when a domain was registered), Photo Check (a medicine's US label) and Recall Check (the official recall
interfaces). The code that makes the request knows nothing about workspaces; the service hands it `web_log(ctx)`, and
every request, answered or not, becomes one row of the outbound log (core/outbound.py): the host, what it was for,
the method and the exact address, a short summary of the answer (never the body) and how long it took.

With the look-up switched off no request is made, so nothing is written.

A look-up is sent by the tool itself, with no moment for the person to read it first. So in a workspace that switched
on "ask me before anything is sent" (core/outbound.py) no look-up is made at all: `held(ctx)` is True, the tool answers
as it does with the look-up switched off, and its result says NOT_LOOKED_UP where it says what it did not check.
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable
from urllib.parse import urlsplit

from . import outbound

if TYPE_CHECKING:
    from .kit import Context


NOT_LOOKED_UP = "not looked up: ask-first is on"


def held(ctx: Context) -> bool:
    """True when this workspace asked to be asked before anything is sent: its tools make no web look-up."""
    return outbound.ask_first(ctx.db, ctx.workspace_id)


def web_log(ctx: Context) -> Callable[..., None]:
    """fn(method, url, what_for, answer, started): one outbound row per request. `answer` is a short summary such as
    "HTTP 200", or None when nothing came back; `started` is time.monotonic() from just before the request."""
    def log(method: str, url: str, what_for: str, answer: str | None, started: float | None = None, why: str = "no answer") -> None:
        ms = None if started is None else int((time.monotonic() - started) * 1000)
        outbound.note(ctx, "web", urlsplit(url).hostname or "", what_for, f"{method} {url}",
                      state="sent" if answer is not None else "no_answer", reply_text=answer if answer is not None else why, ms=ms)
    return log
