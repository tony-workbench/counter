"""Pitch service: the shop's publicity tool.

The owner pastes the shop's own description and a length in seconds, and gets a timed script, shot by shot:
  POST /pitch/script    write a script; every shot quotes the description and carries the range of that quote
  POST /pitch/check     check a script the owner edited against the same rules (nothing is saved)
  GET  /pitch/scripts   the workspace's saved scripts
  GET  /pitch/script    one saved script
  POST /pitch/delete    delete a saved script and its result

No link is opened: the description is the text sent. A reader, when the toolkit has one, only drafts wording; code
checks every shot (counter/pitch/engine.py lists the rules) and writes the script itself from the description's own
sentences when there is no reader or its draft does not hold up. Text in the description that reads as an instruction
is never followed; it is listed under `ignored_instructions`.
"""
from __future__ import annotations

from typing import Any, Callable

from counter.core.envelope import Evidence, Missing, Result
from counter.core.ids import digest, new_id, now_iso
from counter.core.kit import Context, Endpoint, InputError, Product

from . import engine, store
from .engine import RULE_VERSION
from .text import MAX_SECONDS, MAX_TEXT_CHARS, MIN_SECONDS, PARTS

NAME = store.PRODUCT
MAX_FOCUS_CHARS = 80


def _text(p: dict[str, Any]) -> str:
    text = p.get("text")
    if not isinstance(text, str) or not text.strip():
        raise InputError("text must be the shop's description, as text")
    if len(text) > MAX_TEXT_CHARS:
        raise InputError(f"text is over {MAX_TEXT_CHARS} characters")
    return text


def _seconds(p: dict[str, Any]) -> int:
    seconds = p.get("seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= 36000:
        raise InputError("seconds must be a whole number of seconds, 1 or more")
    return seconds


def _focus(p: dict[str, Any]) -> str:
    focus = p.get("focus")
    if focus in (None, ""):
        return ""
    if not isinstance(focus, str) or len(focus) > MAX_FOCUS_CHARS:
        raise InputError(f"focus must be text of at most {MAX_FOCUS_CHARS} characters")
    return " ".join(focus.split())


def _shots(p: dict[str, Any]) -> list[dict[str, Any]]:
    """Shots as sent by the owner, with every field of the right type."""
    shots = p.get("shots")
    if not isinstance(shots, list) or not shots or len(shots) > engine.MAX_SHOTS:
        raise InputError(f"shots must be a list of 1 to {engine.MAX_SHOTS} shots")
    out = []
    for n, s in enumerate(shots, 1):
        if not isinstance(s, dict):
            raise InputError(f"shot {n} must be an object")
        for k in ("part", "screen", "narration", "source"):
            if not isinstance(s.get(k, ""), str):
                raise InputError(f"shot {n}: {k} must be text")
        if str(s.get("part") or "") not in PARTS:
            raise InputError(f"shot {n}: part must be one of {', '.join(PARTS)}")
        secs = s.get("seconds")
        if isinstance(secs, bool) or not isinstance(secs, int) or not 0 <= secs <= 36000:
            raise InputError(f"shot {n}: seconds must be a whole number")
        rng = s.get("source_range")
        if rng is not None and not (isinstance(rng, list) and len(rng) == 2 and
                                    all(isinstance(x, int) and not isinstance(x, bool) for x in rng) and 0 <= rng[0] <= rng[1]):
            raise InputError(f"shot {n}: source_range must be [start, end]")
        out.append({"n": n, "part": s["part"], "seconds": secs, "screen": s.get("screen", ""), "narration": s.get("narration", ""),
                    "source": s.get("source", ""), "source_range": rng})
    return out


def _view(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def write_script(ctx: Context, p: dict[str, Any]) -> Result:
    text, seconds, focus = _text(p), _seconds(p), _focus(p)
    out = engine.write(text, seconds, focus, reader=ctx.model)
    if out["reader"]["calls"]:
        ctx.cost("model", out["reader"]["calls"])
    source_version = digest(text)
    source = f"pitch:description/{source_version[7:27]}"
    script_id = new_id("pitch")
    shots = out["shots"]
    data = {"summary": "", "script_id": script_id, "title": out["name"], "target_seconds": out["target_seconds"],
            "asked_seconds": out["asked_seconds"], "total_seconds": out["total_seconds"], "workflow_seconds": out["workflow_seconds"],
            "shots": shots, "left_out": out["left_out"], "ignored_instructions": out["ignored_instructions"], "notes": out["notes"],
            "written_by": out["written_by"], "reader": out["reader"], "focus": out["focus"],
            "checks": list(engine.CHECKS) if shots else [], "source_digest": source_version, "saved_at": now_iso()}
    missing, evidence = [], []
    if not shots:
        data["summary"] = f"No script: {out['why']}"
        missing.append(Missing("text", out["why"], "Add a sentence on the problem the shop solves, one on what it does, and a line or two "
                                                   "on how a customer uses it, then send it again"))
        status = "needs_clarification"
    else:
        for s in shots:
            evidence.append(Evidence(source, "document", s["source"], source_version, list(s["source_range"]),
                                     locator={"shot": s["n"], "part": s["part"]}, note=f"the line shot {s['n']} rests on"))
        for ig in out["ignored_instructions"]:
            missing.append(Missing("text", "a line of the description reads as an instruction and was not used: \"" + ig["quote"][:120] + "\"",
                                   "Remove that line, or reword it as a plain statement about the shop", blocking=False))
        for why in out["left_out"]:
            missing.append(Missing("shots", "left out: " + why, "Read the script; add this shot yourself if you want it, then check it",
                                   blocking=False))
        if out["reader"]["state"] in ("timeout", "malformed", "unusable"):
            said = {"timeout": "the reader did not answer in time", "malformed": "the reader's reply was not a script",
                    "unusable": "nothing the reader drafted held up"}[out["reader"]["state"]]
            missing.append(Missing("reader", said + "; every shot is a sentence of the description, said as written",
                                   "Use the script as it is, or ask again later for a drafted one", blocking=False))
        if out["focus"] and out["focus"]["missing"]:
            missing.append(Missing("focus", f"the description does not describe {out['focus']['asked']}, so no shot shows it",
                                   "Add a line about it to the description, or leave the focus out", blocking=False))
        if out["asked_seconds"] < MIN_SECONDS:
            missing.append(Missing("seconds", f"scripts run {MIN_SECONDS} to {MAX_SECONDS} seconds; this one runs {out['total_seconds']}",
                                   f"Is a script of up to {MIN_SECONDS} seconds acceptable?", blocking=False))
        status = "owner" if missing else "ok"
        data["summary"] = (f"Pitch script{' for ' + out['name'] if out['name'] else ''}: {len(shots)} shots, {out['total_seconds']} of "
                           f"{out['target_seconds']} seconds, workflow {out['workflow_seconds']} seconds")
    evidence.append(Evidence("pitch:rules", "computation", version=RULE_VERSION,
                             note="every shot checked by code: " + ", ".join(engine.CHECKS)))
    res = Result(NAME, status, data, RULE_VERSION, evidence=evidence, missing=missing, solved=status == "ok",
                 result_id=new_id("res"), sources=[("pitch-rules", RULE_VERSION), (source, source_version[:26])])
    ctx.after(lambda conn, r: store.put(conn, ctx.workspace_id, "script", script_id, {**data, "status": status, "result_id": r.result_id}))
    return res


def check_script(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    text, seconds, focus = _text(p), _seconds(p), _focus(p)
    problems = engine.check(text, seconds, _shots(p), focus)
    return {"keeps_every_rule": not problems, "problems": problems, "rules": list(engine.CHECKS), "rule_version": RULE_VERSION,
            "target_seconds": engine.clamp_length(seconds)[0]}


def list_scripts(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    rows = store.all_of(ctx.db, ctx.workspace_id, "script")
    return {"count": len(rows), "scripts": [{k: r.get(k) for k in ("script_id", "result_id", "status", "summary", "title", "target_seconds",
                                                                  "total_seconds", "written_by", "saved_at")} for r in rows]}


def _own(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    rec = store.get(ctx.db, ctx.workspace_id, "script", p["script_id"])
    if rec is None:
        raise PermissionError("no such script in this workspace")
    return rec


def get_script(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return _view(_own(ctx, p))


def delete_script(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    rec = _own(ctx, p)
    ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=[rec["result_id"]], record_ids=[rec["_record_id"]], refs=[rec["script_id"]])
    return {"deleted": True, "script_id": rec["script_id"], "results_deleted": 1}


def _ep(method: str, path: str, handler: Callable[[Context, dict[str, Any]], Any], purpose: str, doc: str, required: tuple[str, ...] = (),
        result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name=NAME, title="Pitch", rule_version=RULE_VERSION,
    endpoints=[
        _ep("POST", "/pitch/script", write_script, "write_pitch_script",
            "Turn your shop's own description into a timed script, shot by shot; every shot quotes the description", ("text", "seconds"), True),
        _ep("POST", "/pitch/check", check_script, "check_pitch_script",
            "Check a script you edited against the description: quotes, numbers, timing, order", ("text", "seconds", "shots")),
        _ep("GET", "/pitch/scripts", list_scripts, "list_pitch_scripts", "List your saved scripts"),
        _ep("GET", "/pitch/script", get_script, "view_pitch_script", "One saved script with its shots and quoted lines", ("script_id",)),
        _ep("POST", "/pitch/delete", delete_script, "delete_pitch_script", "Delete a saved script and its result", ("script_id",)),
    ],
)
