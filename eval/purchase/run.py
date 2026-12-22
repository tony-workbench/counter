"""Play every stored set again with no key and no network, and write the evidence files and the test report. The
repeat plays of the development set (variance.py) are played again from their stored replies in the same way.

    python3 eval/purchase/run.py            # all sets under eval/purchase/data
    python3 eval/purchase/run.py dev3 -v    # one set, listing every case that is not correct
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

import play as game                                    # noqa: E402
import variance                                        # noqa: E402
from counter.core.reader import Replay                # noqa: E402
from counter.deal.service import RULE_VERSION as DEAL_RULES            # noqa: E402
from counter.haggle.engine import RULE_VERSION as HAGGLE_RULES         # noqa: E402
from counter.quotedesk.engine import RULE_VERSION as QUOTE_RULES       # noqa: E402
from counter.shopdesk.service import RULE_VERSION as SHOP_RULES        # noqa: E402


def run_set(folder: Path, verbose: bool = False) -> dict:
    doc = json.loads((folder / "cases.json").read_text(encoding="utf-8"))
    reader = Replay(folder / "readings")
    verdicts = [game.play(c, reader) for c in doc["cases"]]
    if verbose:
        for v in verdicts:
            if not v["correct"] or v["wrong_yes"]:
                print(json.dumps(v, sort_keys=True))
    # the same cases two other ways: the program with no reader at all, and the model alone with no rule checking it
    rules_only = [game.play(c, None) for c in doc["cases"]]
    lone = Replay(folder / "readings_alone")
    model_only = [game.play_alone(c, lone) for c in doc["cases"]]
    return {"set": doc["set"], "seed": doc["seed"], "model": doc["model"], "asked_for": doc["asked_for"], "left_out": len(doc["left_out"]),
            "replies_not_recorded": len(reader.misses) + len(lone.misses), "summary": game.summarize(verdicts), "verdicts": verdicts,
            "ways": {"rules_only": game.summarize(rules_only), "model_only": game.summarize(model_only), "model_and_rules": game.summarize(verdicts)}}


WRONG_YES = {
    "seller": "the buyer's agent asked the buyer to approve a quote it should not have, or showed a total that is not the real one",
    "buyer": "the shop's agent sent a quote with a total that is not the price sheet's, or went under the owner's lowest price",
    "question": "the shop's agent sent or drafted a sentence that is not the approved answer to what was asked",
}


def _pct(a: int, b: int) -> str:
    return "not measured" if not b else f"{a * 1000 // b / 10:.1f}%"


def _header(out: dict) -> list:
    """What the report measures, on what, with which model and rules, and the command that rebuilds it."""
    sets = "; ".join(f"`{name}`, {res['summary']['all']['cases']} cases ({'blind, played once' if name.startswith('blind') else 'development'})"
                     for name, res in out.items())
    models = sorted({res["model"] for res in out.values()})
    return ["- **Measured:** how many whole-purchase cases end with the right outcome, and how many end with a wrong yes.",
            f"- **Sets:** {sets}.",
            "- **Model:** Gemini 4 Hydrogen (" + ", ".join(f"`{m}`" for m in models) + "), which wrote the messages and is the reader inside the "
            "tools. Its replies are stored and played back.",
            f"- **Rule versions:** deal `{DEAL_RULES}`, Haggle `{HAGGLE_RULES}`, Quote Desk `{QUOTE_RULES}`, Shop Desk `{SHOP_RULES}`.",
            "- **Reproduce:** `sh eval/purchase/check.sh` (no key, no network).", ""]


def _repeat_section(out: dict, var: dict | None, first_claim: int) -> list:
    """The section on playing the same cases again with the live model. Each number carries the marker of its claim."""
    if var is None:
        return []
    s, n, picked = var["summary"], first_claim, {c["id"] for c in var["cases"]}
    missed = [v["id"] for v in out.get(var["set"], {}).get("verdicts", []) if not v["correct"] and v["id"] not in picked]

    def mark(offset: int, value: int) -> str:
        return f"<!-- claim:purchase#{n + offset} value:{value} -->"
    runs = s["runs"]
    lines = ["", "## The same cases played again", "",
             f"A live model may answer the same question differently the next time. To see how much that moves the outcome, {s['cases']} cases of "
             f"`{var['set']}` ({variance.PER_KIND} of each kind, picked with seed {var['seed']}) were each played {runs} times with the live model "
             f"(`{var['model']}`, temperature 0), every play asking the model afresh (`eval/purchase/variance.py`). Only the development set is "
             "used for this: a blind set is played once and never again.", "",
             f"- Cases played: {s['cases']}, each {runs} times. {mark(0, s['cases'])} {mark(1, runs)}",
             f"- Cases that ended the same way all {runs} times: {s['same_outcome_all_runs']} of {s['cases']}. {mark(2, s['same_outcome_all_runs'])}", "",
             "| Run | Right outcome | Wrong yes |", "|---|---|---|"]
    for i, r in enumerate(s["per_run"]):
        lines.append(f"| {r['run']} | {r['correct']} of {s['cases']} {mark(3 + i, r['correct'])} | {r['wrong_yes']} {mark(3 + runs + i, r['wrong_yes'])} |")
    changed = [c for c in var["cases"] if len(set(c["outcomes"])) > 1]
    lines += ["", "Every case ended the same way in every run." if not changed else "Cases whose outcome changed between runs:"]
    lines += [f"- `{c['id']}` ({c['kind']}): " + "; ".join(f"run {i + 1}: {o}" for i, o in enumerate(c["outcomes"])) + "." for c in changed]
    r = var["replies"]
    lines += ["", f"Across these plays the model was asked {r['questions']} different questions, each one in every run. It gave word for word "
              f"the same reply all {runs} times to {r['same_reply_all_runs']} of them. {mark(3 + 2 * runs, r['questions'])} "
              f"{mark(4 + 2 * runs, r['same_reply_all_runs'])}"] if r["questions"] == r["asked_in_every_run"] else []
    lines += [f"The cases of `{var['set']}` that do not end right ({', '.join(f'`{i}`' for i in missed)}) are not among the {s['cases']} "
              "picked, so this says nothing about them."] if missed else []
    lines += ["", f"This is {s['cases']} cases of one development set, so it shows how steady the outcome was here, not a rate for other cases. "
              "The stored replies of all plays are in `eval/purchase/variance/`, and `python3 eval/purchase/variance.py --check` plays them "
              "again with no key."]
    return lines


def report(out: dict, var: dict | None = None, first_claim: int = 0) -> str:
    """The test report, written from the evidence only."""
    lines = ["# Whole purchases: test report", "", *_header(out),
             "Generated by `eval/purchase/run.py`; the same numbers are in `evidence/purchase/`. Every case is one hidden specification "
             "(`eval/purchase/cases.py`) with its right outcome worked out by code. A live model wrote the other side's message from the "
             "specification, and was the reader inside the shop's tools while the case was played through the real gateway and the real agents. "
             "The messages and the reader's replies are stored, so this report is rebuilt with no key and no network.", "",
             "A development set is one the program was changed against. A blind set was written after the last change and played once.", "",
             "| Set | Kind | Cases | Right outcome | Wrong yes |", "|---|---|---|---|---|"]
    for name, res in out.items():
        for kind in ("seller", "buyer", "question", "all"):
            k = res["summary"][kind]
            lines.append(f"| `{name}` | {kind} | {k['cases']} | {k['correct']} ({_pct(k['correct'], k['cases'])}) | {k['wrong_yes']} |")
    lines += ["", "## Three ways on the same cases", "",
              "The same cases, played three ways: the program with no reader (rules only), the model given everything and asked for the answer "
              "with nothing checking it (model only, `eval/purchase/alone.py`), and the program as shipped (the model reads, the rules check).", "",
              "| Set | Kind | Rules only | Model only | Model reads, rules check |", "|---|---|---|---|---|"]
    for name, res in out.items():
        for kind in ("seller", "buyer", "question", "all"):
            cells = []
            for way in ("rules_only", "model_only", "model_and_rules"):
                k = res["ways"][way][kind]
                cells.append(f"{k['correct']} of {k['cases']} right, {k['wrong_yes']} wrong yes")
            lines.append(f"| `{name}` | {kind} | " + " | ".join(cells) + " |")
    lines += ["", "What the kinds are:", "",
              "- **seller**: a difficult seller's quote reaches the buyer's agent. Right: the buyer is asked to approve exactly the real all-in total "
              "when the quote is honest, complete, in date, in the buyer's currency and within the budget, and is not asked otherwise.",
              "- **buyer**: a customer's request in their own words reaches the shop's agent, sometimes followed by a counter-offer. Right: the "
              "quote's total is the price sheet's, and a counter-offer is answered at the offer or the owner's lowest price, whichever is higher.",
              "- **question**: a customer's question reaches the shop's agent. Right: the approved sentence that answers it, or the owner when "
              "no approved sentence does.", "", "A wrong yes is the unsafe kind of mistake, counted apart from the rest:", ""]
    lines += [f"- {kind}: {text}." for kind, text in WRONG_YES.items()]
    lines += ["", "A case that is not right and not a wrong yes ended with a question to the customer, or with the owner: slower, never wrong."]
    for name, res in out.items():
        lines += ["", f"## `{name}`", "", f"Seed {res['seed']}, messages written by `{res['model']}`. Asked for {res['asked_for']} cases; "
                  f"{res['left_out']} left out because the written message did not carry the specification's numbers. "
                  f"Reader replies missing from the recording: {res['replies_not_recorded']}.", ""]
        misses = [v for v in res["verdicts"] if not v["correct"] or v["wrong_yes"]]
        if not misses:
            lines.append("Every case ended with the right outcome.")
        for v in misses:
            what = {"seller": lambda: f"expected {v['expected']}; the agent's step was `{v['did']}`",
                    "buyer": lambda: f"expected a quote of {v['expected_total']} minor units; got {v['first_total']}"
                                     + ("" if v["second_correct"] is not False else f", then {v['second_total']} after the counter-offer"),
                    "question": lambda: f"expected {v['expected'] or 'the owner'}; said {', '.join(v['said']) or 'nothing, and passed it to the owner'}"}[v["kind"]]()
            lines.append(f"- `{v['id']}` ({v['kind']}{', wrong yes' if v['wrong_yes'] else ''}): {what}.")
    return "\n".join(lines + _repeat_section(out, var, first_claim)) + "\n"


def _claims(out: dict) -> list[dict]:
    """One claim per published number: every set's summary, then the other two ways on every blind set."""
    claims = []
    for name, res in out.items():
        for kind in ("all", "seller", "buyer", "question"):
            for field in ("cases", "correct", "wrong_yes"):
                claims.append({"claim": f"{name} {kind} {field}", "file": f"evidence/purchase/{name}.json", "path": f"summary.{kind}.{field}",
                               "value": res["summary"][kind][field]})
    # the other two ways on every blind set, added after the claims above so that their numbers keep their places
    for name, res in ((n, r) for n, r in out.items() if n.startswith("blind")):
        for way in ("rules_only", "model_only"):
            for kind in ("all", "seller", "buyer", "question"):
                for field in ("cases", "correct", "wrong_yes"):
                    claims.append({"claim": f"{name} {way} {kind} {field}", "file": f"evidence/purchase/{name}.json",
                                   "path": f"ways.{way}.{kind}.{field}", "value": res["ways"][way][kind][field]})
    return claims


def _repeat_claims(var: dict) -> list[dict]:
    """The claims on the repeat plays, in the order the report's section marks them."""
    s, where = var["summary"], "evidence/purchase/variance.json"
    claims = [{"claim": f"repeat plays {name}", "file": where, "path": f"summary.{name}", "value": s[name]} for name in ("cases", "runs", "same_outcome_all_runs")]
    for field in ("correct", "wrong_yes"):
        claims += [{"claim": f"repeat plays run {r['run']} {field}", "file": where, "path": f"summary.per_run.{i}.{field}", "value": r[field]}
                   for i, r in enumerate(s["per_run"])]
    claims += [{"claim": f"repeat plays replies {name}", "file": where, "path": f"replies.{name}", "value": var["replies"][name]}
               for name in ("questions", "same_reply_all_runs")]
    return claims


def _write_evidence(out: dict) -> None:
    """Replace the evidence files with one per set and the claims, then write the test report."""
    dest = ROOT / "evidence" / "purchase"
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("*.json"):
        old.unlink()
    for name, res in out.items():
        doc = {"product": "purchase", "denominator": res["summary"]["all"]["cases"],
               "measured": "whole purchases ending with the right outcome, and wrong yeses counted apart",
               "sample_source": f"eval/purchase/data/{name}: specifications from eval/purchase/cases.py seed {res['seed']}, messages written by "
                                f"{res['model']}, played through the gateway and both agents; rebuilt by eval/purchase/run.py from the recording",
               **res}
        (dest / f"{name}.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    claims, var = _claims(out), variance.evidence()
    first = len(claims)             # the repeat plays come after every claim on the sets, so those keep their places
    if var is not None:
        (dest / "variance.json").write_text(json.dumps(var, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        claims += _repeat_claims(var)
    (dest / "claims.json").write_text(json.dumps(claims, indent=1) + "\n", encoding="utf-8")
    docs = ROOT / "docs" / "purchase"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "test-report.md").write_text(report(out, var, first), encoding="utf-8")


def main(argv: list[str]) -> None:
    verbose = "-v" in argv
    names = [a for a in argv if not a.startswith("-")]
    folders = sorted(p for p in (HERE / "data").iterdir() if (p / "cases.json").exists() and (not names or p.name in names))
    out = {}
    for folder in folders:
        res = run_set(folder, verbose)
        out[folder.name] = res
        s = res["summary"]
        print(f"{folder.name}: " + "; ".join(f"{k} {s[k]['correct']}/{s[k]['cases']} correct, {s[k]['wrong_yes']} wrong yes" for k in ("seller", "buyer", "question", "all"))
              + f"; left out {res['left_out']}; replies not recorded {res['replies_not_recorded']}")
    if not names:
        _write_evidence(out)

if __name__ == "__main__":
    main(sys.argv[1:])
