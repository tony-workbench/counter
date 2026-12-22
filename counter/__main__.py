"""python3 -m counter <command>

  serve [--port N] [--host H] [--reader] [--allow-remote-reader]
                                run the web app and API (data in COUNTER_HOME or ./.counter-data); with a reader on, a
                                host other than this computer is refused unless --allow-remote-reader is given
  validate [--root DIR]         check every published number against its evidence file (repository root by default)
  products                      list every tool and its entry point
  ops status                    switches, data sources and paused capabilities (operator)
  ops off TARGET --reason R     switch off one rule, data source or capability (rule:..., source:..., capability:...)
  ops on TARGET                 switch it back on (not for paused capabilities: use resume)
  ops resume TARGET --impact-review R --fix R --retest R --user-correction R
                                resume a capability paused by a stop condition; every step needs a reference
  ops jobs                      failed and dead background jobs (outbox events) with their last error
  ops retry EVENT_ID            retry one job now (manual task retry) and run the queue once
  ops costs                     recorded costs by kind and product, and the cost per solved problem
  ops metrics                   completion, next use, payment and refund per product, and contribution per transaction
  ops backup DIR                back up the database, the files and the tombstone log to DIR
  ops restore DIR [--tombstones DIR_OR_LOG ...] [--newest]
                                restore a backup; deletions in every tombstone log stay deleted
"""
from __future__ import annotations

import argparse
import sys
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from .core.kit import Toolkit
    from .server import Platform


def _parser() -> argparse.ArgumentParser:
    """The command line: serve, validate, products and ops, with every option each takes."""
    p = argparse.ArgumentParser(prog="python3 -m counter", description="Counter")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--reader", action="store_true",
                   help="let the tools ask a reader model to read text and photos (key in the FAL_KEY environment variable); off by default, "
                        "and then nothing is sent off this computer")
    s.add_argument("--allow-remote-reader", action="store_true",
                   help="with --reader and a --host other than this computer: accept that anyone who can reach the server can use the reader")
    v = sub.add_parser("validate")
    v.add_argument("--root", default=None)
    sub.add_parser("products")
    o = sub.add_parser("ops")
    o.add_argument("action", choices=["status", "off", "on", "resume", "jobs", "retry", "costs", "metrics", "backup", "restore"])
    o.add_argument("target", nargs="?")
    o.add_argument("--reason", default="")
    o.add_argument("--impact-review", default="")
    o.add_argument("--fix", default="")
    o.add_argument("--retest", default="")
    o.add_argument("--user-correction", default="")
    o.add_argument("--tombstones", action="append", default=[])
    o.add_argument("--newest", action="store_true")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    a = _parser().parse_args(argv)
    if a.cmd == "ops":
        return _ops(a)
    if a.cmd == "serve":
        return _serve(a)
    if a.cmd == "validate":
        from .validate import main as vmain
        return vmain([a.root] if a.root else [])
    if a.cmd == "products":
        return _products()
    return 2


def _serve(a: argparse.Namespace) -> int:
    """Run the web app and API until it is stopped; 2 when the reader or the host it would listen on is refused."""
    from .server import RemoteReaderRefused, serve
    model = None
    if a.reader:
        from .core.reader import LiveReader, ReaderOff
        try:
            model = LiveReader()
        except ReaderOff as e:
            print(f"no reader: {e}")
            return 2
    try:
        serve(a.host, a.port, model=model, allow_remote_reader=a.allow_remote_reader)
    except RemoteReaderRefused as e:
        print(f"not started: {e}", file=sys.stderr)
        return 2
    return 0


def _products() -> int:
    """List every tool and its entry point."""
    from counter import PRODUCTS, SERVICES
    for name in PRODUCTS:
        print(f"{name:12s} python3 -m counter.{name} --help    web: /{name}/")
    for name in SERVICES:
        print(f"{name:12s} through the gateway: /{name}/...")
    return 0


def _ops(a: argparse.Namespace) -> int:
    import json

    from .core.lifecycle import RestoreRefused
    from .server import build
    kit, platform = build()
    try:
        code, out = _ops_run(a, kit, platform)
    except (ValueError, RestoreRefused) as exc:
        print(f"ops: {exc}", file=sys.stderr)
        return 1
    if code:
        return code
    print(json.dumps(out, indent=1, default=str))
    return 0


def _ops_run(a: argparse.Namespace, kit: Toolkit, platform: Platform) -> tuple[int, Any]:
    """Do one operator action. Returns (exit code, what to print); a code other than 0 was already explained on stderr."""
    from .core import ledger, outbox
    if a.action == "status":
        return 0, platform.status()
    if a.action == "jobs":
        return 0, outbox.jobs(kit.db)
    if a.action == "costs":
        return 0, ledger.cost_report(kit.db)
    if a.action == "metrics":
        return 0, {"products": ledger.metrics_report(kit.db), "contribution": ledger.contribution_report(kit.db)}
    if not a.target:
        print("ops: TARGET is required", file=sys.stderr)
        return 2, None
    return _ops_on_target(a, kit)


def _ops_on_target(a: argparse.Namespace, kit: Toolkit) -> tuple[int, Any]:
    """The operator actions that name a target: one job, a backup folder, or a rule, source or capability."""
    from .core import controls
    if a.action == "retry":
        return _ops_retry(a, kit)
    if a.action == "backup":
        return 0, {"backup": kit.lifecycle.backup(a.target)}
    if a.action == "restore":
        return 0, kit.lifecycle.restore(a.target, a.tombstones, newest=a.newest)
    if a.action == "off":
        return _ops_off(a, kit)
    if a.action == "on":
        return _ops_switch_on(a, kit)
    return 0, controls.resume(kit.db, a.target, {"impact_review": a.impact_review, "fix": a.fix,
                                                 "independent_retest": a.retest, "user_correction": a.user_correction})


def _ops_retry(a: argparse.Namespace, kit: Toolkit) -> tuple[int, Any]:
    from .core import outbox
    if not outbox.retry_now(kit.db, a.target):
        print(f"ops retry: no waiting or dead job {a.target}", file=sys.stderr)
        return 1, None
    queue = kit.run_queue()
    row = kit.db.one("SELECT state, attempts, last_error FROM events WHERE event_id=?", (a.target,))
    return 0, {"event_id": a.target, "retried": True, "queue": queue, "job": dict(row) if row else None}


def _ops_off(a: argparse.Namespace, kit: Toolkit) -> tuple[int, Any]:
    from .core import controls
    if not a.reason.strip():
        print("ops off: --reason is required", file=sys.stderr)
        return 2, None
    controls.switch_off(kit.db, a.target, a.reason)
    return 0, {"target": a.target, "state": "off", "reason": a.reason}


def _ops_switch_on(a: argparse.Namespace, kit: Toolkit) -> tuple[int, Any]:
    from .core import controls
    row = controls.state(kit.db, a.target)
    if row and row["state"] == "paused":
        print("ops on: this capability was paused by a stop condition; use ops resume", file=sys.stderr)
        return 2, None
    controls.switch_on(kit.db, a.target)
    return 0, {"target": a.target, "state": "on"}


if __name__ == "__main__":
    sys.exit(main())
