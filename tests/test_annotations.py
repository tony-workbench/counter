"""Source shape checks for the package, the evaluations and the scripts, read from the syntax tree.

Every function and method in `counter/`, `eval/` and `scripts/`:
  - annotates every parameter (except `self` and `cls`) and its return value (a lambda has no place for either),
  - is at most 50 lines long, counted from its `def` line to its last line, docstring included,
  - nests control flow (`if`, `for`, `while`, `try`, `with`) at most 4 levels deep; an `elif` counts as one level
    deeper than the `if` it belongs to, and a nested function counts from the depth of the function around it.
No source file in `counter/` is longer than 800 lines, and no query in `counter/` selects `*`.

`eval/fineprint/heldout/frozen_rules/` is left out: it holds verbatim copies of rule files as they were when the
held-out set was frozen, and their digests are pinned, so they can never be edited.
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOPS = ("counter", "eval", "scripts")
FROZEN_COPIES = "eval/fineprint/heldout/frozen_rules/"
MAX_FUNCTION_LINES = 50
MAX_NESTING = 4
MAX_FILE_LINES = 800
CONTROL = (ast.If, ast.For, ast.While, ast.Try, ast.With, ast.AsyncFor, ast.AsyncWith)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
# "path::function" -> why it stays longer than MAX_FUNCTION_LINES. At most 5 entries.
LONG_ALLOWED: dict[str, str] = {}


def sources() -> list[tuple[str, str]]:
    """(path relative to the repository, text) of every checked source file."""
    out = []
    for top in TOPS:
        for p in sorted((ROOT / top).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if not rel.startswith(FROZEN_COPIES):
                out.append((rel, p.read_text(encoding="utf-8")))
    return out


def functions(text: str) -> list[ast.AST]:
    return [n for n in ast.walk(ast.parse(text)) if isinstance(n, FUNCTIONS)]


def unannotated(fn: ast.AST) -> list[str]:
    """Names of the parameters with no annotation, plus "return" when the return value has none."""
    a = fn.args
    params = [*a.posonlyargs, *a.args, *([a.vararg] if a.vararg else []), *a.kwonlyargs, *([a.kwarg] if a.kwarg else [])]
    missing = [p.arg for p in params if p.annotation is None and p.arg not in ("self", "cls")]
    return missing + (["return"] if fn.returns is None else [])


def nesting(node: ast.AST, depth: int = 0) -> int:
    """The deepest level of control flow under `node`."""
    deepest = depth
    for child in ast.iter_child_nodes(node):
        deepest = max(deepest, nesting(child, depth + 1 if isinstance(child, CONTROL) else depth))
    return deepest


class SourceShape(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.files = sources()
        cls.found = [(rel, fn) for rel, text in cls.files for fn in functions(text)]

    def test_the_check_reads_the_whole_tree(self) -> None:
        self.assertGreater(len(self.files), 150)
        self.assertGreater(len(self.found), 2000)
        for top in TOPS:
            self.assertTrue(any(rel.startswith(top + "/") for rel, _ in self.files), top)

    def test_every_function_is_fully_annotated(self) -> None:
        bad = [f"{rel}:{fn.lineno} {fn.name}: {', '.join(unannotated(fn))}" for rel, fn in self.found if unannotated(fn)]
        self.assertEqual(bad, [], f"{len(bad)} function(s) lack an annotation")

    def test_every_module_with_a_function_delays_its_annotations(self) -> None:
        # Python 3.9 reads `dict[str, int]` and `Optional[...]` in an annotation only as text
        bad = [rel for rel, text in self.files if functions(text) and "from __future__ import annotations" not in text]
        self.assertEqual(bad, [])

    def test_no_function_is_longer_than_fifty_lines(self) -> None:
        long = {f"{rel}::{fn.name}": fn.end_lineno - fn.lineno + 1 for rel, fn in self.found
                if fn.end_lineno - fn.lineno + 1 > MAX_FUNCTION_LINES}
        self.assertEqual({k: v for k, v in long.items() if k not in LONG_ALLOWED}, {})
        self.assertLessEqual(len(LONG_ALLOWED), 5)
        self.assertEqual(sorted(k for k in LONG_ALLOWED if k not in long), [], "an allowed function is no longer long: remove it")
        self.assertTrue(all(why.strip() for why in LONG_ALLOWED.values()))

    def test_no_function_nests_deeper_than_four_levels(self) -> None:
        deep = [f"{rel}:{fn.lineno} {fn.name}: {nesting(fn)}" for rel, fn in self.found if nesting(fn) > MAX_NESTING]
        self.assertEqual(deep, [])

    def test_no_package_file_is_longer_than_800_lines(self) -> None:
        big = {rel: len(text.splitlines()) for rel, text in self.files
               if rel.startswith("counter/") and len(text.splitlines()) > MAX_FILE_LINES}
        self.assertEqual(big, {})

    def test_no_query_in_the_package_selects_every_column(self) -> None:
        star = "SELECT" + " *"
        bad = [f"{rel}:{i}" for rel, text in self.files if rel.startswith("counter/")
               for i, line in enumerate(text.splitlines(), 1) if star.lower() in " ".join(line.lower().split())]
        self.assertEqual(bad, [])


class TheChecksCatchWhatTheyShould(unittest.TestCase):
    def test_a_missing_annotation_is_named(self) -> None:
        fn = functions("class A:\n    def f(self, a, b: int, *c, d=1, **e): pass\n")[0]
        self.assertEqual(unannotated(fn), ["a", "c", "d", "e", "return"])
        self.assertEqual(unannotated(functions("def f(a: int, *b: int, c: int = 1, **d: int) -> None: pass\n")[0]), [])

    def test_an_elif_and_a_nested_function_count_as_deeper(self) -> None:
        chain = "def f(x: int) -> int:\n    if x == 1:\n        return 1\n    elif x == 2:\n        return 2\n    elif x == 3:\n        return 3\n    return 0\n"
        self.assertEqual(nesting(functions(chain)[0]), 3)
        inner = "def f() -> None:\n    for a in ():\n        def g() -> None:\n            with a:\n                pass\n"
        self.assertEqual(nesting(functions(inner)[0]), 2)
        self.assertEqual(nesting(functions("def f() -> int:\n    return [a for a in () if a][0]\n")[0]), 0)


if __name__ == "__main__":
    unittest.main()
