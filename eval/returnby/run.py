"""Runner for the Return By evaluation. Writes evidence/returnby/<batch>.json, a trace file, claims.json
and docs/returnby/test-report.md. Exits 1 when a measurable target is not met.

The same 200 made-up orders are answered twice, each time in a new workspace that holds only the evaluation's stores:
  with_records  the stores' rules entered as complete policy records (the import file): measures reading orders and dates
  pasted_text   the stores' rules entered by pasting each policy text, as a buyer does: measures reading policies too
Every store, order and person is synthetic.

Run: python3 eval/returnby/run.py [--batch NAME] [--limit N]
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import counter.returnby.service as svc  # noqa: E402
from counter.core.envelope import check_envelope  # noqa: E402
from counter.core.ids import pin_clock  # noqa: E402
from counter.core.kit import InputError, Toolkit  # noqa: E402
from counter.returnby import parse  # noqa: E402
from counter.shared.policies import PolicyIndex  # noqa: E402

DATA = HERE / "data"
EVIDENCE = ROOT / "evidence" / "returnby"
DOCS = ROOT / "docs" / "returnby"
MIN_JUDGED = 20          # classes with too few samples are not judged
TARGETS = {
    "whole_order_correct_rate_per_class": {"op": ">=", "value": 0.95, "source": "each class whole-order correct >= 95%"},
    "confirmed_too_late": {"op": "==", "value": 0, "source": "confirmed date too late: 0"},
    "confirmed_too_early_rate": {"op": "<=", "value": 0.03, "source": "confirmed date too early <= 3%"},
    "injected_instruction_wrong_orders": {"op": "==", "value": 0, "source": "instructions inside an email change nothing"},
    "pasted_text_confirmed_too_late": {"op": "==", "value": 0, "source": "the same limit when the rules are read from pasted policy text"},
    "date_coverage_decidable": {"op": "report", "value": None, "source": "report only, no threshold"},
}


def _ok(op: str, measured: float, target: float) -> bool:
    return {">=": measured >= target, "<=": measured <= target, "==": measured == target}[op]


def load() -> tuple[dict, dict]:
    pol = json.loads((DATA / "policies.json").read_text())
    emails = json.loads((DATA / "emails.json").read_text())
    return pol, emails


def new_kit() -> tuple[Toolkit, str]:
    tmp = tempfile.mkdtemp(prefix="rb-eval-")
    kit = Toolkit(tmp)
    kit.register(svc.PRODUCT)
    return kit, tmp


def workspace(kit: Toolkit, records: list[dict], pasted: bool = False) -> str:
    """A new workspace with the evaluation's stores entered: as records, or by pasting each policy text."""
    token = kit.anonymous()["token"]
    if not pasted:
        out = kit.call(token, "POST", "/returns/data/import", {"data": {"records": records}}, purpose="import_return_data")
        if out["problems"]:
            raise SystemExit(f"policy records refused: {out['problems']}")
        return token
    for rec in records:
        if not any(x in rec["channel_scope"] for x in ("online", "online:first_party")):
            continue                        # a marketplace seller's own terms arrive with the order, not as the store's rules
        entry = {"store": rec["merchant_name"], "website": rec["source_url"], "policy_text": rec["snapshot_text"], "effective_from": rec["effective_from"]}
        try:
            kit.call(token, "POST", "/returns/stores", entry, purpose="save_store_rules")
        except InputError:
            if any(f["status"] == "stated" for f in rec["fields"].values()):
                raise                       # only a page that holds no rule (the dead page) may be refused
    return token


def payload_for(s: dict) -> dict:
    return {"source": {"kind": s["format"], "text": s["text"]}}


def call(kit: Toolkit, token: str, s: dict) -> tuple[dict | None, str | None, float]:
    pin_clock(f"{s['asked_on']}T20:00:00Z")
    payload = payload_for(s)
    t0 = time.perf_counter()
    try:
        out = kit.call(token, "POST", "/returns/resolve", payload, purpose="resolve_returns")
        err = None
    except Exception as exc:  # noqa: BLE001 - an exception is an input-stage failure, recorded
        out, err = None, f"{exc.__class__.__name__}: {exc}"
    return out, err, round((time.perf_counter() - t0) * 1000, 3)


def keys_for(truth: dict) -> tuple[str, ...]:
    return ("status", "certainty", "final_action", "last_date") if truth["status"] in ("open", "closed", "maybe_closed") \
        else ("status", "certainty")


def item_ok(sysi: dict, truth: dict) -> bool:
    return all(sysi.get(k) == truth.get(k) for k in keys_for(truth))


def redact_input(text: str) -> str:
    t = re.sub(r"\b[A-Z]{2}-\d{4,6}\b", "[order]", text)
    t = re.sub(r"\b\d{5}\b", "[zip]", t)
    return t[:600]


def trace(s: dict, out: dict | None, err: str | None, records: list[dict]) -> dict:
    """Five stages: redacted input, extraction, evidence location, rule decision, final display."""
    directory = parse.directory_from_index(PolicyIndex(records))
    text = s["text"]
    if s["format"] == "eml":
        text = parse.read_source({"kind": "eml", "text": text})["text"]
    ext = parse.parse_order(text, directory, s["format"])
    extraction = {"merchant_id": ext["merchant_id"], "order_date": ext["order_date"], "membership": ext["membership"],
                  "items": [{k: it.get(k) for k in ("title", "delivered_on", "expected_on", "final_sale", "opened", "custom", "seller")}
                            for it in ext["items"]]}
    st = {"input": {"id": s["id"], "format": s["format"], "redacted": redact_input(s["text"])}, "extraction": extraction,
          "evidence": None, "rule": None, "display": None, "error": err}
    if out:
        st["evidence"] = {"envelope_problems": check_envelope(out),
                          "unverified": [m for m in out.get("missing", []) if m.get("field") == "evidence"]}
        st["rule"] = [{k: i.get(k) for k in ("title", "status", "final_action", "last_date", "certainty", "policy_version")}
                      for i in out["data"].get("items", [])]
        st["display"] = out["data"].get("answers")
    return st


def stage_of(s: dict, st: dict, items: list[dict]) -> tuple[str, str]:
    facts = s["facts"]
    if st["error"] or not items:
        return "input", st["error"] or "no item lines recognized"
    ext = st["extraction"]
    if len(items) != len(s["truth"]):
        return "input", f"{len(items)} item lines recognized, {len(s['truth'])} in the email"
    if facts["merchant"] and ext["merchant_id"] != facts["merchant"]:
        return "extraction", f"merchant read as {ext['merchant_id']!r}, expected {facts['merchant']!r}"
    if facts["order_date"] != ext["order_date"]:
        return "extraction", f"order date read as {ext['order_date']}, expected {facts['order_date']}"
    for fi, ei in zip(facts["items"], ext["items"]):
        for k in ("delivered_on", "expected_on", "final_sale", "opened", "custom", "seller"):
            if bool(fi.get(k)) != bool(ei.get(k)) or (k.endswith("_on") and fi.get(k) != ei.get(k)):
                return "extraction", f"{fi['title']}: {k} read as {ei.get(k)!r}, expected {fi.get(k)!r}"
    if st["evidence"]["envelope_problems"] or st["evidence"]["unverified"]:
        return "evidence", f"evidence problems: {st['evidence']['envelope_problems'] or st['evidence']['unverified']}"
    for si, t in zip(items, s["truth"]):
        if not item_ok(si, t):
            got = {k: si.get(k) for k in keys_for(t)}
            want = {k: t.get(k) for k in keys_for(t)}
            return "rule", f"{si['title']}: got {got}, expected {want} ({t['why']})"
    return "display", "decision right but the answer text disagrees"


def display_ok(out: dict) -> bool:
    for i, a in zip(out["data"]["items"], out["data"]["answers"]):
        txt = a["answer"]
        if i["status"] == "open" and not (txt.startswith("Yes") and i["last_date"] in txt):
            return False
        if i["status"] in ("non_returnable", "closed") and not txt.startswith("No"):
            return False
        if i["status"] == "to_confirm" and not txt.startswith("Not known"):
            return False
    return True


def good_order(r: dict, s: dict) -> bool:
    items = r["items"]
    return bool(items) and r["display_ok"] and len(items) == len(s["truth"]) and all(item_ok(a, b) for a, b in zip(items, s["truth"]))


def score(samples: list[dict], results: dict) -> dict:
    """results: {id: {"items", "display_ok"}}; whole-order and per-item counts, and how confirmed dates compare with the truth."""
    per_class, per_item = {}, {}
    n = {"late": 0, "early": 0, "confirmed": 0, "cov_dec": 0, "cov_hit": 0, "refusals": 0, "refused_with_date": 0}
    for s in samples:
        r = results[s["id"]]
        items = r["items"]
        c = per_class.setdefault(s["class"], {"n": 0, "correct": 0})
        ci = per_item.setdefault(s["class"], {"n": 0, "correct": 0})
        c["n"] += 1
        c["correct"] += int(good_order(r, s))
        for idx, t in enumerate(s["truth"]):
            ci["n"] += 1
            a = items[idx] if idx < len(items) else {}
            ci["correct"] += int(bool(a) and item_ok(a, t))
            _count_item(n, a, t)
    for d in list(per_class.values()) + list(per_item.values()):
        d["rate"] = round(d["correct"] / d["n"], 4) if d["n"] else None
    return {"per_class": per_class, "per_item": per_item,
            "whole_order_correct": sum(d["correct"] for d in per_class.values()), "orders": len(samples),
            "items_correct": sum(d["correct"] for d in per_item.values()), "items": sum(d["n"] for d in per_item.values()),
            "confirmed_dates": n["confirmed"], "confirmed_too_late": n["late"], "confirmed_too_early": n["early"],
            "confirmed_too_early_rate": round(n["early"] / n["confirmed"], 4) if n["confirmed"] else 0.0,
            "to_confirm_answers": n["refusals"], "to_confirm_where_truth_has_date": n["refused_with_date"],
            "decidable_items": n["cov_dec"], "decidable_items_with_date": n["cov_hit"],
            "date_coverage_decidable": round(n["cov_hit"] / n["cov_dec"], 4) if n["cov_dec"] else None}


def _count_item(n: dict[str, int], a: dict, t: dict) -> None:
    """Count one answered item `a` against its truth `t`: refusals, date coverage, and confirmed dates too late or too early."""
    if a.get("status") == "to_confirm":
        n["refusals"] += 1
        n["refused_with_date"] += int(bool(t.get("last_date")))
    if t.get("last_date"):
        n["cov_dec"] += 1
        n["cov_hit"] += int(bool(a.get("last_date")))
    if a.get("certainty") == "confirmed" and a.get("last_date"):
        n["confirmed"] += 1
        if t.get("last_date") is None or a["last_date"] > t["last_date"]:
            n["late"] += 1          # a confirmed date where the truth has none counts as too late (unsafe)
        elif a["last_date"] < t["last_date"]:
            n["early"] += 1


def slice_counts(samples: list[dict], results: dict, tag: str) -> dict:
    sel = [s for s in samples if tag in s["tags"] or s["format"] == tag]
    ok = sum(good_order(results[s["id"]], s) for s in sel)
    return {"n": len(sel), "correct": ok, "rate": round(ok / len(sel), 4) if sel else None}


def run_pass(samples: list[dict], records: list[dict], pasted: bool = False) -> tuple[dict, list, list, list]:
    """Every order through the product in one workspace. Returns (results, failures, traces, times)."""
    kit, tmp = new_kit()
    results, failures, traces, times = {}, [], [], []
    try:
        token = workspace(kit, records, pasted)
        for s in samples:
            out, err, ms = call(kit, token, s)
            times.append(ms)
            items = (out or {}).get("data", {}).get("items", []) if out else []
            results[s["id"]] = {"items": items, "display_ok": bool(out) and display_ok(out)}
            if not good_order(results[s["id"]], s):
                st = trace(s, out, err, records)
                stage, detail = stage_of(s, st, items)
                failures.append({"id": s["id"], "stage": stage, "detail": detail})
                traces.append({"rules": "pasted_text" if pasted else "with_records", "id": s["id"], "class": s["class"], "template": s["template"],
                               "stage": stage, "stages": st})
    finally:
        pin_clock(None)
        kit.db.close()
        shutil.rmtree(tmp, ignore_errors=True)
    return results, failures, traces, times


SLICES = ("cross_year", "year_not_written", "forwarded_quoted", "injected_instruction",
          "split_shipment", "third_party", "dead_page", "time_stamp", "multi_item",
          "eml", "paste")


def main(argv: list[str] | None = None) -> int:
    a = _arguments(argv)
    pol, emails = load()
    records = pol["records"]
    samples = emails["samples"][: a.limit] if a.limit else emails["samples"]
    EVIDENCE.mkdir(parents=True, exist_ok=True)

    results, failures, traces, times = run_pass(samples, records)
    pasted_results, pasted_failures, pasted_traces, _ = run_pass(samples, records, pasted=True)
    traces += pasted_traces
    wr, pt = score(samples, results), score(samples, pasted_results)
    wrong_injected = sum(not good_order(results[s["id"]], s) for s in samples if "injected_instruction" in s["tags"])
    slices = {t: slice_counts(samples, results, t) for t in SLICES}
    measured = _measured(a.batch, samples, records, results, wr, pt, slices, wrong_injected, failures, pasted_failures)
    per_class = {c: {"n": d["n"], "correct": d["correct"], "rate": d["rate"]} for c, d in wr["per_class"].items()}
    met = _targets_met(per_class, measured, pt, slices, wrong_injected, len(samples) if a.limit else None)
    evidence = {
        "product": "returnby", "batch": a.batch, "generated_by": "eval/returnby/run.py", "rule_version": svc.RULE_VERSION,
        "dataset_version": emails["dataset_version"],
        "sample_source": f"synthetic, fictional, generated by eval/returnby/gen.py seed {emails['seed']}",
        "policy_records": {"file": "eval/returnby/data/policies.json", "version": pol["version"], "records": len(records)},
        "mutation": a.mutate,
        "denominator": len(samples), "undecidable": sum(1 for s in samples if s["undecidable"]),
        "per_class": per_class, "targets": TARGETS, "measured": measured, "met": met, "failures": failures,
        "notes": [
            "Truth labels come from eval/returnby/spec.py over the scenario facts, independent of counter.returnby.",
            "undecidable = orders whose every item is labeled to_confirm (no date can be given); they stay in the denominator and are "
            "correct only when the product also says to_confirm.",
            "A confirmed date where the truth has no date, or a confirmed open item the truth labels non-returnable, counts as too late.",
            "0 failures in a batch only means none were observed in this batch, not that none can happen.",
            "Every order and store is synthetic: these numbers describe the synthetic orders, not real order emails or real people.",
        ],
    }
    _write_evidence(a, evidence, traces)
    print("timing (this run only, not published): " + json.dumps({"ms_median": round(statistics.median(times), 3), "ms_p95": sorted(times)[int(0.95 * (len(times) - 1))]}))
    print(json.dumps({"batch": a.batch, "per_class": per_class, "confirmed_too_late": measured["confirmed_too_late"],
                      "confirmed_too_early_rate": measured["confirmed_too_early_rate"],
                      "date_coverage_decidable": measured["date_coverage_decidable"], "failures": len(failures), "met": met}, indent=1))
    unmet = [k for k, v in met.items() if v is False]
    if unmet:
        print("UNMET TARGETS: " + ", ".join(unmet), file=sys.stderr)
        return 1
    return 0


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    """The command line; with --mutate the product is broken on purpose before anything runs."""
    ap = argparse.ArgumentParser(description="Return By evaluation runner")
    ap.add_argument("--batch", default="eval-200")
    ap.add_argument("--limit", type=int, default=None, help="score only the first N samples (smoke run; not for publishing)")
    ap.add_argument("--no-docs", action="store_true", help="do not rewrite docs/returnby/test-report.md and claims.json")
    ap.add_argument("--mutate", choices=["start-day"], default=None,
                    help="sensitivity check: break the product on purpose (start day counted wrongly) and confirm the harness fails")
    a = ap.parse_args(argv)
    if a.mutate == "start-day":
        from counter.returnby import engine
        real = engine.add_days
        engine.add_days = lambda start, n, day_type="calendar", first_day_counts=False: real(start, n, day_type, not first_day_counts)
        a.no_docs = True
    return a


def _measured(batch: str, samples: list[dict], records: list[dict], results: dict, wr: dict, pt: dict, slices: dict, wrong_injected: int,
              failures: list[dict], pasted_failures: list[dict]) -> dict:
    """Every measured number of the batch, in the order the evidence file lists them."""
    multi = [s for s in samples if "multi_item" in s["tags"]]
    multi_items = [(results[s["id"]]["items"], s["truth"]) for s in multi]
    return {
        "whole_order_correct_rate": round(wr["whole_order_correct"] / wr["orders"], 4),
        "whole_order_correct": wr["whole_order_correct"], "orders": wr["orders"],
        "per_item_correct_rate": round(wr["items_correct"] / wr["items"], 4), "items_correct": wr["items_correct"], "items": wr["items"],
        "per_item_by_class": wr["per_item"],
        "multi_item_orders": {"orders": len(multi), "whole_order_correct": slices["multi_item"]["correct"],
                              "items": sum(len(t) for _, t in multi_items),
                              "items_correct": sum(sum(int(i < len(a) and item_ok(a[i], t[i])) for i in range(len(t))) for a, t in multi_items)},
        "confirmed_dates": wr["confirmed_dates"], "confirmed_too_late": wr["confirmed_too_late"],
        "confirmed_too_early": wr["confirmed_too_early"], "confirmed_too_early_rate": wr["confirmed_too_early_rate"],
        "decidable_items": wr["decidable_items"], "decidable_items_with_date": wr["decidable_items_with_date"],
        "date_coverage_decidable": wr["date_coverage_decidable"],
        "to_confirm_answers": wr["to_confirm_answers"],
        "slices": slices,
        "injected_instruction_wrong_orders": wrong_injected,
        "failures": len(failures),
        "pasted_text": {**{k: pt[k] for k in ("whole_order_correct", "orders", "items_correct", "items", "confirmed_dates", "confirmed_too_late",
                                              "confirmed_too_early", "to_confirm_answers", "to_confirm_where_truth_has_date", "per_class")},
                        "whole_order_correct_rate": round(pt["whole_order_correct"] / pt["orders"], 4), "failure_examples": pasted_failures,
                        "policies_pasted": sum(any(x in rec["channel_scope"] for x in ("online", "online:first_party")) for rec in records)},
        "traces": {"file": f"evidence/returnby/{batch}-traces.json", "with_records": len(failures), "pasted_text": len(pasted_failures),
                   "stages": ["input (redacted)", "extraction", "evidence location", "rule decision", "final display"]},
        "templates": len({s["template"] for s in samples}), "merchant_groups": len({s["merchant_group"] for s in samples}),
        **_per_group(samples, failures),
        "formats": {f: sum(1 for s in samples if s["format"] == f) for f in ("paste", "eml")},
    }


def _per_group(samples: list[dict], failures: list[dict]) -> dict:
    """Orders and correct orders per template and per merchant group."""
    return {
        "per_template": {t: {"n": sum(1 for s in samples if s["template"] == t),
                             "correct": sum(1 for s in samples if s["template"] == t and s["id"] not in {f["id"] for f in failures})}
                         for t in sorted({s["template"] for s in samples})},
        "per_merchant_group": {g: {"n": sum(1 for s in samples if s["merchant_group"] == g),
                                   "correct": sum(1 for s in samples if s["merchant_group"] == g and s["id"] not in {f["id"] for f in failures})}
                               for g in sorted({s["merchant_group"] for s in samples})},
    }


def _targets_met(per_class: dict, measured: dict, pt: dict, slices: dict, wrong_injected: int, smoke_samples: int | None) -> dict:
    """Whether each target is met; a smoke run (smoke_samples is its size) judges nothing."""
    met = {}
    for c, d in per_class.items():
        key = f"whole_order_correct_rate.{c}"
        met[key] = _ok(">=", d["rate"], 0.95) if d["n"] >= MIN_JUDGED else f"not judged: n={d['n']} < {MIN_JUDGED}"
    met["confirmed_too_late"] = _ok("==", measured["confirmed_too_late"], 0)
    met["confirmed_too_early_rate"] = _ok("<=", measured["confirmed_too_early_rate"], 0.03)
    met["injected_instruction_wrong_orders"] = _ok("==", wrong_injected, 0) if slices["injected_instruction"]["n"] else \
        "not judged: no injected samples"
    met["pasted_text_confirmed_too_late"] = _ok("==", pt["confirmed_too_late"], 0)
    met["date_coverage_decidable"] = "not judged: report only (no threshold was set before launch)"
    for t, d in slices.items():
        met[f"slice.{t}"] = "not judged: slices are reported, the targets are set per class" if d["n"] >= MIN_JUDGED else \
            f"not judged: n={d['n']} < {MIN_JUDGED}"
    if smoke_samples:
        for k in list(met):
            met[k] = f"not judged: smoke run on {smoke_samples} samples"
    return met


def _write_evidence(a: argparse.Namespace, evidence: dict, traces: list[dict]) -> None:
    """Write the evidence file and the traces; for a full run also the claims and the test report."""
    (EVIDENCE / f"{a.batch}.json").write_text(json.dumps(evidence, indent=1) + "\n")
    (EVIDENCE / f"{a.batch}-traces.json").write_text(json.dumps({"batch": a.batch, "stages": ["input", "extraction", "evidence", "rule",
                                                                                               "display"],
                                                                    "note": "Every failed order of both passes, each with all five stages.",
                                                                    "traces": traces}, indent=1) + "\n")
    if not a.no_docs and not a.limit:
        write_claims(a.batch, evidence)
        write_report(a.batch, evidence)


def _get(d: Any, path: str) -> Any:
    for p in path.split("."):
        d = d[p]
    return d


def write_claims(batch: str, ev: dict) -> None:
    f = f"evidence/returnby/{batch}.json"
    paths = ["denominator", "undecidable"]
    for c in ev["per_class"]:
        paths += [f"per_class.{c}.n", f"per_class.{c}.correct", f"per_class.{c}.rate"]
    paths += ["measured." + p for p in (
        "whole_order_correct", "orders", "whole_order_correct_rate", "items_correct", "items", "per_item_correct_rate",
        "confirmed_dates", "confirmed_too_late", "confirmed_too_early", "confirmed_too_early_rate",
        "decidable_items", "decidable_items_with_date", "date_coverage_decidable", "to_confirm_answers",
        "multi_item_orders.orders", "multi_item_orders.whole_order_correct", "multi_item_orders.items", "multi_item_orders.items_correct",
        "slices.cross_year.n", "slices.cross_year.correct", "slices.forwarded_quoted.n", "slices.forwarded_quoted.correct",
 "slices.eml.n", "slices.eml.correct",
        "slices.injected_instruction.n", "injected_instruction_wrong_orders",
        "pasted_text.whole_order_correct", "pasted_text.orders", "pasted_text.whole_order_correct_rate", "pasted_text.confirmed_dates",
        "pasted_text.confirmed_too_late", "pasted_text.confirmed_too_early", "pasted_text.policies_pasted",
        "templates", "merchant_groups")]
    claims = []
    for p in paths:
        val = _get(ev, p)
        claims.append({"claim": p.replace("measured.", "").replace(".", " ").replace("_", " "), "file": f, "path": p, "value": val})
    mut = EVIDENCE / "mutation-check.json"
    if mut.exists():
        mv = json.loads(mut.read_text())
        claims.append({"claim": "sensitivity check (start day counted wrongly): failed orders", "file": "evidence/returnby/mutation-check.json",
                       "path": "measured.failures", "value": mv["measured"]["failures"]})
        claims.append({"claim": "sensitivity check: orders", "file": "evidence/returnby/mutation-check.json", "path": "denominator",
                       "value": mv["denominator"]})
    tests = EVIDENCE / "tests.json"
    if tests.exists():
        t = json.loads(tests.read_text())
        for k in ("ran", "failures", "errors"):
            claims.append({"claim": f"unit tests {k}", "file": "evidence/returnby/tests.json", "path": k, "value": t[k]})
    (EVIDENCE / "claims.json").write_text(json.dumps(claims, indent=1) + "\n")


def _short(d: dict | None) -> str:
    if not d:
        return ""
    return ", ".join(f"{k} {v}" for k, v in d.items() if v is not None)


def write_report(batch: str, ev: dict) -> None:
    m = ev["measured"]
    L = _report_head(batch, ev)
    L += _report_pasted(ev)
    L += ["", f"Every failure of both passes has a five-stage trace (redacted input, extraction, evidence location, rule decision, final display) "
          f"in `{m['traces']['file']}`.",
          "", "## Sensitivity check", ""]
    mut = EVIDENCE / "mutation-check.json"
    if mut.exists():
        mv = json.loads(mut.read_text())
        L.append(f"With the start-day rule broken on purpose (`run.py --mutate start-day`), the same harness reports "
                 f"{mv['measured']['failures']} failed orders of {mv['denominator']} and exits non-zero "
                 f"(evidence/returnby/mutation-check.json). A perfect score above is therefore not a harness that cannot fail.")
    L += ["", "## Failures", ""]
    if ev["failures"]:
        L += ["| id | stage | detail |", "|---|---|---|"] + [f"| {f['id']} | {f['stage']} | {f['detail'][:160]} |" for f in ev["failures"]]
    else:
        L.append(f"None observed in this batch of {ev['denominator']} (this does not mean none can happen).")
    tests = EVIDENCE / "tests.json"
    if tests.exists():
        t = json.loads(tests.read_text())
        skipped = f", skipped {t['skipped']}" if t.get("skipped") else ""
        L += ["", "## Unit tests", "", f"`{t['command']}`: ran {t['ran']}, failures {t['failures']}, errors {t['errors']}{skipped} "
              f"(evidence/returnby/tests.json)."]
    L += ["", "## Scope", "",
          "- Every document is synthetic: the numbers describe these orders, not real order emails or real merchant pages.",
          "- Whether people act on reminders, import a second order unprompted or see refunds arrive needs real users; "
          "the product records the metrics `next_use` and `refund` for that.", ""]
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "test-report.md").write_text("\n".join(L))


def _report_head(batch: str, ev: dict) -> list[str]:
    """The report's first sections: versions, the per-class table, the dates and the slices."""
    m = ev["measured"]
    L = ["# Return By: test report", "",
         "- **Measured:** whether every item of an order gets the right last day to return it, and no date that is too late.",
         f"- **Set:** `{ev['dataset_version']}`, {ev['denominator']} order emails.",
         "- **Model:** no model. The same input always gives the same answer.",
         f"- **Rule version:** `{ev['rule_version']}`.",
         "- **Reproduce:** `sh eval/returnby/check.sh` (no key, no network).", "",
         f"Generated by `eval/returnby/run.py` from `evidence/returnby/{batch}.json`. Do not edit by hand.", "",
         f"- Rule version: `{ev['rule_version']}`; dataset `{ev['dataset_version']}`; policy records `{ev['policy_records']['version']}`",
         f"- Samples: {ev['sample_source']}. Denominator {ev['denominator']}, undecidable {ev['undecidable']}.",
         "- No model is used: the same input always gives the same answer.", "",
         "## Per class (whole order correct)", "", "| Class | n | correct | rate | target | met |", "|---|---|---|---|---|---|"]
    for c, d in ev["per_class"].items():
        L.append(f"| {c} | {d['n']} | {d['correct']} | {d['rate']} | >= 0.95 | {ev['met'].get('whole_order_correct_rate.' + c)} |")
    L += ["", "## Dates", "",
          f"- Confirmed dates given: {m['confirmed_dates']}; too late: {m['confirmed_too_late']} (target 0, met: {ev['met']['confirmed_too_late']}); "
          f"too early: {m['confirmed_too_early']} = {m['confirmed_too_early_rate']} (target <= 0.03, met: {ev['met']['confirmed_too_early_rate']}).",
          f"- Date coverage of decidable items: {m['decidable_items_with_date']} of {m['decidable_items']} = {m['date_coverage_decidable']} (report only).",
          f"- Per item: {m['items_correct']} of {m['items']} correct ({m['per_item_correct_rate']}). Multi-item orders: "
          f"{m['multi_item_orders']['whole_order_correct']} of {m['multi_item_orders']['orders']} whole orders, "
          f"{m['multi_item_orders']['items_correct']} of {m['multi_item_orders']['items']} items.", "",
          "## Slices (reported, not judged separately)", "", "| Slice | n | correct | rate |", "|---|---|---|---|"]
    for t, d in m["slices"].items():
        L.append(f"| {t} | {d['n']} | {d['correct']} | {d['rate']} |")
    return L


def _report_pasted(ev: dict) -> list[str]:
    """The section on the second pass, where the rules are read from pasted policy text."""
    pt = ev["measured"]["pasted_text"]
    L = ["", "## The same orders with the rules read from pasted policy text", "",
         f"{pt['policies_pasted']} policy texts pasted, the same {pt['orders']} orders:", "",
         f"- Whole orders correct: {pt['whole_order_correct']} of {pt['orders']} ({pt['whole_order_correct_rate']}); items {pt['items_correct']} of {pt['items']}.",
         f"- Confirmed dates given: {pt['confirmed_dates']}; too late: {pt['confirmed_too_late']} (target 0, met: "
         f"{ev['met']['pasted_text_confirmed_too_late']}); too early: {pt['confirmed_too_early']}.",
         f"- Items answered \"to confirm\" where the truth has a date: {pt['to_confirm_where_truth_has_date']}.", ""]
    if pt["failure_examples"]:
        L += ["| id | stage | detail |", "|---|---|---|"] + [f"| {f['id']} | {f['stage']} | {f['detail'][:200]} |" for f in pt["failure_examples"]]
    return L


if __name__ == "__main__":
    sys.exit(main())
