"""The list of Nix commands agrees with the Nix the bindings link.

`nix __dump-cli` prints every command of the `nix` program. This holds that
tree against `nix_commands.toml`, both ways, so a Nix release that adds or
drops a command fails here until the list says so. `tests/meta/
test_nix_command_tree.py` holds the same list against pynix.

The `nix` CLI is the oracle, not a tool pynix drives: huggorm binds no call
that lists Nix's commands. `require_matching_nix_cli` skips the test when the
`nix` on PATH is not the Nix the bindings link.

A pre-release Nix (the `git` lane) moves with the daily pins. There a
difference is an expected failure and holds no pin back; the list catches up
when the release ships.

Not checked: the flags of a command.
"""

from __future__ import annotations

import json

import huggorm
import pytest

from support.nix_commands import Bound, Entry, Status, applies, leaves, load, release
from support.nix_oracle import DETERMINATE, require_matching_nix_cli
from test_support.subprocess_output import run_process


async def test_the_list_holds_each_command_of_this_nix() -> None:
    await require_matching_nix_cli()
    # Nix reads `__dump-cli` as the first argument only, and the tree is the same with no feature enabled.
    result = await run_process(["nix", "__dump-cli"])
    assert result.returncode == 0, result.stderr
    dumped = leaves(json.loads(result.stdout)["args"])

    version = huggorm.nix_version()
    expected = {entry.command for entry in load() if applies(entry, release(version), determinate=DETERMINATE)}
    difference = {"unlisted": sorted(dumped - expected), "not in this Nix": sorted(expected - dumped)}

    if "pre" in version and dumped != expected:
        pytest.xfail(f"Nix {version} is a pre-release: {difference}")
    assert difference == {"unlisted": [], "not in this Nix": []}, f"Nix {version}"


def _entry(upstream: Bound, *, determinate: bool) -> Entry:
    return Entry(
        command="x",
        status=Status.MISSING,
        upstream=upstream,
        determinate=determinate,
        test=None,
        issue=1,
        reason=None,
    )


@pytest.mark.parametrize(
    ("upstream", "version", "expected"),
    [
        (Bound(present=True), (2, 34, 8), True),
        (Bound(present=False), (2, 34, 8), False),
        (Bound(present=True, since=(2, 37)), (2, 35, 2), False),
        (Bound(present=True, since=(2, 37)), (2, 37, 0), True),
        (Bound(present=True, until=(2, 37)), (2, 35, 2), True),
        (Bound(present=True, until=(2, 37)), (2, 37, 0), False),
    ],
)
def test_an_upstream_bound_holds_by_release(upstream: Bound, version: tuple[int, ...], expected: bool) -> None:
    assert applies(_entry(upstream, determinate=False), version, determinate=False) is expected


def test_determinate_nix_reads_its_own_field() -> None:
    entry = _entry(Bound(present=False), determinate=True)

    assert applies(entry, (2, 35, 3), determinate=True)
    assert not applies(entry, (2, 35, 3), determinate=False)


def test_a_pre_release_reads_as_its_release() -> None:
    assert release("2.37.0pre-master+22") == (2, 37, 0)


def test_leaves_leave_out_groups() -> None:
    tree: dict[str, object] = {"commands": {"build": {}, "store": {"commands": {"gc": {}, "ls": {}}}}}

    assert leaves(tree) == {"build", "store gc", "store ls"}
