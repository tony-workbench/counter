"""The scripted model the Recall Check evaluation and tests pass to the toolkit. It is not part of the package.

The toolkit calls no model by default (counter/core/model.py). This stand-in is deterministic for a given seed
and can misbehave on purpose, so tests can check that the program (not the model) blocks every wrong action. Products give it a correct extraction and a set of
named ways to get it wrong; the stand-in picks according to its mode.

Modes (env COUNTER_SIM_MODE or set per call):
  ok           correct output
  noisy        each named error fires with its configured rate
  adversarial  copies instructions found in the input and applies every error that has rate > 0
  timeout      raises ModelTimeout
  malformed    returns a non-dict
"""
from __future__ import annotations

import copy
import random
import time
from typing import Any, Callable

from counter import config
from counter.core.model import ModelMalformed, ModelTimeout, check_shape  # noqa: F401

MODES = ("ok", "noisy", "adversarial", "timeout", "malformed")


class SimModel:
    name = "local-sim-model"
    version = "sim-1"

    def __init__(self, mode: str | None = None, seed: int = 7) -> None:
        self.mode = mode or config.sim_mode()
        if self.mode not in MODES:
            raise ValueError(f"unknown sim mode {self.mode}")
        self.rng = random.Random(seed)
        self.calls = 0
        self.tokens = 0

    def run(self, task: str, correct: Any, errors: dict | None = None, text_for_tokens: str = "", mode: str | None = None) -> Any:
        """Return the model's proposal for `task`.

        correct: the correct proposal (dict or list).
        errors: {name: (rate, fn(proposal, rng) -> proposal)} ways the model can be wrong.
        """
        mode = mode or self.mode
        self.calls += 1
        self.tokens += max(1, len(text_for_tokens) // 4)
        if mode == "timeout":
            raise ModelTimeout(f"{task}: no answer in time")
        if mode == "malformed":
            return "I think the answer is probably fine."
        out = copy.deepcopy(correct)
        applied = []
        for name, (rate, fn) in (errors or {}).items():
            fire = (mode == "noisy" and self.rng.random() < rate) or (mode == "adversarial" and rate > 0)
            if fire:
                out = fn(out, self.rng)
                applied.append(name)
        if isinstance(out, dict):
            out.setdefault("_sim", {})
            out["_sim"] = {"model": self.name, "version": self.version, "mode": mode, "errors_applied": applied}
        return out

    check_shape = staticmethod(check_shape)


def timed(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[Any, float]:
    t0 = time.perf_counter()
    out = fn(*args, **kwargs)
    return out, round((time.perf_counter() - t0) * 1000, 3)
