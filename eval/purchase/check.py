"""Check the whole-purchase evidence: every reply was in the recording, there is a blind set, and the targets hold.

    python3 eval/purchase/check.py [FOLDER]     # the evidence folder; evidence/purchase when left out

Targets, on every blind set: at least 95.0% of cases end with the right outcome, not one wrong yes, and no kind is left
unmeasured. Every total is counted again from the verdicts: a summary (per kind, `all`, or one of the three ways) that
does not match what the verdicts add up to fails the check, so a number edited by hand cannot pass.
Wrong yeses are counted and printed; the README states the same count, and `python3 -m counter validate` compares them.

The repeat plays of the development set (`variance.json`, written from stored replies by run.py) are checked the same
way: every count in their summary is counted again from the per-case rows, and they must come from a development set
with every reply in the recording. They are reported as measured and carry no target.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET_TENTHS = 950


KINDS = ("seller", "buyer", "question")
FIELDS = ("cases", "correct", "wrong_yes")


def counted(verdicts: list) -> dict:
    """The summary worked out again from the verdicts alone: one row per kind, and `all` as their sum."""
    out = {k: {"cases": sum(1 for v in verdicts if v["kind"] == k), "correct": sum(1 for v in verdicts if v["kind"] == k and v["correct"]),
               "wrong_yes": sum(1 for v in verdicts if v["kind"] == k and v["wrong_yes"])} for k in KINDS}
    out["all"] = {f: sum(out[k][f] for k in KINDS) for f in FIELDS}
    return out


def problems_in(doc: dict) -> list:
    """Everything wrong with the evidence in `doc` (set name -> its evidence file). The 95.0% target is judged on the
    totals counted from the verdicts, and a stored summary that says anything else is itself a problem."""
    problems, blind = [], [n for n in doc if n.startswith("blind")]
    if not blind:
        problems.append("no blind set in the evidence")
    for name, res in doc.items():
        if res["replies_not_recorded"]:
            problems.append(f"{name}: {res['replies_not_recorded']} reader replies are not in the recording, so the play is not the recorded one")
        real, stored = counted(res["verdicts"]), res["summary"]
        for kind in (*KINDS, "all"):
            if stored.get(kind) != real[kind]:
                problems.append(f"{name}: the {kind} summary does not match its verdicts")
        for kind in KINDS:
            if not real[kind]["cases"]:
                problems.append(f"{name}: no {kind} cases, so nothing was measured")
        for way, summary in (res.get("ways") or {}).items():
            # the shipped way is the verdicts themselves; the other two keep no verdicts, so their total must at least be the sum of its kinds
            want = real if way == "model_and_rules" else {**{k: summary.get(k) for k in KINDS},
                                                            "all": {f: sum((summary.get(k) or {}).get(f, 0) for k in KINDS) for f in FIELDS}}
            if any(summary.get(kind) != want[kind] for kind in (*KINDS, "all")):
                problems.append(f"{name}: the {way} totals " + ("do not match the verdicts" if way == "model_and_rules" else "are not the sum of their kinds"))
        k = real["all"]
        if name in blind and k["cases"] and k["correct"] * 1000 // k["cases"] < TARGET_TENTHS:
            problems.append(f"{name}: {k['correct']} of {k['cases']} right, under the 95.0% target")
        if name in blind and k["wrong_yes"]:
            problems.append(f"{name}: {k['wrong_yes']} wrong yes; a blind set may have none")
    return problems


def repeat_summary(cases: list) -> dict:
    """The summary of the repeat plays, counted again from the per-case rows alone."""
    runs = len(cases[0]["correct"]) if cases else 0
    same = [c for c in cases if len(set(c["outcomes"])) == 1]
    return {"cases": len(cases), "runs": runs, "plays": len(cases) * runs, "same_outcome_all_runs": len(same),
            "outcome_changed": len(cases) - len(same), "right_all_runs": sum(1 for c in cases if all(c["correct"])),
            "per_run": [{"run": r + 1, "correct": sum(1 for c in cases if c["correct"][r]), "wrong_yes": sum(1 for c in cases if c["wrong_yes"][r])}
                        for r in range(runs)],
            "by_kind": {k: {"cases": sum(1 for c in cases if c["kind"] == k), "same_outcome_all_runs": sum(1 for c in same if c["kind"] == k)}
                        for k in KINDS}}


def repeat_problems(var: dict) -> list:
    """Everything wrong with the evidence of the repeat plays."""
    problems, cases = [], var.get("cases") or []
    if not str(var.get("set", "")).startswith("dev"):
        problems.append("repeat plays: only a development set may be played more than once")
    if var.get("replies_not_recorded"):
        problems.append(f"repeat plays: {var['replies_not_recorded']} reader replies are not in the recording")
    if not cases or any(not (len(c["outcomes"]) == len(c["correct"]) == len(c["wrong_yes"]) == len(cases[0]["outcomes"]) > 1) for c in cases):
        return problems + ["repeat plays: every case needs the same number of runs, and more than one"]
    if var.get("summary") != repeat_summary(cases) or var.get("denominator") != len(cases):
        problems.append("repeat plays: the summary does not match its per-case rows")
    return problems


def main(folder: Path | None = None) -> int:
    folder = folder or ROOT / "evidence" / "purchase"
    doc = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json")) if p.name not in ("claims.json", "variance.json")}
    problems = problems_in(doc)
    if (folder / "variance.json").exists():
        var = json.loads((folder / "variance.json").read_text(encoding="utf-8"))
        problems += repeat_problems(var)
        if not repeat_problems(var):
            s = var["summary"]
            print(f"repeat plays: {s['same_outcome_all_runs']} of {s['cases']} cases ended the same way in all {s['runs']} runs")
    for name in doc:
        if name.startswith("blind"):
            k = counted(doc[name]["verdicts"])["all"]
            print(f"{name}: {k['correct']} of {k['cases']} right, {k['wrong_yes']} wrong yes")
    if problems:
        print("\n".join(problems))
        return 1
    print("ok: whole-purchase evidence is complete, replayed from its recording, and meets its target")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else None))
