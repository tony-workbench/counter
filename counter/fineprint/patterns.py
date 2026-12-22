"""The words Fine Print's clause rules look for: clause types, their labels and checks, and every pattern.

Data only. `rules.py` detects clauses with these, `values.py` reads amounts and periods with them, and `cards.py`
labels what was found.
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

# What else to check after reading each clause type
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
        r"\b(?:fees?|prices?|pricing|rates?|charges?|rent|dues)\s+(?:are|is|may|will|shall|can)\s+(?:not\s+)?(?:be\s+)?(?:subject\s+to\s+change|change[sd]?|increase[sd]?|adjusted|revised|go\s+up|raised)",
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
# the exception is the real term, so the sentence is a flag to verify, never a plain "does not apply".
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
