"""Document model for Fine Print: page register, one canonical text, paragraphs that cross pages, locators.

Pure functions, no I/O. A document is a list of pages; each page is "text" (a text layer) or "missing" (not
supplied). Unread pages are listed, never guessed.

The canonical text joins the read pages in order with one newline, so a paragraph that runs from the
bottom of one page to the top of the next stays one paragraph. Every quote the product
shows is an exact slice of this canonical text, and every slice maps back to page, line and column.
"""
from __future__ import annotations

import bisect
import html
import re
from dataclasses import dataclass, field

PAGE_KINDS = ("text", "missing")
TERMINAL = ".;:!?)”\""
HEADING = re.compile(r"^[ \t]*(?:#+[ \t]*)?(?:(?:Section|SECTION|Article|ARTICLE)[ \t]+)?(?P<num>\d+(?:\.\d+)*)[.)]?[ \t]+(?P<title>[A-Z][^\n]{0,80})$", re.M)
# a page's own number and the document's stated page count: "Page 1 of 3", "Page 2/3", or a footer line "1/3"
PAGE_LABEL = re.compile(r"\bpage[ \t]+(?P<x>\d{1,3})[ \t]*(?:of|/)[ \t]*(?P<n>\d{1,3})\b", re.I)
PAGE_FOOTER = re.compile(r"^[ \t\-\u2013\u2014(\[]*(?P<x>\d{1,3})[ \t]*/[ \t]*(?P<n>\d{1,3})[ \t\-\u2013\u2014)\]]*$", re.M)
MAX_STATED_PAGES = 500
ATTACH_HEADING = re.compile(r"^[ \t]*(?:#+[ \t]*)?(?P<kind>Exhibit|Schedule|Appendix|Attachment|Annex|Addendum|Rider|Amendment|EXHIBIT|SCHEDULE|APPENDIX|ATTACHMENT|ANNEX|ADDENDUM|RIDER|AMENDMENT)(?:[ \t]+(?P<label>[A-Z]|\d{1,2}))?\b[^\n]{0,80}$", re.M)


@dataclass
class Page:
    number: int
    kind: str
    text: str = ""
    read: bool = True
    note: str = ""
    digest: str = ""

    def register_row(self) -> dict:
        return {"page": self.number, "kind": self.kind, "read": self.read,
                "chars": len(self.text), "note": self.note}


@dataclass
class Paragraph:
    start: int
    end: int
    pages: list
    section: str | None = None
    section_title: str | None = None
    attachment: str | None = None          # "Exhibit B" when the paragraph sits inside an attachment
    continues_to_unread: int | None = None  # page number the paragraph may continue on, which was not read
    starts_after_unread: int | None = None
    crosses_pages: bool = False


@dataclass
class Doc:
    pages: list
    text: str = ""
    spans: dict = field(default_factory=dict)        # page number -> [start, end) in text (read pages only)
    paragraphs: list = field(default_factory=list)
    headings: list = field(default_factory=list)     # (pos, num, title)
    attachments: list = field(default_factory=list)  # (pos, "Exhibit B")
    _starts: list = field(default_factory=list)
    _order: list = field(default_factory=list)

    # ---- page register -------------------------------------------------------------------------
    def register(self) -> list:
        return [p.register_row() for p in self.pages]

    def unread_pages(self) -> list:
        """Pages not read: blank or missing pages, and pages the document's own page labels say exist but were not given."""
        return sorted({p.number for p in self.pages if not p.read} | set(self.stated_pages()["missing"]))

    def stated_pages(self) -> dict:
        """The page count the text itself states ("Page 1 of 3", a "1/3" footer) and the stated pages not supplied.

        With labels, a page counts as present when its label was read; a page you separated yourself without a label
        counts by its own number. Pages split automatically (no page breaks pasted) count only by their labels."""
        labels, total = {}, 0
        for p in self.pages:
            if not p.read:
                continue
            for rx in (PAGE_LABEL, PAGE_FOOTER):
                for m in rx.finditer(p.text):
                    x, n = int(m.group("x")), int(m.group("n"))
                    if 1 <= x <= n <= MAX_STATED_PAGES:
                        labels.setdefault(p.number, set()).add(x)
                        total = max(total, n)
        if not total:
            return {"total": None, "missing": []}
        seen = set().union(*labels.values())
        if not any("page break added" in (p.note or "") for p in self.pages):
            seen |= {p.number for p in self.pages if p.read and p.number not in labels}
        return {"total": total, "missing": [n for n in range(1, total + 1) if n not in seen]}

    def page_count(self) -> int:
        return len(self.pages)

    # ---- locating ------------------------------------------------------------------------------
    def page_at(self, pos: int) -> int | None:
        if not self._starts:
            return None
        i = bisect.bisect_right(self._starts, pos) - 1
        if i < 0:
            return self._order[0]
        num = self._order[i]
        a, b = self.spans[num]
        if pos >= b and i + 1 < len(self._order):
            return self._order[i + 1]
        return num

    def line_col(self, pos: int) -> tuple:
        num = self.page_at(pos)
        if num is None:
            return None, 0, 0
        a, _ = self.spans[num]
        rel = max(0, pos - a)
        before = self.text[a:a + rel]
        line = before.count("\n") + 1
        col = rel - (before.rfind("\n") + 1 if "\n" in before else 0)
        return num, line, col

    def locate(self, a: int, b: int) -> dict:
        p1, l1, c1 = self.line_col(a)
        p2, l2, c2 = self.line_col(max(a, b - 1))
        sec = self.section_at(a)
        out = {"page": p1, "line": l1, "col": c1, "page_end": p2, "line_end": l2, "col_end": c2 + 1 if b > a else c2,
               "section": sec[0], "section_title": sec[1]}
        if p1 is not None:
            out["page_char_start"] = a - self.spans[p1][0]
        att = self.attachment_at(a)
        if att:
            out["attachment"] = att
        return out

    def segments(self, a: int, b: int) -> list:
        """Split [a, b) at page boundaries: one piece per page, each an exact slice of the text."""
        out = []
        for num in self._order:
            pa, pb = self.spans[num]
            lo, hi = max(a, pa), min(b, pb)
            if lo < hi:
                out.append((num, lo, hi))
        return out

    def section_at(self, pos: int) -> tuple:
        best = (None, None)
        for hpos, num, title in self.headings:
            if hpos <= pos:
                best = (num, title)
            else:
                break
        return best

    def attachment_at(self, pos: int) -> str | None:
        best = None
        for apos, label in self.attachments:
            if apos <= pos:
                best = label
            else:
                break
        return best

    def paragraph_of(self, pos: int) -> Paragraph | None:
        for p in self.paragraphs:
            if p.start <= pos < p.end:
                return p
        return None


def _ends_terminal(s: str) -> bool:
    s = s.rstrip()
    return bool(s) and s[-1] in TERMINAL


def _starts_new_block(s: str) -> bool:
    s = s.lstrip()
    if not s:
        return True
    return bool(re.match(r"(?:#|[A-Z0-9(“\"]|Section\b|SECTION\b)", s))


def build(pages_in: list) -> Doc:
    """pages_in: [{"page": n, "kind": "text"|"missing", "text": str, "read": bool, "note": str}]"""
    pages = []
    for i, p in enumerate(sorted(pages_in, key=lambda x: int(x.get("page", 0)))):
        kind = p.get("kind", "text")
        if kind not in PAGE_KINDS:
            raise ValueError(f"page kind must be one of {PAGE_KINDS}")
        text = p.get("text") or ""
        read = bool(p.get("read", kind != "missing")) and kind != "missing" and text.strip() != ""
        pages.append(Page(int(p.get("page", i + 1)), kind, text if read else "", read, p.get("note", ""), p.get("digest", "")))
    nums = [p.number for p in pages]
    if len(set(nums)) != len(nums):
        raise ValueError("duplicate page numbers")
    doc = Doc(pages=pages)
    parts, pos = [], 0
    prev_read = None
    boundary_info = []   # (pos_of_join, prev_page, next_page, gap_unread)
    for idx, p in enumerate(pages):
        if not p.read:
            continue
        if parts:
            gap = [q.number for q in pages if prev_read.number < q.number < p.number]
            joiner = "\n\n" if gap else "\n"
            parts.append(joiner)
            boundary_info.append((pos, prev_read.number, p.number, gap))
            pos += len(joiner)
        doc.spans[p.number] = [pos, pos + len(p.text)]
        doc._starts.append(pos)
        doc._order.append(p.number)
        parts.append(p.text)
        pos += len(p.text)
        prev_read = p
    doc.text = "".join(parts)
    doc.headings = [(m.start(), m.group("num"), m.group("title").strip()) for m in HEADING.finditer(doc.text)]
    doc.attachments = [(m.start(), (m.group("kind").title() + (" " + m.group("label") if m.group("label") else "")))
                       for m in ATTACH_HEADING.finditer(doc.text)]
    doc.paragraphs = _paragraphs(doc, boundary_info)
    return doc


def _blocks(text: str) -> list:
    """[(start, end)] of the runs of text between blank lines."""
    blocks, start = [], 0
    for m in re.finditer(r"\n[ \t]*\n", text):
        blocks.append((start, m.start()))
        start = m.end()
    blocks.append((start, len(text)))
    return blocks


def _cut_points(doc: Doc, boundary_info: list) -> set:
    """Page joins where a new paragraph clearly starts."""
    cut_points = set()
    for jpos, prev_n, next_n, gap in boundary_info:
        if gap:
            continue  # already a paragraph break (unread page in between)
        prev_text = doc.text[doc.spans[prev_n][0]:doc.spans[prev_n][1]]
        next_text = doc.text[doc.spans[next_n][0]:doc.spans[next_n][1]]
        if _ends_terminal(prev_text) and _starts_new_block(next_text):
            cut_points.add(jpos)
    return cut_points


def _paragraph(doc: Doc, pa: int, pb: int) -> Paragraph | None:
    """The paragraph in [pa, pb), or None when the range holds only white space."""
    text = doc.text
    # trim surrounding whitespace so a paragraph range starts and ends on text
    while pa < pb and text[pa] in " \t\n":
        pa += 1
    while pb > pa and text[pb - 1] in " \t\n":
        pb -= 1
    if pa >= pb:
        return None
    pgs = sorted({n for n in (doc.page_at(pa), doc.page_at(pb - 1)) if n is not None})
    if len(pgs) == 2:
        pgs = [n for n in doc._order if pgs[0] <= n <= pgs[1]]
    sec = doc.section_at(pa)
    return Paragraph(pa, pb, pgs, sec[0], sec[1], doc.attachment_at(pa), crosses_pages=len(pgs) > 1)


def _flag_unread_neighbours(doc: Doc, boundary_info: list, out: list) -> None:
    """Flags for paragraphs that touch an unread page."""
    for jpos, prev_n, next_n, gap in boundary_info:
        if not gap:
            continue
        pa_end = doc.spans[prev_n][1]
        prev_text = doc.text[doc.spans[prev_n][0]:pa_end]
        nb_start = doc.spans[next_n][0]
        next_text = doc.text[nb_start:doc.spans[next_n][1]]
        for para in out:
            if (para.end == pa_end or (para.end <= pa_end and para.end >= pa_end - 1)) and not _ends_terminal(prev_text):
                para.continues_to_unread = gap[0]
            if para.start == nb_start and not _starts_new_block(next_text):
                para.starts_after_unread = gap[-1]


def _paragraphs(doc: Doc, boundary_info: list) -> list:
    # split blocks at page boundaries where a new paragraph clearly starts
    cut_points = _cut_points(doc, boundary_info)
    out = []
    for a, b in _blocks(doc.text):
        pieces, cur = [], a
        for cp in sorted(cut_points):
            if a < cp < b:
                pieces.append((cur, cp))
                cur = cp + 1
        pieces.append((cur, b))
        out += [para for para in (_paragraph(doc, pa, pb) for pa, pb in pieces) if para is not None]
    _flag_unread_neighbours(doc, boundary_info, out)
    # pages after the last read page that are unread
    last = doc._order[-1] if doc._order else None
    trailing = [p.number for p in doc.pages if last is not None and p.number > last and not p.read]
    if trailing and out and not _ends_terminal(doc.text):
        out[-1].continues_to_unread = trailing[0]
    return out


# ---- text layers ---------------------------------------------------------------------------------

def plain_text_from_markup(src: str) -> str:
    """A text layer for Markdown/HTML documents: tags and emphasis markers removed, entities decoded.

    The original file is kept unmodified; quotes are taken from this derived text layer, and the
    evidence says so."""
    t = re.sub(r"<[^>]+>", "", src)
    t = html.unescape(t)
    t = t.replace("**", "").replace("__", "")
    t = re.sub(r"^[ \t]*#{1,6}[ \t]*", "", t, flags=re.M)
    t = re.sub(r"[ \t]+\n", "\n", t)
    return t


def paginate(text: str, chars_per_page: int = 3000) -> list:
    """Split a text without page breaks into pages of about chars_per_page characters at line boundaries."""
    lines = text.splitlines(keepends=True)
    pages, cur = [], ""
    for ln in lines:
        if cur and len(cur) + len(ln) > chars_per_page:
            pages.append(cur)
            cur = ""
        cur += ln
    if cur:
        pages.append(cur)
    out = []
    for i, ptxt in enumerate(pages):
        ptxt = ptxt.rstrip("\n")
        out.append({"page": i + 1, "kind": "text", "text": ptxt, "note": "page break added every ~%d characters" % chars_per_page})
    return out


def parse_page_range(spec: str | list | tuple | None, total: int) -> list:
    """'1-10', '3', [2, 5], '1-3,7' -> sorted page numbers within 1..total."""
    if spec in (None, "", [], "all"):
        return list(range(1, total + 1))
    if isinstance(spec, (list, tuple)) and len(spec) == 2 and all(isinstance(x, int) for x in spec):
        lo, hi = spec
        if lo > hi:
            raise ValueError("page range start is after its end")
        return [n for n in range(lo, hi + 1) if 1 <= n <= total]
    out = set()
    for part in str(spec).replace(" ", "").split(","):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError(f"page range '{spec}' is not like 1-10 or 3,5")
        lo = int(m.group(1))
        hi = int(m.group(2) or lo)
        if lo > hi:
            raise ValueError("page range start is after its end")
        out.update(n for n in range(lo, hi + 1) if 1 <= n <= total)
    if not out:
        raise ValueError("page range selects no page of this document")
    return sorted(out)
