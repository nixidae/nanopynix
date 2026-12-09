"""`libpynix._finder.Finder`: after a remainder positional starts, no option of the program is offered."""

from __future__ import annotations

import io
from typing import NoReturn, override

import pytest
from argcomplete import io as argcomplete_io

from libpynix import Command, build_parser, opt, pos
from libpynix._finder import Finder

#: The separator argcomplete puts between candidates.
_IFS = "\013"


class _ExitedError(Exception):
    """argcomplete calls its exit method at the end of every answer."""


def _exit(_code: int = 0) -> NoReturn:
    raise _ExitedError


class _QuietFinder(Finder):
    """argcomplete opens fd 9 for its debug stream, and under pytest that fd is pytest's.

    argcomplete's docstring names this override for that case.
    """

    @override
    def _init_debug_stream(self) -> None:
        argcomplete_io.debug_stream = io.StringIO()


class Runner(Command):
    """A command whose last positional takes the rest of the line, as `pynix task` has."""

    name: str | None = pos(default=None, help="The task.", complete=lambda **_: ["fmt", "format"])
    args: list[str] = pos(
        remainder=True,
        help="Arguments for the task.",
        complete=lambda *, parsed_args, **_: ["--check", "file"] if getattr(parsed_args, "name", None) else [],
    )
    verbose: bool = opt(help="An option of the command itself.")


class Group(Command):
    """A group, so the remainder sits in a subparser."""

    subcommands = (Runner,)


def _complete(line: str, monkeypatch: pytest.MonkeyPatch) -> set[str]:
    monkeypatch.setenv("_ARGCOMPLETE", "1")
    monkeypatch.setenv("_ARGCOMPLETE_IFS", _IFS)
    monkeypatch.setenv("_ARGCOMPLETE_SHELL", "bash")
    monkeypatch.setenv("_ARGCOMPLETE_SUPPRESS_SPACE", "1")
    monkeypatch.setenv("COMP_LINE", line)
    monkeypatch.setenv("COMP_POINT", str(len(line)))
    output = io.StringIO()
    with pytest.raises(_ExitedError):
        _QuietFinder()(build_parser(Group), exit_method=_exit, output_stream=output, exclude=("-h", "--help"))
    return {candidate for candidate in output.getvalue().split(_IFS) if candidate}


def test_before_the_name_the_options_and_the_names_are_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _complete("prog runner ", monkeypatch) == {"--verbose", "fmt", "format"}


def test_after_the_name_only_the_remainder_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _complete("prog runner fmt ", monkeypatch) == {"--check", "file"}


def test_a_dash_after_the_name_is_the_tasks_and_not_the_programs(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _complete("prog runner fmt --", monkeypatch) == {"--check"}


def test_an_option_before_the_name_is_still_the_programs(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _complete("prog runner --ver", monkeypatch) == {"--verbose"}
