"""The list of Nix commands agrees with pynix's command tree.

`pynix/tests/nix_commands.toml` marks each Nix command implemented, untested,
partial or missing in pynix. This holds that list against the live tree, both
ways, with no Nix: a command pynix gains or loses fails here until the list
says so. `pynix/tests/test_nix_command_dump.py` holds the same list against Nix.

Not checked: the flags of a command, and whether a named test really runs the
command it is listed under.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from libpynix import Command, command_name
from pynix import Pynix
from support.nix_commands import PRESENT, Bound, Entry, Status, load, missing_test, parse, problems


def _tree(cmd: type[Command], prefix: tuple[str, ...] = ()) -> dict[str, bool]:
    """Every command under *cmd*, by path, and whether it is a group."""
    found: dict[str, bool] = {}
    for sub in cmd.subcommands:
        path = (*prefix, command_name(sub))
        found[" ".join(path)] = bool(sub.subcommands)
        found |= _tree(sub, path)
    return found


BASE = Entry(
    command="build",
    status=Status.IMPLEMENTED,
    upstream=Bound(present=True),
    determinate=True,
    test="pynix/tests/test_build.py::test_build_file_derivation",
    issue=None,
    reason=None,
)


def test_the_list_and_the_tree_are_not_empty() -> None:
    """A guard: both checks below pass over an empty list or an empty tree."""
    assert len(load()) > 90
    assert len(_tree(Pynix)) > 50


def test_each_entry_is_complete() -> None:
    found = {entry.command: why for entry in load() if (why := problems(entry))}

    assert found == {}


def test_each_named_test_exists() -> None:
    found = {entry.command: why for entry in load() if entry.test and (why := missing_test(entry.test))}

    assert found == {}


def test_pynix_has_each_command_the_list_says_it_has() -> None:
    tree = _tree(Pynix)
    wrong = {
        entry.command: entry.status.value for entry in load() if (entry.command in tree) != (entry.status in PRESENT)
    }

    assert wrong == {}, "pynix's tree and the status in nix_commands.toml disagree"


def test_each_command_of_pynix_is_listed() -> None:
    listed = {entry.command for entry in load()}
    unlisted = sorted(path for path, group in _tree(Pynix).items() if not group and path not in listed)

    assert unlisted == [], "add these to pynix/tests/nix_commands.toml"


def test_a_partial_group_is_listed_as_partial() -> None:
    """`store gc` is a group in pynix and a command in Nix, so only the list can name it."""
    tree = _tree(Pynix)
    groups = {entry.command for entry in load() if tree.get(entry.command)}

    assert all(entry.status is Status.PARTIAL for entry in load() if entry.command in groups)


class TestProblems:
    def test_a_complete_entry_has_none(self) -> None:
        assert problems(BASE) == []

    def test_implemented_needs_a_test(self) -> None:
        assert problems(replace(BASE, test=None)) == ["is implemented and names no test"]

    def test_implemented_names_no_issue(self) -> None:
        assert problems(replace(BASE, issue=1)) == ["is implemented and still names an issue"]

    @pytest.mark.parametrize("status", [Status.UNTESTED, Status.PARTIAL, Status.MISSING])
    def test_anything_else_needs_an_issue(self, status: Status) -> None:
        assert problems(replace(BASE, status=status, test=None)) == [f"is {status} and names no issue"]

    def test_pynix_own_command_needs_a_reason(self) -> None:
        entry = replace(BASE, upstream=Bound(present=False), determinate=False)

        assert problems(entry) == ["is in no Nix and gives no reason for pynix to have it"]

    def test_omitted_needs_a_reason(self) -> None:
        entry = replace(BASE, status=Status.OMITTED, test=None)

        assert problems(entry) == ["is omitted and needs a reason and no issue"]

    def test_omitted_names_no_issue(self) -> None:
        entry = replace(BASE, status=Status.OMITTED, test=None, issue=1, reason="x")

        assert problems(entry) == ["is omitted and needs a reason and no issue"]

    def test_a_command_of_no_nix_and_no_pynix_is_refused(self) -> None:
        entry = replace(
            BASE,
            status=Status.MISSING,
            test=None,
            issue=1,
            upstream=Bound(present=False),
            determinate=False,
            reason="x",
        )

        assert problems(entry) == ["is in no Nix and not in pynix: delete it"]


class TestParse:
    def test_defaults_to_every_nix(self) -> None:
        (entry,) = parse('["eval"]\nstatus = "implemented"\ntest = "x"\n')

        assert (entry.upstream, entry.determinate) == (Bound(present=True), True)

    def test_a_bound_reads_both_ways(self) -> None:
        since, until = parse(
            '["a"]\nstatus = "missing"\nissue = 1\nupstream = ">=2.37"\n'
            '["b"]\nstatus = "missing"\nissue = 1\nupstream = "<2.37"\n'
        )

        assert since.upstream == Bound(present=True, since=(2, 37))
        assert until.upstream == Bound(present=True, until=(2, 37))

    def test_an_unknown_status_is_refused(self) -> None:
        with pytest.raises(ValueError, match="'done'"):
            parse('["eval"]\nstatus = "done"\n')

    def test_an_unknown_bound_is_refused(self) -> None:
        with pytest.raises(ValueError, match="upstream must be"):
            parse('["eval"]\nstatus = "missing"\nissue = 1\nupstream = "2.37"\n')


class TestMissingTest:
    def test_a_test_that_exists(self) -> None:
        assert missing_test("pynix/tests/test_build.py::test_build_file_derivation") is None

    def test_a_name_the_file_lacks(self) -> None:
        assert (
            missing_test("pynix/tests/test_build.py::test_nothing")
            == "pynix/tests/test_build.py has no top-level test_nothing"
        )

    def test_a_file_that_does_not_exist(self) -> None:
        assert missing_test("pynix/tests/test_nothing.py") == "pynix/tests/test_nothing.py does not exist"
