"""Shared helper for the Recall Check skill scripts: an in-process client, the notice file and JSON output."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def run(fn, notices: str | None = None) -> int:
    """Open a client (a temporary data folder unless COUNTER_HOME is set), enter the notice file, print fn(client) as JSON."""
    from counter.core.kit import InputError
    from counter.sdk import Client
    home = os.environ.get("COUNTER_HOME")
    folder = home or tempfile.mkdtemp(prefix="recall-check-")
    try:
        c = Client(home=folder)
        skipped = []
        if notices:
            with open(notices, encoding="utf-8") as fh:
                skipped = c.add_notices(json=fh.read())["skipped"]
        out = fn(c)
        emit({**out, "notices_skipped": skipped} if skipped else out)
        return 0
    except (InputError, OSError, ValueError) as exc:
        emit({"error": "input", "message": str(exc)})
        return 2
    except Exception as exc:   # report any other refusal (paused) as JSON
        emit({"error": type(exc).__name__, "message": str(exc)})
        return 3
    finally:
        if not home:
            shutil.rmtree(folder, ignore_errors=True)


def emit(obj) -> None:
    print(json.dumps(obj, indent=2, default=str, ensure_ascii=True))
