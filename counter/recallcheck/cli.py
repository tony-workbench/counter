"""python3 -m counter.recallcheck <command>

  check --category C [--brand B --model M --lot L --serial S --date D --product P --make K --year Y --best-by D --upc U]
        --notices FILE       compare one label with the notices in FILE
  batch --file ITEMS.json --notices FILE [--save --alerts new_notice,notice_update]
                             check many labels at once; nothing is saved unless --save
  notices --file FILE        show what is read from each notice in FILE, and what it leaves open
  template                   print an empty notice file to fill in
  evaluation                 the evaluation numerators and denominators
  sources                    list sources, coverage, alerts allowed or not, entered or live

A notice FILE is JSON: a record or response of the official CPSC, NHTSA or openFDA interface, or the file that
"template" prints and the web page exports. Without --notices the answer is "no notices to compare with yet".

Data: COUNTER_HOME (default: a temporary folder, removed afterwards; --save needs COUNTER_HOME). COUNTER_LIVE_RECALLS=1 queries the official interfaces instead of a file.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile

from .. import config
from ..core.kit import InputError, Toolkit
from . import engine, notices

LABEL_FLAGS = (("--brand", "brand"), ("--model", "model"), ("--lot", "lot"), ("--serial", "serial"), ("--date", "production_date"),
               ("--product", "product_name"), ("--make", "make"), ("--year", "model_year"), ("--best-by", "best_by"), ("--upc", "upc"),
               ("--vin", "vin"))
EMPTY_NOTICE = {"category": "", **{k: "" for k in notices.FORM_FIELDS}}


def template() -> dict:
    return {"format": notices.DATA_FORMAT, "notices": [{"form": dict(EMPTY_NOTICE)}], "categories": list(engine.CATEGORIES)}


def _short(r: dict) -> dict:
    d = r.get("data", {})
    return {"result_id": r.get("result_id"), "status": r.get("status"), "status_text": d.get("status_text"), "summary": d.get("summary"),
            "candidates": [{"notice": c["notice_number"], "verdict": c["verdict"],
                            "conditions": [f"{x['field_name']}: {x['notice_condition']} | label {x['label_value'] or '-'} | {x['state']}"
                                           + (f" ({x['note']})" if x["note"] else "") for x in c["conditions"]],
                            "official_link": c["official_link"], "remedy": c["remedy_quote"]} for c in d.get("candidates", [])],
            "missing": [m["ask"] or m["reason"] for m in r.get("missing", []) if m.get("blocking")],
            "compared_with": d.get("snapshot_notice"), "sources_unchecked": d.get("sources_unchecked", []), "rule_version": r.get("rule_version")}


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if not text.strip():
        raise ValueError(f"{path} is empty: print a file to fill in with the template command")
    return text


def _run(a: argparse.Namespace, p: argparse.ArgumentParser) -> dict:
    from .service import PRODUCT
    if a.cmd == "template":
        return template()
    given = config.home_given()
    if getattr(a, "save", False) and not given:
        p.error("--save keeps the labels in COUNTER_HOME; set it to a folder first")
    home = given or tempfile.mkdtemp(prefix="dk-recall-")
    kit = Toolkit(home).register(PRODUCT)
    try:
        t = kit.anonymous()["token"]
        loaded = None
        if getattr(a, "notices", None):
            loaded = kit.call(t, "POST", "/recalls/notices", {"json": _read(a.notices)}, purpose="add_recall_notices")
        skipped = {"notices_skipped": loaded["skipped"]} if loaded and loaded["skipped"] else {}
        if a.cmd == "check":
            ids = {key: getattr(a, key) for _, key in LABEL_FLAGS if getattr(a, key)}
            return {**_short(kit.call(t, "POST", "/recalls/check", {"category": a.category, "identifiers": ids}, purpose="check_recalls")), **skipped}
        if a.cmd == "batch":
            data = json.loads(_read(a.file))
            payload = {"items": data.get("items") if isinstance(data, dict) else data}
            if a.save:
                payload.update(save=True, alerts=[x for x in a.alerts.split(",") if x])
            return {**kit.call(t, "POST", "/recalls/batch", payload, purpose="check_recalls_batch"), **skipped}
        if a.cmd == "notices":
            return {"notices": [{k: n[k] for k in ("number", "title", "source_name", "kind", "reads", "gaps", "link")} for n in loaded["notices"]],
                    "skipped": loaded["skipped"]}
        if a.cmd == "sources":
            return kit.call(t, "GET", "/recalls/sources", {}, purpose="recall_sources_status")
        return kit.call(t, "GET", "/recalls/evaluation", {}, purpose="recall_evaluation_summary")
    finally:
        kit.db.close()
        if not given:
            shutil.rmtree(home, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m counter.recallcheck", description="Recall Check: compare a product label with recall notices you enter")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="compare one label with your notices")
    c.add_argument("--category", required=True, help=", ".join(engine.CATEGORIES))
    for flag, key in LABEL_FLAGS:
        c.add_argument(flag, dest=key, default=None)
    b = sub.add_parser("batch", help="check many labels at once (nothing saved unless --save)")
    b.add_argument("--file", required=True, help="JSON file: a list of {ref, category, identifiers} or {\"items\": [...]}")
    b.add_argument("--save", action="store_true", help="save every label and its result in COUNTER_HOME")
    b.add_argument("--alerts", default="", help="comma-separated alerts for saved labels: " + ", ".join(("new_notice", "notice_update")))
    for x in (c, b):
        x.add_argument("--notices", default=None, help="JSON file with the recall notices to compare with")
    n = sub.add_parser("notices", help="show what is read from a notice file")
    n.add_argument("--file", dest="notices", required=True)
    sub.add_parser("template", help="print an empty notice file to fill in")
    sub.add_parser("sources", help="list sources and their status")
    sub.add_parser("evaluation", help="evaluation numerators and denominators")
    a = p.parse_args(argv)
    try:
        out = _run(a, p)
    except (InputError, OSError, ValueError) as exc:
        print(f"recallcheck: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
