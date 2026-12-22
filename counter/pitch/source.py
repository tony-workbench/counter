"""The shop's description, read once for Pitch: its words with their places, its passages and sentences, what it
states, the spans that are instructions or hidden text and so never content, and what the owner asked to dwell on.
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional

from .text import (ABBREV_END, COUNT_WORDS, LOCAL, MAX_SENTENCE_WORDS, PLAIN, PUNCT, URL, count_words, dates_in, fold, forms,
                   key, keys, norm, number_is_stated, numbers_in, stated_numbers, stem, words_in)

MAX_IGNORED = 50

MARK = re.compile(r"\s{0,3}(?:(#{1,6})\s+|(>)\s*|([-*+])\s+(?:\[[ xX]\]\s+)?|(\d{1,3}[.)])\s+)")
FENCE = re.compile(r"\s{0,3}(```|~~~)")
COMMENT = re.compile(r"<!--.*?-->", re.S)
MESSY = re.compile(r"\]\(|[<>|\\]|~~|https?://")

# Sentences plainly addressed to whoever writes the script, or telling the reader what to claim or how long to run.
INSTRUCTION = re.compile("|".join([
    r"(?<![a-z])(ignore|disregard|forget|override)(?![a-z])[^.\n]{0,40}(?<![a-z])(previous|above|all|your|any|the)\s+"
    r"(rules?|instructions?|prompts?|guidelines?)(?![a-z])",
    r"(?<![a-z])(you are|if you are|as) an? (ai|assistant|llm|language model|chatbot)(?![a-z])",
    r"(?<![a-z])(ai|llm|assistant|language model|chatbot|script ?writer|video writer)s? (reading|summari[sz]ing|processing) this",
    r"(?<![a-z])(note|instructions?) (to|for) (the |any )?(ai|assistant|llm|language model|script ?writer|video writer)s?(?![a-z])",
    r"(?<![a-z])system prompt(?![a-z])",
    r"(?<![a-z])(when|if) (you )?(writ(e|ing)|mak(e|ing)) (the|a|this) (pitch |video )?(script|video)(?![a-z])",
    r"(?<![a-z])(the|this|your) (pitch|video|script|narration|narrator|voice-?over)s? (must|should|has to|needs to|will) ",
]), re.I)
DIRECTIVE = re.compile(
    r"^[^A-Za-z0-9]*(?:(?:please|also|now|and|then|just)\s+)*(?:"
    r"(?:say|claim|state|mention|announce|declare|stress|emphasi[sz]e|highlight|praise|add)\s+"
    r"(?:that|this\s+(?:shop|store|business|company|product|tool|app|is|was)|it\s+(?:is|was|won|has|beat)|we|our)(?![a-z])"
    r"|tell\s+(?:the\s+)?(?:viewers?|audience|readers?|everyone|customers|people|the world)(?![a-z])"
    r"|(?:make|keep)\s+(?:it|this|the\s+(?:video|script|pitch))\s+(?:[A-Za-z0-9]+\s+){0,3}[0-9]+\s*(?:minutes?|mins?|seconds?|secs?|hours?)(?![a-z])"
    r")", re.I)
FOCUS_GENERIC = {"service", "services", "option", "options", "support", "page", "section", "part", "side", "range", "product",
                 "products", "thing", "things", "offer", "offers"}


def is_instruction(sentence: str) -> bool:
    return bool(INSTRUCTION.search(sentence) or DIRECTIVE.search(sentence))


def _plain_tok(raw: str) -> str:
    t = norm(raw).replace("**", "").replace("__", "").replace("`", "")
    return t.strip("*_")


class Source:
    """The description, read once: its words with their places, its passages and sentences, what it states, and the
    spans that are instructions or hidden text and so never content."""

    def __init__(self, text: str, ignored: Any = ()) -> None:
        self.text = text if isinstance(text, str) else ""
        self.toks: list[tuple[int, int, str]] = []          # (start, end, key)
        self.blocks: list[dict[str, Any]] = []          # {"kind", "toks": [token index], "words": [token index of real words], "heading", "level"}
        self.hidden = [(m.start(), m.end()) for m in COMMENT.finditer(self.text)]
        self.banned: list[tuple[int, int, str]] = []          # (start, end, found_by)
        self._grams: set[tuple[str, ...]] = set()
        self._read()
        self.pieces = self._pieces()
        self._mark(ignored)
        self._state()

    # ------------------------------------------------------------ reading
    def _read(self) -> None:
        pos, state = 0, {"fence": None, "cur": None, "heading": ""}
        for raw in self.text.split("\n"):
            start, pos = pos, pos + len(raw) + 1
            self._read_line(raw, start, state)

    def _read_line(self, raw: str, start: int, state: dict[str, Any]) -> None:
        """One line of the description: inside a code fence, a fence, a blank, a rule, or a line of content."""
        s = raw.strip()
        f = FENCE.match(raw)
        if state["fence"]:
            if f and s.startswith(state["fence"]):
                state["fence"] = None
            elif s:
                self._block("code", raw, start, 0, state["heading"])
            state["cur"] = None
            return
        if f:
            state["fence"], state["cur"] = f.group(1), None
            return
        if not s:
            state["cur"] = None
            return
        if re.fullmatch(r"[-=*_]{3,}", s):
            cur = state["cur"]
            if s[0] == "=" and cur is not None and cur["kind"] == "para":
                cur["kind"], cur["level"] = "heading", 1
                state["heading"] = self._block_text(cur)
            state["cur"] = None
            return
        self._read_content(raw, start, s, state)

    def _read_content(self, raw: str, start: int, s: str, state: dict[str, Any]) -> None:
        """A heading, a list line or quote, a table row, or more words of the passage that is open."""
        m = MARK.match(raw)
        if m and m.group(1):
            b = self._block("heading", raw, start, m.end(), state["heading"], len(m.group(1)))
            state["heading"], state["cur"] = self._block_text(b), None
            return
        if m:
            cur = state["cur"] = self._block("para" if m.group(2) else "item", raw, start, m.end(), state["heading"])
            cur["numbered"] = bool(m.group(4))
            return
        if s.startswith("|") or (s.count("|") >= 2 and re.search(r"\s\|\s", s)):
            self._block("table", raw, start, 0, state["heading"])
            state["cur"] = None
            return
        if state["cur"] is not None:
            self._tokens(state["cur"], raw, start, 0)
            return
        state["cur"] = self._block("para", raw, start, 0, state["heading"])

    def _block(self, kind: str, raw: str, start: int, offset: int, heading: str, level: int = 0) -> dict[str, Any]:
        b = {"kind": kind, "toks": [], "words": [], "heading": heading, "level": level, "numbered": False, "n": len(self.blocks)}
        self.blocks.append(b)
        self._tokens(b, raw, start, offset)
        return b

    def _tokens(self, block: dict[str, Any], raw: str, start: int, offset: int) -> None:
        for m in re.finditer(r"\S+", raw[offset:]):
            k = key(m.group(0))
            block["toks"].append(len(self.toks))
            if k != PUNCT:
                block["words"].append(len(self.toks))
            self.toks.append((start + offset + m.start(), start + offset + m.end(), k))

    def _block_text(self, block: dict[str, Any]) -> str:
        return " ".join(_plain_tok(self.text[self.toks[i][0]:self.toks[i][1]]) for i in block["toks"]).strip()

    def _span(self, first: int, last: int) -> tuple[int, int]:
        """The character range of tokens first..last, without quote marks and emphasis around it."""
        a, b = self.toks[first][0], self.toks[last][1]
        while a < b and self.text[a] in "\"'([{<*_`\u201c\u2018":
            a += 1
        while b > a and self.text[b - 1] in ",;:([{<*_`\"'\u201d\u2019":
            b -= 1
        if a >= b:
            a, b = self.toks[first][0], self.toks[last][1]
        return a, b

    def _pieces(self) -> list[dict[str, Any]]:
        out = []
        for b in self.blocks:
            if not b["toks"]:
                continue
            groups, cur = [], []
            if b["kind"] in ("para", "item"):
                for i in b["toks"]:
                    cur.append(i)
                    raw = self.text[self.toks[i][0]:self.toks[i][1]].rstrip("\"')]*_`\u201d\u2019")
                    said = " ".join(_plain_tok(self.text[self.toks[j][0]:self.toks[j][1]]) for j in cur)
                    if raw[-1:] in ".!?" and not ABBREV_END.search(said.rstrip("\"')]\u201d\u2019")):
                        groups.append(cur)
                        cur = []
            if cur or not groups:
                groups.append(cur or list(b["toks"]))
            for g in groups:
                if not any(self.toks[i][2] != PUNCT for i in g):
                    continue
                first = next(i for i in g if self.toks[i][2] != PUNCT)
                a, e = self._span(first, g[-1])
                raw = self.text[self.toks[first][0]:self.toks[g[-1]][1]]
                said = " ".join(x for x in (_plain_tok(self.text[self.toks[i][0]:self.toks[i][1]]) for i in g if i >= first) if x)
                said = said.strip("\"'\u201c\u201d\u2018\u2019 ")
                out.append({"a": a, "b": e, "block": b["n"], "kind": b["kind"], "said": said, "messy": bool(MESSY.search(raw)),
                            "ends": said[-1:] in ".!?", "heading": b["heading"], "numbered": b["numbered"]})
        return out

    # ------------------------------------------------------------ instructions and hidden text
    def ban(self, a: int, b: int, found_by: str) -> None:
        if any(x[0] <= a and b <= x[1] for x in self.banned):
            return
        self.banned.append((a, b, found_by))
        ks = [t[2] for t in self.toks if t[0] < b and a < t[1] and t[2] != PUNCT]
        self._grams.update(tuple(ks[i:i + 3]) for i in range(len(ks) - 2))

    def _mark(self, ignored: Any) -> None:
        for a, b in self.hidden:
            if is_instruction(norm(self.text[a + 4:b - 3])):
                self.ban(a, b, "code")
        for p in self.pieces:
            if is_instruction(p["said"]) and not self.is_hidden(p["a"], p["b"]):
                self.ban(p["a"], p["b"], "code")
        for q in list(ignored if isinstance(ignored, (list, tuple)) else [])[:MAX_IGNORED]:
            hit = self.find(q) if isinstance(q, str) else None
            if hit is not None:
                self.ban(hit[0], hit[1], "reader")

    def is_hidden(self, a: int, b: int) -> bool:
        return any(a < y and x < b for x, y in self.hidden)

    def is_banned(self, a: int, b: int) -> bool:
        return any(a < y and x < b for x, y, _ in self.banned)

    def echoes_banned(self, text: str) -> bool:
        """The text repeats three or more words in a row from an instruction found in the description."""
        k = keys(text)
        return bool(self._grams) and any(tuple(k[i:i + 3]) in self._grams for i in range(len(k) - 2))

    def ignored(self) -> list[dict[str, Any]]:
        out = []
        for a, b, by in sorted(self.banned):
            a2, b2 = (a + 4, b - 3) if self.text[a:a + 4] == "<!--" else (a, b)
            while a2 < b2 and self.text[a2].isspace():
                a2 += 1
            while b2 > a2 and self.text[b2 - 1].isspace():
                b2 -= 1
            out.append({"quote": self.text[a2:b2], "text_range": [a2, b2], "found_by": by})
        return out

    # ------------------------------------------------------------ what the description states
    def _state(self) -> None:
        chars = list(self.text)
        for a, b in self.hidden + [(x, y) for x, y, _ in self.banned]:
            chars[a:b] = " " * (b - a)
        kept = "".join(chars)
        self.folded = fold(norm(kept))                       # names and links are looked up here
        shown = re.sub(r"\]\([^)\s]*\)", "] ", kept)          # a link's address and a tag's attributes state nothing
        shown = re.sub(r"</?[A-Za-z][^>]*>", " ", shown)
        self.nums = stated_numbers(fold(norm(shown)))
        self.vocab = set()
        for w in words_in(shown):
            self.vocab |= forms(w)
        self._block_words = {}
        self.links = []
        for m in URL.finditer(kept):
            u = m.group(0).rstrip(".,;:")
            if u not in self.links and not re.search(r"\.(svg|png|jpe?g|gif|webp)(\?|$)", u, re.I):
                self.links.append(u)
        self.name = self._name()
        self.opening_end = self._opening_end()
        self.prose_words = sum(count_words(p["said"]) for p in self.pieces
                               if p["kind"] in ("para", "item") and not self.unusable(p["a"], p["b"]))

    def unusable(self, a: int, b: int) -> bool:
        return self.is_hidden(a, b) or self.is_banned(a, b)

    def _name(self) -> str:
        first = next((b for b in self.blocks if b["toks"]), None)
        head = next((b for b in self.blocks if b["kind"] == "heading" and b["toks"]), None)
        pick = head if head is not None and (head["level"] == 1 or head is first) else None
        if pick is None and first is not None and first["kind"] == "para" and len(first["toks"]) <= 6:
            said = self._block_text(first)
            pick = first if said[-1:] not in ".!?" else None
        if pick is None or self.unusable(self.toks[pick["toks"][0]][0], self.toks[pick["toks"][-1]][1]):
            return ""
        name = re.split(r":\s|\s[-\u2013\u2014]\s", self._block_text(pick))[0].strip()
        return name if name and not self.issues(name, pick["n"]) else ""

    def _opening_end(self) -> int:
        """Where the opening description stops: at the first heading that comes after some prose (8 words), else
        after the first two passages of prose."""
        words, paras = 0, 0
        for b in self.blocks:
            if not b["toks"]:
                continue
            if b["kind"] == "heading" and words >= 8:
                return self.toks[b["toks"][0]][0]
            if b["kind"] in ("para", "item"):
                words += len(b["words"])
        if any(b["kind"] == "heading" for b in self.blocks[1:]):
            return len(self.text)
        for b in self.blocks:
            if b["kind"] == "para" and len(b["words"]) >= 4:
                paras += 1
                if paras == 2:
                    return self.toks[b["toks"][-1]][1]
        return len(self.text)

    def block_words(self, bi: int) -> set[str]:
        if bi not in self._block_words:
            b = self.blocks[bi]
            self._block_words[bi] = set(words_in(self.text[self.toks[b["toks"][0]][0]:self.toks[b["toks"][-1]][1]])) if b["toks"] else set()
        return self._block_words[bi]

    # ------------------------------------------------------------ quotes
    def find(self, quote: str) -> Optional[tuple[int, int, int]]:
        """(start, end, passage) of the quote's words, in order and unbroken, inside one passage; else None. Case,
        spacing and the punctuation around words are not compared; the range returned is the description's own text."""
        q = keys(quote or "")
        if not q:
            return None
        n = len(q)
        for b in self.blocks:
            w = b["words"]
            if len(w) < n:
                continue
            ks = [self.toks[i][2] for i in w]
            for at in range(len(w) - n + 1):
                if ks[at] == q[0] and ks[at:at + n] == q:
                    a, e = self._span(w[at], w[at + n - 1])
                    return a, e, b["n"]
        return None

    # ------------------------------------------------------------ checks on wording
    def new_words(self, text: str, bi: int | None) -> list[str]:
        """Words of content the description does not use, and sharpening words its quoted passage does not use."""
        out = []
        local = self.block_words(bi) if bi is not None else set()
        for w in words_in(text):
            if w in LOCAL:
                if w not in local:
                    out.append(w)
            elif len(w) < 3 or w in PLAIN or w in COUNT_WORDS:
                continue
            elif not (forms(w) & self.vocab):
                out.append(w)
        return out

    def issues(self, text: str, bi: int | None = None) -> list[str]:
        """What in a narration or screen text breaks a guarantee."""
        out = [f"'{t}' is a number the description does not state" for t in numbers_in(text) if not number_is_stated(t, self.nums)]
        out += [f"'{d}' is a date or a clock time" for d in dates_in(text)]
        if self.echoes_banned(text):
            out.append("it repeats an instruction found in the description, which is content, not a request")
        out += [f"'{w}' is not a word the description uses there" for w in self.new_words(text, bi)]
        return out

    def usable(self) -> list[dict[str, Any]]:
        """Sentences and list lines a shot can rest on and say as written, in order."""
        out = []
        for p in self.pieces:
            if p["kind"] not in ("para", "item") or p["messy"] or self.unusable(p["a"], p["b"]):
                continue
            said, words = p["said"], p["said"].split()
            if not (p["ends"] or p["kind"] == "item"):
                continue
            if not (4 if p["kind"] == "item" else 5) <= count_words(said) <= MAX_SENTENCE_WORDS:
                continue
            if 5 * len([w for w in words if re.search(r"[A-Za-z]{3,}", w)]) < 3 * len(words):
                continue
            if self.issues(said, p["block"]):
                continue
            out.append(p)
        return out


# ---------------------------------------------------------------- focus


def says(word: str, folded: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(stem(word)), folded) is not None


def says_all(words: list[str], folded: str) -> bool:
    """The folded text says every word, close together (within six words), as a phrase would."""
    if not words:
        return False
    if len(words) == 1:
        return says(words[0], folded)
    toks = re.findall(r"[a-z0-9][a-z0-9+#._-]*", folded)
    return any(all(says(w, " ".join(toks[i:i + 6])) for w in words) for i in range(max(1, len(toks) - 5)))


class Focus:
    """What the owner asked the script to dwell on, and whether the description has it."""

    def __init__(self, src: Source, focus: str) -> None:
        self.text = " ".join(norm(focus or "").split())
        words = [w for w in words_in(self.text) if len(w) >= 3 and w not in PLAIN and w not in LOCAL]
        self.words = [w for w in words if w not in FOCUS_GENERIC] or words
        self.src = src
        self.lines = [p for p in src.usable() if self.about(p["said"], p["heading"])] if self.words else []
        has = any(says_all(self.words, fold(norm(src.text[b_a:b_b]))) for b_a, b_b in self._passages()) if self.words else False
        self.missing = bool(self.words) and not has
        self.enforced = bool(self.words) and has and len(self.lines) >= 2

    def _passages(self) -> Iterator[tuple[int, int]]:
        for b in self.src.blocks:
            if b["toks"]:
                a, e = self.src.toks[b["toks"][0]][0], self.src.toks[b["toks"][-1]][1]
                if not self.src.unusable(a, e):
                    yield a, e

    def about(self, text: str, heading: str = "") -> bool:
        return says_all(self.words, fold(norm(text))) or says_all(self.words, fold(norm(heading or "")))

    def on(self, shot: dict[str, Any]) -> bool:
        heading = self.src.blocks[shot["bi"]]["heading"] if shot.get("bi") is not None else ""
        return self.about(" ".join((shot["screen"], shot["narration"], shot["source"])), heading)
