"""The implementation of the ``pynix task`` command."""

from __future__ import annotations

from pathlib import Path

import anyio
from huggorm import AsyncEvalState, AsyncValue

from pynix._evaluate import app_attr_search, evaluate_target, is_derivation, optional_attr, optional_set
from pynix._impl.run import ProgramRequest, exec_program, resolve_program
from pynix._tasks_file import TASKS_FILE, find_tasks_file
from pynix._util import error_exit, huggorm_eval_session, print_json, report_and_exit
from pynix.target import EvaluationTarget, EvaluationTargetError
from pynix.task import Task


async def tasks(state: AsyncEvalState, value: AsyncValue, prefix: str = "") -> dict[str, str | None]:
    """Each derivation under *value*, by attribute path, with its ``meta.description``.

    Every attribute set that is not a derivation is a group, and the walk goes into it.
    """
    await state.force(value)
    if await value.type_name() != "attrs":
        raise EvaluationTargetError(f"{TASKS_FILE} should evaluate to an attribute set of tasks")
    found: dict[str, str | None] = {}
    for name in sorted(await value.names()):
        member = await value.get(name)
        path = f"{prefix}.{name}" if prefix else name
        if await is_derivation(state, member):
            description = await optional_attr(state, await optional_set(state, member, "meta"), "description")
            found[path] = description if isinstance(description, str) else None
        elif await member.type_name() == "attrs":
            found |= await tasks(state, member, path)
    return found


async def _list(command: Task, target: EvaluationTarget) -> None:
    async with huggorm_eval_session(command.store, print_build_logs=command.print_build_logs) as (_, _, state):
        try:
            listed = await tasks(state, await evaluate_target(target, state, auto_call_file=True))
        except EvaluationTargetError as exc:
            report_and_exit(exc)
    print_json(listed)


async def run_task(command: Task) -> None:
    """The body of :meth:`pynix.task.Task.run`."""
    cwd = Path.cwd()
    found = await anyio.to_thread.run_sync(find_tasks_file, cwd)
    if found is None:
        error_exit(f"no {TASKS_FILE} in {cwd} or a parent, up to the root of the repository")
    target = EvaluationTarget(file=str(found), attr=command.name, flake=None)
    if command.name is None:
        await _list(command, target)
        return
    request = ProgramRequest(
        target=target,
        attr_search=app_attr_search(),
        store=command.store,
        impure=False,
        verbosity=command.verbosity,
        print_build_logs=command.print_build_logs,
    )
    exec_program(await resolve_program(request), command.args)
