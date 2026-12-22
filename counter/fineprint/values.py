"""Value parsing for Fine Print: amounts, periods, formulas and the checks of each clause type.

Pure functions. Everything is read from the original sentence, then from its paragraph for fields the sentence lacks,
never from a model proposal; a number that allows more than one reading is listed as an ambiguity.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .patterns import (I, WORDNUM, PERIOD_RE, MONEY_RE, WRITTEN_MONEY_RE, SUFFIX_MONEY_RE, WORDS_MONEY_RE, PERCENT_RE, FORMULA_RE, CAP_RE,
                       WHICHEVER_RE, METHOD_RE, RECIPIENT_RE, DATA_TYPES, RECIPIENTS, REF_DOC_RE, WHO_RE, EXCLUSION_RE, OPT_OUT_RE, CHOICE_RE,
                       EXCEPTION_WINDOW_RE, ANCHOR_RE)


def word_number(s: str) -> Optional[float]:
    """'thirty' -> 30, 'forty-five' -> 45, 'one hundred fifty' -> 150; None if not a number."""
    s = s.lower().replace("-", " ").replace(" and ", " ").strip()
    if s in ("half a", "one half"):
        return 0.5
    total, cur = 0, 0
    for w in s.split():
        if w not in WORDNUM and w != "thousand":
            return None
        v = WORDNUM.get(w, 0)
        if w == "hundred":
            cur = max(cur, 1) * 100
        elif w == "thousand":
            total += cur * 1000
            cur = 0
        else:
            cur += v
    return total + cur


def _minor(num: str, dec: str | None) -> int:
    whole = int(num.replace(",", ""))
    cents = 0
    if dec:
        d = dec[1:]
        cents = int(d) * (10 if len(d) == 1 else 1)
    return whole * 100 + cents


def parse_money(s: str, base: int) -> list:
    out = []
    written_spans = []
    for m in WRITTEN_MONEY_RE.finditer(s):
        wv = word_number(m.group("words"))
        dv = _minor(m.group("num"), m.group("dec"))
        readings = sorted({dv} | ({int(wv * 100)} if wv is not None else set()))
        out.append({"minor": dv, "currency": "USD", "text": m.group(0), "range": [base + m.start(), base + m.end()],
                    "readings": readings, "ambiguous": len(readings) > 1,
                    "why": "the amount in words and in digits differ" if len(readings) > 1 else ""})
        written_spans.append((m.start(), m.end()))
    for m in MONEY_RE.finditer(s):
        if any(a <= m.start() < b for a, b in written_spans):
            continue
        readings = [_minor(m.group("num"), m.group("dec"))]
        why = ""
        if m.group("bad"):
            alt = _minor(m.group("num") + m.group("bad").replace(",", ""), None)
            alt2 = _minor(m.group("num"), "." + m.group("bad")[1:])
            readings = sorted({alt, alt2})
            why = "the comma in the amount allows two readings"
        out.append({"minor": readings[0] if len(readings) == 1 else None, "currency": "USD", "text": m.group(0),
                    "range": [base + m.start(), base + m.end()], "readings": readings, "ambiguous": len(readings) > 1, "why": why})
    taken = [tuple(x["range"]) for x in out]
    for m in SUFFIX_MONEY_RE.finditer(s):
        a, b = base + m.start(), base + m.end()
        if any(x < b and a < y for x, y in taken):
            continue
        out.append({"minor": _minor(m.group("num"), m.group("dec")), "currency": "USD", "text": m.group(0), "range": [a, b],
                    "readings": [_minor(m.group("num"), m.group("dec"))], "ambiguous": False, "why": ""})
        taken.append((a, b))
    for m in WORDS_MONEY_RE.finditer(s):
        a, b = base + m.start(), base + m.end()
        if any(x < b and a < y for x, y in taken):
            continue
        wv = word_number(m.group("words").strip(" -"))
        if not wv:
            continue
        # written only in words: read it, but ask to verify the figure (no digits to check it against)
        out.append({"minor": None, "currency": "USD", "text": m.group(0).strip(), "range": [a, b], "readings": [int(wv * 100)],
                    "ambiguous": True, "why": "the amount is written only in words; check the figure"})
        taken.append((a, b))
    return sorted(out, key=lambda x: x["range"][0])


def _period_readings(m: re.Match) -> Optional[list]:
    """The numbers one period match can mean, smallest first; None when its number word is not a number."""
    w = m.group("w") or m.group("w2")
    if m.group("w") and m.group("d1"):
        wv = word_number(m.group("w"))
        return sorted({int(m.group("d1"))} | ({wv} if wv is not None else set()))
    if m.group("d2"):
        return [int(m.group("d2"))]
    if w:
        wv = word_number(w)
        return None if wv is None else [wv]
    return []


def _period_anchor(am: Optional[re.Match]) -> tuple[Optional[str], Optional[str]]:
    """(direction, anchor) from the words that follow a period."""
    if not am:
        return None, None
    if am.group("anchor"):
        return "before", am.group("anchor").strip().lower()
    if am.group("after"):
        return "after", am.group("after").strip().lower()
    if am.group("notice"):
        return "notice", "notice"
    return None, None


def parse_periods(s: str, base: int) -> list:
    out = []
    for m in PERIOD_RE.finditer(s):
        unit = m.group("unit").lower()
        qual = (m.group("qual") or "").lower() or None
        readings = _period_readings(m)
        if readings is None:
            continue
        tail = s[m.end():m.end() + 70].lstrip("'\u2019")
        am = ANCHOR_RE.match(tail)
        direction, anchor = _period_anchor(am)
        lead = s[max(0, m.start() - 40):m.start()].lower()
        if re.search(r"(?:within|in)\s*$", lead):
            direction = direction or "within"
        if re.search(r"(?:notice\s+of|notice\s+at\s+least|at\s+least)\s*$", lead) and direction is None:
            direction = "notice"
        rng = [base + m.start(), base + m.end()]
        if am and am.group(0).strip():
            rng_full = [base + m.start(), base + m.end() + len(am.group(0).rstrip())]
        else:
            rng_full = rng
        out.append({"value": readings[0] if len(readings) == 1 else None, "readings": readings, "unit": unit,
                    "qualifier": qual, "direction": direction, "anchor": anchor, "text": s[m.start():m.end()],
                    "phrase": s[m.start():rng_full[1] - base], "range": rng, "ambiguous": len(readings) > 1,
                    "why": "the number in words and in digits differ" if len(readings) > 1 else "",
                    "at_least": bool(re.search(r"at\s+least\s*$|no\s+(?:fewer|less)\s+than\s*$|minimum\s+of\s*$", lead))})
    return out


def parse_formulas(s: str, base: int) -> list:
    out = []
    for m in FORMULA_RE.finditer(s):
        out.append({"text": m.group(0), "range": [base + m.start(), base + m.end()], "kind": "formula"})
    for m in PERCENT_RE.finditer(s):
        out.append({"text": m.group(0).strip(), "range": [base + m.start(), base + m.start() + len(m.group(0).rstrip())], "kind": "percent",
                    "percent": m.group("n")})
    return out


def _find_label(patterns: list[tuple[str, str]], s: str) -> list[str]:
    return [lbl for lbl, pat in patterns if re.search(pat, s, I)]


def _terms_found(vocab: list[str], s: str) -> list[str]:
    low = s.lower()
    found = []
    for v in vocab:
        if re.search(r"\b" + re.escape(v) + r"\b", low) and not any(v in f for f in found):
            found.append(v)
    return found


def _period_view(p: dict, role: str, src: str = "sentence") -> dict:
    return {"value": p["value"], "readings": p["readings"], "unit": p["unit"], "qualifier": p["qualifier"], "text": p["phrase"],
            "range": p["range"], "anchor": p["anchor"], "direction": p["direction"], "role": role, "from": src}


@dataclass
class _Clause:
    """One clause sentence being read: its text, its paragraph, what was parsed from both, and what has been found so far."""
    sent: str
    sbase: int
    para: str
    pbase: int
    money: list
    periods: list
    formulas: list
    p_periods: list
    p_money: list
    caps: list = field(default_factory=list)
    checks: dict = field(default_factory=dict)
    ambiguities: list = field(default_factory=list)
    values: dict = field(default_factory=lambda: {"amounts": [], "periods": []})

    @property
    def cap_ranges(self) -> set:
        return {tuple(c[1]["range"]) for c in self.caps}


def _caps(r: _Clause) -> list:
    """The amount or formula that follows each "not to exceed", "up to" and the like in the sentence."""
    caps = []
    for cm in CAP_RE.finditer(r.sent):
        tail_money = [x for x in r.money if x["range"][0] - r.sbase >= cm.end() and x["range"][0] - r.sbase <= cm.end() + 4]
        tail_formula = [x for x in r.formulas if x["range"][0] - r.sbase >= cm.end() and x["range"][0] - r.sbase <= cm.end() + 6]
        if tail_money:
            caps.append(("money", tail_money[0]))
        elif tail_formula:
            caps.append(("formula", tail_formula[0]))
    return caps


def _note_two_readings(r: _Clause) -> None:
    for x in r.money:
        if x["ambiguous"]:
            r.ambiguities.append({"field": "amount", "text": x["text"], "readings": x["readings"], "why": x["why"]})
    for x in r.periods:
        if x["ambiguous"]:
            r.ambiguities.append({"field": "period", "text": x["text"], "readings": x["readings"], "why": x["why"]})


def _cycle_check(r: _Clause, ctype: str, before: list) -> None:
    sent, sbase, para, pbase = r.sent, r.sbase, r.para, r.pbase
    cyc = [p for p in r.periods if p not in before and p["direction"] not in ("within",) and re.search(r"\b(?:term|terms|period|periods|renewal|basis|membership|plan)\b", sent[p["range"][1] - sbase:p["range"][1] - sbase + 20], I)]
    if cyc:
        r.checks["cycle"] = _period_view(cyc[0], "cycle")
        r.values["periods"].append(r.checks["cycle"])
        return
    cw = re.search(r"\b(month-to-month|monthly|yearly|annual|annually|weekly)\b", sent, I)
    if cw:
        r.checks["cycle"] = {"text": cw.group(1), "range": [sbase + cw.start(1), sbase + cw.end(1)]}
    if ctype == "cancellation" and "cycle" not in r.checks:
        pc = [p for p in r.p_periods if p["direction"] not in ("before", "notice") and not p["at_least"] and re.search(r"\b(?:term|terms|renewal)\b", para[p["range"][1] - pbase:p["range"][1] - pbase + 20], I)]
        if pc:
            r.checks["cycle"] = _period_view(pc[0], "cycle", "paragraph")


def _days_ahead_check(r: _Clause, before: list, src_b: str) -> None:
    distinct = sorted({(p["value"], p["unit"]) for p in before if p["value"] is not None})
    if before:
        r.checks["days_ahead"] = _period_view(before[0], "days_ahead", src_b)
        r.values["periods"].append(r.checks["days_ahead"])
        if len(distinct) > 1:
            r.ambiguities.append({"field": "days_ahead", "text": "; ".join(p["text"] for p in before),
                                  "readings": [f"{v} {u}" for v, u in distinct], "why": "more than one notice period is stated"})


def _notice_checks(r: _Clause) -> None:
    sent, para = r.sent, r.para
    meth = _find_label(METHOD_RE, sent) or _find_label(METHOD_RE, para)
    if meth:
        r.checks["notice_method"] = {"text": ", ".join(meth), "methods": meth, "from": "sentence" if _find_label(METHOD_RE, sent) else "paragraph"}
    rm = RECIPIENT_RE.search(sent) or RECIPIENT_RE.search(para)
    if rm:
        who = rm.group("who") or rm.group("email") or rm.group("addr")
        r.checks["recipient"] = {"text": who.strip()}
    ew = EXCEPTION_WINDOW_RE.search(sent) or EXCEPTION_WINDOW_RE.search(para)
    if ew:
        r.checks["exception_window"] = {"text": ew.group(0).strip()}


def _renewal_checks(r: _Clause, ctype: str) -> None:
    """Automatic renewal and cancellation: cycle, days ahead, notice method, recipient, exception window."""
    sent, sbase = r.sent, r.sbase
    in_sentence = [p for p in r.periods if p["direction"] in ("before", "notice") or p["at_least"]]
    from_paragraph = not in_sentence and ctype == "auto_renewal"
    before = in_sentence
    if from_paragraph:
        before = [p for p in r.p_periods if (p["direction"] in ("before", "notice") or p["at_least"]) and not (sbase <= p["range"][0] < sbase + len(sent))]
    _cycle_check(r, ctype, in_sentence)
    _days_ahead_check(r, before, "paragraph" if from_paragraph else "sentence")
    _notice_checks(r)


def _fee_money(r: _Clause, ctype: str) -> list:
    """The amounts that are the fee or the deposit itself, never a cap."""
    sent, sbase, para, pbase, cap_ranges = r.sent, r.sbase, r.para, r.pbase, r.cap_ranges
    fee_money = [x for x in r.money if tuple(x["range"]) not in cap_ranges]
    if ctype != "deposit_deduction":
        return fee_money
    dep = [x for x in fee_money if re.search(r"deposit", sent[max(0, x["range"][0] - sbase - 40):x["range"][1] - sbase + 30], I)]
    fee_money = dep or fee_money
    if not fee_money:
        pm = [x for x in r.p_money if tuple(x["range"]) not in cap_ranges
              and re.search(r"deposit", para[max(0, x["range"][0] - pbase - 40):x["range"][1] - pbase + 30], I)]
        fee_money = pm[:1]
    return fee_money


def _amount_check(r: _Clause, ctype: str) -> None:
    sent, cap_ranges = r.sent, r.cap_ranges
    fee_money = _fee_money(r, ctype)
    fee_formulas = [x for x in r.formulas if tuple(x["range"]) not in cap_ranges]
    parts = [x["text"] for x in fee_money] + [x["text"] for x in fee_formulas]
    if parts:
        r.checks["amount_or_formula"] = {"text": "; ".join(parts), "amounts": [x["minor"] for x in fee_money],
                                         "formulas": [x["text"] for x in fee_formulas],
                                         "relation": "whichever" if WHICHEVER_RE.search(sent) else None}
    for x in fee_money:
        r.values["amounts"].append({"minor": x["minor"], "readings": x["readings"], "currency": x["currency"], "text": x["text"],
                                    "range": x["range"], "role": "deposit" if ctype == "deposit_deduction" else "fee"})
    distinct_amounts = sorted({x["minor"] for x in fee_money if x["minor"] is not None and ctype == "early_termination_fee"})
    alternatives = (len(distinct_amounts) > 1 or (distinct_amounts and fee_formulas)) and not WHICHEVER_RE.search(sent)
    if alternatives and ctype == "early_termination_fee":
        r.ambiguities.append({"field": "amount_or_formula", "text": "; ".join(parts), "readings": parts,
                              "why": "more than one amount or formula is stated without saying which applies"})


def _cap_check(r: _Clause) -> None:
    if not r.caps:
        return
    kind, c = r.caps[0]
    r.checks["cap"] = {"text": c["text"], "minor": c.get("minor")}
    if kind == "money":
        r.values["amounts"].append({"minor": c["minor"], "readings": c["readings"], "currency": c["currency"], "text": c["text"],
                                    "range": c["range"], "role": "cap"})


def _trigger_check(r: _Clause, ctype: str) -> None:
    sent = r.sent
    trig = re.search(r"\b(?:if|when|should|in\s+the\s+event)\b[^.;]{3,160}?(?=,|;|\.|$)", sent, I)
    if ctype == "deposit_deduction":
        dm = (re.search(r"\b(?:for|to\s+cover)\s+(?P<t>[^.;]{3,160}?)(?=[.;]|$)", sent, I)
              or re.search(r"\b(?:the\s+)?costs?\s+of\s+(?P<t>[^,.;]{3,100})", sent, I))
        if dm:
            r.checks["trigger"] = {"text": dm.group("t").strip()}
    if trig and "trigger" not in r.checks:
        r.checks["trigger"] = {"text": trig.group(0).strip()}


def _refundable_check(r: _Clause) -> None:
    para, pbase = r.para, r.pbase
    rf = re.search(r"\b(?:remaining|remainder|rest|balance)\b[^.;]{0,60}?\b(?:returned|refunded|repaid)\b[^.;]{0,80}|\bnon-?refundable\b[^.;]{0,80}|\b(?:returned|refunded)\s+within\b[^.;]{0,60}|\b(?:prorated|pro\s+rata)\b[^.;]{0,60}", para, I)
    if rf:
        r.checks["refundable_part"] = {"text": rf.group(0).strip()}
        for p in parse_periods(rf.group(0), pbase + rf.start()):
            r.values["periods"].append({"value": p["value"], "readings": p["readings"], "unit": p["unit"], "qualifier": p["qualifier"],
                                        "text": p["phrase"], "range": p["range"], "role": "refund_within", "anchor": p["anchor"], "direction": p["direction"], "from": "paragraph"})


def _fee_checks(r: _Clause, ctype: str) -> None:
    """Early termination fee and deposit deduction: amount or formula, cap, trigger, refundable part."""
    _amount_check(r, ctype)
    _cap_check(r)
    _trigger_check(r, ctype)
    _refundable_check(r)


def _data_checks(r: _Clause) -> None:
    sent, para = r.sent, r.para
    dt = _terms_found(DATA_TYPES, sent) or _terms_found(DATA_TYPES, para)
    if re.search(r"personal\s+(?:data|information)", sent, I) and "personal information" not in dt:
        dt = dt + ["personal information"]
    if dt:
        r.checks["data_types"] = {"text": ", ".join(dt), "items": dt}
    rc = _terms_found(RECIPIENTS, sent) or _terms_found(RECIPIENTS, para)
    if rc:
        r.checks["recipients"] = {"text": ", ".join(rc), "items": rc}


def _price_checks(r: _Clause) -> None:
    money = r.money
    pct = [f for f in r.formulas if f["kind"] == "percent"]
    if pct or money:
        r.checks["amount_or_limit"] = {"text": "; ".join([f["text"] for f in pct] + [m["text"] for m in money])}
    for x in money:
        r.values["amounts"].append({"minor": x["minor"], "readings": x["readings"], "currency": x["currency"], "text": x["text"], "range": x["range"], "role": "price"})


def _change_checks(r: _Clause, ctype: str) -> None:
    """Price increase and data sharing: notice period, the user's choice, then data types and recipients or the amount."""
    sent, sbase, para = r.sent, r.sbase, r.para
    np_ = [p for p in r.periods if p["direction"] in ("notice", "before", "within") or re.search(r"notice", sent[p["range"][1] - sbase:p["range"][1] - sbase + 30], I)]
    np_.sort(key=lambda p: (p["direction"] != "notice", p["text"].split()[0].lower() in ("a", "an")))
    if np_:
        r.checks["notice_period"] = _period_view(np_[0], "notice_period")
        r.values["periods"].append(r.checks["notice_period"])
    elif re.search(r"\bwithout\s+(?:prior\s+)?notice\b|\bat\s+any\s+time\b", sent, I):
        r.checks["notice_period"] = {"text": re.search(r"\bwithout\s+(?:prior\s+)?notice\b|\bat\s+any\s+time\b", sent, I).group(0), "value": 0}
    ch = CHOICE_RE.search(sent) or CHOICE_RE.search(para)
    if ch:
        r.checks["user_choice"] = {"text": ch.group(0).strip()}
    if ctype == "data_sharing":
        _data_checks(r)
    else:
        _price_checks(r)


def _who_covered(ctype: str, sent: str) -> list:
    whos = []
    if ctype == "liability_waiver":
        for rx in (r"\b[Ii]n\s+no\s+event\s+(?:will|shall)\s+(?P<who>[A-Z][\w&.\-]*(?:\s+[A-Z][\w&.\-]*){0,3})\s+be\s+(?:held\s+)?(?:liable|responsible)",
                   r"(?P<who>\b[A-Z][\w&.\-]*(?:\s+[A-Z][\w&.\-]*){0,3})\s+(?:is|are|will|shall)\s+not\s+(?:be\s+)?(?:held\s+)?(?:liable|responsible)",
                   r"\brelease\w*\s+(?P<who>[A-Z][\w&.\-]*(?:\s+[A-Z][\w&.\-]*){0,3}(?:\s+and\s+its\s+\w+)?)"):
            m = re.search(rx, sent)
            if m:
                whos.append(m.group("who"))
    if not whos:
        whos = [m.group("who") for m in WHO_RE.finditer(sent)]
    return whos


def _who_check(r: _Clause, ctype: str) -> None:
    whos = _who_covered(ctype, r.sent)
    if whos:
        uniq = []
        pron = {"we": 'the provider ("we")', "us": 'the provider ("us")', "the company": "the company"}
        whos = [pron.get(w.strip().lower(), w) for w in whos]
        for w in whos:
            if w.lower() not in [u.lower() for u in uniq]:
                uniq.append(w)
        r.checks["who_covered"] = {"text": ", ".join(uniq[:4])}


def _opt_out_check(r: _Clause) -> None:
    sent, sbase, para, pbase = r.sent, r.sbase, r.para, r.pbase
    oo = OPT_OUT_RE.search(sent) or OPT_OUT_RE.search(para)
    if oo:
        r.checks["opt_out"] = {"text": oo.group(0).strip()}
        for p in parse_periods(oo.group(0), (sbase if OPT_OUT_RE.search(sent) else pbase) + oo.start()):
            r.values["periods"].append({"value": p["value"], "readings": p["readings"], "unit": p["unit"], "qualifier": p["qualifier"],
                                        "text": p["phrase"], "range": p["range"], "role": "opt_out_within", "anchor": p["anchor"], "direction": p["direction"]})


def _waiver_checks(r: _Clause, ctype: str) -> None:
    """Arbitration and liability waivers: who is covered, exclusions, opt-out, referenced documents."""
    sent, para = r.sent, r.para
    _who_check(r, ctype)
    ex = EXCLUSION_RE.search(sent) or EXCLUSION_RE.search(para)
    if ex:
        r.checks["exclusions"] = {"text": ex.group(0).strip()}
    _opt_out_check(r)
    refs = sorted({m.group(0) for m in REF_DOC_RE.finditer(sent)} | {m.group(0) for m in REF_DOC_RE.finditer(para)})
    if refs:
        r.checks["referenced_documents"] = {"text": ", ".join(refs), "items": refs}
    for x in r.money:
        r.values["amounts"].append({"minor": x["minor"], "readings": x["readings"], "currency": x["currency"], "text": x["text"], "range": x["range"], "role": "limit"})


def _keep_mentioned(r: _Clause) -> None:
    """Every other amount and period stated in the sentence is kept too, read from the original words."""
    values = r.values
    seen_p = {tuple(v["range"]) for v in values["periods"]}
    for p in r.periods:
        if tuple(p["range"]) not in seen_p:
            values["periods"].append({"value": p["value"], "readings": p["readings"], "unit": p["unit"], "qualifier": p["qualifier"],
                                      "text": p["phrase"], "range": p["range"], "role": "mentioned", "anchor": p["anchor"], "direction": p["direction"]})
    seen_m = {tuple(v["range"]) for v in values["amounts"]}
    for x in r.money:
        if tuple(x["range"]) not in seen_m:
            values["amounts"].append({"minor": x["minor"], "readings": x["readings"], "currency": x["currency"], "text": x["text"],
                                      "range": x["range"], "role": "mentioned"})


def parse_values(ctype: str, sent: str, sbase: int, para: str, pbase: int) -> dict:
    """Checks and values for one clause, read from its sentence, then its paragraph for fields the sentence lacks."""
    r = _Clause(sent, sbase, para, pbase, money=parse_money(sent, sbase), periods=parse_periods(sent, sbase),
                formulas=parse_formulas(sent, sbase), p_periods=parse_periods(para, pbase), p_money=parse_money(para, pbase))
    r.caps = _caps(r)
    _note_two_readings(r)
    if ctype in ("auto_renewal", "cancellation"):
        _renewal_checks(r, ctype)
    elif ctype in ("early_termination_fee", "deposit_deduction"):
        _fee_checks(r, ctype)
    elif ctype in ("price_increase", "data_sharing"):
        _change_checks(r, ctype)
    else:
        _waiver_checks(r, ctype)
    _keep_mentioned(r)
    return {"checks": r.checks, "values": r.values, "ambiguities": r.ambiguities}
