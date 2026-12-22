"""Source Check service: keep only what the document really says.

  POST /sourcecheck/check    claims (or a text to split into claims) and the source texts already at hand; each claim
                             comes back kept, with the exact sentence that supports it, or dropped with the reason
  POST /sourcecheck/verify   code only: is each quote the caller cites in its source character for character, and
                             are the claim's numbers in it?

A source is a name and its text: a quote, a store policy, contract terms, the text of a product page. Nothing is
fetched; a link or a file reference without text is refused. Sources and claims stay in the caller's workspace.

A model, when the person running Counter turned one on, may only propose which sentence supports a claim; code then
finds that quote in the source character for character and checks every number (engine.py). A claim with no matching
quote is dropped whatever a model thinks. With no model the match is code alone, and an uncertain match is dropped as
"not sure", never kept.
"""
from __future__ import annotations

from typing import Any, Callable

from counter.core.envelope import Evidence, Missing, Result, verify_quote
from counter.core.kit import Context, Endpoint, InputError, Product

from . import engine
from .engine import RULE_VERSION

NAME = "sourcecheck"
KINDS = ("quote", "policy", "terms", "product_page", "order", "invoice", "message", "other")


# ------------------------------------------------------------------------------------------------ input
def _sources(value: Any) -> list[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= engine.MAX_SOURCES:
        raise InputError(f"sources must be a list of 1 to {engine.MAX_SOURCES} source texts")
    out, names = [], set()
    for i, s in enumerate(value):
        if isinstance(s, str):
            s = {"name": f"source {i + 1}", "text": s}
        if not isinstance(s, dict):
            raise InputError(f"sources[{i}] must be an object with a name and a text")
        text = s.get("text")
        if not isinstance(text, str) or not text.strip():
            raise InputError(f"sources[{i}] has no text. Send the text itself: nothing is fetched, no link and no file is opened")
        if len(text) > engine.MAX_SOURCE_CHARS:
            raise InputError(f"sources[{i}] is longer than {engine.MAX_SOURCE_CHARS} characters")
        name = s.get("name", f"source {i + 1}")
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise InputError(f"sources[{i}].name must be text of at most 200 characters")
        if name in names:
            raise InputError(f"two sources are named {name[:80]}")
        names.add(name)
        kind = s.get("kind", "other")
        if kind not in KINDS:
            raise InputError(f"sources[{i}].kind must be one of {', '.join(KINDS)}")
        out.append({"name": name, "text": text, "kind": kind})
    return out


def _claims(p: dict, need_quote: bool = False) -> list[dict]:
    value = p.get("claims")
    if value in (None, "", []):
        text = p.get("text")
        if need_quote or not isinstance(text, str) or not text.strip():
            raise InputError("missing input: claims" if need_quote else "missing input: claims, or a text to split into claims")
        if len(text) > engine.MAX_CLAIMS * engine.MAX_CLAIM_CHARS:
            raise InputError("text is too long")
        value = engine.split_claims(text)
    if not isinstance(value, list) or len(value) > engine.MAX_CLAIMS:
        raise InputError(f"claims must be a list of at most {engine.MAX_CLAIMS} claims")
    out = []
    for i, c in enumerate(value):
        if isinstance(c, str):
            c = {"claim": c}
        if not isinstance(c, dict) or not isinstance(c.get("claim"), str) or not c["claim"].strip():
            raise InputError(f"claims[{i}] must be a text, or an object with a claim")
        if len(c["claim"]) > engine.MAX_CLAIM_CHARS:
            raise InputError(f"claims[{i}] is longer than {engine.MAX_CLAIM_CHARS} characters")
        for key in ("quote", "source"):
            if c.get(key) is not None and (not isinstance(c[key], str) or len(c[key]) > 4000):
                raise InputError(f"claims[{i}].{key} must be text")
        if need_quote and not c.get("quote"):
            raise InputError(f"claims[{i}] has no quote to verify")
        out.append({"claim": c["claim"], "quote": c.get("quote") or None, "source": c.get("source") or None})
    if not out:
        raise InputError("There is no claim to check. Send claims" + ("." if need_quote else ", or a text to split into claims."))
    return out


# ------------------------------------------------------------------------------------------------ endpoints
def check(ctx: Context, p: dict[str, Any]) -> Result:
    """Check every claim against the given sources. Saves the result to the caller's workspace."""
    sources = _sources(p.get("sources"))
    claims = _claims(p)
    out = engine.check(claims, sources, reader=ctx.model)
    if out["model"]["used"]:
        ctx.cost("model")
    texts = {s["name"]: s for s in sources}
    digests = {s["name"]: s["digest"] for s in out["sources"]}
    evidence, missing = [], []
    for row in out["claims"]:
        row["evidence"] = None
        if row["kept"]:
            ev = Evidence(source=row["source"], kind="document", quote=row["quote"], version=digests[row["source"]],
                          text_range=row["text_range"], permitted_use="user_private",
                          locator={"source_kind": texts[row["source"]]["kind"], "claim": row["index"]})
            if not verify_quote(ev, texts[row["source"]]["text"]):          # the last gate: never keep a quote that is not there
                row.update(kept=False, step="quote", reason=engine.NO_SENTENCE, source=None, quote=None, text_range=None)
            else:
                row["evidence"] = ev.digest
                if all(e.digest != ev.digest for e in evidence):
                    evidence.append(ev)
        if not row["kept"]:
            missing.append(Missing(f"claims[{row['index']}]", row["reason"], blocking=False,
                                   ask="Leave this claim out, or give the text that states it"))
    kept = sum(1 for r in out["claims"] if r["kept"])
    dropped = len(out["claims"]) - kept
    data = {**out, "kept": kept, "dropped": dropped, "clean_text": " ".join(r["claim"].strip() for r in out["claims"] if r["kept"]),
            "summary": f"{kept} of {len(out['claims'])} claims kept", "status_text": "Every claim is in the sources" if not dropped
            else "Nothing here is in the sources" if not kept else f"{dropped} claim{'s' if dropped != 1 else ''} dropped"}
    return Result(NAME, "ok" if not dropped else "to_confirm", data, RULE_VERSION, evidence=evidence, missing=missing, solved=True)


def verify(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Code only: are the caller's own quotes in the sources, and do they hold the claims' numbers? Saves nothing."""
    sources = _sources(p.get("sources"))
    rows = engine.verify(_claims(p, need_quote=True), sources)
    return {"quotes": rows, "found": sum(1 for r in rows if r["found"]), "not_found": sum(1 for r in rows if not r["found"]),
            "note": "Found means the quote is in the source character for character. Whether it states the claim is not judged here."}


def _ep(method: str, path: str, handler: Callable[[Context, dict[str, Any]], Any], purpose: str, doc: str,
        required: tuple[str, ...] = (), result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name=NAME, title="Source Check", rule_version=RULE_VERSION,
    endpoints=[
        _ep("POST", "/sourcecheck/check", check, "check_claims",
            "Keep each claim only with the exact sentence of a given source that supports it; drop the rest with a reason", ("sources",), True),
        _ep("POST", "/sourcecheck/verify", verify, "verify_quotes",
            "Code only: is each cited quote in its source character for character, with the claim's numbers in it", ("sources", "claims")),
    ],
)
