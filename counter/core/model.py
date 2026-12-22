"""The optional model hook. No model ships with the toolkit and none is called by default.

A tool that can take a model (Recall Check's plain-language summary) gets it as Toolkit(home, model=...). The model only
proposes wording; the program checks the proposal and keeps its own text when the proposal is wrong, late or malformed.
With model=None, the default, every sentence is written by the program. The evaluation passes a scripted stand-in
(eval/recallcheck/simmodel.py) that makes seeded mistakes on purpose.
"""
from __future__ import annotations

from typing import Any, Protocol, Sequence


class ModelTimeout(TimeoutError):
    pass


class ModelMalformed(ValueError):
    pass


class Reader(Protocol):
    """Anything that reads (core/reader.py): one question in, the JSON object of the reply out."""

    def read(self, task: str, instructions: str, text: str = "", images: Sequence[bytes] = ()) -> dict[str, Any]:
        ...


def check_shape(out: Any, kind: type = dict) -> Any:
    """The model's proposal, if it has the expected type; otherwise ModelMalformed."""
    if not isinstance(out, kind):
        raise ModelMalformed(f"model returned {type(out).__name__}, expected {kind.__name__}")
    return out
