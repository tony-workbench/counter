"""Shared by the Store Policy Book skill scripts: the user's own book on this computer, and JSON output.

The book lives in COUNTER_HOME (or .counter-data in the current folder). The same workspace opens every time, so a store added by
one script is there for the next."""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def field_view(f: dict) -> dict:
    """One field: status, value, where the value comes from, and its exact sentences with character ranges."""
    out = {k: f[k] for k in ("group", "label", "status", "status_text", "summary", "value", "source_text")}
    out["quotes"] = [{"quote": e["quote"], "char_range": e["text_range"], "source": e["source"]} for e in f["evidence"]]
    out["passages_to_read"] = [p["quote"] for p in f["passages"]]
    return out


def run(go) -> int:
    """Call go(client) and print its JSON. Exit codes: 0 done, 2 input to fix, 3 refused."""
    from counter.core.kit import Conflict, InputError
    from counter.sdk import Client
    c = Client(remember=True)
    try:
        out, code = go(c), 0
    except (InputError, Conflict, OSError) as exc:
        out, code = {"error": "input", "message": str(exc)}, 2
    except Exception as exc:  # noqa: BLE001 - refusals as JSON
        out, code = {"error": type(exc).__name__, "message": str(exc)}, 3
    finally:
        c.kit.db.close()
    print(json.dumps(out, indent=2, default=str, ensure_ascii=True))
    return code
