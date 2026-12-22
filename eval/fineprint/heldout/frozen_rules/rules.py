"""Deterministic clause rules for Fine Print (plan p.4): detection, negation, value parsing and cards.

Pure functions. Everything here reads the original sentence: amounts, periods and units are parsed from
the text itself, never from a model proposal, and a sentence that allows more than one reading is routed
to "to verify" (P4.6). The rules only flag clauses to check; they never judge whether a contract is valid.
"""
from __future__ import annotations

import re

CLAUSE_TYPES = ("auto_renewal", "cancellation", "early_termination_fee", "deposit_deduction",
                "price_increase", "data_sharing", "arbitration_waiver", "liability_waiver")

TYPE_LABELS = {
    "auto_renewal": "Automatic renewal",
    "cancellation": "Cancellation requirement",
    "early_termination_fee": "Early termination fee",
    "deposit_deduction": "Deposit deduction",
    "price_increase": "Unilateral price increase",
    "data_sharing": "Data sharing or sale",
    "arbitration_waiver": "Arbitration or class-action waiver",
    "liability_waiver": "Liability waiver",
}

# What else to check after reading each clause type (P4.3)
CHECKS = {
    "auto_renewal": ("cycle", "notice_method", "recipient", "days_ahead", "exception_window"),
    "cancellation": ("cycle", "notice_method", "recipient", "days_ahead", "exception_window"),
    "early_termination_fee": ("amount_or_formula", "trigger", "cap", "refundable_part"),
    "deposit_deduction": ("amount_or_formula", "trigger", "cap", "refundable_part"),
    "price_increase": ("notice_period", "user_choice", "data_types", "recipients"),
    "data_sharing": ("notice_period", "user_choice", "data_types", "recipients"),
    "arbitration_waiver": ("who_covered", "exclusions", "opt_out", "referenced_documents"),
    "liability_waiver": ("who_covered", "exclusions", "opt_out", "referenced_documents"),
}
CHECK_LABELS = {
    "cycle": "Cycle", "notice_method": "Notice method", "recipient": "Send notice to", "days_ahead": "Days ahead",
    "exception_window": "Exception window", "amount_or_formula": "Amount or formula", "trigger": "Trigger", "cap": "Cap",
    "refundable_part": "Refundable part", "notice_period": "Notice period", "user_choice": "Your choice",
    "data_types": "Data types", "recipients": "Recipients", "who_covered": "Who it covers", "exclusions": "Exclusions",
    "opt_out": "Opt-out", "referenced_documents": "Referenced documents",
}

I = re.I
DETECT = {
    "auto_renewal": [
        r"\bauto(?:matic(?:ally)?)?[- ]?renew", r"\brenew(?:s|ed|al)?\s+automatically",
        r"\b(?:will|shall)\s+(?:then\s+)?(?:continue|renew|extend)\s+(?:on\s+a\s+)?(?:for\s+)?(?:successive|additional|further|another|consecutive)",
        r"\b(?:renews?|extends?|is\s+extended)\s+for\s+(?:successive|additional|further|another|consecutive)",
        r"\b(?:continues?|rolls?\s+over|converts?)\s+(?:on\s+)?(?:to\s+)?a\s+(?:month-to-month|monthly|yearly|annual)\s+(?:basis|term|plan|membership)",
        r"\bevergreen\b",
        r"\bunless\s+(?:either\s+party|you|one\s+party|a\s+party)\s+(?:gives?|provides?|sends?)\s+(?:written\s+)?notice\s+of\s+non-?renewal",
    ],
    "cancellation": None,  # two-part test below
    "early_termination_fee": [
        r"\b(?:early\s+)?(?:termination|cancell?ation|exit|break|buy-?out)\s+(?:fee|charge|penalty|payment)",
        r"\b(?:cancel|terminat|end)\w*\b.{0,100}?\b(?:before|prior\s+to|during)\s+(?:the\s+)?(?:end|expiration|expiry|completion)\s+of\s+(?:the|your|this)\s+(?:initial\s+|minimum\s+|current\s+|committed\s+)?(?:term|commitment|contract|period)\b.{0,140}?\b(?:pay|owe|charged?|fee|balance)",
        r"\bpay\s+(?:the\s+|all\s+)?(?:remaining|outstanding|unpaid)\s+(?:balance|months|monthly|payments|fees|dues)",
        r"\bliquidated\s+damages",
    ],
    "deposit_deduction": None,  # two-part test below
    "price_increase": [
        r"\b(?:increase|raise|change|adjust|modify|revise|update)\w*\s+(?:the\s+|our\s+|your\s+|its\s+|any\s+|these\s+)?(?:monthly\s+|annual\s+|membership\s+|service\s+|subscription\s+|plan\s+)?(?:fees?|prices?|pricing|rates?|charges?|rent|dues)\b",
        r"\b(?:fees?|prices?|pricing|rates?|charges?|rent|dues)\s+(?:are|is|may|will|shall|can)\s+(?:be\s+)?(?:subject\s+to\s+change|change[sd]?|increase[sd]?|adjusted|revised|go\s+up|raised)",
        r"\bprice\s+(?:increase|change|adjustment)s?\b",
    ],
    "data_sharing": [
        r"\b(?:sell|share|disclose|transfer|rent|trade|license|provide|make\s+available)\w*\b.{0,90}?\b(?:personal\s+(?:data|information)|your\s+(?:data|information|details|contact\s+(?:information|details)|email\s+address)|customer\s+(?:data|information)|member\s+(?:data|information)|usage\s+data|check-in\s+data|attendance\s+data)",
        r"\b(?:personal\s+(?:data|information)|your\s+(?:data|information|details))\b.{0,90}?\b(?:sold|shared|disclosed|transferred|rented|licensed)\b",
    ],
    "arbitration_waiver": [
        r"\barbitrat\w*", r"\bclass[- ]action", r"\bclass,?\s+collective,?\s+(?:or|and)\s+representative",
        r"\bwaive\w*\s+(?:\w+\s+){0,4}(?:right\s+to\s+)?(?:a\s+)?(?:jury\s+trial|trial\s+by\s+jury|class\b)",
    ],
    "liability_waiver": [
        r"\b(?:is|are|will|shall)\s+not\s+(?:be\s+)?(?:held\s+)?(?:liable|responsible)\b",
        r"\bnot\s+(?:be\s+)?(?:held\s+)?(?:liable|responsible)\s+for\b",
        r"\bin\s+no\s+event\b.{0,100}\bliable",
        r"\b(?:waive|release|discharge)\w*\s+(?:[\w'’&.-]+\s+){0,10}(?:claims?|liabilit\w*|rights?\s+to\s+sue)",
        r"\bhold\s+(?:\w+\s+){0,3}harmless", r"\bassume\w*\s+(?:all\s+)?(?:the\s+)?risks?\b",
        r"\blimitation\s+of\s+liability", r"\b(?:total|aggregate|maximum|entire)\s+liability\b.{0,80}\b(?:not\s+exceed|limited\s+to|will\s+not\s+exceed)",
        r"\bwithout\s+(?:any\s+)?liability\b",
    ],
}
_CANCEL_WORD = r"\b(?:cancel\w*|terminat\w*|non-?renewal|opt\s+out\s+of\s+(?:the\s+)?renewal|stop\s+(?:the\s+)?(?:automatic\s+)?renewal|end\s+(?:your|this|the)\s+(?:membership|agreement|subscription|plan|lease|service))\b"
_CANCEL_HOW = r"\b(?:notice|notify|in\s+writing|written|days?\s+(?:before|prior)|in\s+advance|by\s+(?:certified\s+)?mail|e-?mail|in\s+person)\b"
_DEPOSIT = r"\b(?:security\s+|damage\s+|equipment\s+|membership\s+)?deposit\b"
_DEDUCT = r"\b(?:deduct\w*|withh[oe]ld\w*|retain\w*|keep\s+(?:all\s+or\s+)?(?:part|some|any|the)|forfeit\w*|apply\s+(?:the|all\s+or\s+part\s+of\s+the|any\s+part\s+of\s+the)\s+(?:security\s+)?deposit|charge[sd]?\s+against|use\s+(?:the|your)\s+deposit)"

NEGATE = {
    "auto_renewal": r"\b(?:will|shall|does|do|is|are)\s+not\s+(?:be\s+)?(?:automatically\s+)?(?:renew|extend)|\bno\s+automatic\s+renewal|\bnot\s+(?:be\s+)?(?:automatically\s+)?renewed|\bwithout\s+(?:any\s+)?automatic\s+renewal|\bdoes\s+not\s+auto-?renew|\bnever\s+(?:auto(?:matically)?-?\s*)?renews?|\bwill\s+not\s+roll\s+over",
    "early_termination_fee": r"\bno\s+(?:early\s+)?(?:termination|cancell?ation|exit)\s+(?:fee|charge|penalty)|\bwithout\s+(?:any\s+)?(?:early\s+termination|cancell?ation|termination|exit)\s+(?:fee|charge|penalty)|\b(?:will|shall)\s+not\s+(?:be\s+)?charge[sd]?\s+(?:you\s+)?(?:a|an|any)\s+(?:early\s+)?(?:termination|cancell?ation)|\bfree\s+of\s+(?:any\s+)?(?:termination|cancell?ation)\s+(?:fees?|charges?)",
    "deposit_deduction": r"\bwithout\s+(?:any\s+)?deductions?\b|\bno\s+deductions?\s+(?:will|shall|may|are)\b|\bwill\s+not\s+(?:deduct|withhold|retain)|\bno\s+(?:security\s+)?deposit\s+is\s+(?:required|collected|taken)",
    "price_increase": r"\b(?:(?:will|shall)\s+not|cannot|can\s+not|may\s+not)\s+(?:be\s+)?(?:increase|change|raise|adjust)\w*|\bfixed\s+for\s+the\s+(?:entire|whole|full|initial)\s+term|\bno\s+price\s+(?:increases?|changes?)|\bprice\s+lock",
    "data_sharing": r"\b(?:do|does|will|shall)\s+not\s+(?:sell|share|rent|disclose|trade|license)|\bnever\s+(?:sell|share|rent|disclose|trade)|\bno\s+(?:personal\s+)?(?:data|information)\s+(?:is|will\s+be)\s+(?:sold|shared)|\bis\s+not\s+(?:sold|shared|disclosed)",
    "arbitration_waiver": r"\bnothing\b[^.;]{0,60}\b(?:requires?|compels?|mandates?|forces?)\s+(?:you\s+to\s+(?:use\s+)?)?(?:binding\s+)?arbitrat|\bno\s+(?:mandatory\s+)?arbitration|\b(?:not|never)\s+(?:be\s+)?(?:required|subject)\s+to\s+(?:mandatory\s+|binding\s+)?arbitrat|\bdoes\s+not\s+(?:require|include|contain)\s+(?:a\s+)?(?:mandatory\s+|binding\s+)?arbitration|\bno\s+class[- ]action\s+waiver|\bdoes\s+not\s+waive\s+(?:your\s+)?(?:right|rights)",
    "liability_waiver": r"\bnothing\s+in\s+this\s+\w+\s+(?:limits|excludes|waives|releases)|\b(?:does|shall|will)\s+not\s+(?:limit|exclude|waive|release)\s+(?:our|the\s+\w+'s|any|its|your)?\s*(?:liabilit|claims?|rights?)",
}
_DOES_NOT_APPLY = r"\b(?:does|shall|will|do)\s+not\s+apply\b"
_EXCEPTION = r"\b(?:except|unless|other\s+than|excluding|but\s+not|provided\s+that|except\s+where|in\s+that\s+case|save\s+for)\b"
# An exception that follows a negation in the same sentence ("We do not sell your data, except to our partners."):
# the exception is the real term, so the sentence is a flag to verify, never a plain "does not apply" (P4.7).
_NEG_EXCEPTION = re.compile(r"\b(?:except|unless|other\s+than|excluding|save\s+for|but\s+for|apart\s+from|with\s+the\s+exception\s+of)\b", re.I)
_SUBCLAUSE_SPLIT = re.compile(r"[;,]\s*(?:but|however|although|while|whereas|except\s+that)\b|;\s+", re.I)

ABBREV = {"e.g", "i.e", "u.s", "no", "inc", "ltd", "co", "sec", "mr", "ms", "dr", "st", "vs", "etc", "approx", "art"}

WORDNUM = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "a": 1, "an": 1, "half": 0.5,
}
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_UNITS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_WORDNUM_ALT = "|".join(sorted([f"{t}[- ]{u}" for t in _TENS for u in _UNITS] +
                               [k for k in WORDNUM if k not in ("a", "an", "half")], key=len, reverse=True))
PERIOD_RE = re.compile(
    r"(?:(?P<w>\b(?:" + _WORDNUM_ALT + r"))\s*\(\s*(?P<d1>\d{1,4})\s*\)|(?P<d2>\b\d{1,4})|(?P<w2>\b(?:" + _WORDNUM_ALT + r"|a|an)))"
    r"(?:\s*[- ]\s*|\s+)(?:(?P<qual>calendar|business|working)\s+)?(?P<unit>day|week|month|year)(?:s'|s\u2019|'s|\u2019s|s)?(?![\w])", re.I)
MONEY_RE = re.compile(r"(?P<cur>US\$|USD\s?|\$)\s?(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d{1,2})?(?P<bad>,\d{1,2}\b)?", re.I)
WRITTEN_MONEY_RE = re.compile(r"\b(?P<words>(?:(?:" + _WORDNUM_ALT + r"|and)[- ]?)+)\s+(?:US\s+)?dollars\s*\(\s*(?P<cur>US\$|USD\s?|\$)\s?(?P<num>\d[\d,]*)(?P<dec>\.\d{2})?\s*\)", re.I)
# Amounts with the currency written after the number ("250 dollars", "250 USD") or only in words ("two hundred dollars")
SUFFIX_MONEY_RE = re.compile(r"(?<![\d$.,])(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d{1,2})?\s?(?:US\s+dollars|dollars|USD)\b", re.I)
WORDS_MONEY_RE = re.compile(r"\b(?P<words>(?:(?:" + _WORDNUM_ALT + r"|and|thousand)[- ]?)+)\s+(?:US\s+)?dollars\b(?!\s*\()", re.I)
PERCENT_RE = re.compile(r"(?P<n>\d+(?:\.\d+)?)\s?(?:%|percent)(?:\s+of\s+(?P<base>(?:the\s+)?[a-z' ]{2,40}?))?(?=[,.;)]|\s+(?:per|each|for|if|when|or|and)\b|$)", re.I)
FORMULA_RE = re.compile(
    r"(?P<n>\d+|" + _WORDNUM_ALT + r"|half\s+a|one\s+half)\s*(?:\(\s*\d+\s*\)\s*)?(?:full\s+)?(?:month|months|month's|months'|monthly)\s+(?:of\s+)?(?:rent|fees?|dues|membership\s+(?:fees?|dues)|payments?|charges?|service\s+fees?|subscription\s+fees?)"
    r"|(?:the\s+|all\s+)?(?:remaining|outstanding|unpaid)\s+(?:balance|months?|monthly\s+(?:fees|payments|dues)|payments|fees|dues)(?:\s+(?:due|owed|left)\s+(?:for|under|on)\s+the\s+(?:rest|remainder|balance)\s+of\s+(?:the\s+)?(?:initial\s+)?(?:term|contract|commitment))?", re.I)
CAP_RE = re.compile(r"\b(?:not\s+(?:to\s+)?exceed(?:ing)?|up\s+to|no\s+more\s+than|a\s+maximum\s+of|maximum\s+of|capped\s+at|at\s+most|limited\s+to|will\s+not\s+exceed|shall\s+not\s+exceed|but\s+never\s+more\s+than)\s+", re.I)
WHICHEVER_RE = re.compile(r"\bwhichever\s+is\s+(?:greater|less|lower|higher|more|smaller|larger)\b", re.I)
METHOD_RE = [
    ("in writing", r"\bin\s+writing\b|\bwritten\s+(?:notice|request|letter|cancellation)\b"),
    ("by certified mail", r"\b(?:by\s+)?certified\s+(?:mail|letter)\b"),
    ("by mail", r"\b(?:by\s+(?:postal\s+)?mail|by\s+post|mailed?\s+to|send\s+a\s+letter)\b"),
    ("by email", r"\b(?:by\s+)?e-?mail\b"),
    ("in person", r"\bin\s+person\b|\bat\s+the\s+front\s+desk\b"),
    ("by phone", r"\bby\s+(?:phone|telephone|calling)\b|\bcall\s+us\b"),
    ("online", r"\bonline\b|\bthrough\s+(?:your|the)\s+(?:account|portal|app|website)\b"),
]
RECIPIENT_RE = re.compile(r"\b(?:to|addressed\s+to|with)\s+(?P<who>(?:our\s+|the\s+)?(?:Member\s+Services|Customer\s+(?:Service|Support|Care)|Billing\s+(?:Department|Team)|the\s+Landlord|Landlord|Provider|the\s+Company|Legal\s+Department|Account\s+Manager|Club\s+Manager|Property\s+Manager|[A-Z][\w&.\- ]{2,40}(?:Inc\.|LLC|Ltd\.|Services|Department|Team|Office)))"
                          r"|(?P<email>[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.example)\b|(?P<addr>\d{1,5}\s+[A-Z][\w ]{2,40}\s(?:Street|St\.|Avenue|Ave\.|Road|Rd\.|Way|Lane|Blvd\.))", re.I)
DATA_TYPES = ["name", "email address", "email", "phone number", "postal address", "home address", "address", "location",
              "precise location", "payment information", "purchase history", "usage data", "browsing history",
              "health information", "fitness data", "biometric data", "check-in data", "attendance data",
              "device identifiers", "contact information", "contact details", "date of birth", "photos"]
RECIPIENTS = ["marketing partners", "advertising partners", "advertisers", "data brokers", "affiliates", "business partners",
              "partners", "third parties", "third-party", "sponsors", "service providers", "insurers", "lenders",
              "analytics providers", "related companies"]
REF_DOC_RE = re.compile(r"\b(?:(?:Exhibit|Schedule|Appendix|Attachment|Annex|Addendum|Rider)\s+(?:[A-Z]|\d{1,2})\b|Section\s+\d+(?:\.\d+)*|(?:Consumer\s+)?Arbitration\s+Rules|AAA\b|American\s+Arbitration\s+Association|JAMS\b|Terms\s+of\s+(?:Service|Use)|Privacy\s+(?:Policy|Notice)|Member\s+Handbook|Club\s+Rules|House\s+Rules|Order\s+Form|Cover\s+Page|Service\s+Level\s+Agreement)", re.I)
WHO_RE = re.compile(r"\b(?P<who>we|us|the\s+Company|the\s+Club|the\s+Provider|Provider|the\s+Landlord|Landlord|our\s+(?:staff|employees|trainers|agents|affiliates|contractors)|its\s+(?:officers|employees|agents|affiliates)|the\s+parties|either\s+party|each\s+party|you\s+and\s+we|you\s+and\s+us|both\s+parties|the\s+Seller|Seller|Customer|you)\b", re.I)
EXCLUSION_RE = re.compile(r"\b(?:except|other\s+than|excluding|does\s+not\s+apply\s+to|shall\s+not\s+apply\s+to|but\s+not)\b[^.;]{3,160}", re.I)
OPT_OUT_RE = re.compile(r"\bopt[- ]?out\b[^.]{0,160}", re.I)
CHOICE_RE = re.compile(r"\b(?:you\s+may\s+(?:cancel|terminate|opt\s+out|object|withdraw|reject|decline|choose|end)|opt[- ]?out|unsubscribe|without\s+(?:penalty|a\s+fee|any\s+fee))\b[^.;]{0,140}", re.I)
EXCEPTION_WINDOW_RE = re.compile(r"\b(?:within\s+[^.;]{1,30}?\s+(?:of|after)\s+(?:signing|enrollment|joining|purchase|the\s+start\s+date|the\s+effective\s+date|sign-?up)|cooling[- ]off\s+period|except\s+(?:that|where|if|when)[^.;]{3,140}|unless\s+[^.;]{3,140}|does\s+not\s+apply\s+(?:to|if|when)[^.;]{3,140})", re.I)
DEFINITION_RES = [
    re.compile(r"[“\"](?P<term>[A-Z][\w\-' ]{1,40}?)[”\"]\s+(?:means|shall\s+mean|refers\s+to|is\s+defined\s+as|has\s+the\s+meaning)"),
    re.compile(r"\((?:the\s+|each\s+a\s+|each,\s+a\s+|a\s+|an\s+)?[“\"](?P<term>[A-Z][\w\-' ]{1,40}?)[”\"]\)"),
]
DATE_RE = re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}\b|\b\d{4}-\d{2}-\d{2}\b")
ATTACH_REF_RE = re.compile(r"\b(?P<kind>Exhibit|Schedule|Appendix|Attachment|Annex|Rider)\s+(?P<label>[A-Z]|\d{1,2})\b")
ADDENDUM_OVERRIDE_RE = re.compile(
    r"(?:Section|clause|paragraph)\s+(?P<a>\d+(?:\.\d+)*)\s+(?:of\s+the\s+\w+\s+)?(?:is|are|shall\s+be)\s+(?:hereby\s+)?(?:replaced|amended|deleted|superseded|modified|revised)"
    r"|(?:replaces|supersedes|amends|overrides|modifies)\s+(?:Section|clause|paragraph)\s+(?P<b>\d+(?:\.\d+)*)"
    r"|notwithstanding\s+(?:anything\s+in\s+)?(?:Section|clause|paragraph)\s+(?P<c>\d+(?:\.\d+)*)", re.I)
ANCHOR_RE = re.compile(r"^\s*(?:(?:before|prior\s+to|in\s+advance\s+of|ahead\s+of|preceding)\s+(?:the\s+(?:end\s+of\s+the\s+)?|each\s+|any\s+|your\s+|its\s+)?(?P<anchor>[A-Za-z][A-Za-z\- ]{1,40}?)(?=[,.;)]|\s+(?:by|to|in|via|and|or|if|unless|at|of\s+this)\b|$)"
                       r"|(?:after|following|from|of)\s+(?:the\s+|each\s+|any\s+|your\s+)?(?P<after>[A-Za-z][A-Za-z\- ]{1,40}?)(?=[,.;)]|\s+(?:by|to|in|via|and|or|if|unless|at)\b|$)"
                       r"|(?P<notice>notice|written\s+notice|advance\s+notice|prior\s+notice|prior\s+written\s+notice|advance\s+written\s+notice|in\s+advance\b|['’]\s*(?:prior\s+|advance\s+)?(?:written\s+)?notice))", re.I)


def word_number(s: str):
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


# ---- sentences -----------------------------------------------------------------------------------

_HEAD_LINE = re.compile(r"^[ \t]*(?:#+[ \t]*)?(?:(?:Section|SECTION|Article)[ \t]+)?\d+(?:\.\d+)*[.)]?[ \t]+[A-Z][^\n]{0,80}$|^[ \t]*(?:Exhibit|Schedule|Appendix|Attachment|Annex|Addendum|Rider|Amendment)\b[^\n]{0,60}$|^[ \t]*[A-Z][A-Z ,&\-]{3,60}$")


def sentences(text: str, a: int, b: int) -> list:
    """Exact sentence spans [(start, end)] inside text[a:b]. Abbreviations and list markers are kept together."""
    out, cur = [], a
    i = a
    seg = text[a:b]
    cands = []
    for m in re.finditer(r"[.!?;](?:[\"”)\]])?(?=\s+)", seg):
        end = a + m.end()
        nxt = re.match(r"\s+", text[end:b])
        if not nxt:
            continue
        after = end + nxt.end()
        if after >= b:
            continue
        ch = text[after]
        if not (ch.isupper() or ch.isdigit() or ch in "(\"“"):
            continue
        if re.search(r"(?:^|\n)[ \t]*(?:#+[ \t]*)?(?:(?:Section|SECTION|Article)[ \t]+)?\d+(?:\.\d+)*\.$", text[max(a, end - 30):end]):
            continue
        word = re.search(r"([A-Za-z.]+)[.!?;][\"”)\]]?$", text[max(a, end - 12):end])
        if word and text[end - 1] == "." and word.group(1).lower().rstrip(".") in ABBREV:
            continue
        if text[end - 1] == ";" and not ch.isupper():
            continue
        cands.append((end, after))
    for m in re.finditer(r"\n", seg):
        pos = a + m.start()
        line_start = text.rfind("\n", a, pos) + 1
        line_start = max(line_start, a)
        line = text[line_start:pos]
        nxt_start = pos + 1
        while nxt_start < b and text[nxt_start] in " \t\n":
            nxt_start += 1
        if nxt_start >= b:
            continue
        ch = text[nxt_start]
        if _HEAD_LINE.match(line) or (line.rstrip() and line.rstrip()[-1] in ".:!?" and (ch.isupper() or ch.isdigit() or ch in "(\"“#")):
            cands.append((pos, nxt_start))
    for end, after in sorted(set(cands)):
        if end <= cur:
            continue
        s, e = cur, end
        while s < e and text[s] in " \t\n":
            s += 1
        while e > s and text[e - 1] in " \t\n":
            e -= 1
        if e > s:
            out.append((s, e))
        cur = after
        i = after
    s, e = cur, b
    while s < e and text[s] in " \t\n":
        s += 1
    while e > s and text[e - 1] in " \t\n":
        e -= 1
    if e > s:
        out.append((s, e))
    return out


# ---- detection -----------------------------------------------------------------------------------

def _positive(ctype: str, s: str) -> bool:
    if ctype == "cancellation":
        return bool(re.search(_CANCEL_WORD, s, I) and re.search(_CANCEL_HOW, s, I))
    if ctype == "deposit_deduction":
        return bool(re.search(_DEPOSIT, s, I) and re.search(_DEDUCT, s, I))
    return any(re.search(p, s, I) for p in DETECT[ctype])


def _negated_sub(ctype: str, s: str) -> bool:
    pat = NEGATE.get(ctype)
    if pat and re.search(pat, s, I):
        return True
    if ctype in ("early_termination_fee", "deposit_deduction", "price_increase", "data_sharing", "auto_renewal"):
        m = re.search(_DOES_NOT_APPLY, s, I)
        if m and not re.search(_EXCEPTION, s[:m.start()], I):
            return True
    return False


def _negation_end(ctype: str, s: str):
    """End offset of the negating words in s, or None."""
    pat = NEGATE.get(ctype)
    m = re.search(pat, s, I) if pat else None
    if m:
        return m.end()
    if ctype in ("early_termination_fee", "deposit_deduction", "price_increase", "data_sharing", "auto_renewal"):
        m = re.search(_DOES_NOT_APPLY, s, I)
        if m and not re.search(_EXCEPTION, s[:m.start()], I):
            return m.end()
    return None


def negation_exception(ctype: str, s: str):
    """For a sentence that negates a clause and then makes an exception ("No fee applies, except that a $200 fee
    applies if ..."), the exception text from its connector to the end of the sentence; otherwise None."""
    s = re.sub(r"\s+", " ", s)
    end = _negation_end(ctype, s)
    if end is None:
        return None
    m = _NEG_EXCEPTION.search(s, end)
    if not m:
        return None
    return s[m.start():].rstrip(" .;")


def classify_sentence(s: str) -> dict:
    """{type: "positive" | "negated"} for every clause type the sentence speaks to."""
    s = re.sub(r"\s+", " ", s)
    out = {}
    subs = [x for x in _SUBCLAUSE_SPLIT.split(s) if x and x.strip()] or [s]
    for ctype in CLAUSE_TYPES:
        if not _positive(ctype, s):
            continue
        verdicts = []
        for sub in subs:
            if _positive(ctype, sub):
                verdicts.append("negated" if _negated_sub(ctype, sub) else "positive")
        if not verdicts:
            if ctype in ("cancellation", "deposit_deduction"):
                continue  # the two halves of the test sit in different parts of the sentence
            verdicts = ["negated" if _negated_sub(ctype, s) else "positive"]
        verdict = "positive" if "positive" in verdicts else "negated"
        if verdict == "negated" and negation_exception(ctype, s):
            verdict = "positive"  # the exception after the negation is the real term (P4.7); assemble marks it to verify
        out[ctype] = verdict
    return out


# ---- value parsing (from the original sentence only) ----------------------------------------------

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


def parse_periods(s: str, base: int) -> list:
    out = []
    for m in PERIOD_RE.finditer(s):
        unit = m.group("unit").lower()
        qual = (m.group("qual") or "").lower() or None
        readings = set()
        w = m.group("w") or m.group("w2")
        if m.group("w") and m.group("d1"):
            wv = word_number(m.group("w"))
            readings = {int(m.group("d1"))} | ({wv} if wv is not None else set())
        elif m.group("d2"):
            readings = {int(m.group("d2"))}
        elif w:
            wv = word_number(w)
            if wv is None:
                continue
            readings = {wv}
        readings = sorted(readings)
        tail = s[m.end():m.end() + 70].lstrip("'\u2019")
        am = ANCHOR_RE.match(tail)
        direction, anchor = None, None
        if am:
            if am.group("anchor"):
                direction, anchor = "before", am.group("anchor").strip().lower()
            elif am.group("after"):
                direction, anchor = "after", am.group("after").strip().lower()
            elif am.group("notice"):
                direction, anchor = "notice", "notice"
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


def _find_label(patterns, s: str) -> list:
    return [lbl for lbl, pat in patterns if re.search(pat, s, I)]


def _terms_found(vocab, s: str) -> list:
    low = s.lower()
    found = []
    for v in vocab:
        if re.search(r"\b" + re.escape(v) + r"\b", low) and not any(v in f for f in found):
            found.append(v)
    return found


def parse_values(ctype: str, sent: str, sbase: int, para: str, pbase: int) -> dict:
    """Checks and values for one clause, read from its sentence, then its paragraph for fields the sentence lacks."""
    money = parse_money(sent, sbase)
    periods = parse_periods(sent, sbase)
    formulas = parse_formulas(sent, sbase)
    p_periods = parse_periods(para, pbase)
    p_money = parse_money(para, pbase)
    checks, ambiguities, values = {}, [], {"amounts": [], "periods": []}
    caps = []
    for cm in CAP_RE.finditer(sent):
        tail_money = [x for x in money if x["range"][0] - sbase >= cm.end() and x["range"][0] - sbase <= cm.end() + 4]
        tail_formula = [x for x in formulas if x["range"][0] - sbase >= cm.end() and x["range"][0] - sbase <= cm.end() + 6]
        if tail_money:
            caps.append(("money", tail_money[0]))
        elif tail_formula:
            caps.append(("formula", tail_formula[0]))
    cap_ranges = {tuple(c[1]["range"]) for c in caps}
    for x in money + p_money:
        if x["ambiguous"] and x not in ambiguities:
            pass
    for x in money:
        if x["ambiguous"]:
            ambiguities.append({"field": "amount", "text": x["text"], "readings": x["readings"], "why": x["why"]})
    for x in periods:
        if x["ambiguous"]:
            ambiguities.append({"field": "period", "text": x["text"], "readings": x["readings"], "why": x["why"]})

    def period_view(p, role, src="sentence"):
        return {"value": p["value"], "readings": p["readings"], "unit": p["unit"], "qualifier": p["qualifier"], "text": p["phrase"],
                "range": p["range"], "anchor": p["anchor"], "direction": p["direction"], "role": role, "from": src}

    if ctype in ("auto_renewal", "cancellation"):
        before = [p for p in periods if p["direction"] in ("before", "notice") or p["at_least"]]
        cyc = [p for p in periods if p not in before and p["direction"] not in ("within",) and re.search(r"\b(?:term|terms|period|periods|renewal|basis|membership|plan)\b", sent[p["range"][1] - sbase:p["range"][1] - sbase + 20], I)]
        if not before and ctype == "auto_renewal":
            before = [p for p in p_periods if (p["direction"] in ("before", "notice") or p["at_least"]) and not (sbase <= p["range"][0] < sbase + len(sent))]
            src_b = "paragraph"
        else:
            src_b = "sentence"
        if not cyc:
            cw = re.search(r"\b(month-to-month|monthly|yearly|annual|annually|weekly)\b", sent, I)
            if cw:
                checks["cycle"] = {"text": cw.group(1), "range": [sbase + cw.start(1), sbase + cw.end(1)]}
            if ctype == "cancellation" and "cycle" not in checks:
                pc = [p for p in p_periods if p["direction"] not in ("before", "notice") and not p["at_least"] and re.search(r"\b(?:term|terms|renewal)\b", para[p["range"][1] - pbase:p["range"][1] - pbase + 20], I)]
                if pc:
                    checks["cycle"] = period_view(pc[0], "cycle", "paragraph")
        else:
            checks["cycle"] = period_view(cyc[0], "cycle")
            values["periods"].append(checks["cycle"])
        distinct = sorted({(p["value"], p["unit"]) for p in before if p["value"] is not None})
        if before:
            checks["days_ahead"] = period_view(before[0], "days_ahead", src_b)
            values["periods"].append(checks["days_ahead"])
            if len(distinct) > 1:
                ambiguities.append({"field": "days_ahead", "text": "; ".join(p["text"] for p in before),
                                    "readings": [f"{v} {u}" for v, u in distinct], "why": "more than one notice period is stated"})
        meth = _find_label(METHOD_RE, sent) or _find_label(METHOD_RE, para)
        if meth:
            checks["notice_method"] = {"text": ", ".join(meth), "methods": meth, "from": "sentence" if _find_label(METHOD_RE, sent) else "paragraph"}
        rm = RECIPIENT_RE.search(sent) or RECIPIENT_RE.search(para)
        if rm:
            who = rm.group("who") or rm.group("email") or rm.group("addr")
            checks["recipient"] = {"text": who.strip()}
        ew = EXCEPTION_WINDOW_RE.search(sent) or EXCEPTION_WINDOW_RE.search(para)
        if ew:
            checks["exception_window"] = {"text": ew.group(0).strip()}
    elif ctype in ("early_termination_fee", "deposit_deduction"):
        fee_money = [x for x in money if tuple(x["range"]) not in cap_ranges]
        fee_formulas = [x for x in formulas if tuple(x["range"]) not in cap_ranges]
        if ctype == "deposit_deduction":
            dep = [x for x in fee_money if re.search(r"deposit", sent[max(0, x["range"][0] - sbase - 40):x["range"][1] - sbase + 30], I)]
            fee_money = dep or fee_money
            if not fee_money:
                pm = [x for x in p_money if tuple(x["range"]) not in cap_ranges
                      and re.search(r"deposit", para[max(0, x["range"][0] - pbase - 40):x["range"][1] - pbase + 30], I)]
                fee_money = pm[:1]
        parts = [x["text"] for x in fee_money] + [x["text"] for x in fee_formulas]
        if parts:
            checks["amount_or_formula"] = {"text": "; ".join(parts), "amounts": [x["minor"] for x in fee_money],
                                           "formulas": [x["text"] for x in fee_formulas],
                                           "relation": "whichever" if WHICHEVER_RE.search(sent) else None}
        for x in fee_money:
            values["amounts"].append({"minor": x["minor"], "readings": x["readings"], "currency": x["currency"], "text": x["text"],
                                      "range": x["range"], "role": "deposit" if ctype == "deposit_deduction" else "fee"})
        distinct_amounts = sorted({x["minor"] for x in fee_money if x["minor"] is not None and ctype == "early_termination_fee"})
        alternatives = (len(distinct_amounts) > 1 or (distinct_amounts and fee_formulas)) and not WHICHEVER_RE.search(sent)
        if alternatives and ctype == "early_termination_fee":
            ambiguities.append({"field": "amount_or_formula", "text": "; ".join(parts), "readings": parts,
                                "why": "more than one amount or formula is stated without saying which applies"})
        if caps:
            kind, c = caps[0]
            checks["cap"] = {"text": c["text"], "minor": c.get("minor")}
            if kind == "money":
                values["amounts"].append({"minor": c["minor"], "readings": c["readings"], "currency": c["currency"], "text": c["text"],
                                          "range": c["range"], "role": "cap"})
        trig = re.search(r"\b(?:if|when|should|in\s+the\s+event)\b[^.;]{3,160}?(?=,|;|\.|$)", sent, I)
        if ctype == "deposit_deduction":
            dm = (re.search(r"\b(?:for|to\s+cover)\s+(?P<t>[^.;]{3,160}?)(?=[.;]|$)", sent, I)
                  or re.search(r"\b(?:the\s+)?costs?\s+of\s+(?P<t>[^,.;]{3,100})", sent, I))
            if dm:
                checks["trigger"] = {"text": dm.group("t").strip()}
        if trig and "trigger" not in checks:
            checks["trigger"] = {"text": trig.group(0).strip()}
        rf = re.search(r"\b(?:remaining|remainder|rest|balance)\b[^.;]{0,60}?\b(?:returned|refunded|repaid)\b[^.;]{0,80}|\bnon-?refundable\b[^.;]{0,80}|\b(?:returned|refunded)\s+within\b[^.;]{0,60}|\b(?:prorated|pro\s+rata)\b[^.;]{0,60}", para, I)
        if rf:
            checks["refundable_part"] = {"text": rf.group(0).strip()}
            for p in parse_periods(rf.group(0), pbase + rf.start()):
                values["periods"].append({"value": p["value"], "readings": p["readings"], "unit": p["unit"], "qualifier": p["qualifier"],
                                          "text": p["phrase"], "range": p["range"], "role": "refund_within", "anchor": p["anchor"], "direction": p["direction"], "from": "paragraph"})
    elif ctype in ("price_increase", "data_sharing"):
        np_ = [p for p in periods if p["direction"] in ("notice", "before", "within") or re.search(r"notice", sent[p["range"][1] - sbase:p["range"][1] - sbase + 30], I)]
        np_.sort(key=lambda p: (p["direction"] != "notice", p["text"].split()[0].lower() in ("a", "an")))
        if np_:
            checks["notice_period"] = period_view(np_[0], "notice_period")
            values["periods"].append(checks["notice_period"])
        elif re.search(r"\bwithout\s+(?:prior\s+)?notice\b|\bat\s+any\s+time\b", sent, I):
            checks["notice_period"] = {"text": re.search(r"\bwithout\s+(?:prior\s+)?notice\b|\bat\s+any\s+time\b", sent, I).group(0), "value": 0}
        ch = CHOICE_RE.search(sent) or CHOICE_RE.search(para)
        if ch:
            checks["user_choice"] = {"text": ch.group(0).strip()}
        if ctype == "data_sharing":
            dt = _terms_found(DATA_TYPES, sent) or _terms_found(DATA_TYPES, para)
            if re.search(r"personal\s+(?:data|information)", sent, I) and "personal information" not in dt:
                dt = dt + ["personal information"]
            if dt:
                checks["data_types"] = {"text": ", ".join(dt), "items": dt}
            rc = _terms_found(RECIPIENTS, sent) or _terms_found(RECIPIENTS, para)
            if rc:
                checks["recipients"] = {"text": ", ".join(rc), "items": rc}
        else:
            pct = [f for f in formulas if f["kind"] == "percent"]
            if pct or money:
                checks["amount_or_limit"] = {"text": "; ".join([f["text"] for f in pct] + [m["text"] for m in money])}
            for x in money:
                values["amounts"].append({"minor": x["minor"], "readings": x["readings"], "currency": x["currency"], "text": x["text"], "range": x["range"], "role": "price"})
    else:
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
        if whos:
            uniq = []
            pron = {"we": 'the provider ("we")', "us": 'the provider ("us")', "the company": "the company"}
            whos = [pron.get(w.strip().lower(), w) for w in whos]
            for w in whos:
                if w.lower() not in [u.lower() for u in uniq]:
                    uniq.append(w)
            checks["who_covered"] = {"text": ", ".join(uniq[:4])}
        ex = EXCLUSION_RE.search(sent) or EXCLUSION_RE.search(para)
        if ex:
            checks["exclusions"] = {"text": ex.group(0).strip()}
        oo = OPT_OUT_RE.search(sent) or OPT_OUT_RE.search(para)
        if oo:
            checks["opt_out"] = {"text": oo.group(0).strip()}
            for p in parse_periods(oo.group(0), (sbase if OPT_OUT_RE.search(sent) else pbase) + oo.start()):
                values["periods"].append({"value": p["value"], "readings": p["readings"], "unit": p["unit"], "qualifier": p["qualifier"],
                                          "text": p["phrase"], "range": p["range"], "role": "opt_out_within", "anchor": p["anchor"], "direction": p["direction"]})
        refs = sorted({m.group(0) for m in REF_DOC_RE.finditer(sent)} | {m.group(0) for m in REF_DOC_RE.finditer(para)})
        if refs:
            checks["referenced_documents"] = {"text": ", ".join(refs), "items": refs}
        for x in money:
            values["amounts"].append({"minor": x["minor"], "readings": x["readings"], "currency": x["currency"], "text": x["text"], "range": x["range"], "role": "limit"})
    # every other amount and period stated in the sentence is kept too, read from the original words
    seen_p = {tuple(v["range"]) for v in values["periods"]}
    for p in periods:
        if tuple(p["range"]) not in seen_p:
            values["periods"].append({"value": p["value"], "readings": p["readings"], "unit": p["unit"], "qualifier": p["qualifier"],
                                      "text": p["phrase"], "range": p["range"], "role": "mentioned", "anchor": p["anchor"], "direction": p["direction"]})
    seen_m = {tuple(v["range"]) for v in values["amounts"]}
    for x in money:
        if tuple(x["range"]) not in seen_m:
            values["amounts"].append({"minor": x["minor"], "readings": x["readings"], "currency": x["currency"], "text": x["text"],
                                      "range": x["range"], "role": "mentioned"})
    return {"checks": checks, "values": values, "ambiguities": ambiguities}


# ---- cards ---------------------------------------------------------------------------------------

def _plural(v, unit: str) -> str:
    if v is None:
        return unit + "s"
    return unit if v == 1 else unit + "s"


def _period_words(p: dict) -> str:
    if not p or p.get("value") is None:
        return ""
    q = (p.get("qualifier") + " ") if p.get("qualifier") else ""
    v = p["value"]
    vs = str(int(v)) if float(v).is_integer() else str(v)
    return f"{vs} {q}{_plural(v, p['unit'])}"


def _money_words(minor) -> str:
    if minor is None:
        return ""
    return "$" + (f"{minor // 100:,}" if minor % 100 == 0 else f"{minor / 100:,.2f}")


def make_card(ctype: str, parsed: dict, sentence: str) -> dict:
    """Plain-language card: trigger, consequence and what to ask next. Nothing else (P4.1)."""
    c = parsed["checks"]
    da = c.get("days_ahead")
    method = c.get("notice_method", {}).get("methods", [])
    method_word = "written" if "in writing" in method else (method[0].replace("by ", "").replace("in ", "") if method else "")
    # a specific way of sending (certified mail, email, ...) stated beside "in writing" stays in the card
    how = [m for m in method if m != "in writing" and m.startswith("by ")] if "in writing" in method else []
    if "by certified mail" in how and "by mail" in how:
        how.remove("by mail")
    how_words = (" " + " or ".join(how)) if how else ""
    anchor = (da or {}).get("anchor") or ""
    anchor = re.sub(r"^(?:the|each|any|your)\s+", "", anchor)
    ask, trigger, consequence, summary = [], "", "", ""
    if ctype == "cancellation":
        when = f"at least {_period_words(da)} before {anchor}" if da and da.get("value") is not None and anchor and da.get("direction") == "before" else (
            f"with {_period_words(da)} notice" if da and da.get("value") is not None else "")
        summary = "To cancel, give " + (method_word + " " if method_word else "") + "notice" + how_words + (" " + when if when else "") + "."
        trigger = "You decide to cancel or stop the renewal."
        consequence = "The clause ties cancellation to this notice; a notice sent late or in another form may not meet it."
    elif ctype == "auto_renewal":
        cyc = c.get("cycle")
        cyc_words = _period_words(cyc) if cyc and cyc.get("value") is not None else (cyc or {}).get("text", "")
        summary = "Renews automatically" + (f" for {cyc_words} at a time" if cyc_words and cyc and cyc.get("value") is not None else (f" ({cyc_words})" if cyc_words else "")) + "."
        trigger = "The current term ends and no cancellation notice was given in time."
        consequence = "The agreement continues for another term and its charges continue."
    elif ctype == "early_termination_fee":
        aof = c.get("amount_or_formula", {})
        amt = aof.get("text", "")
        cap = c.get("cap", {}).get("text")
        summary = "Ending early costs " + (amt if amt else "a fee (amount not stated in this sentence)") + (f", capped at {cap}" if cap else "") + "."
        trigger = c.get("trigger", {}).get("text") or "You end the agreement before the committed term is over."
        consequence = "A fee becomes due on top of any amount already owed."
    elif ctype == "deposit_deduction":
        amt = c.get("amount_or_formula", {}).get("text", "")
        summary = ("The deposit" + (f" ({amt})" if amt else "") + " can be reduced" + (f" for {c['trigger']['text']}" if c.get("trigger") else "")
                   + (f", up to {c['cap']['text']}" if c.get("cap") else "") + ".")
        trigger = "The agreement ends and the other side claims costs against the deposit."
        consequence = "Part or all of the deposit may not come back."
    elif ctype == "price_increase":
        npd = c.get("notice_period")
        summary = "The price can change" + (f" with {_period_words(npd)} notice" if npd and npd.get("value") else (" without stated notice" if npd and npd.get("value") == 0 else "")) + "."
        trigger = "The other side announces a new price during the term."
        consequence = "You pay the new price unless the agreement gives you a way out."
    elif ctype == "data_sharing":
        dt = c.get("data_types", {}).get("text", "your information")
        rc = c.get("recipients", {}).get("text", "others")
        verb = ("sold to" if re.search(r"\b(?:sell|sold|sale)\b", sentence, re.I) and not re.search(r"\bshar", sentence, re.I)
                else "shared with or sold to" if re.search(r"\b(?:sell|sold|sale)\b", sentence, re.I) else "shared with")
        summary = f"Your {dt.replace('your ', '')} may be {verb} {rc}."
        trigger = "You sign up or keep using the service."
        consequence = "Your information may reach the listed recipients."
    elif ctype == "arbitration_waiver":
        class_w = bool(re.search(r"class|collective|representative|jury", sentence, I))
        summary = "Disputes go to arbitration" + ("; class actions or jury trials are waived" if class_w else "") + "." if re.search(r"arbitrat", sentence, I) else "Class actions or jury trials are waived."
        trigger = "You have a dispute with the other side."
        consequence = "A court case or group claim may not be available in the usual way."
    elif ctype == "liability_waiver":
        who = c.get("who_covered", {}).get("text", "the other side")
        summary = f"Limits or waives responsibility for losses when something goes wrong (covers: {who})."
        trigger = "Something goes wrong and you suffer a loss or injury."
        consequence = "Your ability to recover the loss from the covered party may be limited."
    # what to ask next: one question for each check the text leaves open
    if ctype in ("cancellation", "auto_renewal"):
        if not c.get("days_ahead"):
            ask.append("How many days ahead must the notice be sent?")
        if not c.get("notice_method"):
            ask.append("How must the notice be sent (letter, email, online)?")
        elif "in writing" in method and "by email" not in method and not how:
            ask.append("Does email count as writing?")
        elif how and "by email" not in method:
            ask.append(f"Is any way other than {' or '.join(h[3:] for h in how)} accepted, such as email?")
        if not c.get("recipient"):
            ask.append("Who should receive the notice, and at what address?")
        if ctype == "auto_renewal" and not c.get("cycle"):
            ask.append("How long is each renewal term?")
    elif ctype == "early_termination_fee":
        if not c.get("amount_or_formula"):
            ask.append("What exactly is the fee, as an amount or a formula?")
        if not c.get("cap"):
            ask.append("Is there a cap on the fee?")
        if not c.get("refundable_part"):
            ask.append("Is the fee reduced (prorated) as the term goes on?")
        ask.append("Which situations waive the fee (for example moving or medical reasons)?")
    elif ctype == "deposit_deduction":
        if not c.get("trigger"):
            ask.append("Which costs can be deducted from the deposit?")
        if not c.get("cap"):
            ask.append("Is there a limit on deductions?")
        if not c.get("refundable_part"):
            ask.append("When is the rest of the deposit returned, and how?")
        ask.append("What receipts or photos will support a deduction?")
    elif ctype == "price_increase":
        if not c.get("notice_period") or not c["notice_period"].get("value"):
            ask.append("How much notice is given before a price change?")
        if not c.get("user_choice"):
            ask.append("Can you cancel without a fee if the price goes up?")
        ask.append("Is there a limit on how much or how often the price can change?")
    elif ctype == "data_sharing":
        if not c.get("user_choice"):
            ask.append("Can you opt out of the sharing or sale, and how?")
        if not c.get("recipients"):
            ask.append("Who exactly receives the data?")
        if not c.get("data_types"):
            ask.append("Which data is shared?")
        if not c.get("notice_period"):
            ask.append("Will you be told before new sharing starts?")
    elif ctype in ("arbitration_waiver", "liability_waiver"):
        if not c.get("opt_out"):
            ask.append("Is there a way to opt out, and by when?")
        if not c.get("exclusions"):
            ask.append("Which claims or situations are excluded?")
        if c.get("referenced_documents"):
            ask.append("Have you seen the referenced documents: " + c["referenced_documents"]["text"] + "?")
        if ctype == "liability_waiver" and not c.get("who_covered"):
            ask.append("Who exactly is covered by this waiver?")
    return {"summary": summary, "trigger": trigger, "consequence": consequence, "ask_next": ask}


# ---- document-wide helpers -----------------------------------------------------------------------

def definitions(text: str) -> dict:
    """Defined terms -> (start, end) of the defining sentence region (first definition wins)."""
    out = {}
    for rx in DEFINITION_RES:
        for m in rx.finditer(text):
            term = m.group("term").strip()
            if term not in out:
                out[term] = (m.start(), m.end())
    return out


def attachment_refs(text: str) -> list:
    return [(m.start(), m.end(), f"{m.group('kind')} {m.group('label')}") for m in ATTACH_REF_RE.finditer(text)]


def overrides(text: str, a: int, b: int) -> list:
    out = []
    for m in ADDENDUM_OVERRIDE_RE.finditer(text, a, b):
        out.append((m.start(), m.end(), m.group("a") or m.group("b") or m.group("c")))
    return out


def find_dates(s: str, base: int) -> list:
    return [{"text": m.group(0), "range": [base + m.start(), base + m.end()]} for m in DATE_RE.finditer(s)]


def is_heading(s: str) -> bool:
    """A section heading line on its own is not a clause sentence."""
    s = s.strip()
    return bool(_HEAD_LINE.match(s)) or (len(s.split()) <= 6 and s[-1:] not in ".;:!?" and "\n" not in s and s[:1].isupper() and s.istitle())
