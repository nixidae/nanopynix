"""Find the ``tasks.nix`` that ``pynix task`` reads.

The standard library alone: a shell completion imports this on each Tab.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

TASKS_FILE: Final = "tasks.nix"
#: A directory that holds one of these is the root of a repository. The search stops there.
ROOT_MARKERS: Final = (".git", ".jj")


def find_tasks_file(start: Path) -> Path | None:
    """The ``tasks.nix`` in *start* or the nearest parent, up to the root of the repository."""
    for directory in (start, *start.parents):
        candidate = directory / TASKS_FILE
        if candidate.is_file():
            return candidate
        if any((directory / marker).exists() for marker in ROOT_MARKERS):
            return None
    return None
