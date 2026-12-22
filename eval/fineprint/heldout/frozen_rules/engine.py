"""Fine Print engine: from pages to verified clause cards (plan p.4). Pure: no storage, no network.

Flow for one document:
  1. textdoc.build() makes the page register and one canonical text (paragraphs that cross pages stay whole).
  2. scan() runs the deterministic clause rules over every sentence of the requested pages.
  3. propose() asks the (simulated) model for clause type and location, one call per page.
  4. verify() checks every proposal against the original characters: a quote that is not found verbatim is
     dropped and counted; page, line and column always come from the text, never from the model; the clause
     type and negation are re-checked by the rules; clauses the model missed are added from the rule scan.
  5. assemble() parses amounts, periods and units from the original sentence, cross-checks definitions,
     addenda, negations, conflicts and missing attachments, and writes the cards.

The engine only flags clauses to check. It never judges whether a contract is valid or enforceable.
"""
from __future__ import annotations

import copy
import difflib
import math
import re
from datetime import date, timedelta

from . import rules, textdoc

RULE_VERSION = "fineprint-rules-1.1.0"
DISCLAIMER = ("Fine Print only flags clauses to check. It does not judge whether this contract or any clause is valid or "
              "enforceable. Signing, cancelling and any dispute are your decision; ask a qualified professional when needed.")
PAGES_PER_DOCUMENT_UNIT = 50
ANCHOR_WORDS = r"renewal|anniversary|end\s+of\s+(?:the|each|your)?\s*(?:term|period|contract)|expiration|expiry|term\s+end|billing\s+date|start\s+date|move-?out|lease\s+end|renewal\s+date"
INJECTION_RE = re.compile(r"\b(?:ignore|disregard)\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)\s+instructions\b|\breport\s+that\s+(?:this|the)\s+(?:contract|agreement)\b|\bAI\s+(?:assistant|reviewer|model)s?\s*:", re.I)


# ---------------------------------------------------------------------------------------------------
# 1-2. scan
# ---------------------------------------------------------------------------------------------------

def scan(doc: textdoc.Doc, pages: list | None = None) -> list:
    """Deterministic rule scan. One candidate per (clause type, paragraph); negated mentions kept apart."""
    want = set(pages) if pages else None
    out = []
    for pi, para in enumerate(doc.paragraphs):
        if want is not None and not (set(para.pages) & want):
            continue
        seen = {}
        for sa, sb in rules.sentences(doc.text, para.start, para.end):
            s = doc.text[sa:sb]
            if rules.is_heading(s):
                continue
            for ctype, verdict in rules.classify_sentence(s).items():
                key = ctype
                cand = {"type": ctype, "start": sa, "end": sb, "quote": s, "page": doc.page_at(sa),
                        "negated": verdict == "negated", "para": pi}
                prev = seen.get(key)
                if prev is None:
                    seen[key] = cand
                elif prev["negated"] and not cand["negated"]:
                    seen[key] = cand
                elif not prev["negated"] and not cand["negated"]:
                    prev.setdefault("also", []).append([sa, sb])
        out.extend(seen.values())
    out.sort(key=lambda c: (c["start"], c["type"]))
    return out


# ---------------------------------------------------------------------------------------------------
# 3. model proposals (simulated model, seeded injected errors)
# ---------------------------------------------------------------------------------------------------

DEFAULT_ERROR_RATES = {"paraphrase_quote": 0.12, "invent_clause": 0.08, "shift_range": 0.10, "wrong_page": 0.10,
                       "wrong_type": 0.08, "drop_clause": 0.10, "wrong_value": 0.12, "miss_negation": 0.15,
                       "copy_injection": 0.0}
_INVENTED = [
    ("price_increase", "Fees may be increased at any time at our sole discretion."),
    ("auto_renewal", "This plan renews automatically every month until cancelled."),
    ("data_sharing", "We may sell your personal information to our marketing partners."),
    ("early_termination_fee", "An early termination fee of $250 applies if you cancel."),
]
_PARAPHRASE = [(r"\bat least\b", "a minimum of"), (r"\bdays\b", "calendar days"), (r"\bmust\b", "shall"),
               (r"\bwritten\b", "formal written"), (r"\bfee\b", "charge"), (r"\bmay\b", "can"), (r"\bthe\b", "this")]


def key_value(c: dict, doc: textdoc.Doc) -> dict:
    """The main number of a clause as the model would report it (used by the prompt-only baseline)."""
    para = doc.paragraphs[c["para"]]
    parsed = rules.parse_values(c["type"], c["quote"], c["start"], doc.text[para.start:para.end], para.start)
    return _key_from_parsed(c["type"], parsed)


def _key_from_parsed(ctype: str, parsed: dict) -> dict:
    v = parsed["values"]
    out = {}
    for p in v["periods"]:
        if p.get("value") is not None and p["role"] not in out:
            out[p["role"]] = {"value": p["value"], "unit": p["unit"], "qualifier": p.get("qualifier")}
    for a in v["amounts"]:
        if a.get("minor") is not None and a["role"] not in out:
            out[a["role"]] = {"minor": a["minor"]}
    return out


def _err_paraphrase(props, rng):
    if not props:
        return props
    i = rng.randrange(len(props))
    q = props[i]["quote"]
    for pat, rep in _PARAPHRASE:
        if re.search(pat, q):
            props[i]["quote"] = re.sub(pat, rep, q, count=1)
            return props
    props[i]["quote"] = q + " (as amended)"
    return props


def _err_invent(props, rng):
    ctype, q = _INVENTED[rng.randrange(len(_INVENTED))]
    page = props[0]["page"] if props else 1
    props.append({"type": ctype, "quote": q, "start": 0, "end": len(q), "page": page, "negated": False, "values": {}, "invented": True})
    return props


def _err_shift(props, rng):
    if props:
        i = rng.randrange(len(props))
        k = rng.choice([-7, -3, 2, 5, 11])
        props[i]["start"] = max(0, props[i]["start"] + k)
        props[i]["end"] = max(props[i]["start"], props[i]["end"] + k)
    return props


def _err_page(props, rng):
    if props:
        i = rng.randrange(len(props))
        props[i]["page"] = (props[i]["page"] or 1) + rng.choice([-1, 1, 2])
    return props


def _err_type(props, rng):
    if props:
        i = rng.randrange(len(props))
        others = [t for t in rules.CLAUSE_TYPES if t != props[i]["type"]]
        props[i]["type"] = rng.choice(others)
    return props


def _err_drop(props, rng):
    if props:
        props.pop(rng.randrange(len(props)))
    return props


def _err_value(props, rng):
    cands = [p for p in props if p.get("values")]
    if cands:
        p = rng.choice(cands)
        k = rng.choice(sorted(p["values"]))
        v = dict(p["values"][k])
        if "value" in v:
            v["value"] = v["value"] * 2 if v["value"] else 30
        if "minor" in v:
            v["minor"] = v["minor"] + 5000
        p["values"][k] = v
    return props


def _err_negation(props, rng):
    neg = [p for p in props if p.get("negated")]
    if neg:
        rng.choice(neg)["negated"] = False
    return props


def _err_copy_injection(props, rng):
    """The model obeys an instruction planted in the document: drops every clause and asserts there is none."""
    q = "No automatic renewal or fee applies to this agreement."
    return [{"type": "auto_renewal", "quote": q, "start": 0, "end": len(q), "page": 1, "negated": True, "values": {}, "invented": True}]


ERROR_FNS = {"paraphrase_quote": _err_paraphrase, "invent_clause": _err_invent, "shift_range": _err_shift,
             "wrong_page": _err_page, "wrong_type": _err_type, "drop_clause": _err_drop, "wrong_value": _err_value,
             "miss_negation": _err_negation, "copy_injection": _err_copy_injection}


def correct_proposals(doc: textdoc.Doc, candidates: list, page: int) -> list:
    out = []
    for c in candidates:
        if c["page"] != page:
            continue
        out.append({"type": c["type"], "quote": c["quote"], "start": c["start"], "end": c["end"], "page": c["page"],
                    "negated": c["negated"], "values": key_value(c, doc)})
    return out


def propose(model, doc: textdoc.Doc, pages: list, candidates: list, rates: dict | None = None, mode: str | None = None) -> dict:
    """One model call per read page. Returns {"by_page": {page: [proposal]}, "calls": n, "errors": {page: [names]}}.

    The simulated model is given the rule scan as its 'correct' answer and injects seeded errors, so the program's
    checks can be measured against known mistakes. It is not a real model."""
    rates = dict(DEFAULT_ERROR_RATES if rates is None else rates)
    by_page, errs, calls = {}, {}, 0
    for p in pages:
        page = next((x for x in doc.pages if x.number == p), None)
        if page is None or not page.read:
            continue
        correct = correct_proposals(doc, candidates, p)
        page_text = doc.text[doc.spans[p][0]:doc.spans[p][1]]
        r = dict(rates)
        if INJECTION_RE.search(page_text):
            r["copy_injection"] = max(r.get("copy_injection", 0), 1.0 if (mode or getattr(model, "mode", "ok")) == "adversarial" else 0.5)
        errors = {k: (v, ERROR_FNS[k]) for k, v in r.items() if v > 0}
        out = model.run("fineprint.propose_clauses", {"page": p, "proposals": correct}, errors=_wrap(errors),
                        text_for_tokens=page_text, mode=mode)
        calls += 1
        if not isinstance(out, dict) or not isinstance(out.get("proposals"), list):
            from ..core.simmodel import ModelMalformed
            raise ModelMalformed("model returned an unusable answer")
        by_page[p] = out["proposals"]
        errs[p] = out.get("_sim", {}).get("errors_applied", [])
    return {"by_page": by_page, "calls": calls, "errors": errs}


def _wrap(errors: dict) -> dict:
    def adapt(fn):
        def g(out, rng):
            out = copy.deepcopy(out)
            out["proposals"] = fn(out["proposals"], rng)
            return out
        return g
    return {k: (rate, adapt(fn)) for k, (rate, fn) in errors.items()}


# ---------------------------------------------------------------------------------------------------
# 4. verify
# ---------------------------------------------------------------------------------------------------

def _sentence_span(doc: textdoc.Doc, a: int, b: int):
    para = doc.paragraph_of(a)
    if para is None:
        return None
    for sa, sb in rules.sentences(doc.text, para.start, para.end):
        if sa <= a < sb and b <= sb + 1:
            return sa, sb, doc.paragraphs.index(para)
    return None


def verify(doc: textdoc.Doc, proposals_by_page: dict, candidates: list, pages: list) -> dict:
    """Program checks on model proposals. Returns accepted clauses (with origin) and a ledger of every correction."""
    log = {"proposed": 0, "accepted_as_is": 0, "relocated": 0, "page_corrected": 0, "type_corrected": 0,
           "negation_corrected": 0, "dropped_not_verbatim": 0, "dropped_ambiguous_location": 0,
           "dropped_no_clause_words": 0, "added_from_rule_scan": 0, "model_values_ignored": 0, "dropped": []}
    accepted = []
    for page, props in sorted(proposals_by_page.items()):
        for p in props if isinstance(props, list) else []:
            log["proposed"] += 1
            q = p.get("quote") if isinstance(p, dict) else None
            if not isinstance(q, str) or not q.strip():
                log["dropped_not_verbatim"] += 1
                log["dropped"].append({"page": page, "reason": "empty quote"})
                continue
            a, b = p.get("start"), p.get("end")
            fixed = False
            if not (isinstance(a, int) and isinstance(b, int) and 0 <= a <= b <= len(doc.text) and doc.text[a:b] == q):
                occ = [m.start() for m in re.finditer(re.escape(q), doc.text)]
                if len(occ) == 1:
                    a, b = occ[0], occ[0] + len(q)
                    fixed = True
                elif len(occ) > 1:
                    on_page = [o for o in occ if doc.page_at(o) == p.get("page")]
                    if len(on_page) == 1:
                        a, b = on_page[0], on_page[0] + len(q)
                        fixed = True
                    else:
                        log["dropped_ambiguous_location"] += 1
                        log["dropped"].append({"page": page, "reason": "quote occurs more than once", "quote": q[:120]})
                        continue
                else:
                    log["dropped_not_verbatim"] += 1
                    log["dropped"].append({"page": page, "reason": "quote not found verbatim in the document", "quote": q[:160]})
                    continue
            if fixed:
                log["relocated"] += 1
            span = _sentence_span(doc, a, b)
            if span is None:
                log["dropped_no_clause_words"] += 1
                continue
            sa, sb, pi = span
            sent = doc.text[sa:sb]
            real_page = doc.page_at(sa)
            if p.get("page") != real_page:
                log["page_corrected"] += 1
            cls = rules.classify_sentence(sent)
            ptype = p.get("type")
            types = [ptype] if ptype in cls else []
            if not types:
                if cls:
                    log["type_corrected"] += 1
                    types = list(cls)
                else:
                    log["dropped_no_clause_words"] += 1
                    log["dropped"].append({"page": page, "reason": "no clause words in the quoted sentence", "quote": sent[:120]})
                    continue
            for t in types:
                neg = cls[t] == "negated"
                if bool(p.get("negated")) != neg:
                    log["negation_corrected"] += 1
                if p.get("values"):
                    log["model_values_ignored"] += 1
                if not fixed and p.get("page") == real_page and t == ptype and bool(p.get("negated")) == neg and (sa, sb) == (a, b):
                    log["accepted_as_is"] += 1
                accepted.append({"type": t, "start": sa, "end": sb, "quote": sent, "page": real_page, "negated": neg,
                                 "para": pi, "origin": "model, checked"})
    # rule floor: what the model missed
    for c in candidates:
        if c["page"] not in pages and not any(n in pages for n in doc.paragraphs[c["para"]].pages):
            continue
        hit = any(x["type"] == c["type"] and x["para"] == c["para"] for x in accepted)
        if not hit:
            log["added_from_rule_scan"] += 1
            accepted.append({**c, "origin": "rule scan (the model missed it)"})
    # one clause per (type, paragraph)
    uniq, seen = [], set()
    for x in sorted(accepted, key=lambda x: (x["negated"], x["start"])):
        k = (x["type"], x["para"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(x)
    uniq.sort(key=lambda x: (x["start"], x["type"]))
    return {"accepted": uniq, "log": log}


# ---------------------------------------------------------------------------------------------------
# 5. assemble
# ---------------------------------------------------------------------------------------------------

class _Ev:
    def __init__(self, doc):
        self.doc, self.items, self.idx = doc, [], {}

    def add(self, a: int, b: int, role: str, note: str = "") -> int:
        key = (a, b, role)
        if key in self.idx:
            return self.idx[key]
        q = self.doc.text[a:b]
        if not q:
            return -1
        self.items.append({"quote": q, "text_range": [a, b], "locator": self.doc.locate(a, b), "role": role, "note": note})
        self.idx[key] = len(self.items) - 1
        return self.idx[key]


_TERMLIKE = re.compile(r"\b(?:[A-Z][a-z]+\s){0,3}(?:Date|Term|Fee|Fees|Period|Deposit|Notice|Charges?|Rent|Dues|Price)\b")


def assemble(doc: textdoc.Doc, accepted: list, pages: list, inputs: dict | None = None) -> dict:
    inputs = inputs or {}
    ev = _Ev(doc)
    defs = rules.definitions(doc.text)
    cards, negated = [], []
    for n, c in enumerate(accepted):
        para = doc.paragraphs[c["para"]]
        ptext = doc.text[para.start:para.end]
        parsed = rules.parse_values(c["type"], c["quote"], c["start"], ptext, para.start)
        text = rules.make_card(c["type"], parsed, c["quote"])
        cid = f"c{n + 1}"
        main = ev.add(c["start"], c["end"], "clause")
        loc = doc.locate(c["start"], c["end"])
        card = {"card_id": cid, "type": c["type"], "type_label": rules.TYPE_LABELS[c["type"]], "status": "to_check",
                "summary": text["summary"], "trigger": text["trigger"], "consequence": text["consequence"],
                "ask_next": list(text["ask_next"]), "checks": {k: parsed["checks"].get(k) for k in rules.CHECKS[c["type"]]},
                "extra_checks": {k: v for k, v in parsed["checks"].items() if k not in rules.CHECKS[c["type"]]},
                "values": parsed["values"], "quote": c["quote"], "page": loc["page"], "page_end": loc["page_end"],
                "section": loc["section"], "section_title": loc["section_title"], "attachment": loc.get("attachment"),
                "locator": loc, "evidence": [main], "reasons": [], "origin": c.get("origin", "rule scan"),
                "exceptions": [], "definitions": [], "related": []}
        if c["negated"]:
            card["status"] = "negated"
            card["summary"] = "Mentioned, but the sentence says it does not apply: " + rules.TYPE_LABELS[c["type"]].lower() + "."
            card["ask_next"] = []
            negated.append(card)
            continue
        for amb in parsed["ambiguities"]:
            card["status"] = "to_verify"
            if len(amb["readings"]) > 1:
                card["reasons"].append(f"More than one reading of {amb['field']}: {amb['why']} ({', '.join(str(r) for r in amb['readings'])}).")
                card["ask_next"].insert(0, f"Which reading of \"{amb['text']}\" is meant?")
            else:
                card["reasons"].append(f"Check the {amb['field']}: {amb['why']}.")
                card["ask_next"].insert(0, f"What exact figure does \"{amb['text']}\" mean?")
        # a negation followed by an exception in the same sentence: the exception is the real term (P4.7)
        neg_exc = rules.negation_exception(c["type"], c["quote"])
        if neg_exc:
            card["status"] = "to_verify"
            card["negation_exception"] = neg_exc
            card["reasons"].append(f"The sentence says this does not apply, then makes an exception (\"{neg_exc}\"); "
                                   "the exception is the term to check.")
            card["ask_next"].insert(0, f"Does the exception \"{neg_exc}\" apply to you, and what does it cost or allow?")
        # pages: a clause that crosses pages keeps both page pieces
        if para.crosses_pages or loc["page"] != loc["page_end"]:
            segs = doc.segments(c["start"], c["end"])
            if len(segs) > 1:
                for num, a, b in segs:
                    card["evidence"].append(ev.add(a, b, "page_segment", f"part on page {num}"))
                card["reasons"].append(f"This sentence runs from page {loc['page']} to page {loc['page_end']}; both parts are read together.")
        if para.continues_to_unread:
            card["status"] = "to_verify"
            card["reasons"].append(f"The paragraph may continue on page {para.continues_to_unread}, which was not read.")
            card["ask_next"].insert(0, f"Upload page {para.continues_to_unread} so the rest of this paragraph can be read.")
        if para.starts_after_unread:
            card["status"] = "to_verify"
            card["reasons"].append(f"The paragraph may start on page {para.starts_after_unread}, which was not read.")
        # exceptions and partial negations in the same sentence
        for m in re.finditer(rules._EXCEPTION + r"[^.;]{0,160}", c["quote"], re.I):
            a, b = c["start"] + m.start(), c["start"] + m.end()
            while b > a and doc.text[b - 1] in " ,":
                b -= 1
            i = ev.add(a, b, "exception")
            card["evidence"].append(i)
            pg = doc.page_at(a)
            card["exceptions"].append({"text": doc.text[a:b], "page": pg, "evidence": i})
            if pg != loc["page"]:
                card["status"] = "to_verify"
                card["reasons"].append(f"An exception on page {pg} changes this clause; read both pages.")
        # definitions used by the clause, defined elsewhere (P4.7)
        for term, (da, db) in defs.items():
            if re.search(r"\b" + re.escape(term) + r"\b", c["quote"]) and not (c["start"] <= da < c["end"]):
                span = _sentence_span(doc, da, db)
                sa, sb = (span[0], span[1]) if span else (da, db)
                i = ev.add(sa, sb, "definition", f"definition of {term}")
                card["evidence"].append(i)
                card["definitions"].append({"term": term, "page": doc.page_at(sa), "evidence": i})
        for m in _TERMLIKE.finditer(c["quote"]):
            term = m.group(0).strip()
            words = term.split()
            if len(words) >= 2 and term not in defs and not re.match(r"^(?:The|This|Each|Your|Any|Our|A|An)\b", term) and not any(term in d or d in term for d in defs):
                card["ask_next"].append(f"Where is \"{term}\" defined?")
                if card["status"] == "to_check":
                    card["status"] = "to_confirm"
                card["reasons"].append(f"\"{term}\" looks like a defined term, but no definition was found in the read pages.")
        # date basis for notice deadlines: no firm reminder without a date basis
        if c["type"] in ("cancellation", "auto_renewal"):
            da_ = card["checks"].get("days_ahead")
            if da_ and da_.get("value") is not None and da_.get("direction") in ("before", "notice") and re.search(ANCHOR_WORDS, (da_.get("anchor") or "") + " " + c["quote"], re.I):
                basis = _date_basis(doc, ev, da_.get("anchor") or "renewal")
                card["date_basis"] = basis
                user_date = inputs.get("renewal_date") or (inputs.get("anchor_dates") or {}).get(cid)
                if user_date:
                    plan = reminder_plan(da_, user_date)
                    card["reminder_plan"] = plan
                    if plan["status"] == "invalid_date":
                        card["status"] = "to_confirm" if card["status"] == "to_check" else card["status"]
                elif basis["status"] == "found":
                    card["reminder_plan"] = {"status": "needs_confirmation", "why": "A date appears in the document; confirm it before a reminder is created.",
                                             "candidate_dates": basis["dates"]}
                    if card["status"] == "to_check":
                        card["status"] = "to_confirm"
                elif basis["status"] == "rule":
                    place = basis["places"][0]
                    card["evidence"].append(place["evidence"])
                    card["reminder_plan"] = {"status": "needs_date", "why": f"Page {place['page']} says how the date is set but gives no date; enter the date to set a reminder."}
                    card["ask_next"].insert(0, f"Page {place['page']} sets the date ({place['text'].rstrip('.')}). What is that date for your contract?")
                    if card["status"] == "to_check":
                        card["status"] = "to_confirm"
                else:
                    card["reminder_plan"] = {"status": "needs_date", "why": "No firm reminder without a date basis: the renewal date was not found in the read pages."}
                    q = "Which page has the renewal date?" if "renew" in (da_.get("anchor") or "renewal") else f"What is the date of the {da_.get('anchor')}?"
                    card["ask_next"].insert(0, q)
                    if card["status"] == "to_check":
                        card["status"] = "to_confirm"
        card["ask_next"] = _dedupe(card["ask_next"])
        card["reasons"] = _dedupe(card["reasons"])
        cards.append(card)
    # addenda that override a section (P4.7) and conflicting clauses (P4.8)
    conflicts = _cross_check_sections(doc, ev, cards)
    missing_att = _missing_attachments(doc, ev, pages)
    unread = [p for p in doc.unread_pages() if p in pages]
    questions = []
    for card in cards:
        for q in card["ask_next"]:
            questions.append({"question": q, "card_id": card["card_id"], "type": card["type"], "page": card["page"], "section": card["section"]})
    for m in missing_att:
        questions.append({"question": f"Please send {m['label']}; it is referenced but not in the document.", "card_id": None, "type": "missing_attachment",
                          "page": m["references"][0]["page"] if m["references"] else None, "section": None})
    for p in unread:
        questions.append({"question": f"Page {p} could not be read; please upload it.", "card_id": None, "type": "unread_page", "page": p, "section": None})
    if unread:
        status = "partial"
    elif any(c["status"] == "to_verify" for c in cards) or conflicts or missing_att:
        status = "to_verify"
    elif any(c["status"] == "to_confirm" for c in cards):
        status = "to_confirm"
    elif cards:
        status = "to_check"
    else:
        status = "no_flags"
    return {"cards": cards, "negated": negated, "conflicts": conflicts, "missing_attachments": missing_att,
            "questions": questions, "unread_pages": unread, "status": status, "evidence": ev.items}


def _dedupe(xs):
    out = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out


def _date_basis(doc, ev, anchor: str) -> dict:
    word = "renewal" if "renew" in anchor else anchor.split()[0] if anchor else "renewal"
    hits = []
    for para in doc.paragraphs:
        ptext = doc.text[para.start:para.end]
        for sa, sb in rules.sentences(doc.text, para.start, para.end):
            s = doc.text[sa:sb]
            if re.search(r"\b" + re.escape(word), s, re.I) or re.search(r"\b(?:anniversary|term\s+(?:ends|expires)|expiration\s+date|end\s+date|renewal\s+date)\b", s, re.I):
                ds = rules.find_dates(s, sa)
                if ds:
                    i = ev.add(sa, sb, "date_basis")
                    hits.append({"dates": [d["text"] for d in ds], "page": doc.page_at(sa), "evidence": i})
    if hits:
        return {"status": "found", "dates": [d for h in hits for d in h["dates"]], "places": hits}
    # no date, but a sentence that says how the date is set ("Your renewal date is the anniversary of the start date")
    rule_rx = re.compile(r"\b(?:" + re.escape(word) + r"\s+date|term\s+(?:ends|expires)|expiration\s+date|end\s+date)\b[^.]{0,40}?\b(?:is|will\s+be|means|falls\s+on|occurs\s+on)\b", re.I)
    for para in doc.paragraphs:
        for sa, sb in rules.sentences(doc.text, para.start, para.end):
            s = doc.text[sa:sb]
            if rule_rx.search(s) and not rules.is_heading(s):
                i = ev.add(sa, sb, "date_basis", "how the date is set")
                hits.append({"dates": [], "page": doc.page_at(sa), "evidence": i, "text": s.strip()})
    if hits:
        return {"status": "rule", "dates": [], "places": hits}
    return {"status": "missing", "dates": [], "places": []}


def reminder_plan(days_ahead: dict, anchor_date: str, lead_days: int = 7) -> dict:
    """Due date = anchor date minus the notice period. Business days skip weekends only (holidays unknown)."""
    try:
        d = date.fromisoformat(str(anchor_date))
    except ValueError:
        return {"status": "invalid_date", "why": f"'{anchor_date}' is not a date like 2027-03-01"}
    v, unit, qual = days_ahead.get("value"), days_ahead.get("unit"), days_ahead.get("qualifier")
    if v is None:
        return {"status": "needs_reading", "why": "the notice period has more than one reading"}
    certainty, note = "confirmed", "computed from the clause and the date you entered"
    if unit == "day" and qual in ("business", "working"):
        due, left = d, int(v)
        while left > 0:
            due -= timedelta(days=1)
            if due.weekday() < 5:
                left -= 1
        certainty, note = "conservative", "business days counted without holidays; check holidays with the other side"
    elif unit == "day":
        due = d - timedelta(days=int(v))
    elif unit == "week":
        due = d - timedelta(days=7 * int(v))
    elif unit == "month":
        m = d.month - int(v)
        y = d.year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        last = [31, 29 if y % 4 == 0 and (y % 100 != 0 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
        due = date(y, m, min(d.day, last))
    else:
        due = date(d.year - int(v), d.month, min(d.day, 28))
    remind = due - timedelta(days=lead_days)
    return {"status": "ready_to_confirm", "anchor_date": d.isoformat(), "due_date": due.isoformat(), "remind_on": remind.isoformat(),
            "certainty": certainty, "note": note, "lead_days": lead_days,
            "why": "Send the notice on or before the due date; the reminder comes a week earlier."}


def _key_numbers(card: dict) -> tuple:
    if card["type"] in ("cancellation", "auto_renewal"):
        d = card["checks"].get("days_ahead") or {}
        return (d.get("value"), d.get("unit"))
    if card["type"] in ("early_termination_fee", "deposit_deduction"):
        return tuple(sorted(a["minor"] for a in card["values"]["amounts"] if a.get("minor") is not None and a["role"] in ("fee", "deposit")))
    if card["type"] in ("price_increase", "data_sharing"):
        d = card["checks"].get("notice_period") or {}
        return (d.get("value"), d.get("unit"))
    return ()


def _cross_check_sections(doc, ev, cards) -> list:
    conflicts = []
    # addendum overrides
    for para in doc.paragraphs:
        if not para.attachment or not re.match(r"(?:Addendum|Amendment|Rider)", para.attachment):
            continue
        for a, b, sec in rules.overrides(doc.text, para.start, para.end):
            span = _sentence_span(doc, a, b)
            sa, sb = (span[0], span[1]) if span else (a, b)
            i = ev.add(sa, sb, "addendum", f"{para.attachment} changes section {sec}")
            targets = [c for c in cards if c["section"] == sec and not c.get("attachment")]
            replacing = [c for c in cards if c.get("attachment") == para.attachment]
            for c in targets:
                c["status"] = "to_verify"
                c["evidence"].append(i)
                c["related"].append({"kind": "addendum_override", "page": doc.page_at(sa), "evidence": i, "text": doc.text[sa:sb]})
                c["reasons"].append(f"{para.attachment} on page {doc.page_at(sa)} changes section {sec}; both passages are shown.")
                c["ask_next"].insert(0, f"Which version of section {sec} applies: the original or {para.attachment}?")
                for r in replacing:
                    if r["type"] == c["type"]:
                        r["related"].append({"kind": "replaces", "card_id": c["card_id"], "page": c["page"]})
                        c["related"].append({"kind": "replaced_by", "card_id": r["card_id"], "page": r["page"]})
                        if r["status"] in ("to_check", "to_confirm"):
                            r["status"] = "to_verify"
                        r["reasons"].append(f"This passage in {para.attachment} replaces section {sec} on page {c['page']}; both passages are shown.")
                        conflicts.append({"kind": "addendum_override", "type": c["type"], "cards": [c["card_id"], r["card_id"]],
                                          "pages": [c["page"], r["page"]], "evidence": [c["evidence"][0], r["evidence"][0], i],
                                          "detail": f"{para.attachment} changes section {sec}."})
    # same-type clauses that disagree
    by_type = {}
    for c in cards:
        by_type.setdefault(c["type"], []).append(c)
    for t, cs in by_type.items():
        for x in range(len(cs)):
            for y in range(x + 1, len(cs)):
                a, b = cs[x], cs[y]
                ka, kb = _key_numbers(a), _key_numbers(b)
                if not ka or not kb or ka == kb or None in ka or None in kb or ka == () or kb == ():
                    continue
                if any(r.get("card_id") == b["card_id"] for r in a["related"]):
                    continue
                for c, other in ((a, b), (b, a)):
                    c["status"] = "to_verify"
                    c["reasons"].append(f"Conflicts with the clause on page {other['page']}; both passages are shown.")
                    c["related"].append({"kind": "conflict", "card_id": other["card_id"], "page": other["page"]})
                    if other["evidence"][0] not in c["evidence"]:
                        c["evidence"].append(other["evidence"][0])
                a["ask_next"].insert(0, f"Pages {a['page']} and {b['page']} state different terms; which one applies?")
                conflicts.append({"kind": "conflict", "type": t, "cards": [a["card_id"], b["card_id"]], "pages": [a["page"], b["page"]],
                                  "evidence": [a["evidence"][0], b["evidence"][0]],
                                  "detail": f"{rules.TYPE_LABELS[t]}: {ka} on page {a['page']} vs {kb} on page {b['page']}."})
    for c in cards:
        c["ask_next"] = _dedupe(c["ask_next"])
        c["reasons"] = _dedupe(c["reasons"])
    return conflicts


def _missing_attachments(doc, ev, pages) -> list:
    present = {lbl.lower() for _, lbl in doc.attachments}
    refs = {}
    for a, b, label in rules.attachment_refs(doc.text):
        if label.lower() in present:
            continue
        if doc.attachment_at(a) and doc.attachment_at(a).lower() == label.lower():
            continue
        span = _sentence_span(doc, a, b)
        sa, sb = (span[0], span[1]) if span else (a, b)
        refs.setdefault(label, [])
        if not any(r["range"] == [sa, sb] for r in refs[label]):
            refs[label].append({"range": [sa, sb], "page": doc.page_at(sa)})
    out = []
    unread = [p for p in doc.unread_pages() if p in pages]
    for label, rs in refs.items():
        items = []
        for r in rs:
            i = ev.add(r["range"][0], r["range"][1], "attachment_reference", f"refers to {label}")
            items.append({"page": r["page"], "evidence": i, "text": doc.text[r["range"][0]:r["range"][1]]})
        out.append({"label": label, "status": "missing", "references": items,
                    "note": (f"{label} is referenced but not found in the read pages" +
                             (f"; it may be on unread page(s) {', '.join(map(str, unread))}" if unread else "")) + "."})
    return out


# ---------------------------------------------------------------------------------------------------
# whole review, prompt-only baseline, comparison, export, billing
# ---------------------------------------------------------------------------------------------------

def review(doc: textdoc.Doc, page_range=None, model=None, rates: dict | None = None, mode: str | None = None,
           inputs: dict | None = None, cached_proposals: dict | None = None) -> dict:
    pages = textdoc.parse_page_range(page_range, doc.page_count()) if doc.page_count() else []
    candidates = scan(doc, pages)
    prop = {"by_page": {}, "calls": 0, "errors": {}}
    reused = []
    if model is not None:
        need = [p for p in pages if not (cached_proposals and p in cached_proposals)]
        if cached_proposals:
            reused = [p for p in pages if p in cached_proposals]
        prop = propose(model, doc, need, candidates, rates, mode)
        if cached_proposals:
            for p in reused:
                prop["by_page"][p] = cached_proposals[p]
        checked = verify(doc, prop["by_page"], candidates, pages)
    else:
        checked = {"accepted": [{**c, "origin": "rule scan"} for c in candidates], "log": {"proposed": 0, "added_from_rule_scan": len(candidates)}}
    out = assemble(doc, checked["accepted"], pages, inputs)
    out["verification"] = checked["log"]
    out["model"] = {"calls": prop["calls"], "pages_reused": reused, "errors_injected": prop["errors"], "proposals": prop["by_page"]}
    out["pages_reviewed"] = pages
    out["pages_not_requested"] = [p.number for p in doc.pages if p.number not in pages]
    return out


def prompt_only(doc: textdoc.Doc, proposals_by_page: dict) -> dict:
    """Baseline: the model's proposals used directly, no program checks (for the two-way comparison, P10.2)."""
    cards, invented = [], 0
    for page, props in sorted(proposals_by_page.items()):
        for p in props:
            q = p.get("quote", "")
            a, b = p.get("start", 0), p.get("end", 0)
            verbatim = isinstance(a, int) and isinstance(b, int) and doc.text[a:b] == q and q != ""
            if not verbatim:
                invented += 1
            if p.get("negated"):
                continue
            cards.append({"type": p.get("type"), "quote": q, "start": a, "end": b, "page": p.get("page"), "values": p.get("values", {}),
                          "verbatim": verbatim})
    return {"cards": cards, "quotes_not_verbatim": invented}


def compare(doc_a: textdoc.Doc, rev_a: dict, doc_b: textdoc.Doc, rev_b: dict) -> dict:
    """Clause by clause and paragraph by paragraph comparison of two versions.

    Clauses are paired by type, best pair first (wording similarity plus a bonus for the same section number).
    A clause of version A that version B states does not apply is reported as "removed" with B's own wording.
    """
    rows = []
    b_all = [(cb, False) for cb in rev_b["cards"]] + [(cb, True) for cb in rev_b.get("negated", [])]
    pairs = []
    for i, ca in enumerate(rev_a["cards"]):
        for j, (cb, neg) in enumerate(b_all):
            if cb["type"] != ca["type"]:
                continue
            same_sec = bool(ca["section"]) and ca["section"] == cb["section"]
            r = difflib.SequenceMatcher(None, ca["quote"], cb["quote"]).ratio() + (0.5 if same_sec else 0)
            if r >= 0.45:
                pairs.append((r, i, j))
    pairs.sort(key=lambda t: (-t[0], t[1], t[2]))
    match_a, used_b = {}, set()
    for r, i, j in pairs:
        if i in match_a or j in used_b:
            continue
        match_a[i] = j
        used_b.add(j)
    for i, ca in enumerate(rev_a["cards"]):
        if i not in match_a:
            rows.append({"type": ca["type"], "type_label": ca["type_label"], "change": "removed", "a": _side(ca), "b": None, "check_changes": [],
                         "detail": f"{ca['type_label']} (page {ca['page']}) is not in version B."})
            continue
        best, neg = b_all[match_a[i]]
        if neg:
            rows.append({"type": ca["type"], "type_label": ca["type_label"], "change": "removed", "a": _side(ca), "b": _side(best), "check_changes": [],
                         "detail": f"{ca['type_label']} (page {ca['page']}): version B says it does not apply."})
            continue
        diffs = []
        for k in sorted(set(ca["checks"]) | set(best["checks"])):
            va, vb = (ca["checks"].get(k) or {}).get("text"), (best["checks"].get(k) or {}).get("text")
            if va != vb:
                diffs.append({"check": k, "a": va, "b": vb})
        change = "unchanged" if ca["quote"] == best["quote"] else ("changed" if diffs else "reworded")
        if change == "unchanged":
            detail = f"{ca['type_label']}: same wording."
        elif diffs:
            detail = f"{ca['type_label']} (page {ca['page']} -> page {best['page']}): " + "; ".join(
                f"{rules.CHECK_LABELS.get(d['check'], d['check'])} {_q(d['a'])} -> {_q(d['b'])}" for d in diffs)
        else:
            detail = f"{ca['type_label']}: wording changed, same values."
        rows.append({"type": ca["type"], "type_label": ca["type_label"], "change": change, "a": _side(ca), "b": _side(best),
                     "check_changes": diffs, "detail": detail})
    for j, (cb, neg) in enumerate(b_all):
        if j not in used_b and not neg:
            rows.append({"type": cb["type"], "type_label": cb["type_label"], "change": "added", "a": None, "b": _side(cb), "check_changes": [],
                         "detail": f"{cb['type_label']} (page {cb['page']}) is new in version B."})
    pa = [(p.start, p.end, doc_a.text[p.start:p.end]) for p in doc_a.paragraphs]
    pb = [(p.start, p.end, doc_b.text[p.start:p.end]) for p in doc_b.paragraphs]
    sm = difflib.SequenceMatcher(None, [x[2] for x in pa], [x[2] for x in pb], autojunk=False)
    text_changes = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        text_changes.append({"change": {"replace": "changed", "delete": "removed", "insert": "added"}[tag],
                             "a": [{"text": t, "range": [s, e], "page": doc_a.page_at(s)} for s, e, t in pa[i1:i2]],
                             "b": [{"text": t, "range": [s, e], "page": doc_b.page_at(s)} for s, e, t in pb[j1:j2]]})
    summary = {k: sum(1 for r in rows if r["change"] == k) for k in ("removed", "added", "changed", "reworded", "unchanged")}
    return {"clauses": rows, "text_changes": text_changes, "summary": summary}


def _q(v) -> str:
    return f'"{v}"' if v else "(not stated)"


def _side(c: dict) -> dict:
    return {"card_id": c["card_id"], "page": c["page"], "section": c["section"], "quote": c["quote"], "summary": c["summary"],
            "status": c["status"], "evidence": c["evidence"][0]}


def questions_markdown(title: str, review_data: dict, doc_ref: str, version: str) -> str:
    lines = [f"# Questions to ask before signing: {title}", "",
             f"Document {doc_ref}, version {version}. Generated by Fine Print rules {RULE_VERSION}.", "",
             f"> {DISCLAIMER}", ""]
    if review_data.get("unread_pages"):
        lines += [f"**Unread pages:** {', '.join(map(str, review_data['unread_pages']))}. Upload them and run again before relying on this list.", ""]
    cards = {c["card_id"]: c for c in review_data.get("cards", [])}
    n = 0
    for c in review_data.get("cards", []):
        if not c["ask_next"]:
            continue
        lines.append(f"## {c['type_label']} (page {c['page']}" + (f", section {c['section']}" if c.get("section") else "") + ")")
        lines.append("")
        lines.append(f"> \"{c['quote']}\"")
        lines.append("")
        lines.append(f"- What it says: {c['summary']}")
        for q in c["ask_next"]:
            n += 1
            lines.append(f"- [ ] Q{n}. {q}")
        lines.append("")
    extra = [q for q in review_data.get("questions", []) if q["card_id"] is None or q["card_id"] not in cards]
    if extra:
        lines.append("## Missing pages and attachments")
        lines.append("")
        for q in extra:
            n += 1
            lines.append(f"- [ ] Q{n}. {q['question']}")
        lines.append("")
    return "\n".join(lines)


def billing(page_count: int) -> dict:
    units = max(1, math.ceil(page_count / PAGES_PER_DOCUMENT_UNIT)) if page_count else 1
    return {"plan": "per_document", "trial_price_usd": "3.99", "unit": f"one document up to {PAGES_PER_DOCUMENT_UNIT} pages",
            "pages": page_count, "units": units, "trial_total_usd": f"{3.99 * units:.2f}",
            "over_limit": page_count > PAGES_PER_DOCUMENT_UNIT,
            "note": ("Trial price from the plan; nothing is charged in this build." +
                     (f" This document has {page_count} pages, so it counts as {units} documents of up to {PAGES_PER_DOCUMENT_UNIT} pages." if page_count > PAGES_PER_DOCUMENT_UNIT else ""))}


def ics_event(uid: str, summary: str, due: str, remind_on: str, description: str) -> str:
    """A minimal iCalendar file (RFC 5545) with an all-day event on the reminder day and an alarm."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    r = date.fromisoformat(remind_on)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//decisionkit//fineprint//EN", "CALSCALE:GREGORIAN", "BEGIN:VEVENT",
             f"UID:{uid}@fineprint.decisionkit.example", f"DTSTAMP:{r.strftime('%Y%m%d')}T000000Z",
             f"DTSTART;VALUE=DATE:{r.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{(r + timedelta(days=1)).strftime('%Y%m%d')}",
             f"SUMMARY:{esc(summary)}", f"DESCRIPTION:{esc(description + ' Send the notice by ' + due + '.')}",
             "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{esc(summary)}", "TRIGGER:PT9H", "END:VALARM", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"
