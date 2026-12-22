"""Captions service: the shop's subtitle tool.

  POST /captions/track    a transcript (SRT, WebVTT, a list of cues, or one spoken block per line) becomes a checked
                          track with SRT and WebVTT files; a translation can be sent along or drafted by a reader
  POST /captions/review   check a translation of a saved track line by line and save it as a track of its own
  POST /captions/check    read an SRT or WebVTT file and report its cues and every problem; nothing is saved
Around them: the saved tracks, one track, the limits, and deleting a track.

Code decides everything that can be checked: times never overlap, never run backwards and never have zero length; a
written file reads back to the same cues; a translated line has the numbers and protected terms of its original.
A track that breaks a rule gets no files; each problem comes back as a question. Fast or long cues are flagged and
the files are still written. A reader, when one is on and asked, only drafts the translation: names and numbers are
replaced by markers before it sees a line, and a line whose markers come back changed is not used. A reader that is
late or malformed leaves the lines untranslated and the track without files. Speech that reads like an instruction
is still only speech: it is captioned as said and listed in `ignored_instructions`.

Audio is used once to find pauses and is not kept.
"""
from __future__ import annotations

import base64
import binascii
import json
from sqlite3 import Connection
from typing import Any, Callable, Sequence

from counter.core.envelope import Evidence, Missing, Result
from counter.core.ids import new_id, now_iso
from counter.core.kit import Conflict, Context, Endpoint, InputError, Product
from counter.core.model import ModelMalformed, ModelTimeout

from . import engine, store
from .engine import RULE_VERSION
from .store import Source

NAME = store.PRODUCT
_HIDDEN = ("_record_id",)
_ASK_CAP = 20


# ------------------------------------------------------------------------------------------------ helpers
def _checked(fn: Callable[..., Any], *args: Any) -> Any:
    try:
        return fn(*args)
    except engine.CaptionError as exc:
        raise InputError(str(exc)) from None


def _own_track(src: Source, ctx: Context, track_id: Any) -> dict:
    track = store.get(src, ctx.workspace_id, "track", str(track_id))
    if track is None:
        raise PermissionError("no such track in this workspace")
    return track


def _view(track: dict) -> dict:
    return {k: v for k, v in track.items() if k not in _HIDDEN}


def _language(value: Any, needed: bool = False) -> str:
    if value in (None, ""):
        if needed:
            raise InputError("language is missing")
        return ""
    if not isinstance(value, str) or len(value) > 40 or "\n" in value:
        raise InputError("language must be a short text")
    return " ".join(value.split())


def _translation(value: Any, count: int) -> list[str] | None:
    """A translation sent by the owner as a list of lines, or None. One line per cue."""
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, str):
        rows = [" ".join(r.split()) for r in value.splitlines() if r.strip()]
    elif isinstance(value, list) and all(isinstance(v, str) for v in value):
        rows = [" ".join(r.split()) for r in value]
    else:
        raise InputError("translation must be text with one line per cue, or a list of texts")
    if len(rows) != count:
        raise InputError(f"Provide one translation line per cue: {count} cue(s), {len(rows)} line(s)")
    return rows


def _audio(p: dict) -> tuple[Sequence[int], int] | None:
    """(samples, rate) of the WAV sent along, or None. It is taken out of the request so it is never stored."""
    raw = p.pop("audio_wav_base64", None)
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise InputError("audio_wav_base64 must be a WAV file in base64")
    if len(raw) > engine.MAX_AUDIO_BYTES * 4 // 3 + 1024:
        raise InputError("The audio file is over 30 MB. Split it before alignment.")
    try:
        data = base64.b64decode(raw.split(",", 1)[1] if raw.startswith("data:") else raw, validate=True)
    except (binascii.Error, ValueError):
        raise InputError("audio_wav_base64 is not valid base64") from None
    return _checked(engine.read_wav, data)


def _draft_translation(ctx: Context, lines: list, terms: list, language: str) -> tuple:
    """(lines or None per cue, why nothing came back or "", ignored). The reader sees markers, never a name or a number."""
    masked, tokens = _checked(engine.mask, lines, terms)
    ctx.cost("model")
    ignored = []
    try:
        reply = ctx.model.read(engine.TRANSLATE_TASK, engine.translate_instructions(language),
                               text=json.dumps({"lines": masked}, ensure_ascii=False))
        if not isinstance(reply, dict) or not isinstance(reply.get("lines"), list) or len(reply["lines"]) != len(lines):
            raise ModelMalformed("the reader did not return one line per cue")
    except ModelTimeout:
        return [None] * len(lines), "the reader did not answer in time", ignored
    except ModelMalformed:
        return [None] * len(lines), "the reader's reply was malformed", ignored
    for extra in sorted(set(reply) - {"lines"})[:10]:
        ignored.append({"where": "reader reply", "text": f"the reader's reply carried \"{str(extra)[:40]}\"",
                        "why": "the reader only translates; anything else it says is not used"})
    return [engine.unmask(src, line, tokens) for src, line in zip(masked, reply["lines"])], "", ignored


def _cap(missing: list, items: list, make: Callable[[Any], Missing]) -> None:
    for item in items[:_ASK_CAP]:
        missing.append(make(item))
    if len(items) > _ASK_CAP:
        missing.append(Missing("cues", f"{len(items) - _ASK_CAP} more cue(s) have the same kind of problem", "Fix the listed cues first, then send the track again"))


def _note_spoken_instructions(lines: list[str], ignored: list[dict[str, Any]]) -> None:
    for n, line in enumerate(lines, 1):
        hit = engine.instruction_like(line)
        if hit:
            ignored.append({"where": f"cue {n}", "text": line[:200], "why": "speech that reads like an instruction is captioned as said and never followed"})


def _translated(ctx: Context, lines: list[str], terms: list, language: str, translation: list[str] | None, translate: bool,
                missing: list[Missing], ignored: list[dict[str, Any]]) -> tuple[str, list[str], dict[int, str]]:
    """(who translated: "none", "owner" or "reader", the text of each cue, cue index -> why its line cannot be used)."""
    if translation is not None:
        return "owner", list(translation), {}
    if not translate:
        return "none", list(lines), {}
    if language not in engine.LANGUAGES:
        raise InputError("a reader can draft " + ", ".join(engine.LANGUAGES) + "; for another language send the translation yourself")
    if ctx.model is None:
        missing.append(Missing("translation", "no reader is turned on, so no translation was drafted",
                               "Send the translation yourself, one line per cue"))
        return "none", list(lines), {}
    drafted, why, more = _draft_translation(ctx, lines, terms, language)
    ignored += more
    if why:
        missing.append(Missing("translation", why + "; no line was translated",
                               "Send again, or send the translation yourself, one line per cue"))
        return "reader", list(lines), {i: why for i in range(len(lines))}
    texts, failed = list(lines), {}
    for i, line in enumerate(drafted):
        if line is None:
            failed[i] = "the reader changed a protected marker"
        else:
            texts[i] = line
    return "reader", texts, failed


def _review_lines(lines: list[str], texts: list[str], terms: list, translated_by: str, failed: dict[int, str],
                  missing: list[Missing]) -> list[dict[str, Any]]:
    """Each cue's text checked against its original; a line that fails is added to `failed` and asked about."""
    review = []
    for i, (a, b) in enumerate(zip(lines, texts)):
        why = failed.get(i) or (engine.guard_problem(a, b, terms) if translated_by != "none" else "")
        if why:
            failed[i] = why
        numbers, found = engine.protected(a, terms)
        review.append({"cue": i + 1, "source": a, "text": None if why else b, "ok": not why, "reason": why,
                       "numbers": sorted(numbers.elements()), "terms": [t for _pos, t in found]})
    if translated_by != "none" and not any(m.field == "translation" for m in missing):
        _cap(missing, sorted(failed), lambda i: Missing(
            f"translation[{i + 1}]", f"cue {i + 1}: {failed[i]}",
            f"Translate cue {i + 1} keeping every number and protected term of \"{lines[i][:120]}\" as written"))
    return review


def _timing_questions(rows: list | None, missing: list[Missing]) -> list[dict[str, Any]]:
    """The timing problems of the cues, each asked about; a track with no times is asked for them."""
    bad_timing = engine.timing_problems(rows) if rows else []
    _cap(missing, bad_timing, lambda t: Missing(f"cues[{t['cue']}]", t["detail"], f"Correct the times of cue {t['cue']}"))
    if rows is None:
        missing.append(Missing("timing", "the transcript has no times, and no audio with one stretch of speech per line was given",
                               "Send timed cues (SRT or WebVTT), or a WAV recording with a pause between the lines"))
    return bad_timing


def _cues(lines: list[str], texts: list[str], rows: list | None, flags: list[dict[str, Any]], failed: dict[int, str]) -> list[dict[str, Any]]:
    cues = []
    for i, line in enumerate(lines):
        cue = {"cue": i + 1, "source": line, "text": texts[i] if i not in failed else None}
        if rows:
            x, y, _t = rows[i]
            cue.update(start_ms=x, end_ms=y, start=engine.stamp(max(x, 0)), end=engine.stamp(max(y, 0)))
        if flags:
            cue.update(chars_per_second=flags[i]["chars_per_second"], columns=flags[i]["columns"], flags=flags[i]["flags"])
        cues.append(cue)
    return cues


def _files(texts: list[str], rows: list | None, flags: list[dict[str, Any]], failed: dict[int, str], missing: list[Missing],
           blocked: bool, translated_by: str, language: str) -> dict[str, str]:
    """The files of a track. With the caption files come the notes to review: fast or long cues, a reader's draft."""
    files = {}
    out_rows = [[x, y, texts[i]] for i, (x, y, _t) in enumerate(rows)] if rows else []
    if not failed and all(m.field == "timing" for m in missing if m.blocking):      # untimed text still gives a text draft
        files["translation.txt"] = "\n".join(texts)
    if not rows or blocked:
        return files
    for ext in ("srt", "vtt"):
        files["captions." + ext] = _checked(engine.encode, out_rows, ext)
    for kind, what, ask in (("fast", f"more than {engine.MAX_CPS} characters a second", "Shorten the text or give the cue more time"),
                            ("long", f"wider than {engine.MAX_LINES} lines of {engine.MAX_LINE_COLUMNS} columns", "Split the cue in two or shorten the text")):
        hit = [str(f["cue"]) for f in flags if kind in f["flags"]]
        if hit:
            missing.append(Missing(f"reading.{kind}", f"cue(s) {', '.join(hit[:40])}: {what}", ask, blocking=False))
    if translated_by == "reader":
        missing.append(Missing("translation", "a reader drafted this translation; code checked its numbers and protected terms, not its wording",
                               "Have someone who reads " + language + " check the lines against the original before publishing", blocking=False))
    return files


def _summary(count: int, shown: str, missing: list[Missing], blocked: bool) -> str:
    if blocked:
        return f"Caption track, {count} cue(s), {shown}: {sum(1 for m in missing if m.blocking)} question(s) before the files are written"
    return f"Caption track, {count} cue(s), {shown}: SRT and WebVTT written" + (", with notes to review" if missing else "")


def _transcript_evidence(lines: list[str], rows: list | None, track_id: str) -> list[Evidence]:
    evidence, at = [], 0
    for i, line in enumerate(lines):
        locator = {"cue": i + 1}
        if rows:
            locator.update(start_ms=rows[i][0], end_ms=rows[i][1])
        evidence.append(Evidence(f"captions:track/{track_id}/transcript", "user_input", line, RULE_VERSION, [at, at + len(line)],
                                 locator=locator, note=f"cue {i + 1} rests on this part of the transcript"))
        at += len(line) + 1
    return evidence


def _save_track(conn: Connection, ws: str, track_id: str, data: dict[str, Any], res: Result) -> None:
    """Save the track; the results of an earlier version of it go stale."""
    old = store.get(conn, ws, "track", track_id)
    if old is not None:
        rows_ = conn.execute("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=? AND stale=0", (ws, NAME)).fetchall()
        for r in rows_:
            if r["result_id"] != res.result_id and (json.loads(r["body_json"]).get("data") or {}).get("track_id") == track_id:
                conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND workspace_id=?",
                             ("replaced by a newer version of this track", r["result_id"], ws))
    store.put(conn, ws, "track", track_id, {**data, "result_id": res.result_id,
                                            "created_at": (old or {}).get("created_at") or now_iso(), "updated_at": now_iso()})


def _make(ctx: Context, p: dict[str, Any], *, lines: list[str], rows: list | None, timed_by: str | None, terms: list, language: str,
          translation: list[str] | None, translate: bool, missing: list[Missing], ignored: list[dict[str, Any]],
          audio: dict[str, Any] | None, offset: int, source_track_id: str | None = None, replaces: str | None = None) -> Result:
    """Check one track and return its Result. `lines` are the original texts; `rows` the timed cues or None."""
    ws = ctx.workspace_id
    track_id = replaces or new_id("track")
    _note_spoken_instructions(lines, ignored)
    translated_by, texts, failed = _translated(ctx, lines, terms, language, translation, translate, missing, ignored)
    review = _review_lines(lines, texts, terms, translated_by, failed, missing)
    bad_timing = _timing_questions(rows, missing)
    blocked = any(m.blocking for m in missing)

    flags = []
    if rows and not bad_timing:
        flags = engine.reading_flags([[x, y, texts[i] if i not in failed else lines[i]] for i, (x, y, _t) in enumerate(rows)])
    cues = _cues(lines, texts, rows, flags, failed)
    files = _files(texts, rows, flags, failed, missing, blocked, translated_by, language)

    status = "needs_owner" if blocked else ("needs_review" if missing else "ok")
    summary = _summary(len(lines), language if translated_by != "none" and language else "original text", missing, blocked)
    transcript = "\n".join(lines)
    data = {"summary": summary, "track_id": track_id, "source_track_id": source_track_id, "state": status,
            "language": language if translated_by != "none" else "", "translated_by": translated_by,
            "timed": rows is not None, "timed_by": timed_by, "offset_ms": offset, "cue_count": len(lines), "cues": cues,
            "review": review, "protected_terms": terms, "ignored_instructions": ignored, "audio": audio, "files": files,
            "transcript": transcript,
            "limits": {"chars_per_second": engine.MAX_CPS, "line_columns": engine.MAX_LINE_COLUMNS, "lines": engine.MAX_LINES},
            "reader_on": ctx.model is not None}
    evidence = _transcript_evidence(lines, rows, track_id)
    res = Result(NAME, status, data, RULE_VERSION, evidence=evidence, missing=missing, solved=status == "ok",
                 result_id=new_id("res"), sources=[("captions-rules", RULE_VERSION)])

    def commit(conn: Connection, _res: Result) -> None:
        _save_track(conn, ws, track_id, data, res)

    ctx.after(commit)
    return res


# ------------------------------------------------------------------------------------------------ build a track
def _timed_source(source: Any) -> tuple[list | None, str | None]:
    """(the timed cues of a source that carries times, how they were timed), or (None, None) for plain lines."""
    if isinstance(source, list):
        return _checked(engine.rows_from, source), "source times"
    if not isinstance(source, str):
        raise InputError("source must be SRT or WebVTT text, one spoken block per line, or a list of cues")
    if len(source) > engine.MAX_TEXT:
        raise InputError(f"source is longer than {engine.MAX_TEXT} characters")
    if "-->" in source:
        return _checked(engine.parse_loose, source.strip()), "source times"
    return None, None


def _plain_lines(source: str, spans: list) -> tuple[list[str], list | None, str | None]:
    """(the lines of a transcript with no times, its cues and how they were timed when the audio has one stretch per line)."""
    lines = [" ".join(v.split()) for v in source.splitlines() if v.strip()]
    if not lines:
        raise InputError("Add a transcript")
    if len(lines) > engine.MAX_CUES:
        raise InputError(f"at most {engine.MAX_CUES} cues in one track")
    if spans and len(spans) == len(lines):
        return lines, [[a, b, v] for (a, b), v in zip(spans, lines)], "audio pauses"
    return lines, None, None


def track(ctx: Context, p: dict[str, Any]) -> Result:
    source = p["source"]
    terms = _checked(engine.read_terms, p.get("protected_terms"))
    offset = p.get("offset_ms") or 0
    if isinstance(offset, bool) or not isinstance(offset, int) or abs(offset) > engine.MAX_OFFSET_MS:
        raise InputError("offset_ms must be whole milliseconds, at most one day either way")
    if p.get("translate") not in (None, True, False):
        raise InputError("translate must be true or false")
    language = _language(p.get("language"), needed=bool(p.get("translate")) or p.get("translation") not in (None, "", []))
    replaces = None
    if p.get("track_id"):
        replaces = _own_track(ctx.db, ctx, p["track_id"])["track_id"]
    sound = _audio(p)
    spans = engine.speech_spans(*sound) if sound else []

    rows, timed_by = _timed_source(source)
    if rows is not None:
        lines = [r[2] for r in rows]
    else:
        lines, rows, timed_by = _plain_lines(source, spans)
    if any("[[K" in line for line in lines):
        raise InputError("The text holds the marker [[K, which this tool uses itself. Remove it and send again.")

    missing, audio = [], None
    if rows is not None:
        if offset:
            rows = _checked(engine.shift, rows, offset)
        if sound:
            drift = engine.drift_problems(rows, spans, len(sound[0]), sound[1])
            _cap(missing, drift, lambda d: Missing("audio" if d["cue"] is None else f"cues[{d['cue']}]", d["detail"],
                                                   "Correct the cue times or the offset, or send the track without audio to check it by hand"))
    if sound:
        audio = {"kept": False, "seconds": round(len(sound[0]) / sound[1], 1), "sample_rate": sound[1], "speech_stretches": len(spans),
                 "matched": rows is not None and not missing}
    translation = _translation(p.get("translation"), len(lines))
    return _make(ctx, p, lines=lines, rows=rows, timed_by=timed_by, terms=terms, language=language, translation=translation,
                 translate=bool(p.get("translate")), missing=missing, ignored=[], audio=audio, offset=offset, replaces=replaces)


# ------------------------------------------------------------------------------------------------ review a translation
def review(ctx: Context, p: dict[str, Any]) -> Result:
    """Check a translation of a saved track against its original lines and save it as its own track with the same times."""
    base = _own_track(ctx.db, ctx, p["track_id"])
    if not base["timed"] or not base["files"].get("captions.srt"):
        raise Conflict("this track has open questions; settle them before translating it")
    language = _language(p["language"], needed=True)
    terms = _checked(engine.read_terms, p["protected_terms"]) if p.get("protected_terms") is not None else list(base["protected_terms"])
    if p.get("translate") not in (None, True, False):
        raise InputError("translate must be true or false")
    lines = [c["source"] for c in base["cues"]]
    rows = [[c["start_ms"], c["end_ms"], c["source"]] for c in base["cues"]]
    translation = _translation(p.get("translation"), len(lines))
    if translation is None and not p.get("translate"):
        raise InputError("send the translation, one line per cue, or set translate to true to have a reader draft it")
    return _make(ctx, p, lines=lines, rows=rows, timed_by=base["timed_by"], terms=terms, language=language, translation=translation,
                 translate=bool(p.get("translate")), missing=[], ignored=[], audio=None, offset=base["offset_ms"],
                 source_track_id=base.get("source_track_id") or base["track_id"])


def check_file(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Read an SRT or WebVTT text and report its cues and every timing problem. Nothing is saved."""
    text = p["text"]
    if not isinstance(text, str) or len(text) > engine.MAX_TEXT:
        raise InputError(f"text must be SRT or WebVTT text of at most {engine.MAX_TEXT} characters")
    rows = _checked(engine.parse_loose, text)
    problems = engine.timing_problems(rows)
    flags = engine.reading_flags(rows) if not problems else []
    return {"valid": not problems, "cue_count": len(rows), "problems": problems,
            "cues": [{"cue": n, "start_ms": a, "end_ms": b, "text": v, **({"flags": flags[n - 1]["flags"]} if flags else {})}
                     for n, (a, b, v) in enumerate(rows, 1)],
            "ignored_instructions": [{"where": f"cue {n}", "text": v[:200], "why": "speech that reads like an instruction is never followed"}
                                     for n, (_a, _b, v) in enumerate(rows, 1) if engine.instruction_like(v)],
            "saved": False}


# ------------------------------------------------------------------------------------------------ read back, delete
def list_tracks(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    tracks = store.all_of(ctx.db, ctx.workspace_id, "track")
    keys = ("track_id", "source_track_id", "language", "translated_by", "state", "cue_count", "timed", "summary", "updated_at")
    return {"count": len(tracks), "tracks": [{k: t.get(k) for k in keys} for t in tracks]}


def get_track(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return _view(_own_track(ctx.db, ctx, p["track_id"]))


def limits(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return {"chars_per_second": engine.MAX_CPS, "line_columns": engine.MAX_LINE_COLUMNS, "lines": engine.MAX_LINES,
            "max_cues": engine.MAX_CUES, "audio": {"format": "16-bit PCM WAV", "max_bytes": engine.MAX_AUDIO_BYTES,
                                                   "max_seconds": engine.MAX_AUDIO_SECONDS, "drift_ms": engine.DRIFT_MS},
            "reader_languages": list(engine.LANGUAGES), "reader_on": ctx.model is not None, "_no_meter": True}


def delete_track(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Delete a track, every translation made from it, and every result made for them."""
    ws = ctx.workspace_id
    base = _own_track(ctx.db, ctx, p["track_id"])
    gone = [base] + [t for t in store.all_of(ctx.db, ws, "track") if t.get("source_track_id") == base["track_id"]]
    ids = {t["track_id"] for t in gone}
    rows = ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=?", (ws, NAME))
    results = [r["result_id"] for r in rows if (json.loads(r["body_json"]).get("data") or {}).get("track_id") in ids]
    ctx.kit.lifecycle.purge_items(ws, result_ids=results, record_ids=[t["_record_id"] for t in gone], refs=sorted(ids), drop_reminders=True)
    return {"deleted": True, "track_id": base["track_id"], "tracks_deleted": len(gone), "results_deleted": len(results)}


def _ep(method: str, path: str, handler: Callable[[Context, dict[str, Any]], Any], purpose: str, doc: str,
        required: tuple[str, ...] = (), result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name="captions", title="Captions", rule_version=RULE_VERSION,
    endpoints=[
        _ep("POST", "/captions/track", track, "build_caption_track",
            "Turn a transcript into checked SRT and WebVTT files; timing problems and changed numbers come back as questions",
            ("source",), True),
        _ep("POST", "/captions/review", review, "review_translation",
            "Check a translation of a saved track line by line and save it with the same times", ("track_id", "language"), True),
        _ep("POST", "/captions/check", check_file, "check_caption_file", "Read an SRT or WebVTT text and list its cues and problems", ("text",)),
        _ep("GET", "/captions/tracks", list_tracks, "list_caption_tracks", "List your caption tracks"),
        _ep("GET", "/captions/track", get_track, "view_caption_track", "One caption track with its cues, review and files", ("track_id",)),
        _ep("GET", "/captions/limits", limits, "view_caption_limits", "The reading limits and what audio can be used"),
        _ep("POST", "/captions/delete", delete_track, "delete_caption_track",
            "Delete a caption track, its translations and every result made for them", ("track_id",)),
    ],
)
