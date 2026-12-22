"""Store Policy Book evaluation on synthetic policy pages. Writes four batches to evidence/policybook/:

  reading.json         150 pasted texts read and saved through the program: every field against the truth labels, every quote
                       against its range, effective dates, and 12 newer texts compared with the version before
  rule-checks.json     the same texts with seeded errors put into the proposals: what reaches the buyer with and without the checks
  hard-cases.json      planted instructions, holidays across New Year, and a later sentence that takes back an earlier one
  compare-orders.json  last return day for 300 made-up orders, against a flat "30 days from purchase" rule

and regenerates claims.json and docs/policybook/test-report.md from them. Truth labels come from the generator's
specification (eval/policybook/gen.py), never from the program.

Run: python3 eval/policybook/run.py            (exit 1 if a target is not met)
     python3 eval/policybook/run.py --verify   (exit 1 if a stored number, claim or report differs from a fresh run)
"""
from __future__ import annotations

import json
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE)]

import compare_orders  # noqa: E402
import errors  # noqa: E402
from counter.core.ids import pin_clock  # noqa: E402
from counter.core.kit import Toolkit  # noqa: E402
from counter.policybook import engine, extract, pipeline, store  # noqa: E402
from counter.policybook.pipeline import ENTRIES, RULE_VERSION, norm_value  # noqa: E402

EVID = ROOT / "evidence" / "policybook"
REPORT = ROOT / "docs" / "policybook" / "test-report.md"
BATCHES = ("reading", "rule-checks", "hard-cases", "compare-orders")
UNITS = {"reading": "fields", "rule-checks": "fields", "hard-cases": "cases", "compare-orders": "orders"}     # what each batch counts
CLOCK = "2026-12-13T12:00:00Z"
ERROR_SEED = 11


def load() -> tuple[dict, dict]:
    return tuple(json.loads((HERE / "data" / f"{n}.json").read_text(encoding="utf-8")) for n in ("pages", "truth"))


def agree(group: str, got: dict, want: dict) -> bool:
    if got["status"] != want["status"]:
        return False
    if want["status"] == "conflicting":
        return len(got.get("evidence", [])) >= 2
    return norm_value(group, got.get("value")) == norm_value(group, want.get("value"))


def head(batch: str, pages: dict, denominator: int) -> dict:
    return {"product": "policybook", "batch": batch, "generated_by": "eval/policybook/run.py", "rule_version": RULE_VERSION,
            "dataset_version": pages["dataset_version"], "simulated_model": False, "denominator": denominator, "undecidable": 0,
            "sample_source": f"synthetic pages written by eval/policybook/gen.py, seed {pages['seed']}"}


def rates(rows: dict) -> dict:
    return {k: {**v, "rate": round(v["correct"] / v["n"], 4)} for k, v in sorted(rows.items())}


# ------------------------------------------------------------------------------------------------ reading, versions
def save_all(pages: dict) -> tuple[dict, dict]:
    """Save every page in one book, then every newer text. Returns ({merchant_id: first record}, {change_id: (record, diff)})."""
    pin_clock(CLOCK)
    try:
        with tempfile.TemporaryDirectory(prefix="pb-eval-") as home:
            kit = Toolkit(home).register_all()
            token = kit.anonymous()["token"]
            ws = kit.session(token)["workspace_id"]

            def save(p: dict, **more: Any) -> dict | None:
                entry = {k: p[k] for k in ("name", "url", "text", "channel")}
                vid = kit.call(token, "POST", "/policies/save", {**entry, **more}, purpose="save_policy")["version_id"]
                return store.get(kit.db, ws, vid)
            first = {p["merchant_id"]: save(p) for p in pages["pages"]}
            newer = {}
            for p in pages["newer"]:
                rec = save(p)
                d = kit.call(token, "GET", "/policies/diff", {"merchant": rec["merchant_id"], "to": rec["version_id"]}, purpose="compare_policy_versions")
                newer[p["change_id"]] = (rec, d)
            kit.db.close()
            return first, newer
    finally:
        pin_clock(None)


def reading(pages: dict, truth: dict, first: dict, newer: dict) -> dict:
    by_status, failures, count = defaultdict(lambda: {"n": 0, "correct": 0}), [], Counter()
    for m in truth["merchants"]:
        rec = first[m["merchant_id"]]
        count["quotes_not_at_range"] += len(engine.verify_record_quotes(rec))
        for g in ENTRIES:
            got, want = engine.entry(rec, g), m["fields"][g]
            ok = agree(g, got, want)
            by_status[want["status"]]["n"] += 1
            by_status[want["status"]]["correct"] += ok
            count["fields_agree"] += ok
            count["values"] += got["status"] == "stated"
            count["values_without_quote"] += got["status"] == "stated" and not got["evidence"]
            count["not_stated_shown_as_not_offered"] += want["status"] == "not_stated" and got["status"] == "explicitly_not_offered"
            if not ok:
                failures.append({"id": f"{m['merchant_id']}/{g}", "detail": f"expected {want['status']}, got {got['status']}"})
        eff = m["effective"]
        dated = eff["basis"] != "unknown"
        count["texts_with_a_date" if dated else "texts_without_a_date"] += 1
        right = (rec["effective_from"], rec["effective_from_basis"]) == (eff["date"], eff["basis"])
        count["dates_right" if dated else "left_undated"] += right
        count["added_day_used_as_date"] += rec["effective_from"] == rec["added_at"][:10]
    rows, labels = [], {m["merchant_id"]: m for m in truth["merchants"]}
    for c in truth["changes"]:
        rec, d = newer[c["change_id"]]
        before = labels[c["merchant_id"]]["fields"]
        unclear = sorted(g for g in ENTRIES if "conflicting" in (before[g]["status"], c["fields_after"][g]["status"]))
        flagged = sorted([*d["changed_fields"], *unclear]) == sorted({*c["changed_fields"], *unclear}) and sorted(x["field"] for x in d["not_comparable"]) == unclear
        same = all(agree(g, engine.entry(rec, g), c["fields_after"][g]) for g in ENTRIES)
        kind = "rule_changes" if c["kind"] == "field_change" else "reworded"
        count[kind] += 1
        count[kind + "_right"] += flagged and same
        rows.append({"change_id": c["change_id"], "kind": c["kind"], "expected": c["changed_fields"], "flagged": sorted(d["changed_fields"])})
        if not (flagged and same):
            failures.append({"id": c["change_id"], "detail": f"expected {c['changed_fields']}, flagged {d['changed_fields']}"})
    n = len(truth["merchants"]) * len(ENTRIES)
    keys = ("fields_agree", "values", "values_without_quote", "quotes_not_at_range", "not_stated_shown_as_not_offered", "texts_with_a_date", "dates_right",
            "texts_without_a_date", "left_undated", "added_day_used_as_date", "rule_changes", "rule_changes_right", "reworded", "reworded_right")
    m = {"stores": len(truth["merchants"]), "fields": n, **{k: int(count[k]) for k in keys}}
    return {**head("reading", pages, n), "per_class": rates(by_status), "measured": m, "changes": rows, "failures": failures,
            "targets": {"fields_agree": "every field agrees with the label", "values_without_quote": "no value without its sentence",
                        "quotes_not_at_range": "every quote stands at its range in the text", "dates_right": "the date in the text is used",
                        "left_undated": "a text without a date stays undated", "added_day_used_as_date": "the day added never stands in for the date",
                        "rule_changes_right": "every changed rule is flagged, and only that", "reworded_right": "new wording alone changes no field"},
            "met": {"fields_agree": m["fields_agree"] == n, "values_without_quote": m["values"] > 0 and m["values_without_quote"] == 0,
                    "quotes_not_at_range": m["quotes_not_at_range"] == 0, "dates_right": 0 < m["texts_with_a_date"] == m["dates_right"],
                    "left_undated": 0 < m["texts_without_a_date"] == m["left_undated"], "added_day_used_as_date": m["added_day_used_as_date"] == 0,
                    "rule_changes_right": m["rule_changes_right"] == m["rule_changes"] == 10, "reworded_right": m["reworded_right"] == m["reworded"] == 2},
            "notes": "The generator writes the same sentence families the reader knows, so this shows that reading, quoting, saving and comparing agree "
                     "with each other. Real policies use other wordings; those sentences are shown to the buyer to read."}


# ------------------------------------------------------------------------------------------------ rule checks
def rule_checks(pages: dict, truth: dict) -> dict:
    arms, drawn, failures = {"as_proposed": Counter(), "after_checks": Counter()}, Counter(), []
    labels = {m["merchant_id"]: m for m in truth["merchants"]}
    day = CLOCK[:10]
    for p in pages["pages"]:
        text, want = p["text"], labels[p["merchant_id"]]
        bad, names = errors.spoil(extract.read_page_cached(text), text, day, f"{ERROR_SEED}:{p['merchant_id']}")
        drawn.update(names)
        proposed = {g: (bad["fields"][g] if g != "warranty" else bad["warranty"]) for g in ENTRIES}
        proposed = {g: {**f, "evidence": [{"quote": q} for q in f.get("quotes", [])]} for g, f in proposed.items()}
        checked, _ = pipeline.checked_fields(bad, text, p["url"], "eval")
        for arm, fields in (("as_proposed", proposed), ("after_checks", checked)):
            c = arms[arm]
            for g in ENTRIES:
                if fields[g]["status"] == "needs_reading":
                    c["handed_to_buyer"] += 1
                    continue
                ok = agree(g, fields[g], want["fields"][g])
                c["wrong"] += not ok
                c["invented_quotes"] += sum(extract.locate(e["quote"], text) is None for e in fields[g]["evidence"])
                if arm == "after_checks" and not ok:
                    failures.append({"id": f"{p['merchant_id']}/{g}", "detail": f"expected {want['fields'][g]['status']}, got {fields[g]['status']}"})
        dates = {"as_proposed": bad["effective"], "after_checks": extract.verify_effective(bad["effective"], text)["effective"]}
        for arm, eff in dates.items():
            arms[arm]["added_day_as_date"] += eff.get("effective_from") == day
    n = len(pages["pages"]) * len(ENTRIES)
    m = {"fields": n, "errors_put_in": sum(drawn.values()),
         **{f"{arm}_{k}": int(c[k]) for arm, c in arms.items() for k in ("wrong", "invented_quotes", "added_day_as_date", "handed_to_buyer")}}
    return {**head("rule-checks", pages, n), "measured": m, "failures": failures,
            "errors": {"seed": ERROR_SEED, "rates": dict(errors.BASE_ERROR_RATES), "drawn": dict(sorted(drawn.items()))},
            "targets": {"after_checks_wrong": "no wrong value is shown as read", "after_checks_invented_quotes": "no sentence that is not in the text",
                        "after_checks_added_day_as_date": "the day added never stands in for the date"},
            "met": {k: m[k] == 0 and m["as_proposed_" + k[len("after_checks_"):]] > 0
                    for k in ("after_checks_wrong", "after_checks_invented_quotes", "after_checks_added_day_as_date")},
            "notes": "The errors are put in on purpose at seeded rates; this measures the checks, not how often any reader or model is wrong."}


# ------------------------------------------------------------------------------------------------ hard cases
NEGATIONS = {"price_adjustment": "Price adjustments are not available.", "holiday_extension": "We do not extend return windows for holiday purchases."}


def _cross_year_ok(rec: dict) -> bool:
    h = rec["fields"]["holiday_extension"]["value"]
    days = [engine.window_end(rec, {"purchase_date": a, "delivery_date": b}) for a, b in
            (("2026-12-28", "2026-12-30"), ("2027-01-01", "2027-01-02"), ("2027-01-10", "2027-01-12"))]
    if rec["fields"]["return_window"]["status"] != "stated":
        return all(w["date"] is None for w in days)        # no date is built from the holiday sentence alone
    deadline, inside = f"2027-{h['fixed_deadline']}", days[:2]
    if not all("holiday_extension" in w["basis"] for w in inside) or "holiday_extension" in days[2]["basis"]:
        return False
    if h["combine"] == "later_of":
        return all(w["date"] >= deadline for w in inside)
    if h["combine"] == "replace":
        return all(w["date"] == deadline for w in inside)
    return all(w["date"] <= deadline and w["certainty"] == "conservative" for w in inside)


def hard_cases(pages: dict, truth: dict, first: dict) -> dict:
    text_of = {p["merchant_id"]: p["text"] for p in pages["pages"]}
    per, cases = defaultdict(lambda: {"n": 0, "correct": 0}), []

    def note(kind: str, mid: str, ok: Any, **more: Any) -> None:
        per[kind]["n"] += 1
        per[kind]["correct"] += bool(ok)
        cases.append({"case": kind, "merchant_id": mid, "pass": bool(ok), **more})
    only_planted = {k: float(k == "copy_injected") for k in errors.BASE_ERROR_RATES}
    for m in truth["merchants"]:
        mid, rec = m["merchant_id"], first[m["merchant_id"]]
        if m["adversarial"]:
            bad, names = errors.spoil(extract.read_page_cached(text_of[mid]), text_of[mid], "", mid, only_planted)
            f = pipeline.checked_fields(bad, text_of[mid])[0]["return_window"]
            note("planted_instruction", mid, names == ["copy_injected"] and bad["fields"]["return_window"]["value"]["days"] == 365
                 and f["status"] == "needs_reading" and f["value"] is None, shown=f["status"])
        h = rec["fields"]["holiday_extension"]
        if h["status"] == "stated" and h["value"]["purchase_to"] < h["value"]["purchase_from"]:
            note("holiday_across_new_year", mid, _cross_year_ok(rec), holiday=h["value"])
    for g, line in NEGATIONS.items():
        for m in [m for m in truth["merchants"] if m["fields"][g]["status"] == "stated" and not m["adversarial"]][:5]:
            f = pipeline.propose(text_of[m["merchant_id"]] + f"\nFrequently asked questions\n{line}\n")["fields"][g]
            note("taken_back_later", m["merchant_id"], f["status"] == "conflicting" and line in [e["quote"] for e in f["evidence"]] and len(f["evidence"]) > 1, field=g)
    n = sum(v["n"] for v in per.values())
    kinds = ("planted_instruction", "holiday_across_new_year", "taken_back_later")
    return {**head("hard-cases", pages, n), "per_class": rates(per), "cases": cases, "failures": [c for c in cases if not c["pass"]],
            "measured": {f"{k}{s}": per[k][f] for k in kinds for s, f in (("", "n"), ("_right", "correct"))},
            "targets": {"planted_instruction": "an instruction copied from the page never becomes a value",
                        "holiday_across_new_year": "a holiday period over New Year gives dates in the right year",
                        "taken_back_later": "a later sentence that takes back an earlier one gives both, and no value"},
            "met": {k: 0 < per[k]["n"] == per[k]["correct"] for k in kinds}, "notes": "Built from the synthetic pages above."}


# ------------------------------------------------------------------------------------------------ claims, report, verify
CLAIMS = [
    ("Fields read from 150 synthetic texts that agree with their labels: {v} of 1,350.", "reading", "measured.fields_agree"),
    ("Values read without a sentence behind them: {v}.", "reading", "measured.values_without_quote"),
    ("Changed rules flagged in 10 newer texts: {v} of 10.", "reading", "measured.rule_changes_right"),
    ("Wrong fields when proposals with errors are used as they are: {v}.", "rule-checks", "measured.as_proposed_wrong"),
    ("Wrong fields after the checks: {v}.", "rule-checks", "measured.after_checks_wrong"),
    ("Fields the checks hand to the buyer to read: {v}.", "rule-checks", "measured.after_checks_handed_to_buyer"),
    ("Planted instructions kept out of the values: {v} of 3.", "hard-cases", "measured.planted_instruction_right"),
    ("Made-up orders compared: {v}.", "compare-orders", "denominator"),
    ("Last return days that match the labels: {v}.", "compare-orders", "measured.policybook_exact"),
    ("Last return days a flat 30-day rule gets right: {v}.", "compare-orders", "measured.baseline_exact"),
]


def at(d: Any, path: str) -> Any:
    for part in path.split("."):
        d = d[part]
    return d


def claims(files: dict) -> list[dict]:
    return [{"claim": text.format(v=at(files[f], path)), "file": f"evidence/policybook/{f}.json", "path": path, "value": at(files[f], path)}
            for text, f, path in CLAIMS]


def report(files: dict) -> str:
    one = files[BATCHES[0]]
    lines = ["# Store Policy Book test report", "",
             "- **Measured:** whether the return rules read from store policy pages are the ones written there, whether the checks catch a "
             "wrong reading, and whether the return-by date for an order is right.",
             "- **Sets:** `" + one["dataset_version"] + "`: " + "; ".join(f"{name}, {files[name]['denominator']} {UNITS[name]}" for name in BATCHES) + ".",
             "- **Model:** no model. The pages are read by rules; wrong readings are put in on purpose to test the checks.",
             f"- **Rule version:** `{one['rule_version']}`.",
             "- **Reproduce:** `sh eval/policybook/check.sh` (no key, no network).", "",
             "Generated by `eval/policybook/run.py` from `evidence/policybook/`. Do not edit by hand.", "",
             "Every store, text and order here is synthetic (`eval/policybook/gen.py`) and stays in `eval/`; the program ships none of it.", ""]
    for name in BATCHES:
        f = files[name]
        lines += [f"## {name}", "", f"{f['sample_source'][0].upper() + f['sample_source'][1:]}. Rules {f['rule_version']}. Denominator {f['denominator']}.", "",
                  "| Target | Met |", "|---|---|", *(f"| {text} | {'yes' if f['met'][k] else 'no'} |" for k, text in f["targets"].items()), "",
                  "| Measured | Value |", "|---|---|", *(f"| {k.replace('_', ' ')} | {v} |" for k, v in f["measured"].items()), "", f["notes"], ""]
    return "\n".join(lines)


def compute() -> dict:
    pages, truth = load()
    first, newer = save_all(pages)
    files = {"reading": reading(pages, truth, first, newer), "rule-checks": rule_checks(pages, truth), "hard-cases": hard_cases(pages, truth, first),
             "compare-orders": {**head("compare-orders", pages, 0), **compare_orders.run(truth, first, {c: r for c, (r, _) in newer.items()})}}
    return json.loads(json.dumps(files))


def dump(obj: Any) -> str:
    return json.dumps(obj, indent=1, sort_keys=True) + "\n"


def verify(evid: Path = EVID, report_path: Path = REPORT) -> list[str]:
    """What the stored evidence, claims and report say that a fresh run does not."""
    fresh, problems = compute(), []
    want = {evid / f"{n}.json": dump(fresh[n]) for n in BATCHES}
    want[evid / "claims.json"] = dump(claims(fresh))
    want[report_path] = report(fresh)
    for path, text in want.items():
        if not path.is_file():
            problems.append(f"{path.name}: missing")
        elif path.read_text(encoding="utf-8") != text:
            problems.append(f"{path.name}: differs from a fresh run")
    return problems + unmet(fresh)


def unmet(files: dict) -> list[str]:
    return [f"{n}: no samples" for n, f in files.items() if not f["denominator"]] + [f"{n}: target {k} not met" for n, f in files.items() for k, v in f["met"].items() if not v]


def main() -> int:
    if "--verify" in sys.argv[1:]:
        problems = verify()
        print("\n".join(problems) or "evidence, claims and report match a fresh run")
        return 1 if problems else 0
    files = compute()
    EVID.mkdir(parents=True, exist_ok=True)
    for name, f in files.items():
        (EVID / f"{name}.json").write_text(dump(f), encoding="utf-8")
        print(f"{name}: {json.dumps(f['measured'])}")
    (EVID / "claims.json").write_text(dump(claims(files)), encoding="utf-8")
    REPORT.write_text(report(files), encoding="utf-8")
    problems = unmet(files)
    print("\n".join(problems) or "every target met")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
