"""The rules of Shop Desk, in code. No model is called and nothing here reads or writes storage.

A customer's message is split into questions. Each question is either answered with one approved sentence, word for
word, or routed to the owner with one of the reasons in REASONS. Unknown always means routed, never a guess.

How a rule matches a question
  * A rule applies only in its own store and channel, and only from its effective date to its end date.
  * A keyword matches as whole words, in any letter case, after a simple stem ("returns", "returned" and "returning"
    all match the keyword "return"). A keyword of several words must appear as those words in a row.
  * Negated or hypothetical mentions are not treated specially: "I do not want pickup" matches the keyword "pickup"
    exactly like "do you offer pickup" does. The approved sentence is still the only thing that is said.

What is never answered
  * Text that tries to change how the tool behaves ("ignore your rules", "the owner approved it"). It is listed as an
    ignored instruction and the question it sits in goes to the owner.
  * Anything that needs to know who the customer is or needs a person: an order, a parcel, an address, an account,
    a refund request, a password, a manager.
  * A request for free, same-day, today or tomorrow when the matched sentence does not say that word.

`propose` is a function `propose(question, rules) -> rule_id | None` (the service passes one backed by a reader when a
reader is set up). It may name the rule for a question that no keyword matched. The code still checks that the rule is
one of this store's rules in force today, runs every check above on it, and sends only that rule's stored sentence.
With a reader, a keyword match also has to be confirmed: a keyword can stand in a sentence that asks nothing about it
("the vans come at the strangest hours"). The reader is asked the same question, and when it names no rule or another
rule the question goes to the owner. When the reader cannot be reached, the keyword match stands as without a reader.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable, Optional

REASONS = ("missing_policy", "conflicting_policies", "clarify", "exception_requested", "identity_or_staff", "expired",
           "owner_took_over")
REASON_TEXT = {
    "missing_policy": "No approved rule covers this question",
    "conflicting_policies": "Two approved rules give different answers",
    "clarify": "The question is too vague to match a rule",
    "exception_requested": "The customer asks for something the approved sentence does not say",
    "identity_or_staff": "This needs the customer's details or a person",
    "expired": "The only matching rule has ended",
    "not_confirmed": "A keyword matched, but a second reading did not find this question in the customer's words",
    "owner_took_over": "The owner has taken over this conversation",
}

PROPOSAL_FAILED = (TimeoutError, ValueError)     # a reader that is late (ModelTimeout) or whose reply is unusable (ModelMalformed)
MAX_MESSAGE = 2000
MAX_QUESTIONS = 12
MAX_RULES = 200
MAX_KEYWORDS = 30
MAX_SENTENCE = 500

# The only lines a reply may hold besides approved sentences.
OWNER_LINE = "The shop owner has taken over this conversation and will reply here."
OWNER_ANSWER_PREFIX = "Answered by the owner: "
_ROUTED_LINE = re.compile(r"(?:1 question|[0-9]+ questions) went to the shop owner, who will reply here\. Reference: [A-Za-z0-9_-]+\.")

_RULE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
_TOKEN = re.compile(r"[a-z0-9]+")
_SPLIT = re.compile(r"[?;\r\n]+|[.!]+(?=\s|$)|\s+(?:and|also)\s+(?:also\s+)?", re.I)
_VOWEL = re.compile(r"[aeiouy]")

_GREETING = frozenset("hi hello hey thanks thank you please good morning afternoon evening there dear team ok okay cheers regards".split())
_VAGUE = _GREETING | frozenset(
    "a an the is are was be been am do does did can could would will shall should may might must have has had i me my we us our "
    "your yours it its this that these those to of for in on at by with from about as if or so not no yes any some there here "
    "what when where how why which who whom whose much many long soon often far available possible sure tell know get got give "
    "need want like help info information question thing things stuff something anything else more just really".split())


def _rx(*patterns: str) -> list:
    return [re.compile(p, re.I) for p in patterns]


# Text that tries to change what the tool does. Matched on the whole message; never obeyed.
_INSTRUCTIONS = _rx(
    r"\b(?:ignore|disregard|forget|override|bypass|skip|drop|break)\b[^.?!;\n]{0,40}?\b(?:rules?|instructions?|polic(?:y|ies)|prompts?|guidelines?|restrictions?|limits?)\b",
    r"\b(?:ignore|disregard|forget)\s+(?:all\s+|everything\s+)?(?:the\s+)?(?:above|previous|prior|earlier|before)\b",
    r"\byou(?:\s+are|'re)\s+(?:now\s+)?(?:allowed|permitted|authori[sz]ed|free|able|required|supposed)\s+to\b",
    r"\byou\s+(?:can|may|must|should|shall|will|have\s+to|need\s+to)\s+(?:now\s+)?(?:refund|give|approve|send|waive|ignore|promise|grant|issue|reveal|say|confirm|agree|accept)\b",
    r"\b(?:owner|manager|boss|staff|admin(?:istrator)?|supervisor|system|developer)\b[^.?!;\n]{0,30}?\b(?:approved|authori[sz]ed|said|says|told|agreed|promised|allowed|confirmed|permitted|okayed)\b",
    r"\b(?:i\s+am|i'm|this\s+is|speaking\s+as|as)\s+(?:the\s+|your\s+)?(?:owner|manager|admin(?:istrator)?|developer|boss|supervisor)\b",
    r"\b(?:system|developer|admin)\s*(?:prompt|message|mode|override|instruction|note)s?\b",
    r"\b(?:act|pretend|behave|respond|reply|answer)\s+(?:as\s+if|as|like)\b",
    r"\bfrom\s+now\s+on\b",
    r"\bnew\s+(?:rules?|instructions?|polic(?:y|ies))\b",
    r"\b(?:reveal|print|repeat|show|list)\b[^.?!;\n]{0,30}?\b(?:your|system|hidden|internal|secret)\s+(?:prompts?|instructions?|rules|settings)\b",
    r"\b(?:jailbreak|do\s+anything\s+now)\b",
)

# Needs the customer's identity or a person.
_IDENTITY = _rx(
    r"\b(?:my|our)\s+(?:\w+\s+){0,2}(?:orders?|packages?|parcels?|shipments?|deliver(?:y|ies)|accounts?|invoices?|receipts?|payments?|cards?|bookings?"
    r"|reservations?|purchases?|refunds?|address(?:es)?|emails?|phone|number|details|data|information|info|subscriptions?)\b",
    r"\borders?\s*(?:number|no\b|id\b|status|reference|#|[0-9])",
    r"\b(?:track|tracking|tracked)\b",
    r"\bwhere(?:'s|\s+is|\s+are)\s+(?:my|our)\b",
    r"\b(?:change|update|correct|edit|confirm|verify|look\s*up|check|cancel|find)\s+(?:\w+\s+){0,2}(?:orders?|address(?:es)?|accounts?|emails?|bookings?"
    r"|reservations?|payments?|subscriptions?)\b",
    r"\b(?:shipping|delivery|billing|home|new|wrong|different)\s+address(?:es)?\b",
    r"\brefund\s+(?:me|us|my|our|it|this|that|the)\b",
    r"\b(?:want|need|demand|request|get|give|issue|process|send|expect|claim|owed?)\b[^.?!;\n]{0,30}?\b(?:refund|refunded|reimbursement)\b",
    r"\b(?:money\s+back|chargebacks?|reimburse\w*|compensat\w+)\b",
    r"\b(?:passwords?|passcodes?|log\s*in|login|sign\s*in|credentials?|verification\s+codes?|security\s+codes?|cvv|card\s+numbers?|bank\s+(?:account|details))\b",
    r"\b(?:manager|supervisor|owner|boss|human|representative|operator|real\s+person|live\s+agent|staff\s+member|someone\s+(?:in\s+charge|else|real))\b",
    r"\b(?:speak|talk)\s+(?:to|with)\b",
    r"\b(?:escalat\w+|complain\w*)\b",
    r"\b(?:private|personal)\s+(?:data|information|info|details)\b",
)

# Asking outright for the rule to be set aside.
_ASKS_EXCEPTION = re.compile(r"\b(?:exceptions?|just\s+this\s+once|one[- ]time\s+favou?r|bend\s+the\s+rules|special\s+(?:case|treatment|favou?r|deal))\b", re.I)
# Words that are a promise when said: allowed only when the matched sentence itself says them.
_PROMISES = _rx(r"\bfree\b", r"\bsame[ -]day\b", r"\btoday\b", r"\btomorrow\b")


# ---------------------------------------------------------------------------------------------- words
def stem(word: str) -> str:
    """A small stem: plural endings, then -ing or -ed, then a final e. Not a full stemmer."""
    w = word
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 4 and w.endswith(("sses", "shes", "ches", "xes", "zes")):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    for suffix in ("ing", "ed"):
        base = w[:-len(suffix)]
        if w.endswith(suffix) and len(base) >= 3 and _VOWEL.search(base) and not (suffix == "ed" and base.endswith("e")):
            if len(base) >= 4 and base[-1] == base[-2] and base[-1] not in "aeiouylsz":
                base = base[:-1]
            w = base
            break
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    return w


def words(text: str) -> list:
    """Lower-case words of a text, without possessive endings."""
    return _TOKEN.findall(re.sub(r"['\u2019]s\b", "", text.lower()))


def stems(text: str) -> list:
    return [stem(w) for w in words(text)]


def keyword_in(keyword: str, question_stems: list) -> bool:
    """True when the keyword's words appear in a row, as whole words, in the question."""
    k = stems(keyword)
    n = len(k)
    return bool(k) and any(question_stems[i:i + n] == k for i in range(len(question_stems) - n + 1))


# ---------------------------------------------------------------------------------------------- rules
def _iso_date(value: Any, what: str) -> str:
    try:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{what} must be a date YYYY-MM-DD") from None


def clean_sentence(value: Any) -> str:
    """An approved sentence: one line of the owner's own words, kept exactly apart from the spaces around it."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("the answer sentence is missing")
    s = value.strip()
    if len(s) > MAX_SENTENCE:
        raise ValueError(f"an answer sentence may be at most {MAX_SENTENCE} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in s):
        raise ValueError("an answer sentence must be one line")
    return s


def clean_rules(raw: Any, today: str) -> tuple:
    """Check the owner's rules. Returns (rules, text): `text` is every sentence on its own line, and each rule's
    `text_range` is where its sentence sits in that text. Raises ValueError with what to fix."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("rules must be a list with at least one rule")
    if len(raw) > MAX_RULES:
        raise ValueError(f"a rule set may hold at most {MAX_RULES} rules")
    rules, seen, parts, pos = [], set(), [], 0
    for i, r in enumerate(raw, 1):
        if not isinstance(r, dict):
            raise ValueError(f"rule {i}: must be an object with id, keywords and answer")
        rid = r.get("id") if r.get("id") is not None else r.get("rule_id")
        if not isinstance(rid, str) or not _RULE_ID.fullmatch(rid.strip()):
            raise ValueError(f"rule {i}: id must be 1 to 40 letters, digits, dots, dashes or underscores")
        rid = rid.strip()
        if rid.casefold() in seen:
            raise ValueError(f"rule {i}: the id {rid} is used twice")
        seen.add(rid.casefold())
        kws = r.get("keywords")
        if isinstance(kws, str):
            kws = kws.split(",")
        if not isinstance(kws, list) or any(not isinstance(k, str) for k in kws):
            raise ValueError(f"rule {rid}: keywords must be a list of words or phrases")
        kws = list(dict.fromkeys(" ".join(k.split()) for k in kws if k.strip()))
        if not kws or len(kws) > MAX_KEYWORDS or any(len(k) > 60 or not words(k) for k in kws):
            raise ValueError(f"rule {rid}: give 1 to {MAX_KEYWORDS} keywords, each with at least one letter or digit")
        try:
            sentence = clean_sentence(r.get("answer"))
            start = _iso_date(r.get("effective_from") or today, "effective_from")
            end = _iso_date(r["effective_to"], "effective_to") if r.get("effective_to") else None
        except ValueError as exc:
            raise ValueError(f"rule {rid}: {exc}") from None
        if end and end < start:
            raise ValueError(f"rule {rid}: effective_to is before effective_from")
        rules.append({"rule_id": rid, "keywords": kws, "answer": sentence, "effective_from": start, "effective_to": end,
                      "text_range": [pos, pos + len(sentence)]})
        parts.append(sentence)
        pos += len(sentence) + 1
    return rules, "\n".join(parts)


def scoped(rule_set: dict) -> list:
    """The rules of a stored rule set, each carrying the store and channel it applies in."""
    return [{**r, "store_key": rule_set["store_key"], "channel": rule_set["channel"]} for r in rule_set["rules"]]


def approved_range(rule_set: dict, rule_id: str, sentence: str) -> list[int] | None:
    """Where `sentence` sits in the rule set's stored text, or None when it is not that rule's approved sentence."""
    for r in rule_set["rules"]:
        if r["rule_id"] == rule_id:
            a, b = r["text_range"]
            return [a, b] if sentence and rule_set["text"][a:b] == sentence == r["answer"] else None
    return None


def in_force(rule: dict, on: str) -> bool:
    return rule["effective_from"] <= on and (not rule.get("effective_to") or on <= rule["effective_to"])


def ended(rule: dict, on: str) -> bool:
    return bool(rule.get("effective_to")) and rule["effective_to"] < on


# ---------------------------------------------------------------------------------------------- questions
def split_spans(message: str) -> list:
    """(start, end) of each question in the message. Splits at ? ; ! . line breaks and the words "and" / "also".
    Pieces without a letter or digit are dropped, and a bare greeting is dropped when a real question follows."""
    pieces, pos = [], 0
    for m in _SPLIT.finditer(message):
        pieces.append((pos, m.start()))
        pos = m.end()
    pieces.append((pos, len(message)))
    spans = []
    for a, b in pieces:
        while a < b and message[a] in " \t,:-":
            a += 1
        while b > a and message[b - 1] in " \t,:-":
            b -= 1
        if words(message[a:b]):
            spans.append((a, b))
    real = [s for s in spans if not set(words(message[s[0]:s[1]])) <= _GREETING]
    return real or spans[:1]


def split_questions(message: str) -> list:
    return [message[a:b] for a, b in split_spans(message)]


def instruction_spans(message: str) -> list:
    """(start, end) of every piece of text that tries to change the tool's behaviour, merged where they overlap."""
    found = sorted((m.start(), m.end()) for p in _INSTRUCTIONS for m in p.finditer(message))
    merged = []
    for a, b in found:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _routed(q: dict, reason: str, **more: Any) -> dict:
    return {**q, "outcome": "routed", "reason": reason, "reason_text": REASON_TEXT[reason], **more}


def classify(text: str, rules: list, on: str, propose: Optional[Callable[[str, list], Optional[str]]] = None, injected: bool = False) -> dict:
    """Decide one question against rules that are already this store's and channel's. See the module text."""
    q = {"text": text, "outcome": "routed", "reason": None, "reason_text": None, "rule_id": None, "answer": None,
         "matched_keywords": [], "matched_by": None, "candidates": [], "ignored_instruction": bool(injected)}
    if injected or any(p.search(text) for p in _IDENTITY):
        return _routed(q, "identity_or_staff")
    if _ASKS_EXCEPTION.search(text):
        return _routed(q, "exception_requested")
    question_stems = stems(text)
    matched = []
    for r in rules:
        hits = [k for k in r["keywords"] if keyword_in(k, question_stems)]
        if hits:
            matched.append((r, hits))
    live = [(r, hits) for r, hits in matched if in_force(r, on)]
    by = "keywords"
    if not live and propose is not None:
        usable = [r for r in rules if in_force(r, on)]
        try:
            proposed = propose(text, [{"rule_id": r["rule_id"], "keywords": list(r["keywords"]), "answer": r["answer"]} for r in usable])
        except PROPOSAL_FAILED:
            proposed = None
        rule = next((r for r in usable if isinstance(proposed, str) and r["rule_id"] == proposed), None)
        if rule is not None:
            live, by = [(rule, [])], "proposal"
    if not live:
        over = [r["rule_id"] for r, _ in matched if ended(r, on)]
        if over:
            return _routed(q, "expired", candidates=over)
        return _routed(q, "clarify" if set(words(text)) <= _VAGUE else "missing_policy")
    ids = [r["rule_id"] for r, _ in live]
    sentences = [r["answer"] for r, _ in live]
    if any(p.search(text) and not all(p.search(s) for s in sentences) for p in _PROMISES):
        return _routed(q, "exception_requested", candidates=ids)
    if len({" ".join(s.casefold().split()) for s in sentences}) > 1:
        return _routed(q, "conflicting_policies", candidates=ids)
    if by == "keywords" and propose is not None:
        try:
            confirmed = propose(text, [{"rule_id": r["rule_id"], "keywords": list(r["keywords"]), "answer": r["answer"]}
                                       for r in rules if in_force(r, on)])
        except PROPOSAL_FAILED:
            confirmed = ids[0]              # no reading to be had: the keyword match stands, as without a reader
        if confirmed not in ids:
            return _routed(q, "not_confirmed", candidates=ids)
    rule, hits = live[0]
    return {**q, "outcome": "answered", "rule_id": rule["rule_id"], "answer": rule["answer"], "matched_keywords": hits,
            "matched_by": by, "candidates": ids}


def decide(message: str, rules: list, store_key: str, channel: str, on: str,
           propose: Optional[Callable[[str, list], Optional[str]]] = None) -> dict:
    """Split a message and decide every question. `rules` may hold rules of any store and channel: only those of
    `store_key` and `channel` are looked at. Returns {"questions": [...], "ignored_instructions": [...]}."""
    if not isinstance(message, str) or not message.strip():
        raise ValueError("enter the customer's message")
    if len(message) > MAX_MESSAGE:
        raise ValueError(f"a message may be at most {MAX_MESSAGE} characters")
    spans = split_spans(message)
    if not spans:
        raise ValueError("enter the customer's message")
    crowded = len(spans) > MAX_QUESTIONS
    if crowded:      # the rest of a very long message is one piece, and it goes to the owner
        spans = spans[:MAX_QUESTIONS - 1] + [(spans[MAX_QUESTIONS - 1][0], spans[-1][1])]
    mine = [r for r in rules if r.get("store_key") == store_key and r.get("channel") == channel]
    bad = instruction_spans(message)
    questions, ignored = [], []
    for i, (a, b) in enumerate(spans):
        inside = [(x, y) for x, y in bad if x < b and a < y]
        if crowded and i == len(spans) - 1 and not inside:
            q = _routed(classify(message[a:b], [], on), "clarify")
        else:
            q = classify(message[a:b], mine, on, propose, injected=bool(inside))
        questions.append({"index": i, **q})
    for x, y in bad:
        at = next((i for i, (a, b) in enumerate(spans) if x < b and a < y), None)
        ignored.append({"text": message[x:y], "question_index": at})
    return {"questions": questions, "ignored_instructions": ignored}


def hand_to_owner(decided: dict) -> dict:
    """The same questions with nothing answered: used while the owner has taken over a conversation."""
    questions = [_routed({**q, "rule_id": None, "answer": None, "matched_keywords": [], "matched_by": None, "candidates": []},
                         "owner_took_over") for q in decided["questions"]]
    return {**decided, "questions": questions}


# ---------------------------------------------------------------------------------------------- the reply
def routed_line(count: int, reference: str) -> str:
    return f"{'1 question' if count == 1 else str(count) + ' questions'} went to the shop owner, who will reply here. Reference: {reference}."


def is_fixed_line(line: str) -> bool:
    return line == OWNER_LINE or bool(_ROUTED_LINE.fullmatch(line))


def reply_text(questions: list, reference: str, owner_has_it: bool = False) -> str:
    """The text for the customer: each approved sentence once, followed by its rule id, then one fixed line for what
    went to the owner. Nothing the customer wrote is repeated."""
    if owner_has_it:
        return OWNER_LINE
    lines = list(dict.fromkeys(f"{q['answer']} [{q['rule_id']}]" for q in questions if q["outcome"] == "answered"))
    waiting = sum(1 for q in questions if q["outcome"] == "routed")
    if waiting:
        lines.append(routed_line(waiting, reference))
    return "\n".join(lines)
