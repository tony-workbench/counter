"""Scoring a set of items against a file of answers. Pure code: whole counts in, whole counts out.

Rules that hold for every kind of task:
- an item with no answer counts as wrong;
- an answer its scorer cannot read counts as wrong and is listed under `malformed`;
- an answer line without a text id, two answers for one id, or an id that is not in the set refuse the whole file;
- every fraction is reported as a count, what it is out of, and a percent rounded down to one decimal; a fraction out
  of nothing is "not measured";
- wrong yes answers (a wrong approval, a wrong save, a wrong split) are counted on their own, apart from accuracy.
"""
from __future__ import annotations

import json

from .scorers import SCORERS
from .scorers.common import ratio

RULE_VERSION = "testpack-rules-2026.12.1"
MAX_ANSWER_LINES = 20000
READ_ERRORS = (TypeError, ValueError, KeyError, AttributeError, IndexError, OverflowError, ArithmeticError)


class AnswersRefused(ValueError):
    """The file of answers cannot be scored at all."""


def parse_jsonl(text: str, what: str = "line") -> list:
    """The JSON value on each line that is not blank; a line that is not JSON is refused with its number."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            raise AnswersRefused(f"{what} {n} is not JSON") from None
    return out


def index_answers(answers: list, ids: set) -> dict:
    """Answers by id. Refuses a line that is not an object with a text id, a second answer for an id, and an id that
    is not in the set."""
    if not isinstance(answers, list):
        raise AnswersRefused("answers must be a list of objects, one per item")
    if len(answers) > MAX_ANSWER_LINES:
        raise AnswersRefused(f"more than {MAX_ANSWER_LINES} answers")
    by_id = {}
    for n, a in enumerate(answers, 1):
        if not isinstance(a, dict) or not isinstance(a.get("id"), str) or not a["id"]:
            raise AnswersRefused(f"answer {n} is not an object with a text id")
        if a["id"] in by_id:
            raise AnswersRefused(f"two answers for id {a['id'][:80]}")
        by_id[a["id"]] = a
    unknown = sorted(set(by_id) - ids)
    if unknown:
        raise AnswersRefused(f"{len(unknown)} answers are for ids that are not in the set: " + ", ".join(x[:80] for x in unknown[:5]))
    return by_id


def score(task: str, items: list, answers: list) -> dict:
    """The score of a file of answers on a set, by the task's scorer."""
    mod = SCORERS[task]
    by_id = index_answers(answers, {it["id"] for it in items})
    per, wrong, rows, malformed, misses = {}, {}, [], [], []
    for it in items:
        answer = by_id.get(it["id"])
        try:
            r = mod.score_item(it, answer)
        except READ_ERRORS as e:
            malformed.append({"id": it["id"], "reason": str(e)[:200] if isinstance(e, ValueError) else "the answer has the wrong shape"})
            r = mod.score_item(it, None)
        r["id"], r["kind"] = it["id"], it["kind"]
        rows.append(r)
        units = r.get("units")
        units = [(it["kind"], r["ok"])] if units is None else units
        for kind, ok in units:
            k = per.setdefault(kind, [0, 0])
            k[0] += int(bool(ok))
            k[1] += 1
        w = wrong.setdefault(it["kind"], [0, 0])
        w[0] += r["wrong_yes"]
        w[1] += max(r["chances"], r["wrong_yes"])
        if not all(ok for _, ok in units):
            misses.append(it["id"])
    right, total = sum(v[0] for v in per.values()), sum(v[1] for v in per.values())
    lowest = None
    for kind in sorted(per):
        a, b = per[kind]
        if b and (lowest is None or a * per[lowest][1] < per[lowest][0] * b):
            lowest = kind
    out = {"task": task, "items": len(items), "answered": len(by_id),
           "unanswered": [it["id"] for it in items if it["id"] not in by_id], "malformed": malformed,
           "overall": ratio(right, total), "per_kind": {k: ratio(a, b) for k, (a, b) in sorted(per.items())},
           "lowest_kind": {"kind": lowest, **ratio(*per[lowest])} if lowest is not None else None,
           "wrong_yes": {**ratio(sum(v[0] for v in wrong.values()), sum(v[1] for v in wrong.values())), "means": mod.WRONG_YES,
                         "per_kind": {k: ratio(a, b) for k, (a, b) in sorted(wrong.items())}},
           "misses": misses}
    if hasattr(mod, "extra"):
        out["also_counted"] = mod.extra(rows)
    return out
