"""Fine Print engine: from pages to verified clause cards. Pure: no storage, no network.

Flow for one document:
  1. textdoc.build() makes the page register and one canonical text (paragraphs that cross pages stay whole).
  2. scan() runs the deterministic clause rules over every sentence of the requested pages; page, line and column
     always come from the text.
  3. assemble() parses amounts, periods and units from the original sentence, cross-checks definitions,
     addenda, negations, conflicts and missing attachments, and writes the cards.

The engine only flags clauses to check. It never judges whether a contract is valid or enforceable.
"""
from __future__ import annotations

import difflib
import math
import re
from datetime import date, timedelta

from . import rules, textdoc

RULE_VERSION = "fineprint-rules-1.2.0"
DISCLAIMER = ("Fine Print only flags clauses to check. It does not judge whether this contract or any clause is valid or "
              "enforceable. Signing, cancelling and any dispute are your decision; ask a qualified professional when needed.")
PAGES_PER_DOCUMENT_UNIT = 50
ANCHOR_WORDS = r"renewal|anniversary|end\s+of\s+(?:the|each|your)?\s*(?:term|period|contract)|expiration|expiry|term\s+end|billing\s+date|start\s+date|move-?out|lease\s+end|renewal\s+date"


# ---------------------------------------------------------------------------------------------------
# 1-2. scan
# ---------------------------------------------------------------------------------------------------

def _keep_candidate(seen: dict, cand: dict) -> None:
    """Keep one candidate per clause type in a paragraph: a positive mention replaces a negated one, later positives are listed."""
    prev = seen.get(cand["type"])
    if prev is None or (prev["negated"] and not cand["negated"]):
        seen[cand["type"]] = cand
    elif not prev["negated"] and not cand["negated"]:
        prev.setdefault("also", []).append([cand["start"], cand["end"]])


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
                _keep_candidate(seen, {"type": ctype, "start": sa, "end": sb, "quote": s, "page": doc.page_at(sa),
                                       "negated": verdict == "negated", "para": pi})
        out.extend(seen.values())
    out.sort(key=lambda c: (c["start"], c["type"]))
    return out


# ---------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------

def _sentence_span(doc: textdoc.Doc, a: int, b: int) -> tuple[int, int, int] | None:
    para = doc.paragraph_of(a)
    if para is None:
        return None
    for sa, sb in rules.sentences(doc.text, para.start, para.end):
        if sa <= a < sb and b <= sb + 1:
            return sa, sb, doc.paragraphs.index(para)
    return None


# ---------------------------------------------------------------------------------------------------
# 3. assemble
# ---------------------------------------------------------------------------------------------------

class _Ev:
    def __init__(self, doc: textdoc.Doc) -> None:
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


def _new_card(doc: textdoc.Doc, ev: _Ev, c: dict, cid: str, parsed: dict) -> dict:
    """The card of one accepted clause as first written, before any cross-check."""
    text = rules.make_card(c["type"], parsed, c["quote"])
    main = ev.add(c["start"], c["end"], "clause")
    loc = doc.locate(c["start"], c["end"])
    return {"card_id": cid, "type": c["type"], "type_label": rules.TYPE_LABELS[c["type"]], "status": "to_check",
            "summary": text["summary"], "trigger": text["trigger"], "consequence": text["consequence"],
            "ask_next": list(text["ask_next"]), "checks": {k: parsed["checks"].get(k) for k in rules.CHECKS[c["type"]]},
            "extra_checks": {k: v for k, v in parsed["checks"].items() if k not in rules.CHECKS[c["type"]]},
            "values": parsed["values"], "quote": c["quote"], "page": loc["page"], "page_end": loc["page_end"],
            "section": loc["section"], "section_title": loc["section_title"], "attachment": loc.get("attachment"),
            "locator": loc, "evidence": [main], "reasons": [], "origin": c.get("origin", "rule scan"),
            "exceptions": [], "definitions": [], "related": []}


def _note_ambiguities(card: dict, parsed: dict) -> None:
    for amb in parsed["ambiguities"]:
        card["status"] = "to_verify"
        if len(amb["readings"]) > 1:
            card["reasons"].append(f"More than one reading of {amb['field']}: {amb['why']} ({', '.join(str(r) for r in amb['readings'])}).")
            card["ask_next"].insert(0, f"Which reading of \"{amb['text']}\" is meant?")
        else:
            card["reasons"].append(f"Check the {amb['field']}: {amb['why']}.")
            card["ask_next"].insert(0, f"What exact figure does \"{amb['text']}\" mean?")


def _note_negation_exception(card: dict, c: dict) -> None:
    """A negation followed by an exception in the same sentence: the exception is the real term."""
    neg_exc = rules.negation_exception(c["type"], c["quote"])
    if neg_exc:
        card["status"] = "to_verify"
        card["negation_exception"] = neg_exc
        card["reasons"].append(f"The sentence says this does not apply, then makes an exception (\"{neg_exc}\"); "
                               "the exception is the term to check.")
        card["ask_next"].insert(0, f"Does the exception \"{neg_exc}\" apply to you, and what does it cost or allow?")


def _note_pages(doc: textdoc.Doc, ev: _Ev, card: dict, c: dict, para: textdoc.Paragraph) -> None:
    """A clause that crosses pages keeps both page pieces; a paragraph beside an unread page is to verify."""
    loc = card["locator"]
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


def _note_exceptions(doc: textdoc.Doc, ev: _Ev, card: dict, c: dict) -> None:
    """Exceptions and partial negations in the same sentence."""
    for m in re.finditer(rules._EXCEPTION + r"[^.;]{0,160}", c["quote"], re.I):
        a, b = c["start"] + m.start(), c["start"] + m.end()
        while b > a and doc.text[b - 1] in " ,":
            b -= 1
        i = ev.add(a, b, "exception")
        card["evidence"].append(i)
        pg = doc.page_at(a)
        card["exceptions"].append({"text": doc.text[a:b], "page": pg, "evidence": i})
        if pg != card["locator"]["page"]:
            card["status"] = "to_verify"
            card["reasons"].append(f"An exception on page {pg} changes this clause; read both pages.")


def _note_definitions(doc: textdoc.Doc, ev: _Ev, card: dict, c: dict, defs: dict) -> None:
    """Definitions used by the clause and defined elsewhere, then words that look defined but are not."""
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


def _plan_without_date(card: dict, da_: dict, basis: dict) -> None:
    """The reminder plan when the user gave no date: confirm a date found in the text, or ask for one."""
    if basis["status"] == "found":
        card["reminder_plan"] = {"status": "needs_confirmation", "why": "A date appears in the document; confirm it before a reminder is created.",
                                 "candidate_dates": basis["dates"]}
    elif basis["status"] == "rule":
        place = basis["places"][0]
        card["evidence"].append(place["evidence"])
        card["reminder_plan"] = {"status": "needs_date", "why": f"Page {place['page']} says how the date is set but gives no date; enter the date to set a reminder."}
        card["ask_next"].insert(0, f"Page {place['page']} sets the date ({place['text'].rstrip('.')}). What is that date for your contract?")
    else:
        card["reminder_plan"] = {"status": "needs_date", "why": "No firm reminder without a date basis: the renewal date was not found in the read pages."}
        q = "Which page has the renewal date?" if "renew" in (da_.get("anchor") or "renewal") else f"What is the date of the {da_.get('anchor')}?"
        card["ask_next"].insert(0, q)
    if card["status"] == "to_check":
        card["status"] = "to_confirm"


def _note_date_basis(doc: textdoc.Doc, ev: _Ev, card: dict, c: dict, inputs: dict) -> None:
    """Date basis for notice deadlines: no firm reminder without a date basis."""
    if c["type"] not in ("cancellation", "auto_renewal"):
        return
    da_ = card["checks"].get("days_ahead")
    if not (da_ and da_.get("value") is not None and da_.get("direction") in ("before", "notice") and re.search(ANCHOR_WORDS, (da_.get("anchor") or "") + " " + c["quote"], re.I)):
        return
    basis = _date_basis(doc, ev, da_.get("anchor") or "renewal")
    card["date_basis"] = basis
    user_date = inputs.get("renewal_date") or (inputs.get("anchor_dates") or {}).get(card["card_id"])
    if not user_date:
        _plan_without_date(card, da_, basis)
        return
    plan = reminder_plan(da_, user_date)
    card["reminder_plan"] = plan
    if plan["status"] == "invalid_date":
        card["status"] = "to_confirm" if card["status"] == "to_check" else card["status"]


def _questions(cards: list, missing_att: list, unread: list, stated: dict, missing_sec: list) -> list:
    """Every open question of the review: the cards' own, then missing attachments, unread pages and missing sections."""
    questions = []
    for card in cards:
        for q in card["ask_next"]:
            questions.append({"question": q, "card_id": card["card_id"], "type": card["type"], "page": card["page"], "section": card["section"]})
    for m in missing_att:
        questions.append({"question": f"Please send {m['label']}; it is referenced but not in the document.", "card_id": None, "type": "missing_attachment",
                          "page": m["references"][0]["page"] if m["references"] else None, "section": None})
    for p in unread:
        q = (f"The document says it has {stated['total']} pages, but page {p} was not given; please paste it." if p in stated["missing"]
             else f"Page {p} could not be read; please upload it.")
        questions.append({"question": q, "card_id": None, "type": "unread_page", "page": p, "section": None})
    for m in missing_sec:
        questions.append({"question": f"Please paste {m['label']}; the text refers to it but it was not given.", "card_id": None,
                          "type": "missing_section", "page": m["references"][0]["page"], "section": m["section"]})
    return questions


def _review_status(cards: list, conflicts: list, missing_att: list, unread: list, missing_sec: list) -> str:
    if unread or missing_sec:
        return "partial"
    if any(c["status"] == "to_verify" for c in cards) or conflicts or missing_att:
        return "to_verify"
    if any(c["status"] == "to_confirm" for c in cards):
        return "to_confirm"
    return "to_check" if cards else "no_flags"


def _checked_card(doc: textdoc.Doc, ev: _Ev, card: dict, c: dict, parsed: dict, defs: dict, inputs: dict) -> dict:
    """One clause that applies, with every cross-check of its own sentence and paragraph noted on its card."""
    _note_ambiguities(card, parsed)
    _note_negation_exception(card, c)
    _note_pages(doc, ev, card, c, doc.paragraphs[c["para"]])
    _note_exceptions(doc, ev, card, c)
    _note_definitions(doc, ev, card, c, defs)
    _note_date_basis(doc, ev, card, c, inputs)
    card["ask_next"] = _dedupe(card["ask_next"])
    card["reasons"] = _dedupe(card["reasons"])
    return card


def assemble(doc: textdoc.Doc, accepted: list, pages: list, inputs: dict | None = None) -> dict:
    inputs = inputs or {}
    ev = _Ev(doc)
    defs = rules.definitions(doc.text)
    cards, negated = [], []
    for n, c in enumerate(accepted):
        para = doc.paragraphs[c["para"]]
        ptext = doc.text[para.start:para.end]
        parsed = rules.parse_values(c["type"], c["quote"], c["start"], ptext, para.start)
        card = _new_card(doc, ev, c, f"c{n + 1}", parsed)
        if c["negated"]:
            card["status"] = "negated"
            card["summary"] = "Mentioned, but the sentence says it does not apply: " + rules.TYPE_LABELS[c["type"]].lower() + "."
            card["ask_next"] = []
            negated.append(card)
            continue
        cards.append(_checked_card(doc, ev, card, c, parsed, defs, inputs))
    # addenda that override a section and conflicting clauses
    conflicts = _cross_check_sections(doc, ev, cards)
    missing_att = _missing_attachments(doc, ev, pages)
    stated = doc.stated_pages()
    unread = [p for p in doc.unread_pages() if p in pages or p in stated["missing"]]
    missing_sec = _missing_sections(doc, ev, pages)
    questions = _questions(cards, missing_att, unread, stated, missing_sec)
    status = _review_status(cards, conflicts, missing_att, unread, missing_sec)
    return {"cards": cards, "negated": negated, "conflicts": conflicts, "missing_attachments": missing_att,
            "missing_sections": missing_sec, "stated_page_count": stated["total"],
            "questions": questions, "unread_pages": unread, "status": status, "evidence": ev.items}


def _dedupe(xs: list) -> list:
    out = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out


def _date_basis(doc: textdoc.Doc, ev: _Ev, anchor: str) -> dict:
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


def _link_replacement(c: dict, r: dict, attachment: str, sec: str, i: int) -> dict:
    """Tie a clause to the passage of the same type that replaces it in an addendum; returns the conflict to list."""
    r["related"].append({"kind": "replaces", "card_id": c["card_id"], "page": c["page"]})
    c["related"].append({"kind": "replaced_by", "card_id": r["card_id"], "page": r["page"]})
    if r["status"] in ("to_check", "to_confirm"):
        r["status"] = "to_verify"
    r["reasons"].append(f"This passage in {attachment} replaces section {sec} on page {c['page']}; both passages are shown.")
    return {"kind": "addendum_override", "type": c["type"], "cards": [c["card_id"], r["card_id"]],
            "pages": [c["page"], r["page"]], "evidence": [c["evidence"][0], r["evidence"][0], i],
            "detail": f"{attachment} changes section {sec}."}


def _apply_override(doc: textdoc.Doc, ev: _Ev, cards: list, para: textdoc.Paragraph, a: int, b: int, sec: str) -> list:
    """Mark every clause of section `sec` as changed by the addendum sentence at [a, b); returns the conflicts found."""
    conflicts = []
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
                conflicts.append(_link_replacement(c, r, para.attachment, sec, i))
    return conflicts


def _addendum_overrides(doc: textdoc.Doc, ev: _Ev, cards: list) -> list:
    conflicts = []
    for para in doc.paragraphs:
        if not para.attachment or not re.match(r"(?:Addendum|Amendment|Rider)", para.attachment):
            continue
        for a, b, sec in rules.overrides(doc.text, para.start, para.end):
            conflicts += _apply_override(doc, ev, cards, para, a, b, sec)
    return conflicts


def _mark_conflict(a: dict, b: dict, t: str, ka: tuple, kb: tuple) -> dict:
    """Two clauses of one type that state different numbers: each points at the other; returns the conflict to list."""
    for c, other in ((a, b), (b, a)):
        c["status"] = "to_verify"
        c["reasons"].append(f"Conflicts with the clause on page {other['page']}; both passages are shown.")
        c["related"].append({"kind": "conflict", "card_id": other["card_id"], "page": other["page"]})
        if other["evidence"][0] not in c["evidence"]:
            c["evidence"].append(other["evidence"][0])
    a["ask_next"].insert(0, f"Pages {a['page']} and {b['page']} state different terms; which one applies?")
    return {"kind": "conflict", "type": t, "cards": [a["card_id"], b["card_id"]], "pages": [a["page"], b["page"]],
            "evidence": [a["evidence"][0], b["evidence"][0]],
            "detail": f"{rules.TYPE_LABELS[t]}: {ka} on page {a['page']} vs {kb} on page {b['page']}."}


def _same_type_conflicts(cards: list) -> list:
    """Same-type clauses that disagree."""
    conflicts = []
    by_type = {}
    for c in cards:
        by_type.setdefault(c["type"], []).append(c)
    for t, cs in by_type.items():
        for x, y in ((x, y) for x in range(len(cs)) for y in range(x + 1, len(cs))):
            a, b = cs[x], cs[y]
            ka, kb = _key_numbers(a), _key_numbers(b)
            if not ka or not kb or ka == kb or None in ka or None in kb or ka == () or kb == ():
                continue
            if any(r.get("card_id") == b["card_id"] for r in a["related"]):
                continue
            conflicts.append(_mark_conflict(a, b, t, ka, kb))
    return conflicts


def _cross_check_sections(doc: textdoc.Doc, ev: _Ev, cards: list) -> list:
    conflicts = _addendum_overrides(doc, ev, cards) + _same_type_conflicts(cards)
    for c in cards:
        c["ask_next"] = _dedupe(c["ask_next"])
        c["reasons"] = _dedupe(c["reasons"])
    return conflicts


def _missing_attachments(doc: textdoc.Doc, ev: _Ev, pages: list) -> list:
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


SECTION_REF = re.compile(r"(?:\b(?:Sections?|SECTIONS?|Articles?|ARTICLES?|Clauses?|CLAUSES?)[ \t]+|\u00a7\u00a7?[ \t]*)"
                         r"(?P<nums>\d+(?:\.\d+)*(?:[ \t]*(?:,|and|or|&|through|to|-|\u2013)[ \t]*\d+(?:\.\d+)*)*)")
# "Section 1692 of the Fair Debt Collection Practices Act", "15 U.S.C. \u00a7 1681": a law, not a part of this contract
_LAW_AFTER = re.compile(r"[^.;\n]{0,80}?\b(?:Act|Code|U\.\s?S\.\s?C|C\.\s?F\.\s?R|Regulations?|Statutes?|Law|Constitution)\b")
_LAW_BEFORE = re.compile(r"(?:U\.\s?S\.\s?C|C\.\s?F\.\s?R|Code)\.?[ \t]*$")
_SECTION_LINE = re.compile(r"^[ \t]*(?:#+[ \t]*)?(?:(?:Section|SECTION|Article|ARTICLE|Clause|CLAUSE)[ \t]+|\u00a7[ \t]*)(?P<num>\d+(?:\.\d+)*)", re.M)
_NUMBERED_LINE = re.compile(r"^[ \t]*(?P<num>\d+(?:\.\d+)*)(?:[.)][ \t]|[ \t]+[A-Z])", re.M)


def _present_sections(doc: textdoc.Doc) -> set:
    nums = {num for _, num, _ in doc.headings}
    nums |= {m.group("num") for m in _SECTION_LINE.finditer(doc.text)}
    nums |= {m.group("num") for m in _NUMBERED_LINE.finditer(doc.text)}
    return nums


def _section_present(num: str, present: set) -> bool:
    return num in present or any(num.startswith(p + ".") or p.startswith(num + ".") for p in present)


def _missing_sections(doc: textdoc.Doc, ev: _Ev, pages: list) -> list:
    """Sections the text refers to ("fees in Section 7") whose own text was not given. Never read as nothing to check."""
    present = _present_sections(doc)
    refs = {}
    for m in SECTION_REF.finditer(doc.text):
        if _LAW_AFTER.match(doc.text, m.end()) or _LAW_BEFORE.search(doc.text, max(0, m.start() - 12), m.start()):
            continue
        page = doc.page_at(m.start())
        if page not in pages:
            continue
        span = _sentence_span(doc, m.start(), m.end())
        sa, sb = (span[0], span[1]) if span else (m.start(), m.end())
        for num in re.findall(r"\d+(?:\.\d+)*", m.group("nums")):
            if _section_present(num, present):
                continue
            rs = refs.setdefault(num, [])
            if not any(r["range"] == [sa, sb] for r in rs):
                rs.append({"range": [sa, sb], "page": page})
    out = []
    for num in sorted(refs, key=lambda n: [int(x) for x in n.split(".")]):
        items = []
        for r in refs[num]:
            i = ev.add(r["range"][0], r["range"][1], "section_reference", f"refers to section {num}")
            items.append({"page": r["page"], "evidence": i, "text": doc.text[r["range"][0]:r["range"][1]]})
        out.append({"section": num, "label": f"Section {num}", "status": "missing", "references": items,
                    "note": f"Section {num} is referred to on page {items[0]['page']} but its text was not given, so it was not checked."})
    return out


# ---------------------------------------------------------------------------------------------------
# whole review, comparison, export, billing
# ---------------------------------------------------------------------------------------------------

def review(doc: textdoc.Doc, page_range: str | list | None = None, inputs: dict | None = None) -> dict:
    pages = textdoc.parse_page_range(page_range, doc.page_count()) if doc.page_count() else []
    candidates = scan(doc, pages)
    out = assemble(doc, [{**c, "origin": "rule scan"} for c in candidates], pages, inputs)
    out["pages_reviewed"] = pages
    out["pages_not_requested"] = [p.number for p in doc.pages if p.number not in pages]
    return out


def _pair_clauses(rev_a: dict, b_all: list) -> tuple[dict, set]:
    """Pair clauses of the same type, best pair first: ({index in A: index in B}, the indexes of B that were used)."""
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
    return match_a, used_b


def _paired_row(ca: dict, best: dict) -> dict:
    """The comparison row of a clause found in both versions."""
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
    return {"type": ca["type"], "type_label": ca["type_label"], "change": change, "a": _side(ca), "b": _side(best),
            "check_changes": diffs, "detail": detail}


def _clause_row(ca: dict, match: tuple | None) -> dict:
    """The comparison row of one clause of version A; `match` is its (card, negated) partner in version B, if any."""
    if match is None:
        return {"type": ca["type"], "type_label": ca["type_label"], "change": "removed", "a": _side(ca), "b": None, "check_changes": [],
                "detail": f"{ca['type_label']} (page {ca['page']}) is not in version B."}
    best, neg = match
    if neg:
        return {"type": ca["type"], "type_label": ca["type_label"], "change": "removed", "a": _side(ca), "b": _side(best), "check_changes": [],
                "detail": f"{ca['type_label']} (page {ca['page']}): version B says it does not apply."}
    return _paired_row(ca, best)


def _text_changes(doc_a: textdoc.Doc, doc_b: textdoc.Doc) -> list:
    """Paragraph by paragraph differences between the two texts."""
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
    return text_changes


def compare(doc_a: textdoc.Doc, rev_a: dict, doc_b: textdoc.Doc, rev_b: dict) -> dict:
    """Clause by clause and paragraph by paragraph comparison of two versions.

    Clauses are paired by type, best pair first (wording similarity plus a bonus for the same section number).
    A clause of version A that version B states does not apply is reported as "removed" with B's own wording.
    """
    b_all = [(cb, False) for cb in rev_b["cards"]] + [(cb, True) for cb in rev_b.get("negated", [])]
    match_a, used_b = _pair_clauses(rev_a, b_all)
    rows = [_clause_row(ca, b_all[match_a[i]] if i in match_a else None) for i, ca in enumerate(rev_a["cards"])]
    for j, (cb, neg) in enumerate(b_all):
        if j not in used_b and not neg:
            rows.append({"type": cb["type"], "type_label": cb["type_label"], "change": "added", "a": None, "b": _side(cb), "check_changes": [],
                         "detail": f"{cb['type_label']} (page {cb['page']}) is new in version B."})
    text_changes = _text_changes(doc_a, doc_b)
    summary = {k: sum(1 for r in rows if r["change"] == k) for k in ("removed", "added", "changed", "reworded", "unchanged")}
    return {"clauses": rows, "text_changes": text_changes, "summary": summary}


def _q(v: str | None) -> str:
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
    if review_data.get("missing_sections"):
        lines += [f"**Sections not given:** {', '.join(m['section'] for m in review_data['missing_sections'])}. Paste them and run again before relying on this list.", ""]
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
        lines.append("## Missing pages, sections and attachments")
        lines.append("")
        for q in extra:
            n += 1
            lines.append(f"- [ ] Q{n}. {q['question']}")
        lines.append("")
    return "\n".join(lines)


def billing(page_count: int) -> dict:
    units = max(1, math.ceil(page_count / PAGES_PER_DOCUMENT_UNIT)) if page_count else 1
    return {"unit": f"one document up to {PAGES_PER_DOCUMENT_UNIT} pages",
            "pages": page_count, "units": units,
            "over_limit": page_count > PAGES_PER_DOCUMENT_UNIT,
            "note": f"This document has {page_count} pages, so it counts as {units} documents of up to {PAGES_PER_DOCUMENT_UNIT} pages." if page_count > PAGES_PER_DOCUMENT_UNIT else ""}


def ics_event(uid: str, summary: str, due: str, remind_on: str, description: str) -> str:
    """A minimal iCalendar file (RFC 5545) with an all-day event on the reminder day and an alarm."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    r = date.fromisoformat(remind_on)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//counter//fineprint//EN", "CALSCALE:GREGORIAN", "BEGIN:VEVENT",
             f"UID:{uid}@fineprint.counter.local", f"DTSTAMP:{r.strftime('%Y%m%d')}T000000Z",
             f"DTSTART;VALUE=DATE:{r.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{(r + timedelta(days=1)).strftime('%Y%m%d')}",
             f"SUMMARY:{esc(summary)}", f"DESCRIPTION:{esc(description + ' Send the notice by ' + due + '.')}",
             "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{esc(summary)}", "TRIGGER:PT9H", "END:VALARM", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"
