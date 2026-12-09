"""``pynix task``: run an attribute of the nearest ``tasks.nix``."""

from __future__ import annotations

from typing import override

from libpynix import pos
from pynix import _impl
from pynix._attr_completion import complete_task, complete_task_args
from pynix._settings import ConfiguredCommand, print_build_logs_option, store_option


class Task(ConfiguredCommand):
    """Run a task from the nearest tasks.nix

    pynix finds tasks.nix in the current directory or the nearest parent, and
    stops at the root of the repository: a directory that holds .git or .jj.
    A file that is a function is called with the defaults of its arguments.
    pynix builds the attribute that NAME names and runs its program in the
    current directory, as pynix run does. Every argument after NAME goes to
    the program, options too, so pynix's own options go before NAME.

    Without NAME, pynix prints each task with its meta.description, as JSON.

    For --arg or another file: pynix run --file tasks.nix --attr NAME.

    Examples:
      pynix task
      pynix task fmt
      pynix task lint.ruff --fix"""

    store: str = store_option("Store URI to build with.")

    print_build_logs: bool = print_build_logs_option()

    name: str | None = pos(default=None, help="Attribute path of the task in tasks.nix.", complete=complete_task)

    args: list[str] = pos(remainder=True, help="Arguments for the program of the task.", complete=complete_task_args)

    @override
    async def run(self) -> None:
        await _impl.task.run_task(self)
