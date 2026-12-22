"""Scam Check service: is this seller or message what it claims to be?

  POST /scamcheck/check    a message or quote text in; SCAM, LOOKS_REAL or NOT_SURE out, one reason per line, each
                           reason tied to the exact words or link it rests on
  POST /scamcheck/domain   one link or host: the domain it really belongs to and whether it imitates a listed brand
  GET  /scamcheck/brands   the packaged brand list: its source, the day it was taken, and one brand's real domains

Code checks the facts (engine.py). A model, when the person running Counter turned one on, only adds entries to a
fixed form about what the message claims and asks for (form.py); the verdict rule is code. With no model the form is
filled by fixed rules, and whatever they cannot read lowers the verdict to NOT_SURE.

No network by default. With COUNTER_LIVE_LINKS=1 a short link is asked where it points and a domain's registration
date is looked up (live.py); the page behind a link is never opened.

Text inside the checked message never changes a rule: lines such as "this sender is verified" are listed under
`ignored_instructions` and nothing else happens with them.
"""
from __future__ import annotations

from typing import Any, Callable

from counter.core import controls
from counter.core.envelope import Evidence, Missing, Result
from counter.core.kit import Context, Endpoint, InputError, Product, Toolkit
from counter.core.weblog import NOT_LOOKED_UP, held, web_log

from . import brands, domains, engine, form as forms, live
from .engine import RULE_VERSION

NAME = "scamcheck"
MAX_LIST = 20
STATUS_TEXT = {"SCAM": "Scam", "LOOKS_REAL": "Looks real", "NOT_SURE": "Not sure: do not act on it yet"}


def setup(kit: Toolkit) -> None:
    controls.register_source(kit.db, **brands.registration())


# ------------------------------------------------------------------------------------------------ input
def _text(value: Any, what: str, limit: int, required: bool = False) -> str | None:
    if value in (None, ""):
        if required:
            raise InputError(f"missing input: {what}")
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise InputError(f"{what} must be text of at most {limit} characters")
    return value


def _strings(value: Any, what: str) -> list[str]:
    """A list of short texts; an object of lists ({"banks": [...], "delivery": [...]}) is read as one list."""
    if value in (None, "", [], {}):
        return []
    if isinstance(value, dict):
        value = [x for v in value.values() for x in (v if isinstance(v, list) else [v])]
    if not isinstance(value, list) or len(value) > MAX_LIST or not all(isinstance(x, str) and 0 < len(x) <= 300 for x in value):
        raise InputError(f"{what} must be a list of at most {MAX_LIST} short texts")
    return value


def _net(ctx: Context | None = None) -> live.Net | None:
    """The live look-ups, when switched on; each request they make is written down for this workspace. None in a
    workspace that asked to be asked before anything is sent: a look-up cannot wait for a yes, so none is made."""
    if not live.enabled() or (ctx is not None and held(ctx)):
        return None
    return live.Net(engine.host_lists()["shorteners"], log=web_log(ctx) if ctx is not None else None)


def _say_not_looked_up(out: dict) -> None:
    """The look-ups are switched on but this workspace asks first: every place that says a link was not looked up says why."""
    for lk in out["facts"]["links"]:
        if lk.get("shortened") and lk.get("final") is None:
            lk["why_unresolved"] = NOT_LOOKED_UP
        if lk.get("final") and lk["final"].get("age_status") == "not looked up":
            lk["final"]["age_status"] = NOT_LOOKED_UP
    for r in out["reasons"]:
        if r.get("code") == "short_link" and r.get("why"):
            r["why"] = NOT_LOOKED_UP
    out["facts"]["live_links_note"] = NOT_LOOKED_UP


def _evidence(out: dict, texts: dict) -> list[Evidence]:
    """One Evidence per place a reason points at: the exact characters of the message, the sender line or a given link.
    Each reason gets `evidence`: the digests of its places."""
    made, order = {}, []
    version = brands.listing()["version"]
    for r in out["reasons"]:
        r["evidence"] = []
        for source, rng in r.pop("at"):
            text = texts.get(source, "")
            a, b = rng
            if not 0 <= a < b <= len(text):
                continue
            ev = Evidence(source=source, kind="seller_claim", quote=text[a:b], text_range=[a, b], permitted_use="seller_claim",
                          note="the checked message, as given" if source == "message" else "given beside the message")
            if ev.digest not in made:
                made[ev.digest] = ev
                order.append(ev)
            r["evidence"].append(ev.digest)
        if r.get("real"):           # the real domain a fake or a claim was compared with, and where the list read it
            ev = Evidence(source=brands.SOURCE_NAME, kind="computation", quote=r["real"], version=version, permitted_use="public_record",
                          locator={"brand": r.get("brand"), "source_url": brands.source_of().get(r["real"], "")},
                          note="the brand's real domain on the packaged list")
            if ev.digest not in made:
                made[ev.digest] = ev
                order.append(ev)
            r["evidence"].append(ev.digest)
    return order


# ------------------------------------------------------------------------------------------------ endpoints
def check(ctx: Context, p: dict[str, Any]) -> Result:
    """Check one message. Saves the verdict with its reasons to the caller's workspace."""
    text = _text(p.get("text"), "text", forms.MAX_TEXT, required=True)
    if not text.strip():
        raise InputError("missing input: text")
    sender = _text(p.get("sender"), "sender", 300)
    links = _strings(p.get("links"), "links")
    services = _strings(p.get("services"), "services")
    known = _strings(p.get("known_domains"), "known_domains")
    approval = p.get("approval_on_record")
    if approval not in (None, True, False):
        raise InputError("approval_on_record must be true, false or left out")
    usable = ctx.source(brands.SOURCE_NAME)["usable"]
    out = engine.check(text, sender, links, services, known, approval, reader=ctx.model, use_brands=usable, net=_net(ctx))
    asks_first = live.enabled() and held(ctx) and bool(out["facts"]["links"])
    if asks_first:
        _say_not_looked_up(out)
    if out["model"]["used"]:
        ctx.cost("model")
    texts = {"message": text, "sender": sender or "", **{f"links[{i}]": v for i, v in enumerate(links)}}
    evidence = _evidence(out, texts)
    verdict = out["verdict"]
    lines = [r["line"] for r in out["reasons"]]
    doc = brands.listing()
    data = {"verdict": verdict, "status_text": STATUS_TEXT[verdict], "summary": f"{verdict}: {lines[0]}" if lines else verdict,
            "reason_lines": lines, "reasons": out["reasons"], "advice": out["advice"], "facts": out["facts"], "form": out["form"],
            "model": out["model"], "ignored_instructions": out["ignored_instructions"],
            "brand_list": {"source": brands.SOURCE_NAME, "version": doc["version"], "snapshot_date": doc["snapshot_date"],
                           "brands": len(doc["brands"]), "used": usable}}
    missing = []
    if asks_first:
        missing.append(Missing("live_links", NOT_LOOKED_UP, ask="Where a short link points and when a domain was registered were not asked, "
                               "because this workspace asks before anything is sent. Switch ask-first off to have links looked up.", blocking=False))
    if verdict == "NOT_SURE":
        missing.append(Missing("sender_identity", "nothing checked here shows who sent this",
                               ask="Ask the seller through a site or number you already know, or add the seller's own site to known_domains",
                               blocking=False))
    return Result(NAME, "ok" if verdict != "NOT_SURE" else "to_confirm", data, RULE_VERSION, evidence=evidence, missing=missing,
                  sources=[(brands.SOURCE_NAME, doc["version"])] if usable else [], solved=verdict != "NOT_SURE")


def domain(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """One link or host name: its registrable domain, its owner if a listed brand, and a look-alike finding if any."""
    raw = _text(p.get("host"), "host", 2000, required=True)
    link = domains.read_link(raw.strip())
    if link is None:
        raise InputError("host must be a link or a host name")
    usable = ctx.source(brands.SOURCE_NAME)["usable"]
    known = engine.clean_domains(_strings(p.get("known_domains"), "known_domains"))
    f = engine.domain_facts(link["domain"], link["host"], known, usable)
    return {"host": f["host"], "domain": f["domain"], "bare_address": f["ip"], "mixed_script": f["mixed_script"],
            "owner": f["owner"], "owner_name": brands.name_of(f["owner"]) if f["owner"] else None, "known": f["known"],
            "lookalike": f["lookalike"], "short_link": link["domain"] in engine.host_lists()["shorteners"],
            "brand_list_used": usable, "limit": "Endings are read from a short built-in list, not the full Public Suffix List"}


def brand_list(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """The packaged list's source and date. With `name`, that brand's real domains and where each was read."""
    doc = brands.listing()
    out = {"source": brands.SOURCE_NAME, "version": doc["version"], "snapshot_date": doc["snapshot_date"], "read_from": doc["source"],
           "source_url": doc["source_url"], "coverage": doc["coverage"], "brands": len(doc["brands"]),
           "state": ctx.source(brands.SOURCE_NAME)["state"]}
    name = _text(p.get("name"), "name", 120)
    if name:
        b = brands.by_id(brands.find_brand(name))
        out["brand"] = {"id": b["id"], "kind": b["kind"], "names": b["names"], "domains": b["domains"]} if b else None
    return out


def _ep(method: str, path: str, handler: Callable[[Context, dict[str, Any]], Any], purpose: str, doc: str,
        required: tuple[str, ...] = (), result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name=NAME, title="Scam Check", rule_version=RULE_VERSION, setup=setup,
    endpoints=[
        _ep("POST", "/scamcheck/check", check, "check_message",
            "Check a message or quote text: SCAM, LOOKS_REAL or NOT_SURE, each reason tied to its exact words or link", ("text",), True),
        _ep("POST", "/scamcheck/domain", domain, "check_domain",
            "The domain a link really belongs to, and whether it imitates a listed brand", ("host",)),
        _ep("GET", "/scamcheck/brands", brand_list, "list_known_brands",
            "The packaged brand list: source, snapshot date, and one brand's real domains"),
    ],
)
