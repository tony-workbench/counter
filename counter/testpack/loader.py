"""The test-set format, and the checks a set must pass before anything is scored on it.

A set is a list of items, one JSON object per line in a file:
    {"id": "m-001", "kind": "real", "input": {...}, "expected": {...}}
`id` is text and unique in the set, `kind` names the group its accuracy is reported under, `input` is what the agent
under test is given, `expected` is the truth and is never shown. A folder of sets holds one sub-folder per task with
the set files (`<set>.jsonl`) and one `sets.json` describing them:
    {"<set>": {"status": "blind" | "tuning" | "example", "items": 12, "sha256": "...", "note": "..."}}
`sha256` is `set_digest(items)`. A set is refused when its item count or digest differs from what `sets.json` says,
when an item has other keys, when an id repeats, or when its truth does not fit the task's scorer. A blind item that
shares a fingerprint with a tuning set of the same task is reported, and refused unless `sets.json` lists it under
`near_copies_in_tuning`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

from .engine import AnswersRefused, parse_jsonl
from .scorers import SCORERS

STATUSES = ("blind", "tuning", "example")
NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}[a-z0-9]|[a-z0-9]")
ITEM_KEYS = {"id", "kind", "input", "expected"}
MAX_ITEMS = 5000
MAX_SET_BYTES = 4_000_000
MAX_PROBLEMS = 20


class SetRefused(ValueError):
    """A set failed its integrity check. `problems` lists why."""

    def __init__(self, problems: list) -> None:
        super().__init__("; ".join(problems[:5]) + (f"; and {len(problems) - 5} more" if len(problems) > 5 else ""))
        self.problems = problems


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def set_digest(items: list) -> str:
    """The sha256 of the items in one fixed spelling: any change to an id, an input or a truth changes it."""
    return hashlib.sha256(canonical(items).encode("utf-8")).hexdigest()


def check_items(task: str, items: Any) -> list:
    """Every problem with the items of a set, as text. Empty means the set can be scored."""
    if task not in SCORERS:
        return [f"unknown task {str(task)[:40]}; known: " + ", ".join(sorted(SCORERS))]
    if not isinstance(items, list) or not items:
        return ["a set needs at least one item"]
    if len(items) > MAX_ITEMS:
        return [f"a set holds at most {MAX_ITEMS} items"]
    problems, seen, mod = [], set(), SCORERS[task]
    for n, it in enumerate(items, 1):
        if len(problems) >= MAX_PROBLEMS:
            break
        if not isinstance(it, dict) or set(it) != ITEM_KEYS:
            problems.append(f"item {n}: must have exactly id, kind, input, expected")
            continue
        if not isinstance(it["id"], str) or not it["id"] or len(it["id"]) > 120 or it["id"] != it["id"].strip():
            problems.append(f"item {n}: id must be text of 1 to 120 characters")
            continue
        if it["id"] in seen:
            problems.append(f"item {n}: id {it['id']} is used twice")
        seen.add(it["id"])
        if not isinstance(it["kind"], str) or not it["kind"] or len(it["kind"]) > 60:
            problems.append(f"item {it['id']}: kind must be text")
        elif not isinstance(it["input"], dict) or not isinstance(it["expected"], dict):
            problems.append(f"item {it['id']}: input and expected must be objects")
        else:
            try:
                mod.check_item(it)
            except (TypeError, ValueError, KeyError, AttributeError) as e:
                problems.append(f"item {it['id']}: " + (str(e)[:160] if isinstance(e, ValueError) else "its truth has the wrong shape"))
    if len(canonical(items).encode("utf-8")) > MAX_SET_BYTES:
        problems.append(f"a set holds at most {MAX_SET_BYTES} bytes")
    return problems


def check_set(task: str, items: Any, declared: dict) -> list:
    """The items' own problems, plus every way they differ from what the set's description declares."""
    problems = check_items(task, items)
    if not isinstance(declared, dict):
        return problems + ["the set has no description"]
    if declared.get("status") not in STATUSES:
        problems.append("status must be one of " + ", ".join(STATUSES))
    if isinstance(items, list):
        if "items" in declared and declared["items"] != len(items):
            problems.append(f"the description says {declared['items']} items, the set has {len(items)}")
        if "sha256" in declared and declared["sha256"] != set_digest(items):
            problems.append("the items do not match the sha256 in the description: the set was changed")
    return problems


def public_item(item: dict) -> dict:
    """An item as the agent under test may see it: its id and its input. The kind often gives the answer away
    ("real", "lookalike"), so it is truth too."""
    return {"id": item["id"], "input": item["input"]}


def kind_counts(items: list) -> dict:
    out = {}
    for it in items:
        out[it["kind"]] = out.get(it["kind"], 0) + 1
    return dict(sorted(out.items()))


# ---------------------------------------------------------------- fingerprints: is a blind item also a tuning item?


def norm_text(text: Any, digits: bool = True) -> str:
    """Lower case, punctuation dropped, spacing collapsed, so a copy with only case, punctuation or spacing changed
    gets the same fingerprint. digits=False also drops digits."""
    t = unicodedata.normalize("NFKC", text if isinstance(text, str) else "").lower()
    t = re.sub(r"[\W_]+" if digits else r"[\d\W_]+", " ", t)
    return " ".join(t.split())


def _h(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _statement_prints(inp: dict, exp: dict) -> set[str]:
    """A statement's fingerprints: the whole text, and each line a true series points at."""
    csv = inp.get("csv") if isinstance(inp.get("csv"), str) else ""
    out = {_h(csv)}
    rows = csv.splitlines()
    for s in exp.get("series") or []:
        for n in s.get("lines") or []:
            if isinstance(n, int) and 0 < n <= len(rows):
                out.add(_h(rows[n - 1].strip()))
    return out


def fingerprints(task: str, item: dict) -> set:
    """Every fingerprint of one item. Two items overlap when they share any one."""
    inp, exp = item["input"], item["expected"]
    if task == "memory_messages":
        return {_h(norm_text(inp.get("text")))}
    if task == "memory_sharing":
        return {_h(canonical(inp.get("steps")))}
    if task == "scam":
        return {_h(norm_text(inp.get("text"), digits=False))}
    if task == "claims":
        return {_h(norm_text(inp.get("answer")))}
    if task == "statements":
        return _statement_prints(inp, exp)
    # photos, receipts: the picture itself, and what was asked about it
    if isinstance(inp.get("photo_sha256"), str):
        return {"photo:" + inp["photo_sha256"].lower()}
    return {_h(canonical(inp))}


def overlap(task: str, sets: dict) -> dict:
    """For every blind set in {name: {"status", "items"}}: the ids of its items that share a fingerprint with any
    tuning set of the same task."""
    seen = set()
    for s in sets.values():
        if s["status"] == "tuning":
            for it in s["items"]:
                seen |= fingerprints(task, it)
    return {name: sorted(it["id"] for it in s["items"] if fingerprints(task, it) & seen)
            for name, s in sets.items() if s["status"] == "blind"}


# ---------------------------------------------------------------- sets kept as files


def _manifest(folder: Path) -> dict:
    try:
        doc = json.loads((folder / "sets.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SetRefused([f"{folder.name}: sets.json is missing or is not JSON"]) from None
    if not isinstance(doc, dict) or not all(isinstance(v, dict) for v in doc.values()):
        raise SetRefused([f"{folder.name}: sets.json must describe each set by name"])
    return doc


def inspect_set(root: str | os.PathLike, task: str, name: str) -> dict:
    """One set read from a folder, with every problem found. `problems` empty means it passed."""
    if task not in SCORERS or not isinstance(name, str) or not NAME.fullmatch(name):
        raise SetRefused(["no such set"])
    folder = Path(root) / task
    declared = _manifest(folder).get(name)
    if declared is None:
        raise SetRefused(["no such set"])
    try:
        raw = (folder / f"{name}.jsonl").read_bytes()
        if len(raw) > 2 * MAX_SET_BYTES:
            raise SetRefused([f"a set holds at most {MAX_SET_BYTES} bytes"])
        items = parse_jsonl(raw.decode("utf-8"), "item line")
        problems = check_set(task, items, declared)
    except (OSError, UnicodeDecodeError):
        items, problems = [], ["the set file is missing or is not text"]
    except AnswersRefused as e:
        items, problems = [], [str(e)]
    if "sha256" not in declared:
        problems.append("the description gives no sha256, so a changed set could not be told from the original")
    return {"task": task, "name": name, "ref": f"{task}/{name}", "status": declared.get("status"), "note": str(declared.get("note") or ""),
            "items": items, "sha256": set_digest(items) if items else "", "problems": problems,
            "near_copies_in_tuning": list(declared.get("near_copies_in_tuning") or [])}


def load_set(root: str | os.PathLike, task: str, name: str) -> dict:
    """One set from a folder, or SetRefused when it fails any check."""
    s = inspect_set(root, task, name)
    if s["status"] == "blind" and not s["problems"]:
        found = overlap(task, {n: x for n, x in _all(root, task).items() if not x["problems"]}).get(name, [])
        if found != sorted(s["near_copies_in_tuning"]):
            s["problems"].append("items that match a tuning set and are not disclosed in sets.json: "
                                 + ", ".join(sorted(set(found) - set(s["near_copies_in_tuning"]))[:5]))
    if s["problems"]:
        raise SetRefused(s["problems"])
    return s


def _all(root: str | os.PathLike, task: str) -> dict:
    folder = Path(root) / task
    out = {}
    for name in _manifest(folder):
        try:
            out[name] = inspect_set(root, task, name)
        except SetRefused as e:
            out[name] = {"task": task, "name": str(name)[:60], "ref": f"{task}/{str(name)[:60]}", "status": None, "note": "", "items": [],
                         "sha256": "", "problems": e.problems, "near_copies_in_tuning": []}
    return out


def list_sets(root: str | os.PathLike) -> list:
    """Every set under a folder, each with its status, counts and whether it passed its checks."""
    root, out = Path(root), []
    for task in sorted(SCORERS):
        if not (root / task / "sets.json").is_file():
            continue
        try:
            sets = _all(root, task)
        except SetRefused as e:
            out.append({"ref": task, "task": task, "name": "", "ok": False, "problems": e.problems})
            continue
        near = overlap(task, {n: s for n, s in sets.items() if not s["problems"]})
        for name, s in sorted(sets.items()):
            problems = list(s["problems"])
            if s["status"] == "blind" and not problems and near.get(name, []) != sorted(s["near_copies_in_tuning"]):
                problems.append("items that match a tuning set and are not disclosed in sets.json")
            out.append(describe(s, problems))
    return out


def describe(s: dict, problems: list | None = None) -> dict:
    """A set without its items: what a list of sets shows."""
    problems = s["problems"] if problems is None else problems
    return {"ref": s["ref"], "task": s["task"], "name": s["name"], "status": s["status"], "note": s["note"], "items": len(s["items"]),
            "kinds": kind_counts(s["items"]) if not problems else {}, "sha256": s["sha256"], "asks": SCORERS[s["task"]].ASKS,
            "wrong_yes_means": SCORERS[s["task"]].WRONG_YES, "answer_shape": SCORERS[s["task"]].ANSWER, "ok": not problems,
            "problems": problems, "near_copies_in_tuning": list(s.get("near_copies_in_tuning") or [])}
