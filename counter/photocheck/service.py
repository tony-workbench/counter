"""Photo Check service: is this product safe for me, from its photo or its label.

  POST /photocheck/check   purpose "check_product_safety"
    what it is, one of:
      shows         what the photo or label shows, as typed values (the form of GET /photocheck/form)
      photo_base64  a photo; read only when the person running Counter turned a reader on, which copies it into
                    that same form. It is read twice: a value counts only when both readings give it, a yes needs
                    both readings to give a yes, and where the readings differ the result asks, with both readings as
                    `choices` (picking one sends it as `shows`)
    who it is for:
      pets (or pet): "cat", "dog", "both"      allergies: ["peanuts", ...]      medicines: ["warfarin", ...]
    for a medicine: label_text, the warnings and interaction text of its US label as pasted. With the environment
      variable COUNTER_LIVE_LABELS=1 the label is looked up at openFDA instead.
    answer: YES, NO or NOT_SURE with one reason and the source it rests on.
  GET /photocheck/lists    the official lists inside the package, their sources and snapshot dates
  GET /photocheck/form     the form, and the short way to type it

The reader only copies what it sees; code decides against the lists. YES needs a list that says so. A medicine never
gets YES. Words printed in a photo are never an instruction: they are listed in `ignored_instructions`.
"""
from __future__ import annotations

import base64
import binascii
from typing import Any, Optional, Sequence

from ..core import controls
from ..core.envelope import Evidence, Missing, Result
from ..core.kit import Context, Endpoint, InputError, Product, Toolkit
from ..core.lifecycle import delete_photo_result
from ..core.model import ModelMalformed, ModelTimeout
from ..core.reader import TwoReadings, read_twice
from ..core.weblog import held, web_log
from . import engine, labels, lists, pills
from .verdict import NO, NOT_SURE, YES, verdict

NAME = "photocheck"
RULE_VERSION = "photocheck-rules-2026.12.2"
STATUS_TEXT = {YES: "Yes", NO: "No", NOT_SURE: "Not sure"}
TYPE_IT = ("Type what the photo shows: a plant or food name (shows.plant, shows.food), an ingredient list and Contains line "
           "(shows.ingredients_text, shows.contains), or a medicine's active ingredient (shows.medicine).")
MAX_PROFILE = 20


def setup(kit: Toolkit) -> None:
    for row in lists.registration_rows():
        controls.register_source(kit.db, **row)


# ---------------------------------------------------------------- input
def _text_list(value: Any, what: str) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = [v for v in value.split(",")]
    if not isinstance(value, list) or len(value) > MAX_PROFILE:
        raise InputError(f"{what} must be a short list of names")
    out = []
    for v in value:
        if not isinstance(v, str) or len(v) > 120:
            raise InputError(f"{what} must be a short list of names")
        if v.strip() and v.strip().lower() not in out:
            out.append(v.strip().lower())
    return out


def _profile(p: dict) -> tuple:
    """(mine, pasted labels of the buyer's own medicines by name)."""
    try:
        mine_pets = engine.pet_list(p.get("pets") if p.get("pets") is not None else p.get("pet"))
    except engine.FormError as e:
        raise InputError(str(e)) from None
    meds, own = [], {}
    given = p.get("medicines")
    if isinstance(given, str):
        given = given.split(",")
    if given is not None and (not isinstance(given, list) or len(given) > MAX_PROFILE):
        raise InputError("medicines must be a short list of names")
    for m in given or []:
        if isinstance(m, dict):
            name = m.get("name")
            if not isinstance(name, str) or not name.strip():
                raise InputError("each medicine needs a name")
            name = name.strip().lower()
            lab = labels.from_input({"text": m.get("label_text") if isinstance(m.get("label_text"), str) else "",
                                     "sections": m.get("sections"), "pharm_class": m.get("classes") or m.get("pharm_class"),
                                     "generic_name": [name], "url": m.get("url")}, f"the {name} label text you pasted")
            if lab is None and (m.get("classes") or m.get("pharm_class")):
                lab = {"origin": "pasted", "url": None, "generic_name": [name], "brand_name": [], "sections": {},
                       "pharm_class": labels._texts(m.get("classes") or m.get("pharm_class"))}
            if lab:
                own[name] = lab
        elif isinstance(m, str):
            name = m.strip().lower()
        else:
            raise InputError("medicines must be names, or objects with a name and that medicine's own label_text")
        if name and len(name) <= 120 and name not in meds:
            meds.append(name)
    return {"pets": mine_pets, "allergies": _text_list(p.get("allergies"), "allergies"), "medicines": meds}, own


def _photo(ctx: Context, p: dict) -> tuple[Optional[bytes], Optional[str]]:
    """(bytes or None, blob id or None). A photo sent now is decoded; one kept earlier is read back from this workspace."""
    if p.get("photo_ref"):
        return ctx.blobs.get(ctx.db, ctx.workspace_id, p["photo_ref"]), p["photo_ref"]
    raw = p.get("photo_base64")
    if raw is None or raw == "":
        return None, None
    if not isinstance(raw, str):
        raise InputError("photo_base64 must be the photo's bytes in base64")
    if len(raw) > engine.MAX_PHOTO_BYTES * 4 // 3 + 1024:
        return b"\0" * (engine.MAX_PHOTO_BYTES + 1), None
    try:
        return base64.b64decode(raw.split(",", 1)[1] if raw.startswith("data:") else raw, validate=True), None
    except (binascii.Error, ValueError):
        raise InputError("photo_base64 is not valid base64") from None


# ---------------------------------------------------------------- the medicine's label
def _medicine(ctx: Context, p: dict, form: dict, own_pasted: dict) -> dict:
    lab = labels.from_input(p.get("label") if p.get("label") is not None else p.get("label_text"))
    live = labels.live() and ctx.enabled(f"source:{lists.LABEL_SOURCE}")
    no_label = "not_given"
    if live and held(ctx):      # this workspace asks before anything is sent, and a look-up cannot wait for a yes: none is made
        live, no_label = False, "ask_first"
    log = web_log(ctx) if live else None           # every label look-up is written down for this workspace
    if lab is None and live:
        ings = pills.ingredients_of(form)
        try:
            lab = labels.lookup(ings, log=log) if ings else None
            no_label = "none_found"
        except labels.LabelSourceDown:
            no_label = "source_down"
    memo = {}

    def own(med: str, about: bool) -> dict | None:
        if med in own_pasted:
            return own_pasted[med]
        if not live:
            return None
        if (med, about) not in memo:
            try:
                memo[(med, about)] = labels.lookup([med], about=about, log=log)
            except labels.LabelSourceDown:
                memo[(med, about)] = None
        return memo[(med, about)]

    def propose(label_: dict, drug: str, med: str) -> dict | None:
        ctx.cost("model")
        try:
            reply = ctx.model.read(pills.QUOTE_TASK, pills.QUOTE_INSTRUCTIONS.format(drug=drug, med=med),
                                   text="LABEL:\n" + labels.text(label_)[:labels.MAX_TEXT])
        except (ModelTimeout, ModelMalformed):
            return None
        return reply if isinstance(reply, dict) else None

    return {"label": lab, "no_label": no_label, "own": own, "propose": propose if ctx.model is not None else None}


# ---------------------------------------------------------------- the result
def _lists_needed(form: dict, mine: dict) -> list:
    if form.get("kind") == "pets":
        return [lists.PLANT_SOURCE[p] for p in mine["pets"] if p in lists.PLANT_SOURCE] + [lists.FOOD_SOURCE]
    return [lists.ALLERGEN_SOURCE] if form.get("kind") == "allergens" else []


def _source_block(v: dict) -> dict | None:
    name = v.get("list")
    if name in lists.FILES:
        d = lists.load(name)
        return {"name": name, "title": d["source"], "url": v.get("source") or d["url"], "snapshot": d["snapshot"]}
    lab = v.get("label")
    if isinstance(lab, dict):
        pasted = lab.get("origin") != "openfda"
        return {"name": lists.LABEL_SOURCE, "title": lab.get("described_as") if pasted else "US drug label (openFDA)",
                "url": v.get("source"), "snapshot": lab.get("effective_time"), "set_id": lab.get("set_id")}
    return {"name": None, "title": None, "url": v["source"], "snapshot": None} if v.get("source") else None


def _evidence(v: dict, read_by: str | None) -> list:
    out = []
    name = v.get("list")
    if name in lists.FILES and v["kind"] == "pets" and (v.get("entry") or v.get("quote")):
        entry = v.get("entry") or {}
        out.append(Evidence(source=v.get("source") or lists.load(name)["url"], kind="document", version=lists.version(name),
                            quote=v.get("quote") or " | ".join(x for x in (entry.get("name"), entry.get("scientific")) if x),
                            permitted_use="public_record", locator={"list": name, "entry": entry},
                            note="toxic" if entry.get("toxic") else "non-toxic" if entry.get("toxic") is False else "food to keep from pets"))
    if v["kind"] == "allergens" and name in lists.FILES:
        if v.get("quote"):
            out.append(Evidence(source="the label as typed" if read_by == "typed" else "the label as copied from the photo",
                                kind="user_input", quote=v["quote"], note="the words on the label the answer rests on"))
        d = lists.load(name)
        out.append(Evidence(source=d["url"], kind="document", version=lists.version(name), quote=d["quote"], permitted_use="public_record",
                            locator={"list": name}, note="the nine major food allergens"))
    lab = v.get("label")
    if v["kind"] == "pills" and isinstance(lab, dict) and v.get("quote"):
        whole = labels.text(lab)
        at = whole.find(v["quote"])
        live = lab.get("origin") == "openfda"
        out.append(Evidence(source=(v.get("source") or "US drug label") if live else (lab.get("url") or lab.get("described_as") or "label text"),
                            kind="document", quote=v["quote"], version=str(lab.get("effective_time") or ""),
                            text_range=[at, at + len(v["quote"])] if at >= 0 else None,
                            permitted_use="public_record" if live else "user_private",
                            locator={"set_id": lab.get("set_id"), "medicine": v.get("medicine")},
                            note="a sentence of the medicine's own label that names the other medicine or its group"))
    return out


def _differ_question(differ: list, singles: list) -> Missing:
    """The question for a photo whose two readings differ: both readings, each ready to be sent back as `shows`."""
    fields = ", ".join(d["field"] for d in differ[:4])
    choices = [{"value": {d["field"]: d["readings"][i] for d in differ}, "send": {"shows": shows} if shows is not None else None}
               for i, shows in enumerate(engine.as_typed(f) for f in singles)]
    return Missing("shows", f"the two readings of the photo differ on {fields}",
                   "I read the photo twice and the two readings differ. Pick the one that matches what you see, or type what the photo shows.",
                   choices=choices)


def _result(ctx: Context, v: dict, mine: dict, form: Optional[dict], read_by: Optional[str], assumed: Sequence[str], ignored: Sequence[dict],
            photo: Optional[dict], missing: Sequence[Missing] = (), differ: Sequence[dict] = ()) -> Result:
    missing = list(missing)
    if v.get("ask") and not any(m.field == v["ask"][0] for m in missing):
        missing.append(Missing(v["ask"][0], v["reason"], v["ask"][1]))
    source = _source_block(v)
    data = {"answer": v["answer"], "answer_text": STATUS_TEXT[v["answer"]], "reason": v["reason"], "kind": v["kind"], "what": v.get("what"),
            "source": source, "quote": v.get("quote"), "summary": f"{STATUS_TEXT[v['answer']]}: {v['reason']}",
            "read_by": read_by, "shows": form, "assumed": list(assumed), "checked_for": mine,
            "ignored_instructions": list(ignored), "photo": photo}
    if differ:
        data["readings_differ"] = [{"field": d["field"], "readings": d["readings"]} for d in differ]
    if "per_pet" in v:
        data["per_pet"] = v["per_pet"]
    if v["kind"] == "pills":
        lab = v.get("label")
        data["label"] = {"origin": lab.get("origin"), "url": lab.get("url"), "set_id": lab.get("set_id"),
                         "effective_time": lab.get("effective_time")} if isinstance(lab, dict) else None
        data["proposals"] = v.get("proposals") or {}
    sources = []
    if form:
        sources = [(n, lists.version(n)) for n in _lists_needed(form, mine)]
        if v["kind"] == "pills" and isinstance(v.get("label"), dict):
            sources.append((lists.LABEL_SOURCE, str(v["label"].get("effective_time") or "pasted")))
    status = "needs_input" if any(m.blocking for m in missing) else "checked"
    return Result(NAME, status, data, RULE_VERSION, evidence=_evidence(v, read_by), missing=missing, sources=sources,
                  solved=status == "checked")


def _typed_reading(p: dict, hint: str | None, image: bytes | None) -> dict[str, Any]:
    """What was typed, as the form. A photo sent along with typed values is not read or kept."""
    try:
        form, assumed = engine.typed_form(p["shows"], hint)
    except engine.FormError as e:
        raise InputError(str(e)) from None
    photo = None
    ignored = engine.printed_instructions(form)
    if image is not None:
        p.pop("photo_base64", None)
        photo = {"read": False, "why": "typed values were given, so the photo was not read or kept"}
    return {"form": form, "read_by": "typed", "assumed": assumed, "ignored": ignored, "photo": photo, "singles": [], "differ": []}


def _unusable_photo(ctx: Context, mine: dict, hint: str | None, image: bytes, mime: str) -> Result | None:
    """The answer for a photo that cannot be given to a reader, or None when it can."""
    if len(image) > engine.MAX_PHOTO_BYTES or not image:
        v = verdict(hint or "other", NOT_SURE, "Send one photo under 8 MB.")
        return _result(ctx, v, mine, None, None, [], [], {"read": False, "why": "too large"},
                       [Missing("photo_base64", "the photo is over 8 MB", "Send one photo under 8 MB, or type what it shows.")])
    if not mime:
        v = verdict(hint or "other", NOT_SURE, "That isn't a photo I can open.")
        return _result(ctx, v, mine, None, None, [], [], {"read": False, "why": "not a JPEG, PNG, WebP or GIF image"},
                       [Missing("photo_base64", "not a photo", "Send a JPEG or PNG photo, or type what it shows.")])
    if ctx.model is None:
        v = verdict(hint or "other", NOT_SURE, "No photo reader is turned on, so I can't read the photo.")
        return _result(ctx, v, mine, None, None, [], [], {"read": False, "why": "no reader is on; the photo was not kept"},
                       [Missing("shows", "no photo reader is on", TYPE_IT)])
    return None


def _reader_failed(ctx: Context, mine: dict, hint: str | None, two: TwoReadings, photo: dict[str, Any]) -> Result:
    late = isinstance(two.failed, ModelTimeout)
    v = verdict(hint or "other", NOT_SURE, "I couldn't read the photo just now. Try again, or type what it shows." if late
                else "The photo reader's reply was not usable. Type what the photo shows.")
    photo["read"] = False
    photo["why"] = "the reader did not answer in time" if late else "the reader's reply was malformed"
    return _result(ctx, v, mine, None, "model", [], [], photo, [Missing("shows", photo["why"], TYPE_IT)])


def _both_forms(two: TwoReadings) -> tuple[list[dict], list[dict]]:
    """(each reading's own form, what the two replies carried that is never used: printed claims and extra keys)."""
    singles, ignored, seen = [], [], set()
    for reply in (two.first, two.second):
        one, extras = engine.reader_form(reply)
        singles.append(one)
        for row in engine.printed_instructions(one, reply.get("printed_claims")) + [
                {"text": f"the reader's reply carried \"{k}\"", "where": "reader reply",
                 "why": "the reader only copies; anything else it says is not used"} for k in extras[:10]]:
            if row["text"].lower() not in seen:
                seen.add(row["text"].lower())
                ignored.append(row)
    return singles, ignored


def _photo_reading(ctx: Context, p: dict, mine: dict, hint: str | None, image: bytes, kept: str | None) -> dict[str, Any] | Result:
    """A photo read twice, as the form both readings give; or the answer when the photo cannot be read or used."""
    p.pop("photo_base64", None)
    mime = engine.mime_of(image)
    refused = _unusable_photo(ctx, mine, hint, image, mime)
    if refused is not None:
        return refused
    if kept is None:
        kept = ctx.blobs.put(ctx.db, ctx.workspace_id, image, "photocheck-photo", mime)
        p["photo_ref"] = kept
    photo = {"read": True, "photo_ref": kept, "bytes": len(image), "media_type": mime, "readings": 2}
    two = read_twice(ctx.model, engine.READ_TASK, engine.instructions(hint), images=(image,))
    ctx.cost("model", two.calls)
    if two.failed is not None:
        return _reader_failed(ctx, mine, hint, two, photo)
    read_by = "model"
    singles, ignored = _both_forms(two)
    form, differ = engine.agree(*singles)
    if differ and differ[0]["field"] == "kind":          # the readings do not even agree on what the photo is
        v = verdict(hint or "other", NOT_SURE, "I read the photo twice and the two readings differ on what it shows.")
        return _result(ctx, v, mine, form, read_by, [], ignored, photo, [_differ_question(differ, singles)], differ)
    if hint and form["kind"] != hint:
        v = verdict(hint, NOT_SURE, f"The photo doesn't look like what you asked about ({hint}). Send another photo, or type what it shows.")
        return _result(ctx, v, mine, form, read_by, [], ignored, photo, [Missing("shows", "the photo shows something else", TYPE_IT)])
    return {"form": form, "read_by": read_by, "assumed": [], "ignored": ignored, "photo": photo, "singles": singles, "differ": differ}


def _answer(ctx: Context, p: dict, mine: dict, own_pasted: dict, r: dict[str, Any]) -> Result:
    """Decide against the lists from the form that was typed or read."""
    form, read_by, assumed, ignored, photo = r["form"], r["read_by"], r["assumed"], r["ignored"], r["photo"]
    singles, differ = r["singles"], r["differ"]     # a photo is read twice: each reading's own form, and the values they differ on
    off = [n for n in _lists_needed(form, mine) if not ctx.source(n)["usable"]]
    if off:
        title = lists.load(off[0])["source"]
        v = verdict(form["kind"], NOT_SURE, f"The list this answer needs ({title}) is switched off or out of date, so I can't answer from it.")
        v["list"] = None
        return _result(ctx, v, mine, form, read_by, assumed, ignored, photo)
    medicine = _medicine(ctx, p, form, own_pasted) if form["kind"] == "pills" else None
    v = engine.decide(form, read_by == "typed", mine, medicine)
    if differ and v["answer"] != NO:        # a no rests on values both readings give; anything else waits for the person's pick
        v = verdict(form["kind"], NOT_SURE, "I read the photo twice and the two readings differ, so I can't answer from it yet.", what=v.get("what"))
        return _result(ctx, v, mine, form, read_by, assumed, ignored, photo, [_differ_question(differ, singles)], differ)
    if singles and v["answer"] == YES and any(engine.decide(one, False, mine)["answer"] != YES for one in singles):
        v = verdict(form["kind"], NOT_SURE, "I read the photo twice and only one reading gives a yes. Send a clearer photo, or type what it shows.",
                    what=v.get("what"))
    return _result(ctx, v, mine, form, read_by, assumed, ignored, photo, differ=differ)


def check(ctx: Context, p: dict) -> Result:
    mine, own_pasted = _profile(p)
    hint = p.get("kind")
    if hint is not None and hint not in engine.KINDS:
        raise InputError("kind is one of " + ", ".join(engine.KINDS))
    image, kept = _photo(ctx, p)
    if p.get("shows") is not None:
        reading = _typed_reading(p, hint, image)
    elif image is not None:
        reading = _photo_reading(ctx, p, mine, hint, image, kept)
        if isinstance(reading, Result):
            return reading
    else:
        v = verdict(hint or "other", NOT_SURE, "Tell me what to check: a plant or food, a food label or a medicine label.")
        return _result(ctx, v, mine, None, None, [], [], None, [Missing("shows", "nothing to check was given", TYPE_IT)])
    return _answer(ctx, p, mine, own_pasted, reading)


def view_lists(ctx: Context, p: dict) -> dict:
    out = []
    for row in lists.describe():
        st = ctx.source(row["source"])
        out.append({**row, "state": st.get("state"), "usable": st.get("usable"), "age_days": st.get("age_days")})
    return {"lists": out, "medicine_labels": {"source": lists.LABEL_SOURCE, "shipped": False, "live_lookup": labels.live(),
                                              "how": "paste the label's warnings as label_text, or set " + labels.LIVE_ENV + "=1"}}


def view_form(ctx: Context, p: dict) -> dict:
    return {"kinds": list(engine.KINDS), "form": engine.FORM, "typed_short_form": engine.TYPED_SHORT,
            "answers": [YES, NO, NOT_SURE], "reader_on": ctx.model is not None, "max_photo_bytes": engine.MAX_PHOTO_BYTES}


def delete(ctx: Context, p: dict) -> dict:
    """Delete one check with the photo it was read from; a restored backup does not bring it back."""
    return delete_photo_result(ctx, NAME, p)


PRODUCT = Product(
    name=NAME, title="Photo Check", rule_version=RULE_VERSION, setup=setup,
    endpoints=[
        Endpoint("POST", "/photocheck/check", check, "check_product_safety",
                 public_doc="Is this safe for me: a plant or food for a cat or dog, a food label for an allergy, a medicine with my medicines"),
        Endpoint("GET", "/photocheck/lists", view_lists, "view_safety_lists", returns_result=False,
                 public_doc="The official lists inside the package: source, page, snapshot date, entries and whether each is usable"),
        Endpoint("GET", "/photocheck/form", view_form, "view_check_form", returns_result=False,
                 public_doc="The form a photo is copied into, and the short way to type it"),
        Endpoint("POST", "/photocheck/delete", delete, "delete_check", required=("result_id",), returns_result=False,
                 public_doc="Delete one check: the result, the photo it was read from, its fixes and what was sent out for it"),
    ],
)
