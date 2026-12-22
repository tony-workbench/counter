"""Is a domain a look-alike of a well-known brand's real domain?

The brands and their real domains are data: data/brands.json, with the source of every domain and the day the list
was taken. A domain is a look-alike when it is not one of the brand's real domains and

  digit_swap          it spells the brand with look-alike ASCII characters ("paypa1", "amaz0n", "rnicrosoft")
  mixed_script        it spells the brand with letters of another alphabet (a Cyrillic "a" in "apple")
  letters_changed     it is one or two small edits from the brand's name ("binenae")
  brand_plus_word     it carries the brand's name inside a longer name ("amazon-deliveryhub", "natwestauth")
  brand_in_subdomain  the brand's name sits in front of someone else's domain ("chase.com.secure-login.top")
  other_ending        the brand's exact name on an ending the brand does not own ("paypal.xyz")

Limit: there is no list of popular sites here, so an honest shop whose name holds a listed brand's name
("amazonia-crafts") is flagged too. Brand names that are everyday words (COMMON_WORDS: "apple", "chase", "orange") and
names of three letters count inside a longer name only next to a bait word ("chase-alerts", "ups-redelivery").

The caller may pass domains the buyer already knows (the shop's own site); those are never look-alikes.
"""
from __future__ import annotations

import difflib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .domains import label as _label
from .domains import registrable, subdomain, to_unicode

DATA = Path(__file__).resolve().parent / "data"
SOURCE_NAME = "scamcheck_brand_domains"
MAX_AGE_DAYS = 365

# ASCII characters that pass for a letter at a glance
DIGITS = {"0": "o", "1": "l", "3": "e", "5": "s", "7": "t", "8": "b", "|": "l", "!": "i"}
# letters of other alphabets that look like a Latin letter (Cyrillic, Greek, Armenian and a few others)
FOREIGN = {"\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p", "\u0441": "c", "\u0443": "y", "\u0445": "x",
           "\u0456": "i", "\u0458": "j", "\u0501": "d", "\u0261": "g", "\u04bb": "h", "\u04cf": "l", "\u0578": "n",
           "\u057d": "u", "\u03bd": "v", "\u03bf": "o", "\u03b1": "a", "\u0131": "i", "\u217c": "l", "\u0455": "s",
           "\u0432": "b", "\u043a": "k", "\u043c": "m", "\u043d": "h", "\u0442": "t", "\u03c1": "p", "\u03c4": "t",
           "\u03b5": "e", "\u03b9": "i", "\u03ba": "k", "\u0562": "b", "\u0563": "q", "\u051b": "q", "\u051d": "w"}
CONFUSABLE = {**DIGITS, **FOREIGN}
PAIRS = [("rn", "m"), ("vv", "w"), ("cl", "d"), ("nn", "m")]
# brand names that are also everyday words: inside a longer name they count only next to a bait word
COMMON_WORDS = frozenset("apple chase prime orange ledger visa meta allegro subito outlook halifax santander kraken norton "
                         "disney robinhood telegram adobe twitter optus".split())
BAIT = ("login", "signin", "secure", "security", "verify", "verification", "support", "pay", "account", "alert", "deliver",
        "auth", "help", "service", "update", "wallet", "bank", "online", "billing", "refund", "track", "parcel", "package",
        "customer", "center", "centre", "portal", "confirm", "unlock", "recover", "claim", "reward", "bonus", "gift",
        "invoice", "fee", "toll", "access", "client", "member", "session", "official", "store", "shop", "outlet", "id")
SIMILAR = [set("aceo"), set("il1"), set("nmr"), set("uvw"), set("bdpq"), set("gq9"), set("sz5")]


@lru_cache(maxsize=1)
def listing() -> dict:
    """The packaged list: its source, snapshot date and brands."""
    doc = json.loads((DATA / "brands.json").read_text(encoding="utf-8"))
    for b in doc["brands"]:
        b["names"] = ["".join(c for c in n if unicodedata.category(c) != "Cf").strip() for n in b["names"]]
    return doc


def registration() -> dict:
    """What service.setup registers with core.controls.register_source."""
    doc = listing()
    return {"source": SOURCE_NAME, "version": doc["version"], "snapshot_at": doc["snapshot_date"] + "T00:00:00Z",
            "max_age_days": MAX_AGE_DAYS, "coverage": doc["coverage"], "permitted_use": "public_record"}


def brands() -> list[dict]:
    return listing()["brands"]


@lru_cache(maxsize=1)
def owner_of() -> dict[str, str]:
    """real domain -> brand id"""
    return {d["domain"]: b["id"] for b in brands() for d in b["domains"]}


@lru_cache(maxsize=1)
def source_of() -> dict[str, str]:
    """real domain -> where the list read it"""
    return {d["domain"]: d["source"] for b in brands() for d in b["domains"]}


@lru_cache(maxsize=1)
def _by_id() -> dict:
    return {b["id"]: b for b in brands()}


def by_id(bid: str | None) -> dict | None:
    return _by_id().get(bid or "")


def name_of(bid: str) -> str:
    b = by_id(bid)
    return b["names"][0] if b else bid


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKC", s.lower())
    return "".join(CONFUSABLE.get(c, c) for c in s)


def skeleton(s: str) -> str:
    """What a name looks like to a quick reader: look-alike characters folded, hyphens dropped."""
    s = _fold(s or "")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    for a, b in PAIRS:
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]", "", s)


def scripts(s: str) -> set[str]:
    """The alphabets of the letters in a name ('LATIN', 'CYRILLIC', 'GREEK', ...)."""
    out = set()
    for c in s:
        if c.isalpha():
            out.add((unicodedata.name(c, "UNKNOWN").split(" ") or ["UNKNOWN"])[0])
    return out


def mixed_script(host: str) -> bool:
    """True when one part of the host mixes alphabets, such as Latin letters with one Cyrillic letter."""
    return any(len(scripts(part)) > 1 for part in to_unicode(host).split("."))


def distance(a: str, b: str) -> int:
    """Edit distance counting a swap of two neighbouring letters as one edit."""
    return int(_distance(a, b, lambda x, y: 1.0, 1.0))


def looks_distance(a: str, b: str) -> float:
    """Edit distance where a swap of neighbours or a change between similar-looking letters costs half."""
    return _distance(a, b, lambda x, y: 0.5 if any(x in g and y in g for g in SIMILAR) else 1.0, 0.5)


def _distance(a: str, b: str, sub: Callable[[str, str], float], swap: float) -> float:
    d = [[0.0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0.0 if a[i - 1] == b[j - 1] else sub(a[i - 1], b[j - 1])
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + swap)
    return d[-1][-1]


def near(fake: str, name: str) -> bool:
    """Close enough to pass for the name at a glance: same first letter, and few (mostly similar-looking) changes."""
    n = len(name)
    if n < 5 or fake == name or fake[:1] != name[:1] or abs(len(fake) - n) > 2:
        return False
    return looks_distance(fake, name) <= (0.5 if n <= 6 else 1.0 if n <= 9 else 1.5)


def _ordered_domains(b: dict) -> list[dict]:
    first, keys = skeleton(b["names"][0]), {skeleton(n) for n in b["names"]}
    return sorted(b["domains"], key=lambda d: (skeleton(_label(d["domain"])) != first, skeleton(_label(d["domain"])) not in keys,
                                               not d["domain"].endswith(".com"), len(d["domain"])))


@lru_cache(maxsize=None)
def main_domain(bid: str) -> str:
    """The brand's own domain to show a person: the one carrying its name, .com first, shortest (amazon.com)."""
    b = by_id(bid)
    return _ordered_domains(b)[0]["domain"] if b and b["domains"] else ""


@lru_cache(maxsize=1)
def _names() -> tuple:
    """(brand id, a name it goes by, the real domain to show next to a fake) for matching."""
    out = []
    for b in brands():
        doms = _ordered_domains(b)
        if not doms:
            continue
        pref, seen = doms[0]["domain"], set()
        name_sk = [skeleton(n) for n in b["names"]]
        for d in doms:
            lab = skeleton(_label(d["domain"]))
            # a domain's own name counts only when it is the brand's name (cash.app or canada.ca would not)
            if not any(n and (n in lab or (len(n) >= 5 and distance(lab, n) <= 2)) for n in name_sk):
                continue
            if lab and lab not in seen:
                seen.add(lab)
                out.append((b["id"], lab, pref if lab in name_sk else d["domain"]))
        for k in name_sk:
            if k and k not in seen and len(k) >= 4:
                seen.add(k)
                out.append((b["id"], k, pref))
    return tuple(out)


def _bait(rest: str) -> bool:
    return any(w in rest for w in BAIT)


def _how(name: str, weak: bool, name_part: str, lab_sk: str, sub: str, sub_sk: str, foreign: bool) -> str | None:
    """How this host imitates one brand name, or None when it does not."""
    n = len(name)
    if lab_sk == name and name_part != name:
        return "mixed_script" if foreign else "digit_swap"         # a Cyrillic letter; paypa1, rnicrosoft
    if lab_sk == name:
        return "other_ending"                                       # paypal.xyz, paypal.co.ru
    if near(lab_sk, name):
        return "letters_changed"                                    # binenae
    if (n >= 4 and name in lab_sk) or (n >= 3 and name in re.split(r"[^a-z0-9]+", _fold(name_part))):
        # amazon-deliveryhub, natwestauth, ups-redelivery
        return "brand_plus_word" if not weak or _bait(lab_sk.replace(name, "", 1) + sub_sk) else None
    if n >= 4 and (name in re.split(r"[^a-z0-9]+", _fold(sub)) or (n >= 5 and name in sub_sk)):
        # chase.com.secure-login.top
        return "brand_in_subdomain" if not weak or _bait(sub_sk.replace(name, "", 1) + lab_sk) else None
    return None


def check(host: str, known: frozenset = frozenset()) -> dict | None:
    """A look-alike finding for this host, or None. A brand's own domains and the buyer's known domains are never flagged."""
    d = registrable(host)
    if not d or d in owner_of() or d in known:
        return None
    name_part = _label(d)
    lab_sk = skeleton(name_part)
    sub = to_unicode(subdomain(host))
    sub_sk = skeleton(sub)
    foreign = any(c in FOREIGN for c in name_part) or len(scripts(name_part)) > 1
    best = None
    for bid, name, real in _names():
        n = len(name)
        weak = n <= 3 or name in COMMON_WORDS        # an everyday word or three letters: needs a bait word beside it
        how = _how(name, weak, name_part, lab_sk, sub, sub_sk, foreign)
        if how and (best is None or n > best[0]):                    # the longest brand name matched is the most specific
            fake_marks, real_marks = marks(name_part, _label(real))
            best = (n, {"brand": bid, "brand_name": name_of(bid), "fake": to_unicode(d), "real": real, "how": how,
                        "marks": fake_marks, "real_marks": real_marks, "host": to_unicode(host),
                        "real_source": source_of().get(real, "")})
    return best[1] if best else None


def marks(fake_label: str, real_label: str) -> tuple[list, list]:
    """Character ranges that differ: in the fake name and in the real name, to show side by side."""
    fake, real = [], []
    sm = difflib.SequenceMatcher(a=fake_label.lower(), b=real_label.lower(), autojunk=False)
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op == "equal":
            continue
        if a2 > a1:
            fake.append([a1, a2])
        if b2 > b1:
            real.append([b1, b2])
    return fake, real


def named_in(text: str) -> list[str]:
    """Brands whose name (4+ letters) appears in a piece of a link, such as its path."""
    k = skeleton(text or "")
    return sorted({b["id"] for b in brands() for n in b["names"] if len(skeleton(n)) >= 4 and skeleton(n) in k})


def find_brand(name: str | None) -> str | None:
    """The brand id a name refers to, if it is on the list."""
    if not name or not isinstance(name, str):
        return None
    k = skeleton(name)
    if not k:
        return None
    for b in brands():
        if b["id"] == k or any(skeleton(n) == k for n in b["names"]):
            return b["id"]
    words = re.findall(r"[a-z0-9]+", name.lower())          # "DHL Express Center" -> dhl
    for b in brands():
        for n in b["names"]:
            nw = re.findall(r"[a-z0-9]+", n.lower())
            if len("".join(nw)) >= 3 and any(words[i:i + len(nw)] == nw for i in range(len(words))):
                return b["id"]
    hits = [(len(skeleton(n)), b["id"]) for b in brands() for n in b["names"] if len(skeleton(n)) >= 4 and skeleton(n) in k]
    return max(hits)[1] if hits else None


@lru_cache(maxsize=1)
def _name_patterns() -> tuple:
    out = []
    for b in brands():
        for n in sorted(b["names"], key=len, reverse=True):
            if len(n) >= 2:
                forms = {n, n.upper()}
                out.append((b["id"], re.compile(r"(?<![\w.@/-])(?:" + "|".join(re.escape(f) for f in sorted(forms)) + r")(?![\w-]|\.\w)")))
    return tuple(out)


def mentions(text: str) -> list[dict]:
    """Every place a listed brand is named in the text, written as the brand writes it: {brand, range}."""
    out, taken = [], []
    for bid, pat in _name_patterns():
        for m in pat.finditer(text):
            if all(m.end() <= a or m.start() >= b for a, b in taken):
                taken.append((m.start(), m.end()))
                out.append({"brand": bid, "range": [m.start(), m.end()]})
    return sorted(out, key=lambda x: x["range"][0])
