"""One line on stderr for every error nobody planned for.

The line names the error's class, the route or job it happened in and a fixed reason code, and nothing else: never the
error's own text and never anything of the request, because either can carry what a person typed. With COUNTER_DEBUG
set, the traceback follows the line.
"""
from __future__ import annotations

import re
import sys
import traceback

from .. import config

REASONS = ("unexpected_error", "job_failed", "retention_failed")
_SAFE = re.compile(r"[^A-Za-z0-9 _./:-]")


def error(exc: BaseException, route: str, reason: str = "unexpected_error") -> str:
    """Write the line and return it. `route` is a route or job name known to the program, not text from a request."""
    if reason not in REASONS:
        reason = "unexpected_error"
    line = f"counter error class={type(exc).__name__} route={_SAFE.sub('?', route)[:80]} reason={reason}"
    try:
        sys.stderr.write(line + "\n")
        if config.debug():
            traceback.print_exception(type(exc), exc, exc.__traceback__)
        sys.stderr.flush()
    except (OSError, ValueError):
        pass    # stderr is closed: nothing to write to
    return line
