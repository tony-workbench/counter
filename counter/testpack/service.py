"""Test Pack service: the same code scores Counter's own parts and anyone's agent.

  GET  /testpack/sets            the sets you can use: your own, and the shared ones this installation points to
  POST /testpack/sets/save       save a set of your own (items with their truth); it must pass the integrity checks
  GET  /testpack/show            items of a set as the agent under test sees them: id and input, never the truth
  POST /testpack/score           score a file of answers on a set; the score is saved as a result
  GET  /testpack/scores          your saved scores
  GET  /testpack/scores/show     one saved score
  POST /testpack/scores/delete   delete a saved score and its result
  POST /testpack/sets/delete     delete a set of your own and every score made on it

A set never changes once saved: the same name with other items is refused, so two scores on one set name are scores on
the same items. Shared sets are read from the folder named by the environment variable COUNTER_TESTPACK_SETS (none by
default) and are checked against their sha256 every time they are read. The package itself ships no set.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from counter import config
from counter.core.envelope import Evidence, Missing, Result
from counter.core.ids import new_id, now_iso
from counter.core.kit import Conflict, Context, Endpoint, InputError, Product

from . import engine, loader, store
from .engine import RULE_VERSION
from .scorers import SCORERS

NAME = store.PRODUCT
SETS_ENV = config.TESTPACK_SETS
MAX_TEXT_BYTES = 2 * loader.MAX_SET_BYTES
SHOW_DEFAULT, SHOW_MOST = 20, 200


def _shared_root() -> Path | None:
    return config.testpack_sets()


def _ref(value: Any) -> tuple[str, str]:
    if not isinstance(value, str) or value.count("/") != 1:
        raise InputError("set must be written task/name")
    task, name = value.split("/")
    if task not in SCORERS or not loader.NAME.fullmatch(name):
        raise InputError("set must be written task/name, with a task from: " + ", ".join(sorted(SCORERS)))
    return task, name


def _lines(p: dict[str, Any], key: str, what: str) -> list:
    """A list sent as JSON (`key`) or as text with one JSON object per line (`key`_text); exactly one of the two."""
    as_list, as_text = p.get(key), p.get(key + "_text")
    if (as_list is None) == (as_text is None):
        raise InputError(f"send {key} (a list) or {key}_text (one JSON object per line), one of the two")
    if as_text is not None:
        if not isinstance(as_text, str) or len(as_text.encode("utf-8", "replace")) > MAX_TEXT_BYTES:
            raise InputError(f"{key}_text must be text of at most {MAX_TEXT_BYTES} bytes")
        try:
            return engine.parse_jsonl(as_text, what)
        except engine.AnswersRefused as e:
            raise InputError(str(e)) from None
    if not isinstance(as_list, list):
        raise InputError(f"{key} must be a list")
    return as_list


def _find(ctx: Context, value: Any) -> dict:
    """A set this workspace may use, with its items, or a refusal."""
    task, name = _ref(value)
    own = store.get(ctx.db, ctx.workspace_id, "set", f"{task}/{name}")
    if own is not None:
        problems = loader.check_set(task, own["items"], {"status": own["status"], "sha256": own["sha256"]})
        if problems:
            raise Conflict("this saved set no longer passes its checks: " + "; ".join(problems[:3]))
        return {**own, "origin": "workspace", "problems": []}
    root = _shared_root()
    if root is not None:
        try:
            return {**loader.load_set(root, task, name), "origin": "shared"}
        except loader.SetRefused as e:
            if e.problems != ["no such set"]:
                raise Conflict(f"the shared set {task}/{name} failed its integrity check: {e}") from None
    raise PermissionError("no such set for this workspace")


def list_sets(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    own = [{**loader.describe({**s, "problems": []}), "origin": "workspace", "saved_at": s["saved_at"]}
           for s in store.all_of(ctx.db, ctx.workspace_id, "set")]
    root = _shared_root()
    shared = [{**s, "origin": "shared"} for s in loader.list_sets(root)] if root is not None else []
    sets = sorted(own + shared, key=lambda s: s["ref"])
    return {"count": len(sets), "sets": sets, "tasks": {t: {"asks": m.ASKS, "answer_shape": m.ANSWER, "wrong_yes_means": m.WRONG_YES}
                                                         for t, m in sorted(SCORERS.items())}}


def save_set(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    task, name = _ref(f"{p['task']}/{p['name']}" if isinstance(p["task"], str) and isinstance(p["name"], str) else None)
    status = p.get("status", "tuning")
    note = p.get("note", "")
    if not isinstance(note, str) or len(note) > 400:
        raise InputError("note must be text of at most 400 characters")
    declared = {"status": status}
    if p.get("sha256") is not None:
        if not isinstance(p["sha256"], str):
            raise InputError("sha256 must be text")
        declared["sha256"] = p["sha256"].strip().lower()
    items = _lines(p, "items", "item line")
    problems = loader.check_set(task, items, declared)
    if problems:
        raise InputError("the set failed its checks: " + "; ".join(problems[:5]))
    ref, sha = f"{task}/{name}", loader.set_digest(items)
    root = _shared_root()
    if root is not None and any(s["ref"] == ref for s in loader.list_sets(root)):
        raise Conflict(f"{ref} is the name of a shared set; save yours under another name")
    with ctx.db.tx() as c:
        old = store.get(c, ctx.workspace_id, "set", ref)
        if old is not None and (old["sha256"] != sha or old["status"] != status):
            raise Conflict(f"{ref} is already saved with other items or another status; a saved set never changes, so use a new name")
        if old is None:
            mine = {s["name"]: s for s in store.all_of(c, ctx.workspace_id, "set") if s["task"] == task}
            mine[name] = {"status": status, "items": items}
            near = loader.overlap(task, mine).get(name, [])
            old = {"task": task, "name": name, "ref": ref, "status": status, "note": note, "items": items, "sha256": sha,
                   "near_copies_in_tuning": near, "saved_at": now_iso()}
            store.put(c, ctx.workspace_id, "set", ref, old)
            created = True
        else:
            created = False
    return {"saved": True, "created": created, **loader.describe({**old, "problems": []}), "origin": "workspace", "saved_at": old["saved_at"]}


def _whole(p: dict[str, Any], key: str, default: int, most: int) -> int:
    v = p.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= most:
        raise InputError(f"{key} must be a whole number from 0 to {most}")
    return v


def show_items(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    s = _find(ctx, p["set"])
    offset, limit = _whole(p, "offset", 0, loader.MAX_ITEMS), _whole(p, "limit", SHOW_DEFAULT, SHOW_MOST)
    mod = SCORERS[s["task"]]
    return {"set": s["ref"], "task": s["task"], "status": s["status"], "origin": s["origin"], "sha256": s["sha256"], "items": len(s["items"]),
            "offset": offset, "shown": [loader.public_item(it) for it in s["items"][offset:offset + limit]],
            "asks": mod.ASKS, "answer_shape": mod.ANSWER}


def _short(ids: list) -> str:
    return ", ".join(ids[:5]) + (f" and {len(ids) - 5} more" if len(ids) > 5 else "")


def score_answers(ctx: Context, p: dict[str, Any]) -> Result:
    s = _find(ctx, p["set"])
    answers = _lines(p, "answers", "answer line")
    label = p.get("label", "")
    if not isinstance(label, str) or len(label) > 80:
        raise InputError("label must be text of at most 80 characters")
    try:
        got = engine.score(s["task"], s["items"], answers)
    except engine.AnswersRefused as e:
        raise InputError(str(e)) from None
    score_id = new_id("score")
    wrong = got["wrong_yes"]
    data = {"summary": f"{s['ref']}: {got['overall']['text']} right; {wrong['means'].split(' (')[0]}: {wrong['text']}",
            "score_id": score_id, "set": s["ref"], "set_status": s["status"], "set_origin": s["origin"], "set_sha256": s["sha256"],
            "label": " ".join(label.split()), **got, "saved_at": now_iso()}
    missing = []
    if got["unanswered"]:
        missing.append(Missing("answers", f"{len(got['unanswered'])} items have no answer and count as wrong",
                               "Send an answer line for: " + _short(got["unanswered"]), blocking=False))
    if got["malformed"]:
        missing.append(Missing("answers", f"{len(got['malformed'])} answers could not be read and count as wrong",
                               f"Send answers shaped like {SCORERS[s['task']].ANSWER} for: " + _short([m["id"] for m in got["malformed"]]),
                               blocking=False))
    if not wrong["measured"]:
        missing.append(Missing("wrong_yes", "nothing in these answers and this set could be a wrong yes, so that count is not measured",
                               "Score a set that holds items whose right answer is not a yes", blocking=False))
    status = "incomplete" if got["unanswered"] or got["malformed"] else "ok"
    source = f"testpack:set/{s['ref']}"
    evidence = [Evidence(source, "computation", version=s["sha256"], locator={"set": s["ref"], "task": s["task"], "items": got["items"]},
                         note=f"{got['answered']} answers scored against {got['items']} items by the {s['task']} scorer")]
    res = Result(NAME, status, data, RULE_VERSION, evidence=evidence, missing=missing, solved=status == "ok", result_id=new_id("res"),
                 sources=[("testpack-rules", RULE_VERSION), (source, s["sha256"][:26])])
    ctx.after(lambda conn, r: store.put(conn, ctx.workspace_id, "score", score_id, {**data, "status": status, "result_id": r.result_id}))
    return res


def list_scores(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    rows = store.all_of(ctx.db, ctx.workspace_id, "score")
    if p.get("set") not in (None, ""):
        ref = "/".join(_ref(p["set"]))
        rows = [r for r in rows if r["set"] == ref]
    return {"count": len(rows), "scores": [{k: r.get(k) for k in ("score_id", "result_id", "status", "summary", "set", "set_status",
                                                                 "set_sha256", "label", "overall", "lowest_kind", "saved_at")}
                                           | {"wrong_yes": {k: r["wrong_yes"][k] for k in ("count", "of", "percent", "measured", "text", "means")}}
                                           for r in rows]}


def _own_score(ctx: Context, p: dict[str, Any]) -> dict:
    rec = store.get(ctx.db, ctx.workspace_id, "score", p["score_id"])
    if rec is None:
        raise PermissionError("no such score in this workspace")
    return rec


def show_score(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in _own_score(ctx, p).items() if not k.startswith("_")}


def delete_score(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    rec = _own_score(ctx, p)
    ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=[rec["result_id"]], record_ids=[rec["_record_id"]], refs=[rec["score_id"]])
    return {"deleted": True, "score_id": rec["score_id"], "results_deleted": 1}


def delete_set(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    ref = "/".join(_ref(p["set"]))
    own = store.get(ctx.db, ctx.workspace_id, "set", ref)
    if own is None:
        raise PermissionError("no such set of your own in this workspace")
    scores = [r for r in store.all_of(ctx.db, ctx.workspace_id, "score") if r["set"] == ref and r.get("set_origin") == "workspace"]
    ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=[r["result_id"] for r in scores],
                                  record_ids=[own["_record_id"]] + [r["_record_id"] for r in scores], refs=[r["score_id"] for r in scores])
    return {"deleted": True, "set": ref, "scores_deleted": len(scores)}


def _ep(method: str, path: str, handler: Callable[..., Any], purpose: str, doc: str, required: tuple[str, ...] = (),
        result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name=NAME, title="Test Pack", rule_version=RULE_VERSION,
    endpoints=[
        _ep("GET", "/testpack/sets", list_sets, "list_test_sets", "List the test sets you can use, with their task, status and counts"),
        _ep("POST", "/testpack/sets/save", save_set, "save_test_set",
            "Save a test set of your own: items with their truth, checked before they are kept", ("task", "name")),
        _ep("GET", "/testpack/show", show_items, "show_test_items", "Items of a set as the agent under test sees them, without the truth", ("set",)),
        _ep("POST", "/testpack/score", score_answers, "score_answers",
            "Score a file of answers on a set: accuracy per kind, and wrong yes answers counted on their own", ("set",), True),
        _ep("GET", "/testpack/scores", list_scores, "list_saved_scores", "List your saved scores, optionally for one set"),
        _ep("GET", "/testpack/scores/show", show_score, "view_saved_score", "One saved score in full", ("score_id",)),
        _ep("POST", "/testpack/scores/delete", delete_score, "delete_saved_score", "Delete a saved score and its result", ("score_id",)),
        _ep("POST", "/testpack/sets/delete", delete_set, "delete_test_set", "Delete a set of your own and every score made on it", ("set",)),
    ],
)
