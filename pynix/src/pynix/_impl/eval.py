"""The implementation of the ``pynix eval`` command.

``pynix.eval`` holds the command class and its options, and this module holds
what ``run`` needs. ``pynix._impl`` says why: the parser loads every subcommand module
on every start, and none of these imports is needed to list an option.

The evaluation itself is :func:`pynix.api.evaluated`; this module reads the
flags and prints.
"""

from __future__ import annotations

import json
import sys
from contextlib import AbstractAsyncContextManager
from dataclasses import replace

import structlog
from huggorm import AsyncValue

from pynix._util import error_exit, print_json, report_and_exit
from pynix.api import evaluated, evaluated_expression
from pynix.eval import Eval
from pynix.target import EvaluationTarget, EvaluationTargetError

logger = structlog.get_logger("pynix.eval")


async def run_eval(command: Eval) -> None:
    """The body of :meth:`pynix.eval.Eval.run`."""
    if command.json and command.raw:
        error_exit("--json and --raw contradict each other")
    target = replace(EvaluationTarget.from_command(command), expr=command.expr)
    try:
        target.validate()
    except EvaluationTargetError as exc:
        report_and_exit(exc)
    source: AbstractAsyncContextManager[AsyncValue]
    if target.file is None and target.flake is None and target.expr is None:
        logger.info("reading expression from stdin")
        # An expression on standard input is `nix eval --file -`, so it is a file, and impure.
        source = evaluated_expression(
            sys.stdin.read(), store=command.store, apply=command.apply, read_only=command.read_only
        )
    else:
        if target.expr is not None:
            logger.info("reading expression from argument")
        source = evaluated(
            target, store=command.store, impure=command.impure, apply=command.apply, read_only=command.read_only
        )
    try:
        async with source as root:
            if command.raw:
                sys.stdout.write(await root.coerce_to_string())
                return
            # Nix's `printValueAsJSON`, as `nix eval --json` prints it.
            rendered = await root.to_json()
    except EvaluationTargetError as exc:
        report_and_exit(exc)
    if command.json:
        sys.stdout.write(f"{rendered}\n")
        return
    print_json(json.loads(rendered))
