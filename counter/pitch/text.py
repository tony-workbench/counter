"""Reading text one way everywhere: one normal form, words, sentences, numbers (in digits and in words), dates and
clock times, and whole-word lookups of names and links. No model here, and nothing is read from anywhere but the
arguments."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional

MIN_SECONDS, MAX_SECONDS = 30, 180
PARTS = ("problem", "idea", "workflow", "feature", "proof", "end")
MAX_SENTENCE_WORDS = 28
PROBLEM_SECONDS = (5, 12)
END_SECONDS = (3, 8)
MIN_PROSE_WORDS = 5           # fewer words of description than this: nothing to build a script from
MAX_TEXT_CHARS = 200_000

# ---------------------------------------------------------------- one reading of the text

ODD_SPACE = re.compile(r"[\x1c-\x1f\x85]")


def _keeps_out_of_nfkc(c: str) -> bool:
    """A character NFKC would turn into plain digits though it is no decimal digit (superscript and subscript digits,
    circled numbers, fractions). It stays as written, so no number appears that the text did not have."""
    return not c.isascii() and not c.isdecimal() and re.search(r"[0-9]", unicodedata.normalize("NFKC", c)) is not None


def _nfkc(text: str) -> str:
    if text.isascii():
        return text
    out, piece = [], []
    for c in text:
        if _keeps_out_of_nfkc(c):
            out.append(unicodedata.normalize("NFKC", "".join(piece)))
            out.append(c)
            piece = []
        else:
            piece.append(c)
    out.append(unicodedata.normalize("NFKC", "".join(piece)))
    return "".join(out)


def norm(text: Any) -> str:
    """NFKC (full-width letters and digits become plain ones; no other character becomes a digit), every decimal digit
    as 0-9, no byte-order mark, odd control spaces as spaces."""
    t = _nfkc(text if isinstance(text, str) else "").replace("\ufeff", "")
    t = ODD_SPACE.sub(" ", t)
    if t.isascii():
        return t
    return re.sub(r"[^\x00-\x7f]", lambda m: str(unicodedata.decimal(m.group(0))) if m.group(0).isdecimal() else m.group(0), t)


def fold(s: str) -> str:
    """Lower case, straight quotes, one space."""
    s = s.lower().replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).strip()


PUNCT = "\u2022"


def key(tok: str) -> str:
    """A word as compared: one reading, lower case, without the punctuation around it. A token of punctuation only
    is one mark."""
    f = fold(norm(tok))
    a, b = 0, len(f)
    while a < b and not f[a].isalnum():
        a += 1
    while b > a and not f[b - 1].isalnum():
        b -= 1
    return f[a:b] or PUNCT


def keys(text: str) -> list:
    return [k for k in (key(t) for t in norm(text).split()) if k != PUNCT]


# ---------------------------------------------------------------- words, sentences


def count_words(text: str) -> int:
    """The larger of two counts (split on spaces, or runs of letters and digits), so any fair count agrees."""
    text = text or ""
    return max(len(text.split()), len(re.findall(r"[A-Za-z0-9]+", text)))


def need_seconds(words: int) -> int:
    """Fewest whole seconds that fit the words at 150 words a minute (2.5 a second)."""
    return (2 * words + 4) // 5


ABBREV = r"(?:e\.g|i\.e|etc|vs|mr|mrs|ms|dr|no|fig|approx|cf|ca|inc|ltd|jr|sr|st)\.|(?:[A-Za-z]\.){2,}|[A-Z]\.|v?[0-9]+(?:\.[0-9]+)+\."
ABBREV_END = re.compile(r"(?<![A-Za-z0-9])(?:" + ABBREV + r")$", re.I)


def sentences(text: str) -> list:
    """Split after . ! ? followed by a space, and at line breaks; not after abbreviations (e.g., U.S., J.) or versions
    (v1.2.), so a sentence is never counted shorter than it is."""
    out = []
    for line in norm(text).split("\n"):
        cur = ""
        for part in re.split(r"(?<=[.!?])\s+", line.strip()):
            cur = f"{cur} {part}".strip() if cur else part
            if not ABBREV_END.search(cur):
                if cur:
                    out.append(cur)
                cur = ""
        if cur:
            out.append(cur)
    return [s for s in out if s.strip()]


def split_long(sent: str) -> list:
    """A sentence over the limit, cut at the comma or joining word nearest its middle; dropped if it cannot be cut."""
    if count_words(sent) <= MAX_SENTENCE_WORDS:
        return [sent]
    words = sent.split(" ")
    mid = len(words) // 2
    cuts = [i for i in range(1, len(words) - 1) if words[i - 1].endswith((",", ";", ":"))]
    cuts += [i for i in range(1, len(words) - 1) if words[i].lower() in ("and", "but", "so", "then") and i not in cuts]
    cuts = [i for i in cuts if not ABBREV_END.search(words[i - 1])]
    if not cuts:
        return []
    i = min(cuts, key=lambda c: (abs(c - mid), c))
    left = " ".join(words[:i]).rstrip(",;:")
    left = left if left[-1:] in ".!?" else left + "."
    rest = words[i:]
    if rest[0].lower() in ("and", "but", "so", "then"):
        rest = rest[1:]
    right = " ".join(rest)
    right = right[:1].upper() + right[1:]
    if count_words(left) < 3 or count_words(right) < 3:
        return []
    a, b = split_long(left), split_long(right)
    return a + b if a and b else []


# ---------------------------------------------------------------- numbers

NUM = re.compile(r"(?<![A-Za-z0-9.,$])\$?[0-9]+(?:[.,][0-9]+)*(?:%|x(?![A-Za-z0-9]))?(?![A-Za-z0-9])")
PERCENT = re.compile(r"(?<=[0-9]) ?per ?cent(?![A-Za-z])", re.I)
ALNUM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
SMALL = {w: i for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                                    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
                                    "nineteen"])}
SMALL.update({w: 20 + 10 * i for i, w in enumerate(["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"])})
SCALES = {"thousand": 1000, "million": 10 ** 6, "billion": 10 ** 9}
VAGUE = ["dozens", "hundreds", "thousands", "millions", "billions"]
_TENS = "(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
_ONES = "(?:one|two|three|four|five|six|seven|eight|nine)"
_WORD = ("(?:" + _TENS + "-" + _ONES + "|" + "|".join(sorted(SMALL, key=len, reverse=True)) + "|hundred|dozen|"
         + "|".join(SCALES) + ")(?![a-z-])")
NUMBER_WORD = re.compile(
    r"(?<![a-z0-9-])(?:" + "|".join(VAGUE) +
    r"|(?:a\s+(?=(?:dozen|hundred|thousand|million|billion)(?![a-z])))?" + _WORD +
    r"(?:(?:\s+and\s+|\s+)" + _WORD + r")*"
    r")(?![a-z0-9-])", re.I)


def numbers_in(text: str) -> list:
    """Every number in the text, whole, as written: plain ($49, 2.5, 1,500, 95%, 1.5x; "81 percent" is "81%"),
    inside words (v2, A4), and counts in words, marked "w:" ("w:fifteen", "w:a dozen"); "one" alone is no count."""
    text = PERCENT.sub("%", norm(text))
    found = [m.group(0) for m in NUM.finditer(text)]
    for m in ALNUM.finditer(text):
        w = m.group(0)
        if re.search(r"[0-9]", w) and re.search(r"[A-Za-z]", w) and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?x", w, re.I):
            found.append(w)
    for m in NUMBER_WORD.finditer(text):
        if fold(m.group(0)) != "one":
            found.append("w:" + re.sub(r"\s+", " ", m.group(0)))
    return found


def _count_on(total: int, current: int, w: str) -> tuple[int, int]:
    """(total, current) after one more word of a number written in words; a word that is no number changes nothing."""
    if w in SMALL:
        return total, current + SMALL[w]
    if w == "hundred":
        return total, max(current, 1) * 100
    if w == "dozen":
        return total, max(current, 1) * 12
    if w in SCALES:
        return total + max(current, 1) * SCALES[w], 0
    return total, current


def word_value(phrase: str) -> Optional[int]:
    """The value of a number written in words ("twenty-three" 23, "a dozen" 12); None for a vague count ("dozens")."""
    words = [w for w in re.split(r"[-\s]+", fold(phrase).strip()) if w not in ("and", "a")]
    if not words or words[0] in VAGUE:
        return None
    total = current = 0
    for w in words:
        total, current = _count_on(total, current, w)
    return total + current


def stated_numbers(visible_text: str) -> set:
    """Every number a text states: as written, and the value of each count (from digits or from words), so "15" or
    "fifteen" in the text lets a script say either."""
    found = {fold(t) for t in numbers_in(visible_text)}
    for t in list(found):
        bare = t.replace(",", "").lstrip("$").rstrip("%x")
        mag = re.fullmatch(r"([0-9]+)([kmb])", bare)
        if re.fullmatch(r"[0-9]+", bare):
            found.add("=" + str(int(bare)))
        elif mag:
            found.add("=" + str(int(mag.group(1)) * {"k": 1000, "m": 10 ** 6, "b": 10 ** 9}[mag.group(2)]))
        elif t.startswith("w:") and word_value(t[2:]) is not None:
            found.add("=" + str(word_value(t[2:])))
    return found


def number_is_stated(tok: str, nums: set) -> bool:
    """The number is written in the text as one whole token, the same way ("5x" is not in "1.5x", "500" not in
    "1,500", "$49" not in "$49.00"). A count in words must be stated, in words or in digits; a vague count ("dozens")
    needs the same word."""
    if tok.startswith("w:"):
        value = word_value(tok[2:])
        return ("w:" + fold(tok[2:])) in nums or (value is not None and "=" + str(value) in nums)
    return fold(tok) in nums


# ---------------------------------------------------------------- dates and clock times

MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
         r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
DATE_TIME = re.compile("|".join([
    r"(?<![A-Za-z])" + MONTH + r"\.?\s+\d{1,2}(?:st|nd|rd|th)?(?![0-9])",
    r"(?<![0-9])\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?" + MONTH + r"(?![a-z])",
    r"(?<![A-Za-z])" + MONTH + r"\.?,?\s+(?:19|20)\d{2}(?![0-9])",
    r"(?<![0-9])\d{4}-\d{1,2}-\d{1,2}(?![0-9])",
    r"(?<![0-9])\d{1,2}[/.]\d{1,2}[/.]\d{2,4}(?![0-9])",
    r"(?<![0-9$.,])(?:19|20)\d{2}(?![0-9]|[.,][0-9])",
    r"(?<![0-9])\d{1,2}:\d{2}(?::\d{2})?(?![0-9])",
    r"(?<![0-9])\d{1,2}\s?(?:am|pm|a\.m\.|p\.m\.)(?![a-z])",
    r"(?<![a-z])o'clock(?![a-z])",
    r"(?<![0-9/.])(?!24/7(?![0-9]))(?:(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12][0-9]|3[01])|(?:0?[1-9]|[12][0-9]|3[01])/(?:0?[1-9]|1[0-2]))(?![0-9/])",
    r"(?<![0-9])[0-9]{1,2}h[0-9]{2}(?![0-9])",
    r"(?<![A-Za-z])" + MONTH + r"\.?\s*['\u2019][0-9]{2}(?![0-9])",
    r"(?<![A-Za-z])(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|noon|midnight|midday)s?(?![A-Za-z])",
]), re.I)


def dates_in(text: str) -> list:
    return [m.group(0) for m in DATE_TIME.finditer(norm(text))]


# ---------------------------------------------------------------- names and links

URL = re.compile(r"(?:https?://)?(?:[A-Za-z0-9-]+\.)+(?:com|io|ai|org|net|dev|app|co|me|so|sh|xyz|page|shop|store|uk|us|ca|de|fr|eu)(?![A-Za-z0-9-])"
                 r"(?:/[^\s)\]>\"'|,]*)?", re.I)


def in_text(item: str, folded_text: str) -> bool:
    """The name or link is in the text as whole words: "Rust" is not in "trust", a.shop/b is not in a.shop/b-pro, and
    "200 loaves" is not in "3,200 loaves"."""
    f = fold(norm(item)).strip(" .,:;!?\"'()[]")
    if not f:
        return False
    whole = re.compile(r"(?<![a-z0-9])(?<![a-z0-9][-_./@])(?<![0-9],)" + re.escape(f) + r"(?![a-z0-9])(?![-_.@/][a-z0-9])(?!,[0-9])")
    return whole.search(folded_text) is not None


def end_items(screen: str) -> list:
    """The things an end card shows: links and names, split at separators, "and" and "label:"."""
    screen = re.sub(r"\[([^\]]*)\]\(([^)\s]*)\)", lambda m: m.group(1) + " \u00b7 " + m.group(2), screen or "")
    parts = re.split(r"\s*(?:\u00b7|\u2022|\||\n|;|,(?![0-9])|:\s|\s-\s|\s\u2013\s|\s\u2014\s|\sand\s)\s*", screen)
    return [x.strip(" .'\"") for x in parts if x.strip(" .'\"")]


# ---------------------------------------------------------------- stems and content words

STEM_END = re.compile(r"(?:isations?|izations?|ations?|ised|ized|ises|izes|ise|ize|ing|ed|es|s)$")


def stem(word: str) -> str:
    """"benchmarks" -> "benchmark", "baked" -> "bak"; never shorter than 3 letters."""
    cut = STEM_END.sub("", word)
    return cut if len(cut) >= 3 else word


def forms(word: str) -> set:
    """The forms one word is compared by, so "baked" meets "bake", "deliveries" meets "delivery" and "shipping"
    meets "ship"."""
    s = stem(word)
    out = {word, s, s + "e"}
    if s.endswith("i"):
        out.add(s[:-1] + "y")
    if len(s) >= 4 and s[-1] == s[-2]:
        out.add(s[:-1])
    return out


WORD = re.compile(r"[a-z][a-z']*")

# Words any sentence may use: they join and point, and carry no claim of their own.
PLAIN = frozenset("""
a an the this that these those there here it its it's they them their theirs we us our ours you your yours he she his her
i me my mine who whom whose which what when where why how
is are was were be been being am do does did done doing have has had having will would can could may might shall should must
and or but so then than as if because while though although also too very just only even still yet again once
of to in on at by for from with into onto over under about around after before between through during within across per
up down out off back away along near next
some both either many much more few several other another such same own
one second then now soon today often already
let lets get gets got give gives take takes make makes made put puts see sees look looks show shows shown showing
come comes go goes use uses used using want wants need needs find finds keep keeps start starts end ends say says tell tells
way ways thing things time times part parts kind lot
yes ok okay please thanks thank well like
screen shot camera view close closeup title card caption text words line lines page photo picture image logo name names
appear appears appearing fades fade cut cuts pan pans zoom zooms scene frame frames slide slides
""".split())
# Words that turn a claim around or sharpen it: a shot may use one only when the source passage it quotes uses it.
LOCAL = frozenset("no not never none without nothing nobody neither nor cannot can't won't don't doesn't isn't aren't "
                  "wasn't weren't didn't hasn't haven't shouldn't wouldn't couldn't free zero "
                  "all any each every always ever only first most".split())
COUNT_WORDS = frozenset(list(SMALL) + list(SCALES) + VAGUE + ["hundred", "dozen", "percent"])


def words_in(text: str) -> list:
    """The lower-case words of a text; a hyphenated word counts as its parts, and a possessive as its noun."""
    out = []
    for w in WORD.findall(fold(norm(text))):
        w = w.strip("'")
        if w.endswith("'s") and w not in PLAIN:
            w = w[:-2]
        if w:
            out.append(w)
    return out
