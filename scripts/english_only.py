"""Check that every text file under a folder is English only: no Chinese, Japanese or Korean characters.

Covered: code, pages, docs and data by extension, and text files with no extension. In JSON and JSON-lines files a
\\u-escaped character counts too. A file that is not UTF-8 text, or holds a NUL byte, is binary and is left out.
Usage: python3 scripts/english_only.py [FOLDER]   (default: the current folder). Exit code 1 when anything is found.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Optional

RANGES = ((0x3000, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF), (0xFF00, 0xFFEF))
CJK = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in RANGES) + "]")
ESCAPED = re.compile(r"\\u([0-9a-fA-F]{4})")
SUFFIXES = {".py", ".md", ".html", ".css", ".js", ".json", ".jsonl", ".sh", ".txt", ".yml", ".yaml", ".svg", ""}
JSON_SUFFIXES = {".json", ".jsonl"}
SKIP_DIRS = {".git", ".counter-data", "__pycache__", ".cache"}


def text_of(path: Path) -> Optional[str]:
    """The file's text, or None for a binary file (not UTF-8, or with a NUL byte)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def scan(root: Path) -> list:
    """Every place a CJK character stands, as "path:line"."""
    hits = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix not in SUFFIXES or SKIP_DIRS & set(p.relative_to(root).parts[:-1]):
            continue
        text = text_of(p)
        if text is None:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if p.suffix in JSON_SUFFIXES:
                line = ESCAPED.sub(lambda m: chr(int(m.group(1), 16)), line)
            if CJK.search(line):
                hits.append(f"{p.relative_to(root)}:{i}")
    return hits


def main(argv: Optional[list[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    hits = scan(Path(args[0] if args else "."))
    print("no CJK characters" if not hits else "CJK characters at: " + ", ".join(hits[:20]) + (f" and {len(hits) - 20} more" if len(hits) > 20 else ""))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
