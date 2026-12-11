"""The list of Nix commands and what pynix does with each: `nix_commands.toml`.

Two tests read it. `tests/meta/test_nix_command_tree.py` holds it against
pynix's command tree, with no Nix. `pynix/tests/test_nix_command_dump.py`
holds it against `nix __dump-cli` of the Nix the bindings link.
"""

from __future__ import annotations

import ast
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

LIST_PATH: Final = Path(__file__).resolve().parents[1] / "nix_commands.toml"

#: The nanopynix root, which every `test` path in the list is relative to.
REPOSITORY: Final = Path(__file__).resolve().parents[3]


class Status(StrEnum):
    IMPLEMENTED = "implemented"
    UNTESTED = "untested"
    PARTIAL = "partial"
    MISSING = "missing"
    OMITTED = "omitted"


#: The statuses of a command that pynix's tree holds.
PRESENT: Final = frozenset({Status.IMPLEMENTED, Status.UNTESTED, Status.PARTIAL})


@dataclass(frozen=True, slots=True)
class Bound:
    """Which upstream Nix releases have a command: all, none, or one side of a release."""

    present: bool
    since: tuple[int, ...] | None = None
    until: tuple[int, ...] | None = None

    def holds(self, version: tuple[int, ...]) -> bool:
        if not self.present:
            return False
        if self.since is not None and version < self.since:
            return False
        return not (self.until is not None and version >= self.until)


@dataclass(frozen=True, slots=True)
class Entry:
    command: str
    status: Status
    upstream: Bound
    determinate: bool
    test: str | None
    issue: int | None
    reason: str | None

    @property
    def in_nix(self) -> bool:
        return self.upstream.present or self.determinate


_BOUND = re.compile(r"(>=|<)(\d+(?:\.\d+)*)")


def release(text: str) -> tuple[int, ...]:
    """The release numbers at the start of *text*: `2.37.0pre-master+22` is (2, 37, 0)."""
    match = re.match(r"\d+(?:\.\d+)*", text)
    if match is None:
        msg = f"no release number in {text!r}"
        raise ValueError(msg)
    return tuple(int(part) for part in match.group(0).split("."))


def _bound(value: object) -> Bound:
    if isinstance(value, bool):
        return Bound(present=value)
    if isinstance(value, str) and (match := _BOUND.fullmatch(value)):
        version = release(match.group(2))
        return Bound(present=True, since=version) if match.group(1) == ">=" else Bound(present=True, until=version)
    msg = f"upstream must be true, false, '>=X.Y' or '<X.Y', not {value!r}"
    raise ValueError(msg)


def parse(document: str) -> list[Entry]:
    entries = []
    for command, fields in tomllib.loads(document).items():
        entries.append(
            Entry(
                command=command,
                status=Status(fields["status"]),
                upstream=_bound(fields.get("upstream", True)),
                determinate=fields.get("determinate", True),
                test=fields.get("test"),
                issue=fields.get("issue"),
                reason=fields.get("reason"),
            )
        )
    return entries


def load() -> list[Entry]:
    return parse(LIST_PATH.read_text(encoding="utf-8"))


def problems(entry: Entry) -> list[str]:
    """What is wrong with *entry* on its own, without pynix or Nix."""
    found = []
    if entry.status is Status.IMPLEMENTED and entry.test is None:
        found.append("is implemented and names no test")
    if entry.status in {Status.UNTESTED, Status.PARTIAL, Status.MISSING} and entry.issue is None:
        found.append(f"is {entry.status} and names no issue")
    if entry.status is Status.OMITTED and (entry.reason is None or entry.issue is not None):
        found.append("is omitted and needs a reason and no issue")
    if entry.status is Status.IMPLEMENTED and entry.issue is not None:
        found.append("is implemented and still names an issue")
    if not entry.in_nix and entry.reason is None:
        found.append("is in no Nix and gives no reason for pynix to have it")
    if not entry.in_nix and entry.status in {Status.MISSING, Status.OMITTED}:
        found.append("is in no Nix and not in pynix: delete it")
    return found


def missing_test(reference: str) -> str | None:
    """Why *reference* (`path` or `path::name`) names no test, or None."""
    path_text, _, name = reference.partition("::")
    path = REPOSITORY / path_text
    if not path.is_file():
        return f"{path_text} does not exist"
    if not name:
        return None
    tree = ast.parse(path.read_text(encoding="utf-8"))
    defined = {node.name for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)}
    if name not in defined:
        return f"{path_text} has no top-level {name}"
    return None


def applies(entry: Entry, version: tuple[int, ...], *, determinate: bool) -> bool:
    """Whether the Nix at *version* (Determinate Nix if *determinate*) has *entry*'s command."""
    return entry.determinate if determinate else entry.upstream.holds(version)


def leaves(tree: Mapping[str, object]) -> set[str]:
    """The runnable commands in a `nix __dump-cli` document's `args`: groups are left out."""
    found: set[str] = set()

    def walk(node: Mapping[str, object], prefix: tuple[str, ...]) -> None:
        commands = node.get("commands")
        if not isinstance(commands, dict):
            return
        for name, child in commands.items():
            path = (*prefix, name)
            if isinstance(child, dict) and child.get("commands"):
                walk(child, path)
            else:
                found.add(" ".join(path))

    walk(tree, ())
    return found
