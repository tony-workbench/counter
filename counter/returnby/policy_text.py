"""What a pasted store policy states, read sentence by sentence.

read_text(text, store) gives the return windows, the kinds of item with their own rule, what cannot be returned, the
holiday and member rules and the date the rules took effect, each with the [start, end) range of its sentence. A
sentence about returns that could not be read is listed as unread with the reason; nothing is guessed.

Pure functions: no storage, no network, no clock.
"""
from __future__ import annotations

import re
from typing import Any, Iterator

from . import dates


# ------------------------------------------------------------------ names
def norm_name(name: str | None) -> str:
    """A store name for comparing: letters and digits only, without a leading "the" or a trailing ".com"."""
    s = (name or "").lower().replace("&", " and ").strip()
    s = re.sub(r"\.(com|net|org|co|shop|store|us)\b", "", s)
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[\W_]+", "", s)


# ------------------------------------------------------------------ reading pasted text
_NUMBER = {"five": 5, "seven": 7, "ten": 10, "fourteen": 14, "fifteen": 15, "twenty": 20, "twenty-one": 21, "thirty": 30,
           "forty-five": 45, "sixty": 60, "ninety": 90}
_DAYS = re.compile(r"(?<![\d-])(?P<n>\d{1,3}|" + "|".join(sorted(_NUMBER, key=len, reverse=True)) + r")(?:\s*\(\d{1,3}\))?[\s-]*"
                   r"(?P<type>calendar|business|working)?[\s-]*(?P<unit>days?|weeks?)\b", re.I)
_OTHER_UNIT = re.compile(r"\b(\d+|one|two|three|six|twelve)[\s-]*(months?|years?)\b", re.I)
_NO_RETURN = re.compile(r"\b(?:can\s?not|can't|may not|must not|will not|won't) be (?:returned|refunded|sent back)|\bnon-?returnable|\bnot returnable|"
                        r"\b(?:are|is) not (?:eligible|accepted) for (?:a )?returns?|\bno returns?\b|\bfinal sale\b|\bsales (?:are|is) final\b|"
                        r"\b(?:do|does) not accept returns?\b|\breturns? (?:are|is) not accepted\b|\bnot (?:eligible|available) for returns?", re.I)
_RETURN = re.compile(r"\breturn(?:s|ed|ing|able)?\b|\b(?:send|ship|bring|mail)\w*\s+(?:\w+\s+){0,3}back\b|\bback to us\b|\brefund", re.I)
_PROCESSING = re.compile(r"\b(?:refunds?|credits?|money|payment)\b.{0,90}\b(?:issued?|process(?:ed|ing)?|post(?:ed)?|appear|credited|takes?|allow|"
                         r"arrives?|reach(?:es)?|go(?:es)? to|within)\b|\bprocess(?:ed|ing)?\b.{0,60}\brefunds?\b", re.I)
_PROCESS_TAIL = re.compile(r"^\s*(?:of|from|after|once|when)\s+(?:(?:we|us)\b|(?:the\s+)?(?:receiving|receipt of|getting|inspect\w*|processing)\s+"
                           r"(?:(?:the|your|a)\s+)?(?:returns?|returned|package)|inspection)", re.I)
_OTHER_TOPIC = re.compile(r"\b(?:price (?:adjust|match|protect|drop)\w*|lower price|refund the difference|own price|warrant\w+|damaged|defective|faulty|wrong item|missing item|"
                          r"cancel\w*|exchang\w*|repair\w*)\b", re.I)
_HOLIDAY = re.compile(r"\b(?:holiday|gifts?|christmas|purchased|bought|ordered|orders placed)\b", re.I)
_MEMBER = re.compile(r"\b(?P<tier>(?:[A-Z][\w'+]*\s+){0,4})(?:[Mm]embers?|[Cc]ardholders?)\b")
_EXTRA = re.compile(r"(\d{1,3})\s+(?:extra|additional|more)\s+(?:calendar\s+)?days|(?:extra|additional)\s+(\d{1,3})\s+days", re.I)
_EFFECTIVE = re.compile(r"\beffective\b(?:\s+(?:date|from|as of|on|for (?:purchases|orders)(?: made| placed)? (?:on|from)(?: or after)?))*\s*:?\s*", re.I)
_GENERIC = re.compile(r"^(?:(?:the|a|an|any|all|most|other|your|our|every|each|eligible|new|unused|unworn|unopened|undamaged|regular|full-price|"
                      r"online|standard|original|and|or)\s+)*"
                      r"(?:items?|merchandise|products?|goods|orders?|purchases?|returns?(?: (?:window|period|policy|request|requests|items?))?|"
                      r"return(?:ed)? items?|requests?|everything(?: else)?|anything(?: else)?|you|customers?|we|it|they|this|these|policy|window|period|)$", re.I)
_SUBJECT_END = re.compile(r"\s*(?::|\s[-–—]\s|\||\b(?:must|may|can(?:not|'t)?|should|have|has|are|is|need|needs|get|gets|will|do|does|"
                          r"cannot|returned|shipped|within|which|that|excluding|except|for returns)\b)", re.I)
_TRAIL_CAT = re.compile(r"\bdays?\b[^.;]*?\b(?:for|on)\s+(?P<c>[a-z][a-z ,&/'-]{2,80}?)(?=$|[.;:()]|\s+(?:from|of|after|within|if|when|and the|purchased|only|must)\b)", re.I)
_OBJECT_CAT = re.compile(r"\b(?:returns? of|return|send back|ship back|bring back)\s+(?P<c>[a-z][a-z ,&/'-]{2,60}?)(?=$|[.;:()]|\s+(?:within|in|for|from|of|after|"
                         r"if|with|to|by|up|at|back|online|and get|must|may|can|until|are|is)\b)", re.I)
_EXCEPT = re.compile(r"\b(?:except(?: for)?|excluding|other than|but not)\s+(?P<c>[^.;()]+)", re.I)
_NONE_AT_ALL = re.compile(r"\ball sales (?:are )?final\b|\bwe do not (?:accept|offer|take) (?:any )?returns?(?:\s*(?:or|and)\s+\w+)?\s*[.!]?$|"
                          r"^(?:all )?returns? (?:are|is) not accepted\s*[.!]?$|^no returns?(?: accepted)?\s*[.!]?$", re.I)
_SOLD_BY = re.compile(r"^(?:for\s+)?items?\s+(?:sold|shipped)(?:\s+and\s+(?:sold|shipped))?\s+by\s+(?P<who>[^:,]{2,60}?)\s*(?::|,|\b(?=can|may|must|are|have)\b)\s*", re.I)
_CUSTOM = re.compile(r"custom|personali[sz]ed|monogram|engraved|made[- ]to[- ]order", re.I)
_LEAD_CAT = re.compile(r"^(?:for|on)\s+(?P<c>[a-z][a-z ,&/'-]{2,80}?)(?:,|:|\s+(?:you|the|returns?|we|it)\b)", re.I)


def _sentences(text: str) -> Iterator[tuple[int, int]]:
    """(start, end) of each sentence or line, without list marks and outer spaces."""
    for line in re.finditer(r"[^\n]+", text):
        pos, raw = line.start(), line.group(0)
        cuts = [0] + [m.end() for m in re.finditer(r"[.!?;](?=\s|$)", raw)] + [len(raw)]
        for a, b in zip(cuts, cuts[1:]):
            part = raw[a:b]
            body = part.strip()
            lead = len(part) - len(part.lstrip())
            mark = re.match(r"(?:[-*•·]|\d{1,2}[.)])\s+", body)
            if mark:
                lead += mark.end()
                body = body[mark.end():]
            if body.strip(" .!?;|"):
                yield pos + a + lead, pos + a + lead + len(body)


def _days(m: re.Match[str]) -> tuple[int, str | None]:
    n = int(m.group("n")) if m.group("n").isdigit() else _NUMBER[m.group("n").lower()]
    if m.group("unit").lower().startswith("week"):
        n *= 7
    t = (m.group("type") or "").lower()
    return n, {"calendar": "calendar", "business": "business", "working": "business"}.get(t)


def _start_event(low: str, after: str) -> str | None:
    """What the days are counted from. "with a receipt" is proof of purchase, not a start."""
    for part in (after[:90], low):
        hits = []
        for ev, pat in (("delivery", r"\b(?:deliver(?:y|ed)|arriv(?:al|es|ed)|(?:of|from|after|upon) receipt\b|receipt of (?:your|the)|receiv(?:e|ed|ing)"
                                     r"(?! (?:the|your|a|by us)?\s*(?:return|refund)))"),
                        ("pickup", r"\bpick(?:ed)?[ -]?up\b"),
                        ("ship", r"\b(?:ship(?:ping|ment|ped) date|date of shipment|(?:was|is|has) shipped)\b"),
                        ("purchase", r"\b(?:purchased?|order(?:ed)? date|date of (?:your )?order|(?:of|from|after) (?:your |the |placing your )?order|buying|bought)\b")):
            m = re.search(pat, part)
            if m:
                hits.append((m.start(), ev))
        if hits:
            return min(hits)[1]
    return None


def _first_day(low: str) -> bool | None:
    if re.search(r"(?:day after|following day).{0,60}(?:deliver|receiv|receipt|purchase|order|arriv)|(?:deliver|receiv|receipt|purchase|order|arriv)\w*"
                 r".{0,40}(?:day after|following day)|day after .{0,40}day (?:1|one)\b", low):
        return False
    if re.search(r"(?:delivery|purchase|order|receipt|pickup) (?:date|day) (?:counts as|is) (?:business )?day (?:1|one)|day of (?:delivery|purchase|receipt)"
                 r" (?:counts as|is) day (?:1|one)|including the (?:day|date) of (?:delivery|purchase|receipt)", low):
        return True
    return None


def _action(low: str) -> str | None:
    if re.search(r"\b(?:must arrive|must be received|received by us|arrive (?:at|back)|reach (?:us|our)|delivered to (?:us|our))\b", low):
        return "deliver"
    if re.search(r"\b(?:ship(?:ped|ping)?|mail(?:ed)?|sent?|post(?:ed|marked)?|hand(?:ed)? to the carrier)\b(?:\s+\w+){0,4}\s+back\b|\bpostmarked\b|"
                 r"\bship (?:returns?|it|them|items?)\b|\bdropp?(?:ed)? off\b", low):
        return "ship"
    if re.search(r"\b(?:request\w*|start (?:a|your|the) return|open a return|initiate\w*|begin (?:a|your|the) return)\b", low):
        return "request"
    return None


def _names(phrase: str) -> list[str]:
    """Category names in a phrase: "Phones, tablets and laptops" -> [phones, tablets, laptops]."""
    out = []
    for p in re.split(r",|/|\b(?:and|or|including|such as|like)\b|&", phrase.lower()):
        p = re.sub(r"^\s*(?:the|any|all|our|your|most|other|items? (?:marked|sold as|in)|opened|unopened|sold|sale of)\s+", "", p.strip(" .:;-'"))
        p = re.sub(r"\s+(?:items?|products?|purchases|goods|orders|returns?|devices?)$", "", p).strip()
        if len(p) > 2 and not _GENERIC.match(p) and p not in out:
            out.append(p)
    return out[:12]


def _subject(sentence: str) -> str | None:
    """The thing a sentence is about when that is a kind of item; None when it is about items in general."""
    m = _LEAD_CAT.match(sentence) or _TRAIL_CAT.search(sentence)
    if m and not _GENERIC.match(m.group("c").strip()) and _names(m.group("c")) and \
            not re.search(r"\b(?:refund|credit|exchange|return|returns|size|reason)\b", m.group("c"), re.I):
        return m.group("c").strip()
    m = _OBJECT_CAT.search(sentence)
    if m and not _GENERIC.match(m.group("c").strip()) and not re.match(r"(?:is|are|it|them|the item|your|policy|window|period|requests?|within|shipping)\b", m.group("c"), re.I) \
            and _names(m.group("c")) and len(m.group("c").split()) <= 6:
        return m.group("c").strip()
    cut = _SUBJECT_END.search(sentence)
    head = (sentence[:cut.start()] if cut else "").strip(" ,")
    if not head or _GENERIC.match(head) or len(head.split()) > 9 or _DAYS.search(head) or \
            re.match(r"(?i)(?:return|request|start|ship|send|bring|mail|you|we|if|when|to|in|contact|please|no|our|returns?|refunds?|start)\b", head):
        return None
    return head


def _month_day(text: str, pos: int = 0) -> tuple[str | None, Any]:
    got = dates.find_date(text, pos)
    return (f"{got['month']:02d}-{got['day']:02d}", got["span"]) if got else (None, None)


def _holiday(s: str) -> dict | None:
    """"Purchased Nov 1 to Dec 24 can be returned until Jan 15" -> the three dates and how they combine."""
    a, sa = _month_day(s)
    b, sb = _month_day(s, sa[1]) if a else (None, None)
    c, sc = _month_day(s, sb[1]) if b else (None, None)
    if not (a and b and c):
        return None
    between, before_c = s[sa[1]:sb[0]].lower(), s[sb[1]:sc[0]].lower()
    if not re.search(r"\b(?:to|through|thru|and|until|till)\b|[-–]", between) or not re.search(r"\b(?:until|till|through|by|before|is|to)\b", before_c):
        return None
    low = s.lower()
    combine = "later_of" if re.search(r"whichever (?:is|comes) (?:later|last)|later of", low) else \
        ("replace" if re.search(r"\binstead of\b|replaces the (?:normal|usual|standard)", low) else "not_stated")
    return {"purchase_from": a, "purchase_to": b, "fixed_deadline": c, "combine": combine}


class _Sentence:
    """One sentence of the pasted text while it is read: where it sits, its words, and the reading it adds to."""

    def __init__(self, out: dict, text: str, a: int, b: int) -> None:
        self.out, self.text, self.a, self.b = out, text, a, b
        self.s = text[a:b]
        self.low = self.s.lower()
        self.em: re.Match[str] | None = None       # where the sentence gives a date the rules took effect
        self.fdc: bool | None = None               # whether the sentence says the start day counts as day 1

    def span(self) -> list[int]:
        return [self.a, self.b]

    def unread(self, why: str) -> None:
        self.out["unread"].append({"quote": self.text[self.a:self.b], "range": [self.a, self.b], "why": why})


def read_text(text: str, store: str = "") -> dict:
    """What the pasted policy states. Every rule carries the [start, end) range of its sentence. `store` is the store's
    own name: "items sold by <store>" is its general rule, while other sellers' items are left to those sellers."""
    out = {"windows": [], "params": {}, "categories": [], "non_returnable": [], "holiday": None, "members": [], "effective": None, "excluded": [],
           "none_at_all": None, "unread": []}
    for a, b in _sentences(text):
        _read_sentence(_Sentence(out, text, a, b), store)
    return out


def _read_sentence(st: _Sentence, store: str) -> None:
    """Add what one sentence states to the reading."""
    out = st.out
    st.em = _EFFECTIVE.search(st.s)
    if st.em and out["effective"] is None:
        _note_effective(st)
    _note_parameters(st)
    if _member_rule(st) or _holiday_rule(st) or _other_seller(st, store):
        return
    s = st.s
    found = list(_DAYS.finditer(s))
    if _NONE_AT_ALL.search(s) and not found:
        out["none_at_all"] = st.span()
        return
    head = re.split(r"(?i)\b(?:except|excluding|other than|but not)\b", s)[0]
    no = _NO_RETURN.search(head if found else s)
    late = re.search(r"\b(?:after|past|beyond|later than|older than|more than)\s*$", st.low[:found[0].start()]) if found else None
    if no and not (found and late):
        _no_return_rule(st)
        return
    if not found:
        _no_days(st)
        return
    if _not_the_window(st, found):
        return
    _window_rule(st, found[0], head)


def _note_effective(st: _Sentence) -> None:
    """The date the rules took effect, when the sentence gives one with its year."""
    got = dates.find_date(st.s, st.em.end())
    if got and got["year"] and got["span"][0] - st.em.end() <= 3:
        d, _ = dates.resolve_year(got["month"], got["day"], got["year"], None)
        if d:
            st.out["effective"] = {"value": d.isoformat(), "range": st.span()}


def _note_parameters(st: _Sentence) -> None:
    """Whether the start day counts and the kind of days, each kept from the first sentence that states it."""
    params = st.out["params"]
    st.fdc = _first_day(st.low)
    if st.fdc is not None and "first_day_counts" not in params:
        params["first_day_counts"] = {"value": st.fdc, "range": st.span()}
    dt = re.search(r"\bdays are (calendar|business) days\b|\b(calendar|business) days are\b|\ball days are (calendar|business)\b", st.low)
    if dt and "day_type" not in params:
        params["day_type"] = {"value": next(g for g in dt.groups() if g), "range": st.span()}


def _member_rule(st: _Sentence) -> bool:
    """Extra days for members; True when the sentence was one."""
    extra = _EXTRA.search(st.s)
    mem = _MEMBER.search(st.s)
    if not (extra and mem):
        return False
    tier = re.sub(r"^(?:All|Our|The|For)\s+", "", (mem.group("tier") or "").strip()) or "Member"
    stacks = True if re.search(r"\b(?:added to|on top of|also apply to|in addition to)\b", st.low) else \
        (False if re.search(r"\b(?:not|cannot) be combined\b", st.low) else None)
    st.out["members"].append({"tier": tier, "extra_days": int(extra.group(1) or extra.group(2)), "stacks": stacks, "range": st.span()})
    return True


def _holiday_rule(st: _Sentence) -> bool:
    """A holiday date rule; True when nothing else is to be read from the sentence."""
    s, out = st.s, st.out
    if not (_HOLIDAY.search(s) and dates.find_date(s) and not st.em):
        return False
    hol = _holiday(s)
    if hol and out["holiday"] is None:
        out["holiday"] = {**hol, "range": st.span()}
    elif hol is None and _RETURN.search(s):
        st.unread("a date rule that was not understood; type the holiday dates if they apply")
    return bool(hol or not _DAYS.search(s))


def _other_seller(st: _Sentence, store: str) -> bool:
    """"Items sold by X": True when X is another seller (not used); for the store itself the rest is read as its general rule."""
    sb = _SOLD_BY.match(st.s)
    if not sb:
        return False
    if norm_name(sb.group("who")) not in (norm_name(store), "us") or not norm_name(store):
        if _DAYS.search(st.s):
            st.unread("about items sold by another seller, so not used for the store's own items")
        return True
    st.s = "Items: " + st.s[sb.end():]
    st.low = st.s.lower()
    return False


def _no_return_rule(st: _Sentence) -> None:
    """A sentence that says something cannot be returned: final sale and the kinds of item it names."""
    s, low, out = st.s, st.low, st.out
    subj = _subject(s)
    m = re.search(r"\b(?:no returns? (?:on|for)|not accept returns? (?:on|of|for)|final sale\s*:|not returnable\s*:|non-?returnable(?: items?)?\s*:)\s*(?P<c>[^.;]+)", s, re.I)
    if m:
        subj = m.group("c")
    if re.search(r"\bfinal sale\b", low) and not re.search(r"\b(?:all sales|everything)\b", low):
        out["non_returnable"].append({"label": "final sale", "categories": [], "condition": None, "range": st.span()})
        if re.search(r"(?i)\b(?:marked|labell?ed|sold)\b", subj or ""):      # "clearance items marked final sale": only the marked ones
            inc = re.search(r"(?i)\b(?:including|such as)\b(.*)", subj)
            subj = inc.group(1) if inc else None
        subj = re.sub(r"(?i)\b(?:items?\s+)?(?:marked|labell?ed|sold)?\s*(?:as\s+)?final sale\b(?:\s+items?)?", "", subj or "").strip(" ,") or None
    names = _names(subj) if subj else []
    if names:
        opened = bool(re.search(r"\bopened\b", subj, re.I))
        out["non_returnable"].append({"label": ("opened " if opened else "") + ", ".join(names), "categories": names,
                                      "condition": "opened" if opened else None, "range": st.span()})
    elif not re.search(r"\bfinal sale\b", low):
        st.unread("says something cannot be returned; type the kinds of item it covers")


def _no_days(st: _Sentence) -> None:
    """A sentence with no number of days: note a return rule given as a date, or in months or years."""
    s = st.s
    if dates.find_date(s) and _RETURN.search(s) and not st.em:
        st.unread("a date rule that was not understood; type the holiday dates if they apply")
    elif _OTHER_UNIT.search(s) and _RETURN.search(s) and not _OTHER_TOPIC.search(s):
        st.unread("a window in months or years; type it as days")


def _not_the_window(st: _Sentence, found: list) -> bool:
    """True when the days in the sentence are not a return window that can be used."""
    s, low = st.s, st.low
    m0 = found[0]
    after = low[m0.end():]
    if _PROCESS_TAIL.match(after) or (_PROCESSING.search(s) and not re.match(r"\s*(?:of|from|after)\s+(?:the\s+|your\s+)?(?:deliver|receipt|purchase|order|pick)", after)
                                      and not re.search(r"\b(?:return|send|ship|bring)\w*\b[^.]*\bwithin\b", low[:m0.start() + 1] + "within")):
        return True                      # how long a refund takes
    if _OTHER_TOPIC.search(s) and not (re.search(r"\breturn", low) and not re.search(r"damaged|defective|faulty|wrong item|missing item|price|warrant|cancel", low)):
        st.unread("about damaged items, exchanges, price changes or cancelling, so not used for the return date")
        return True
    if not _RETURN.search(s) and not re.search(r"\b(?:window|eligible|from delivery|of delivery|of purchase|you have|you get)\b", low) and \
            not re.match(r"[A-Z][\w ,&/'-]{2,60}(?::|\s[-–]\s)", s):
        st.unread("a number of days that may be about something else; type it if it is the return window")
        return True
    if len({_days(m)[0] for m in found}) > 1:
        st.unread("two numbers of days in one sentence; type the one that applies")
        st.out["windows"].append({"days": None, "mixed": True, "range": st.span()})
        return True
    return False


def _window_rule(st: _Sentence, m0: re.Match[str], head: str) -> None:
    """The return window a sentence states: for the kinds of item it names, else the general one with what it leaves out."""
    s, low, out = st.s, st.low, st.out
    after = low[m0.end():]
    n, dtype = _days(m0)
    if not 1 <= n <= 730:
        return
    rule = {"days": n, "day_type": dtype, "start_event": _start_event(low, after), "first_day_counts": st.fdc, "final_action": _action(low),
            "range": st.span()}
    subj = _subject(head)
    names = _names(subj) if subj else []
    if names:
        out["categories"] += [{**rule, "category": x} for x in names]
        return
    out["windows"].append(rule)
    ex = _EXCEPT.search(s)
    if ex:
        kinds = ex.group("c")
        if re.search(r"\bfinal sale\b", kinds, re.I):
            out["non_returnable"].append({"label": "final sale", "categories": [], "condition": None, "range": st.span()})
            kinds = re.sub(r"(?i)\b(?:items? )?(?:marked )?(?:as )?final sale(?: items?)?\b", "", kinds)
        out["excluded"] += [x for x in _names(kinds) if x not in out["excluded"]]
