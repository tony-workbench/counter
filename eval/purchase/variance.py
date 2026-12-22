"""Play the same cases several times with the live model and count how often the outcome changes.

    FAL_KEY=... python3 eval/purchase/variance.py     # the live run; run it again to go on where it stopped
    python3 eval/purchase/variance.py --check         # no key: play the stored replies again and compare

Thirty cases of the development set `dev3` (ten of each kind, picked with a fixed seed) are each played five times,
the same way `live.py` plays a set: the live model is the reader inside the tools, at temperature 0. Each of the five
plays of a case asks the model afresh and keeps its replies in a folder of its own, so the whole measurement is
played again with no key. Only a development set is ever used here: a blind set is played once and never again.

The live run saves after every play. A request that fails for a passing reason (no answer, a busy service) is asked
again with growing waits; a play that still cannot be finished is not saved, and the next run takes it up again from
the replies it already has.
"""
from __future__ import annotations

import json
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Sequence

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

import play as game                                                       # noqa: E402
from counter.core.model import ModelMalformed, ModelTimeout, Reader     # noqa: E402
from counter.core.reader import LiveReader, Recorder, Replay             # noqa: E402

SET = "dev3"
SEED = 1221
PER_KIND = 10
RUNS = 5
KINDS = ("seller", "buyer", "question")
FOLDER = HERE / "variance" / SET
WAITS = (5, 15, 45, 90, 180, 300)      # seconds before each further try of one request
_PASSING = ("the reader answered", "the reader's reply has no message")      # the service failed, not the model's reply


def picked() -> list[dict]:
    """The cases that are played: PER_KIND of each kind from the development set, by the fixed seed."""
    if not SET.startswith("dev"):
        sys.exit("only a development set is played more than once")
    cases = json.loads((HERE / "data" / SET / "cases.json").read_text(encoding="utf-8"))["cases"]
    rng, out = random.Random(SEED), []
    for kind in KINDS:
        out += sorted(rng.sample(sorted((c for c in cases if c["kind"] == kind), key=lambda c: c["id"]), PER_KIND), key=lambda c: c["id"])
    return out


def outcome(v: dict) -> str:
    """What one play ended with, in a few words: two plays of a case had the same outcome when these words are equal."""
    if v["kind"] == "seller":
        return v["did"] + ("" if v["total_seen"] is None else f" at {v['total_seen']}")
    if v["kind"] == "buyer":
        first = "no quote" if v["first_total"] is None else f"quote {v['first_total']}"
        return first + ("" if v["second_total"] is None else f", then {v['second_total']}")
    return ("said " + ", ".join(v["said"]) if v["said"] else "said nothing") + (", held for the owner" if v["held_for_owner"] else "")


class Patient:
    """A reader that asks again, with growing waits, when the service fails for a passing reason. `gave_up` is set
    when a request still failed after the last wait: the play it belongs to is then not kept."""

    def __init__(self, reader: Reader) -> None:
        self.reader, self.name, self.gave_up = reader, reader.name, False
        self.sent_to = getattr(reader, "sent_to", reader.name)

    def take_usage(self) -> dict | None:
        take = getattr(self.reader, "take_usage", None)
        return take() if callable(take) else None

    def read(self, task: str, instructions: str, text: str = "", images: Sequence[bytes] = ()) -> dict[str, Any]:
        for wait in (*WAITS, None):
            try:
                return self.reader.read(task, instructions, text, images)
            except ModelMalformed as e:
                if not str(e).startswith(_PASSING):
                    raise                       # the model's own reply was unusable: that is part of what is measured
                failed: Exception = e
            except ModelTimeout as e:
                failed = e
            if wait is None:
                self.gave_up = True
                raise failed
            time.sleep(wait)
        raise ModelTimeout("the reader did not answer in time")


def _folder(case_id: str, run: int) -> Path:
    return FOLDER / "readings" / f"run{run}" / case_id


def _load() -> dict:
    path = FOLDER / "runs.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"set": SET, "seed": SEED, "runs": RUNS, "model": None, "verdicts": {}}


def _save(state: dict) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    tmp = FOLDER / "runs.json.part"
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(FOLDER / "runs.json")


def live() -> int:
    """Play every case-run that has no saved verdict yet. Returns how many could not be finished."""
    state, lock, live_reader = _load(), threading.Lock(), LiveReader()
    state["model"] = live_reader.model
    todo = [(c, r) for r in range(1, RUNS + 1) for c in picked() if str(r) not in state["verdicts"].get(c["id"], {})]
    print(f"{len(todo)} plays to make, {PER_KIND * len(KINDS) * RUNS - len(todo)} already saved", flush=True)

    def one(job: tuple) -> bool:
        case, run = job
        patient = Patient(live_reader)
        verdict = game.play(case, Recorder(patient, _folder(case["id"], run)))
        if patient.gave_up:
            print(f"{case['id']} run {run}: the reader kept failing; not saved", flush=True)
            return False
        with lock:
            state["verdicts"].setdefault(case["id"], {})[str(run)] = verdict
            _save(state)
        print(f"{case['id']} run {run}: {outcome(verdict)}", flush=True)
        return True

    with ThreadPoolExecutor(6) as pool:
        done = list(pool.map(one, todo))
    return done.count(False)


def replay() -> dict | None:
    """Every play made again from its stored replies, with no key: {"verdicts": {case id: [one per run]},
    "replies_not_recorded": n}. None when no live run was stored."""
    if not (FOLDER / "runs.json").exists():
        return None
    verdicts, missing = {}, 0
    for case in picked():
        rows = []
        for run in range(1, RUNS + 1):
            reader = Replay(_folder(case["id"], run))
            rows.append(game.play(case, reader))
            missing += len(reader.misses)
        verdicts[case["id"]] = rows
    return {"verdicts": verdicts, "replies_not_recorded": missing}


def summarize(cases: list) -> dict:
    """The counts, from the per-case rows alone (check.py counts them again the same way)."""
    runs = len(cases[0]["correct"]) if cases else 0
    return {"cases": len(cases), "runs": runs, "plays": len(cases) * runs,
            "same_outcome_all_runs": sum(1 for c in cases if len(set(c["outcomes"])) == 1),
            "outcome_changed": sum(1 for c in cases if len(set(c["outcomes"])) > 1),
            "right_all_runs": sum(1 for c in cases if all(c["correct"])),
            "per_run": [{"run": r + 1, "correct": sum(1 for c in cases if c["correct"][r]), "wrong_yes": sum(1 for c in cases if c["wrong_yes"][r])}
                        for r in range(runs)],
            "by_kind": {k: {"cases": sum(1 for c in cases if c["kind"] == k),
                            "same_outcome_all_runs": sum(1 for c in cases if c["kind"] == k and len(set(c["outcomes"])) == 1)} for k in KINDS}}


def reply_counts() -> dict:
    """How many different questions the model was asked across the plays of a case, and how many of them it answered
    with exactly the same reply in every run. Counted from the stored replies."""
    seen: dict = {}
    for run in range(1, RUNS + 1):
        for path in sorted((FOLDER / "readings" / f"run{run}").glob("*/*.json")):
            reply = json.dumps(json.loads(path.read_text(encoding="utf-8"))["reply"], sort_keys=True)
            seen.setdefault((path.parent.name, path.name), []).append(reply)
    return {"questions": len(seen), "asked_in_every_run": sum(1 for v in seen.values() if len(v) == RUNS),
            "same_reply_all_runs": sum(1 for v in seen.values() if len(v) == RUNS and len(set(v)) == 1)}


def evidence() -> dict | None:
    """The evidence file, built from the stored replies. None when no live run was stored."""
    played = replay()
    if played is None:
        return None
    stored = _load()
    cases = [{"id": cid, "kind": rows[0]["kind"], "outcomes": [outcome(v) for v in rows], "correct": [bool(v["correct"]) for v in rows],
              "wrong_yes": [bool(v["wrong_yes"]) for v in rows]} for cid, rows in played["verdicts"].items()]
    return {"product": "purchase", "denominator": len(cases),
            "measured": "the same whole-purchase cases played several times with the live model: how many end the same way every time",
            "sample_source": f"eval/purchase/data/{SET}: {PER_KIND} cases of each kind picked with seed {SEED}, each played {RUNS} times by "
                             f"eval/purchase/variance.py with {stored['model']} as the reader; rebuilt from the replies in eval/purchase/variance/{SET}",
            "set": SET, "seed": SEED, "model": stored["model"], "replies_not_recorded": played["replies_not_recorded"],
            "cases": cases, "summary": summarize(cases), "replies": reply_counts()}


def check() -> int:
    """Play the stored replies again and compare with what the live run saved and with the evidence file."""
    played = replay()
    if played is None:
        print("no stored run of the repeat plays")
        return 1
    stored, problems = _load()["verdicts"], []
    for cid, rows in played["verdicts"].items():
        for run, v in enumerate(rows, 1):
            if stored.get(cid, {}).get(str(run)) != v:
                problems.append(f"{cid} run {run}: the stored replies do not give the verdict the live run saved")
    if played["replies_not_recorded"]:
        problems.append(f"{played['replies_not_recorded']} reader replies are not in the recording")
    path = ROOT / "evidence" / "purchase" / "variance.json"
    doc = evidence()
    if not path.exists() or json.loads(path.read_text(encoding="utf-8")) != doc:
        problems.append("evidence/purchase/variance.json is not what the stored replies give; run eval/purchase/run.py")
    s = doc["summary"]
    print(f"{s['cases']} cases x {s['runs']} runs: {s['same_outcome_all_runs']} ended the same way every time; right per run "
          + ", ".join(str(r["correct"]) for r in s["per_run"]) + "; wrong yes per run " + ", ".join(str(r["wrong_yes"]) for r in s["per_run"]))
    print("\n".join(problems) if problems else "ok: the repeat plays are rebuilt from their stored replies")
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    if "--check" in argv:
        return check()
    if argv:
        print("usage: eval/purchase/variance.py [--check]   (with no argument it plays the cases with the live model)")
        return 2
    left = live()
    if left:
        print(f"{left} plays could not be finished; run this again to go on from here")
        return 1
    print(json.dumps(evidence()["summary"], indent=1))
    print("now run: python3 eval/purchase/run.py   (writes the evidence file and the report)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
