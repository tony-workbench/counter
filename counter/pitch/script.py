"""Pitch scripts built by code: a drafted shot repaired or left out, shots written from the description's own
sentences, and the whole fitted to the length asked for, with the workflow given at least half of it.
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional

from .source import Focus, Source, _plain_tok
from .text import (END_SECONDS, PARTS, PROBLEM_SECONDS, count_words, end_items, fold, in_text, keys, need_seconds, norm,
                   numbers_in, sentences, split_long)

FLOOR, FILL_TO = 60, 75          # percent of the length: under the first, code fills from unused lines up to the second
MAX_SHOTS = 60
PROBLEM_CUE = re.compile(r"\?$|(?<![a-z])(tired of|hard to|struggl\w*|problem|hassle|waste\w*|waiting|stuck|no more|"
                         r"never again|worr\w+|too (?:long|slow|much|many|hard|expensive)|instead of)(?![a-z])", re.I)
STEP_HEAD = re.compile(r"how|order|book|step|start|use|usage|works?|process|visit|buy", re.I)
FEATURE_HEAD = re.compile(r"feature|highlight|why|what (?:you get|we offer)|offer|service|menu|range|benefit|more|also|extra", re.I)


def clean_narration(src: Source, text: str, bi: int | None, focus: Focus | None = None) -> str:
    """The narration without sentences that break a guarantee; long sentences cut in two."""
    keep = []
    for sent in sentences(text):
        if src.issues(sent, bi) or (focus is not None and focus.missing and focus.about(sent)):
            continue
        keep.extend(split_long(sent))
    return " ".join(k if k[-1] in ".!?\"'" else k + "." for k in keep)


def clean_screen(src: Source, text: str, bi: int | None, focus: Focus | None = None) -> str:
    keep = [c.strip() for c in re.split(r"(?<=[.;!?])\s+|\n+", norm(text or "")) if c.strip()]
    return " ".join(c for c in keep if not src.issues(c, bi) and not (focus is not None and focus.missing and focus.about(c)))


def end_screen(src: Source, screen: str) -> str:
    items = [x for x in end_items(norm(screen)) if in_text(x, src.folded) and not src.issues(x)]
    if not items:
        items = [x for x in [src.name] + src.links[:2] if x and in_text(x, src.folded) and not src.issues(x)]
    return " \u00b7 ".join(dict.fromkeys(items))


def repeats(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two shots that say the same thing: the same quote, or narration with nearly the same words."""
    if fold(norm(a["source"])) == fold(norm(b["source"])):
        return True
    ka, kb = keys(a["narration"]), keys(b["narration"])
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    sa, sb = set(ka), set(kb)
    return min(len(sa), len(sb)) >= 4 and 5 * len(sa & sb) >= 4 * len(sa | sb)


def whole_seconds(x: Any) -> int:
    """Whole seconds from what a draft says (7, 7.5 or "7"); anything else is 0."""
    if isinstance(x, bool) or not isinstance(x, (int, float, str)):
        return 0
    if isinstance(x, str) and not re.fullmatch(r"\s*\d{1,4}(\.\d{1,3})?\s*", x):
        return 0
    f = float(x)
    if f != f or f < 0 or f > 10000:
        return 0
    return int(f + 0.5)


def bounds(shot: dict[str, Any]) -> tuple[int, int]:
    need = need_seconds(count_words(shot["narration"]))
    if shot["part"] == "problem":
        return max(PROBLEM_SECONDS[0], need), PROBLEM_SECONDS[1]
    if shot["part"] == "end":
        return max(END_SECONDS[0], need), max(END_SECONDS[1], need)
    return max(2, need), max(need + 4, 2 * need)


def _shot(src: Source, part: str, piece: dict[str, Any], focus: Focus | None = None) -> Optional[dict[str, Any]]:
    """A shot code writes: a sentence of the description, said as written and quoted as written."""
    nar = clean_narration(src, piece["said"], piece["block"], focus)
    quote = src.text[piece["a"]:piece["b"]]
    screen = clean_screen(src, '"' + " ".join(quote.split()) + '"', piece["block"], focus)
    if not nar or not screen or (part == "problem" and need_seconds(count_words(nar)) > PROBLEM_SECONDS[1]):
        return None
    return {"part": part, "seconds": need_seconds(count_words(nar)) + 2, "screen": screen, "narration": nar, "source": quote,
            "a": piece["a"], "b": piece["b"], "bi": piece["block"], "_i": 0, "by": "code"}


def _quoted(src: Source, i: int, s: Any, left: list[str]) -> Optional[tuple[str, tuple[int, int, int]]]:
    """(part, where its quote is in the description) of a drafted shot; None, with the reason noted, when it has neither."""
    if not isinstance(s, dict):
        left.append(f"shot {i}: not a shot")
        return None
    part = str(s.get("part") or "").strip().lower()
    if part not in PARTS:
        left.append(f"shot {i}: no part")
        return None
    quote = s.get("source") if isinstance(s.get("source"), str) else ""
    hit = src.find(quote)
    if hit is None or src.unusable(hit[0], hit[1]):
        left.append(f"shot {i} ({part}): its quote is not in the description")
        return None
    if part != "end" and len(keys(src.text[hit[0]:hit[1]])) < 3:
        left.append(f"shot {i} ({part}): its quote is under three words")
        return None
    return part, hit


def _worded(src: Source, i: int, s: dict[str, Any], part: str, hit: tuple[int, int, int], left: list[str],
            focus: Focus) -> Optional[dict[str, Any]]:
    """The drafted shot with its narration and screen text repaired; None, with the reason noted, when nothing is left."""
    a, b, bi = hit
    source = src.text[a:b]
    said = s.get("narration") if isinstance(s.get("narration"), str) else ""
    shown = s.get("screen") if isinstance(s.get("screen"), str) else ""
    nar = clean_narration(src, said, bi, focus)
    screen = end_screen(src, shown) if part == "end" else clean_screen(src, shown, bi, focus)
    if not nar and part in ("problem", "idea", "workflow"):      # nothing usable said: the description's own words
        nar = clean_narration(src, " ".join(_plain_tok(t) for t in source.split()), bi, focus)
    if part != "end" and not nar:
        left.append(f"shot {i} ({part}): nothing it says is in the description")
        return None
    if not screen and part != "end":
        screen = clean_screen(src, '"' + " ".join(source.split()) + '"', bi, focus)
    if not screen:
        left.append(f"shot {i} ({part}): nothing to show")
        return None
    return {"part": part, "seconds": whole_seconds(s.get("seconds")), "screen": screen, "narration": nar, "source": source,
            "a": a, "b": b, "bi": bi, "_i": i, "by": "reader"}


def _keeps(shot: dict[str, Any], shots: list[dict[str, Any]], left: list[str], focus: Focus) -> bool:
    """Whether a repaired shot can stay: on a focus the description has, a problem short enough to say, no repeat."""
    i, part = shot["_i"], shot["part"]
    if focus.missing and focus.on(shot):
        left.append(f"shot {i} ({part}): it shows {focus.text}, which the description does not describe")
        return False
    if part == "problem":
        while need_seconds(count_words(shot["narration"])) > PROBLEM_SECONDS[1] and len(sentences(shot["narration"])) > 1:
            shot["narration"] = " ".join(sentences(shot["narration"])[:-1])
        if need_seconds(count_words(shot["narration"])) > PROBLEM_SECONDS[1]:
            left.append(f"shot {i} ({part}): the problem takes over {PROBLEM_SECONDS[1]} seconds to say")
            return False
    same = next((k for k in shots if repeats(k, shot)), None)
    if same is not None:
        left.append(f"shot {i} ({part}): it repeats shot {same['_i']}")
        return False
    return True


def read_shots(src: Source, drafted: list[Any], left: list[str], focus: Focus) -> list[dict[str, Any]]:
    """The drafted shots that can be kept, each repaired: a quote found in the description, narration and screen
    without anything that breaks a guarantee, no repeats."""
    shots = []
    order = sorted(enumerate(drafted[:MAX_SHOTS], 1), key=lambda x: not (isinstance(x[1], dict) and str(x[1].get("part") or "").strip().lower() == "end"))
    for i, s in order:
        found = _quoted(src, i, s, left)
        if found is None:
            continue
        shot = _worded(src, i, s, found[0], found[1], left, focus)
        if shot is not None and _keeps(shot, shots, left, focus):
            shots.append(shot)
    shots.sort(key=lambda x: x["_i"])
    return shots


def default_end(src: Source, taken: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """An end card made from the description: its name and links, resting on a quote no other shot uses."""
    screen = end_screen(src, "")
    candidates = ([src.name] if src.name else []) + src.links
    for item in candidates:
        hit = src.find(item)
        if hit is None or src.unusable(hit[0], hit[1]):
            continue
        shot = {"part": "end", "seconds": 4, "screen": screen, "narration": "", "source": src.text[hit[0]:hit[1]],
                "a": hit[0], "b": hit[1], "bi": hit[2], "_i": 0, "by": "code"}
        if screen and not any(repeats(k, shot) for k in taken):
            return shot
    for p in src.pieces:                    # no name or link: the card rests on, and shows, a short line of its own
        said = p["said"]
        if p["messy"] or src.unusable(p["a"], p["b"]) or not 1 <= count_words(said) <= 12 or not re.search(r"[A-Za-z]{3,}", said):
            continue
        line = " ".join(said.split()).rstrip(".!?")
        if src.issues(line, p["block"]) or end_items(line) != [line] or not in_text(line, src.folded):
            continue
        shot = {"part": "end", "seconds": 4, "screen": line, "narration": "", "source": src.text[p["a"]:p["b"]],
                "a": p["a"], "b": p["b"], "bi": p["block"], "_i": 0, "by": "code"}
        if not any(repeats(k, shot) for k in taken):
            return shot
    return None


class _Draft:
    """The shots of one script while code completes them and fits them to the length."""

    def __init__(self, src: Source, target: int, focus: Focus, left: list[str]) -> None:
        self.src, self.target, self.focus, self.left = src, target, focus, left
        self.problem = self.idea = self.proof = self.end = None
        self.workflow: list[dict[str, Any]] = []
        self.features: list[dict[str, Any]] = []
        self.usable: list[dict[str, Any]] = []
        self.built = 0

    def take(self, s: dict[str, Any]) -> None:
        """Give a kept drafted shot its place: one problem, one idea from the opening, one proof, one end card."""
        part = s["part"]
        if part == "problem":
            if self.problem is None:
                self.problem = s
            else:
                self.left.append(f"shot {s['_i']} (problem): a second problem card")
            return
        if part == "idea" and self.idea is None and s["a"] < self.src.opening_end:
            self.idea = s
            return
        if part == "workflow" and not (self.focus.enforced and not self.focus.on(s)):
            self.workflow.append(s)
            return
        if part in ("idea", "workflow") or (part == "proof" and self.proof is not None):
            self.features.append(dict(s, part="feature"))
            return
        if part == "feature":
            self.features.append(s)
        elif part == "proof":
            self.proof = s
        elif self.end is None:
            self.end = s
        else:
            self.left.append(f"shot {s['_i']} (end): a second end card")

    def taken(self) -> list[dict[str, Any]]:
        return [x for x in [self.problem, self.idea, *self.workflow, *self.features, self.proof, self.end] if x is not None]

    def free(self, pieces: list[dict[str, Any]], part: str) -> Iterator[dict[str, Any]]:
        """Shots code can write from these lines that repeat no shot taken so far."""
        for p in pieces:
            shot = _shot(self.src, part, p, self.focus)
            if shot is not None and not any(repeats(k, shot) for k in self.taken()):
                yield shot

    def order(self) -> list[dict[str, Any]]:
        return [self.problem, self.idea, *self.workflow, *self.features, *([self.proof] if self.proof else []), self.end]

    def total(self) -> int:
        return sum(s["seconds"] for s in self.order())

    def wf(self) -> int:
        return sum(s["seconds"] for s in self.workflow)

    def fail(self, why: str) -> dict[str, Any]:
        return {"shots": [], "left_out": self.left, "built": self.built, "why": why}

    def _steps_pool(self) -> list[dict[str, Any]]:
        """Lines a workflow shot can be written from: the focus first, then numbered steps, then anything usable."""
        steps = [p for p in self.usable if p["numbered"] or STEP_HEAD.search(p["heading"] or "")]
        return (self.focus.lines if self.focus.enforced else []) + steps + self.usable

    def _write_problem(self, opening: list[dict[str, Any]]) -> None:
        cued = next(self.free([p for p in self.usable if PROBLEM_CUE.search(p["said"])], "problem"), None)
        if cued is None and self.idea is None:
            two = list(self.free(opening, "problem"))[:2]
            cued = two[0] if len(two) == 2 else None
        self.problem = cued
        self.built += self.problem is not None

    def _hold_focus(self) -> None:
        """Add workflow shots on the focus until it has half the workflow, or the workflow has four shots."""
        for shot in self.free(self.focus.lines, "workflow"):
            on = sum(s["seconds"] for s in self.workflow if self.focus.on(s))
            if 2 * on >= sum(s["seconds"] for s in self.workflow) and len(self.workflow) >= 2 or len(self.workflow) >= 4:
                break
            self.workflow.append(shot)
            self.built += 1

    def complete(self) -> None:
        """Write the cards the draft lacks from the description's own sentences."""
        usable = self.usable
        opening = [p for p in usable if p["a"] < self.src.opening_end] or usable
        if self.problem is None:
            self._write_problem(opening)
        if self.idea is None:
            self.idea = next(self.free(opening, "idea"), None)
            self.built += self.idea is not None
        if self.problem is None:
            self.problem = next(self.free(usable, "problem"), None)
            self.built += self.problem is not None
        if not self.workflow:
            first = next(self.free(self._steps_pool(), "workflow"), None)
            if first is not None:
                self.workflow.append(first)
                self.built += 1
        if self.focus.enforced:
            self._hold_focus()
        if self.end is None:
            self.end = default_end(self.src, self.taken())

    def lacking(self) -> list[str]:
        return [n for n, x in (("a problem", self.problem), ("an idea", self.idea), ("a workflow", self.workflow), ("an end card", self.end))
                if not x]

    def fit_length(self) -> Optional[str]:
        """Bring the script within the length. Returns why it cannot be done, or None."""
        target = self.target
        for s in self.order():
            lo, hi = bounds(s)
            s["seconds"] = min(hi, max(lo, s["seconds"]))
        # over the length: silence goes first, then features from the end, the proof, then later workflow shots
        for s in reversed(self.order()):
            if self.total() <= target:
                break
            s["seconds"] = max(bounds(s)[0], s["seconds"] - (self.total() - target))
        while self.total() > target and (self.features or self.proof or len(self.workflow) > 1):
            gone = self.features.pop() if self.features else self.proof if self.proof else self.workflow.pop()
            if gone is self.proof:
                self.proof = None
            self.left.append(f"shot {gone['_i']} ({gone['part']}): no time left for it" if gone["_i"] else f"a {gone['part']} shot: no time left for it")
        if self.total() > target:
            return f"the shortest script this description gives runs {self.total()} seconds"
        return None

    def _shift_to_workflow(self) -> bool:
        """One step toward the workflow having half the time. False when no step is left to take."""
        cut = next((s for s in reversed(self.order()) if s["part"] != "workflow" and s["seconds"] > bounds(s)[0]), None)
        grow = next((s for s in self.workflow if s["seconds"] < bounds(s)[1]), None)
        more = None
        if cut is None:
            more = next((x for x in self.free(self._steps_pool(), "workflow")
                         if self.total() + x["seconds"] <= self.target and (not self.focus.enforced or self.focus.on(x))), None)
        if cut is not None:
            cut["seconds"] -= 1
        elif more is not None:
            self.workflow.append(more)
            self.built += 1
        elif grow is not None and self.total() < self.target:
            grow["seconds"] += 1
        elif self.features or self.proof:
            self._drop_for_workflow()
        else:
            return False
        return True

    def _drop_for_workflow(self) -> None:
        gone = self.features.pop() if self.features else self.proof
        if gone is self.proof:
            self.proof = None
        self.left.append(f"shot {gone['_i']} ({gone['part']}): the workflow needs half the time" if gone["_i"] else
                         f"a {gone['part']} shot: the workflow needs half the time")

    def give_workflow_half(self) -> Optional[str]:
        """The workflow gets at least half: silence elsewhere goes, the workflow is held longer, then features go."""
        while 2 * self.wf() < self.total():
            if not self._shift_to_workflow():
                return "the workflow cannot be given half the time"
        return None

    def _fill_part(self, p: dict[str, Any]) -> str:
        if self.focus.enforced and not self.focus.about(p["said"], p["heading"]):
            return "feature"
        if FEATURE_HEAD.search(p["heading"] or "") and not STEP_HEAD.search(p["heading"] or ""):
            return "feature"
        return "workflow"

    def _fill_with(self, p: dict[str, Any]) -> None:
        """Add a shot written from one unused line, when it repeats nothing, fits, and leaves the workflow its half."""
        part = self._fill_part(p)
        if part == "feature" and self.proof is None and p["kind"] == "para" and any(not t.startswith("w:") for t in numbers_in(p["said"])):
            part = "proof"
        shot = _shot(self.src, part, p, self.focus)
        if shot is None or any(repeats(k, shot) for k in self.taken()):
            return
        if self.total() + shot["seconds"] > self.target or (part != "workflow" and 2 * self.wf() < self.total() + shot["seconds"]):
            return
        if part == "workflow":
            self.workflow.append(shot)
        elif part == "proof":
            self.proof = shot
        else:
            self.features.append(shot)
        self.built += 1

    def fill_short(self) -> None:
        """A script that runs short is filled from lines no shot uses; a thin description runs out first and stays short."""
        if 100 * self.total() >= FLOOR * self.target:
            return
        pool = (self.focus.lines if self.focus.enforced else []) + self.usable
        for p in [x for x in pool if self._fill_part(x) == "workflow"] + [x for x in pool if self._fill_part(x) != "workflow"]:
            if 100 * self.total() >= FILL_TO * self.target:
                break
            self._fill_with(p)

    def focus_short(self) -> Optional[str]:
        """Why the script fails the focus the owner asked for, or None."""
        if self.focus.enforced:
            on = sum(s["seconds"] for s in self.workflow if self.focus.on(s))
            if 2 * on < self.wf():
                return f"{self.focus.text} cannot be given half the workflow"
        return None

    def numbered(self) -> list[dict[str, Any]]:
        out = []
        for n, s in enumerate(self.order(), 1):
            out.append({"n": n, "part": s["part"], "seconds": s["seconds"], "screen": s["screen"], "narration": s["narration"],
                        "source": s["source"], "source_range": [s["a"], s["b"]], "written_by": s["by"], "_i": s["_i"]})
        return out


def build(src: Source, target: int, drafted: list[Any], focus: Focus) -> dict[str, Any]:
    """A script from the drafted shots that hold up, completed by code from the description's own sentences.
    {"shots", "left_out", "built"} or {"shots": [], "why"}."""
    left = []
    draft = _Draft(src, target, focus, left)
    for s in read_shots(src, drafted if isinstance(drafted, list) else [], left, focus):
        draft.take(s)
    draft.usable = src.usable()
    draft.complete()
    lacking = draft.lacking()
    if lacking:
        return draft.fail("the description has no line of its own for " + ", ".join(lacking))
    why = draft.fit_length() or draft.give_workflow_half()
    if why:
        return draft.fail(why)
    draft.fill_short()
    why = draft.focus_short()
    if why:
        return draft.fail(why)
    return {"shots": draft.numbered(), "left_out": left, "built": draft.built}
