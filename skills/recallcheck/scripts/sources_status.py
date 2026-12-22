#!/usr/bin/env python3
"""List the recall sources covered, whether they are live, and whether they may raise alerts."""
from __future__ import annotations

from _client import run

if __name__ == "__main__":
    raise SystemExit(run(lambda c: c.call("GET", "/recalls/sources", {}, purpose="recall_sources_status")))
