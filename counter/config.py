"""Every setting Counter takes from the environment, read and typed in this one module.

No other module reads the environment (tests/test_config.py checks that). Each setting is a function, read when it is
called and not when the module is imported, so a process or a test that sets a variable later is still heard.
The example environment file at the top of the repository lists the same names.
"""
from __future__ import annotations

import os
from pathlib import Path

HOME = "COUNTER_HOME"                    # folder for the database, the kept files and the tombstone log
DEBUG = "COUNTER_DEBUG"                  # any value: a traceback follows each one-line error on stderr
HTTP_LOG = "COUNTER_HTTP_LOG"            # any value: one access line per HTTP request on stderr
WORKER_SECONDS = "COUNTER_WORKER_SECONDS"    # seconds between two rounds of the background jobs
HOST_NAME = "COUNTER_HOST_NAME"          # one more Host name this server answers to
LIVE_RECALLS = "COUNTER_LIVE_RECALLS"    # "1": Recall Check asks the public recall sources
LIVE_LINKS = "COUNTER_LIVE_LINKS"        # "1": Scam Check looks up the domains of pasted links
LIVE_LABELS = "COUNTER_LIVE_LABELS"      # "1": Photo Check looks up a medicine's public label
TESTPACK_SETS = "COUNTER_TESTPACK_SETS"  # folder of shared test sets
READER_KEY = "FAL_KEY"                   # the reader's key; sent to the reader's own host only
NOW = "COUNTER_NOW"                      # tests: an ISO time the clock is pinned to
NOTIFY_FAIL = "COUNTER_NOTIFY_FAIL"      # tests: "1" makes the notification channel fail
RECALL_FAIL = "COUNTER_RECALL_FAIL"      # tests: comma-separated recall sources that act dead
SIM_MODE = "COUNTER_SIM_MODE"            # evaluations: how the scripted stand-in reader behaves

DEFAULT_HOME = ".counter-data"
DEFAULT_WORKER_SECONDS = 3.0
MIN_WORKER_SECONDS = 0.05


def _text(name: str) -> str:
    return os.environ.get(name, "").strip()


def _is_one(name: str) -> bool:
    return os.environ.get(name, "") == "1"


def home_given() -> str:
    """COUNTER_HOME as written, "" when it is not set."""
    return os.environ.get(HOME, "")


def home() -> Path:
    return Path(home_given() or DEFAULT_HOME).resolve()


def debug() -> bool:
    return bool(os.environ.get(DEBUG))


def http_log() -> bool:
    return bool(os.environ.get(HTTP_LOG))


def worker_seconds() -> float:
    """Seconds between two rounds of the background jobs; a value that is not a positive number gives the default."""
    try:
        seconds = float(_text(WORKER_SECONDS) or DEFAULT_WORKER_SECONDS)
    except ValueError:
        return DEFAULT_WORKER_SECONDS
    if seconds != seconds or seconds in (float("inf"), float("-inf")) or seconds <= 0:
        return DEFAULT_WORKER_SECONDS
    return max(MIN_WORKER_SECONDS, seconds)


def host_name() -> str:
    return _text(HOST_NAME).lower()


def live_recalls() -> bool:
    return _is_one(LIVE_RECALLS)


def live_links() -> bool:
    return _is_one(LIVE_LINKS)


def live_labels() -> bool:
    return _is_one(LIVE_LABELS)


def testpack_sets() -> Path | None:
    """The folder of shared test sets, or None when it is not set or is not a folder."""
    folder = _text(TESTPACK_SETS)
    return Path(folder) if folder and Path(folder).is_dir() else None


def reader_key() -> str:
    return _text(READER_KEY)


def pinned_now() -> str:
    return os.environ.get(NOW, "")


def notify_fails() -> bool:
    return os.environ.get(NOTIFY_FAIL, "") in ("1", "true", "yes")


def recall_failures() -> set:
    return {s.strip() for s in os.environ.get(RECALL_FAIL, "").split(",") if s.strip()}


def sim_mode() -> str:
    return _text(SIM_MODE) or "ok"
