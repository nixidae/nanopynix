"""pynix as a library: what a command does, without its flags and its output.

Each function here takes what the command line parsed and returns a value. A
refusal raises :class:`pynix.errors.PynixError`, and a failure of Nix raises
``huggorm.errors.NixError``. Nothing here prints a result or exits.

The parser never imports this module, so its imports cost nothing at start-up
(``pynix._impl`` says why that matters).
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from huggorm import AsyncValue

from pynix._evaluate import JsonValue, base_attr_search, call, evaluate_target
from pynix._util import huggorm_eval_session, read_only_mode
from pynix.errors import PynixError
from pynix.target import AutoArgOptions, EvaluationTarget, EvaluationTargetError

__all__ = [
    "AutoArgOptions",
    "EvaluationTarget",
    "EvaluationTargetError",
    "PynixError",
    "evaluate_json",
    "evaluated",
    "evaluated_expression",
]

DEFAULT_STORE = "auto"


@asynccontextmanager
async def evaluated(
    target: EvaluationTarget,
    *,
    store: str = DEFAULT_STORE,
    impure: bool = False,
    apply: str | None = None,
    read_only: bool = False,
) -> AsyncGenerator[AsyncValue]:
    """The value *target* names, as ``pynix eval`` evaluates it.

    The value lives as long as its evaluator, so it is only good inside the
    block. *apply* is a Nix function that the value goes through first.
    """
    target.validate()
    if target.file is None and target.flake is None and target.expr is None:
        raise EvaluationTargetError("a target needs --file, --flake or --expr")
    async with huggorm_eval_session(store, pure=target.pure(impure=impure)) as (_session, _store, state):
        with read_only_mode(read_only):
            root = await evaluate_target(target, state, auto_call_file=True, attr_search=base_attr_search())
            if apply is not None:
                root = await call(await state.eval_expr(apply), root)
            yield root


@asynccontextmanager
async def evaluated_expression(
    expression: str,
    *,
    store: str = DEFAULT_STORE,
    apply: str | None = None,
    read_only: bool = False,
) -> AsyncGenerator[AsyncValue]:
    """The value of *expression*, as ``pynix eval`` evaluates one from stdin.

    Impure, as ``nix eval --file -`` is (``installables.cc:457``).
    """
    async with huggorm_eval_session(store, pure=False) as (_session, _store, state):
        with read_only_mode(read_only):
            root = await state.eval_expr(expression, None)
            if apply is not None:
                root = await call(await state.eval_expr(apply), root)
            yield root


async def evaluate_json(
    target: EvaluationTarget,
    *,
    store: str = DEFAULT_STORE,
    impure: bool = False,
    apply: str | None = None,
    read_only: bool = False,
) -> JsonValue:
    """The value *target* names, as the JSON that ``nix eval --json`` prints."""
    async with evaluated(target, store=store, impure=impure, apply=apply, read_only=read_only) as value:
        loaded: JsonValue = json.loads(await value.to_json())
        return loaded
