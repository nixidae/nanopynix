"""``pynix develop`` and ``pynix print-dev-env``.

The load-bearing test here is :func:`test_print_dev_env_json_matches_nix`. It
runs ``nix print-dev-env --json`` over the same derivation and compares the two
documents, so what proves the derivation rewrite is Nix itself and not an
expectation written by hand.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import huggorm
import pexpect
import pytest
from anyio import Path as AnyioPath, run_process, to_thread
from huggorm.testing.environment import LINUX_CHROOT_BUILD, NixTestEnvironment, with_nixpkgs

from pynix import parse
from pynix._dev_env import BuildEnvironment, make_rc_script, quote
from pynix._impl import develop as develop_impl
from pynix._impl.develop import (
    BashPrompt,
    InteractiveShell,
    _nixpkgs_flake_ref,
    compose_shell_script,
)
from pynix.dev_env import DevEnvError, build_environment
from pynix.develop import Develop
from support.nix_oracle import require_matching_nix_cli

#: A store path, with the hash reduced to a placeholder. The ``-env``
#: derivation is content-addressed over ``get-env.sh``, so any difference in
#: that script changes every path. ``huggorm-bindings`` ships the same
#: ``get-env.sh`` that Nix embeds, so the two derivations agree.
_STORE_PATH = re.compile(r"/nix/store/[a-z0-9]{32}-")

#: Variables that still differ between pynix and the oracle in an otherwise
#: identical environment. Kept for the case a future Nix changes the script
#: between versions:
#:
#: - ``LINENO`` is the line of ``get-env.sh`` that dumps the environment.
#: - ``NIX_CFLAGS_COMPILE`` carries ``-frandom-seed=``, which stdenv derives
#:   from the output path.
_EXPECTED_DIFFERENCES: frozenset[str] = frozenset({"LINENO", "NIX_CFLAGS_COMPILE"})

#: The variables that name the temporary directory of one build.
#:
#: **A Linux build makes them agree, and it is the chroot that does it.** The
#: builder there runs in a mount namespace where the build directory is
#: ``/build``, whatever directory Nix made outside it. pynix and nix therefore
#: read the same string from two different builds.
#:
#: Nothing maps the directory on another operating system. Nix makes
#: ``/nix/var/nix/builds/nix-<pid>-<random>`` for each build, so two builds
#: never agree, and the value says nothing about the code under test.
#:
#: ``NIX_ATTRS_JSON_FILE`` and ``NIX_ATTRS_SH_FILE`` are files inside that
#: directory, so a structured-attributes derivation adds them to the set.
_BUILD_DIRECTORY_VARIABLES = frozenset(
    {
        "NIX_ATTRS_JSON_FILE",
        "NIX_ATTRS_SH_FILE",
        "NIX_BUILD_TOP",
        "TEMP",
        "TEMPDIR",
        "TMP",
        "TMPDIR",
    }
)


def _acceptable_differences() -> frozenset[str]:
    """Which variables may differ between pynix and the oracle, on this host."""
    if sys.platform == "linux":
        return _EXPECTED_DIFFERENCES
    return _EXPECTED_DIFFERENCES | _BUILD_DIRECTORY_VARIABLES


_PLAIN_DERIVATION = """
let
  pkgs = import <nixpkgs> {};
in
pkgs.stdenvNoCC.mkDerivation {
  pname = "pynix-develop-plain";
  version = "1";
  dontUnpack = true;
  PYNIX_MARKER = "a marker with 'quotes' and $dollars";
  PYNIX_LIST = [ "one" "two" ];
  shellHook = ''
    export PYNIX_SHELL_HOOK_RAN=1
  '';
  installPhase = ''
    echo hi > "$out"
  '';
}
"""

_STRUCTURED_DERIVATION = """
let
  pkgs = import <nixpkgs> {};
in
pkgs.stdenvNoCC.mkDerivation {
  pname = "pynix-develop-structured";
  version = "1";
  __structuredAttrs = true;
  dontUnpack = true;
  PYNIX_MARKER = "structured";
  PYNIX_LIST = [ "one" "two" ];
  installPhase = ''
    echo hi > "$out"
  '';
}
"""

_NON_BASH_DERIVATION = """
let
  pkgs = import <nixpkgs> {};
in
derivation {
  name = "pynix-develop-non-bash";
  system = builtins.currentSystem;
  builder = "${pkgs.coreutils}/bin/true";
}
"""


def _write(tmp_path: Path, name: str, source: str, nixpkgs_path: str) -> Path:
    nix_file = tmp_path / name
    nix_file.write_text(with_nixpkgs(source, nixpkgs_path))
    return nix_file


def _normalise(value: object) -> object:
    """Replace every store hash, so only what must agree is compared."""
    if isinstance(value, str):
        return _STORE_PATH.sub("/nix/store/<hash>-", value)
    if isinstance(value, dict):
        entries = cast("dict[str, object]", value)
        return {key: _normalise(item) for key, item in entries.items()}
    if isinstance(value, list):
        items = cast("list[object]", value)
        return [_normalise(item) for item in items]
    return value


async def _nix_print_dev_env(nix_file: Path, store_uri: str, *, env: dict[str, str]) -> dict[str, Any]:
    """The oracle: what ``nix print-dev-env --json`` says about the same file."""
    await require_matching_nix_cli()
    result = await run_process(
        [
            "nix",
            "--extra-experimental-features",
            "nix-command",
            "print-dev-env",
            "--store",
            store_uri,
            "--file",
            str(nix_file),
            "--json",
        ],
        check=False,
        env=env,
    )
    if result.returncode != 0:
        pytest.fail(f"the oracle failed: nix print-dev-env exited {result.returncode}\n{result.stderr.decode()}")
    environment: dict[str, Any] = json.loads(result.stdout)
    return environment


def _full(key: str) -> str:
    """A ``derivation show`` key as a store path: JSON format 4 names the base name only."""
    return key if key.startswith("/") else f"/nix/store/{key}"


def _compare(mine: dict[str, Any], theirs: dict[str, Any]) -> None:
    assert sorted(mine) == sorted(theirs)

    for section in ("bashFunctions", "structuredAttrs"):
        if section not in mine:
            continue
        assert _normalise(mine[section]) == _normalise(theirs[section]), section

    my_variables: dict[str, Any] = mine["variables"]
    their_variables: dict[str, Any] = theirs["variables"]
    assert sorted(my_variables) == sorted(their_variables)
    differing = {name for name in my_variables if _normalise(my_variables[name]) != _normalise(their_variables[name])}
    acceptable = _acceptable_differences()
    assert differing <= acceptable, {
        name: (my_variables[name], their_variables[name]) for name in sorted(differing - acceptable)
    }


# --- the assumption everything rests on -----------------------------------


def test_a_command_after_the_double_dash_reaches_the_command_untouched() -> None:
    """argparse stops parsing options at ``--``, so nothing after it is one.

    This is what lets ``develop`` take its command the way the shell would,
    and not only through a ``--command`` option as ``nix develop`` does. Every
    other test here assumes it.

    Measured across the move of issue #214: clypi and argparse hand back the
    same list, ``-- literal`` as one word included.
    """
    cmd = parse(["develop", "--file", "x.nix", "--", "make", "-j4", "--jobs=2", "-- literal"])
    assert isinstance(cmd, Develop)
    assert cmd.command == ["make", "-j4", "--jobs=2", "-- literal"]


def test_a_second_parse_does_not_inherit_the_first_command() -> None:
    """A second parse in one process sees only its own tail.

    clypi kept the tail on the *class* and never cleared it, so
    ``pynix._impl.develop.take_unparsed`` had to reach into
    ``clypi._cli.main.CLYPI_UNPARSED`` and reset it. A command line parses once
    and would never have shown that; a test, or any program that embeds the
    parser, saw it every time. argparse keeps nothing on the class, and issue
    #214 deleted the workaround. This test stays, because the property is what
    matters and not the mechanism.
    """
    first = parse(["develop", "--file", "x.nix", "--", "make"])
    assert isinstance(first, Develop)
    assert first.command == ["make"]

    second = parse(["develop", "--file", "x.nix"])
    assert isinstance(second, Develop)
    assert second.command == []


@pytest.mark.parametrize(
    ("tail", "words"),
    [
        (["--command", "make", "-j4"], ["make", "-j4"]),
        (["-c", "make", "-j4"], ["make", "-j4"]),
        (["--command", "git", "log", "-p", "--", "README.md"], ["git", "log", "-p", "--", "README.md"]),
        (["--", "make", "-j4"], ["make", "-j4"]),
        ([], []),
    ],
)
def test_nix_command_option_takes_every_word_after_it(tail: list[str], words: list[str]) -> None:
    """``develop.cc:520``: ``--command`` takes the rest of the line, a ``--`` included."""
    cmd = parse(["develop", "--file", "x.nix", *tail])
    assert isinstance(cmd, Develop)
    assert cmd.words == words


def test_nix_command_option_is_hidden_from_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        parse(["develop", "--help"])
    assert "--command" not in capsys.readouterr().out


# --- which nixpkgs the interactive shell comes from ------------------------


@dataclass(frozen=True)
class _FakeRef:
    text: str

    def to_string(self) -> str:
        return self.text


@dataclass(frozen=True)
class _FakeInput:
    """huggorm's ``LockedInput``, which only Nix can make."""

    locked: str
    flake: bool

    def is_flake(self) -> bool:
        return self.flake

    def locked_ref(self) -> _FakeRef:
        return _FakeRef(self.locked)


class _FakeLockedFlake:
    """A lock that answers ``find_input`` and nothing else, which is all
    :class:`pynix._impl.develop.NixpkgsLock` asks."""

    def __init__(self, node: _FakeInput | None) -> None:
        self._node = node

    async def find_input(self, path: list[str]) -> _FakeInput | None:
        assert path == ["nixpkgs"], "the question is about nixpkgs, and nothing else"
        return self._node


async def test_a_flake_target_uses_the_nixpkgs_that_the_flake_locks() -> None:
    """``InstallableFlake::nixpkgsFlakeRef``: the flake's own input wins.

    This is the deviation issue #79 exists to close. Before the lock graph was
    exposed, ``pynix develop`` took the registry's ``nixpkgs`` in every case, so
    on a machine whose registry points elsewhere it gave an interactive bash
    from a different nixpkgs than ``nix develop`` gives.

    A unit test rather than a full run: the end-to-end proof builds
    ``bashInteractive``, and this pins the decision itself.
    """
    locked = _FakeLockedFlake(
        _FakeInput(locked="github:NixOS/nixpkgs/abc123", flake=True),
    )
    assert await _nixpkgs_flake_ref(locked) == "github:NixOS/nixpkgs/abc123"


async def test_a_file_target_falls_back_to_the_registry() -> None:
    """``--file`` has no lock at all, which is ``defaultNixpkgsFlakeRef()``."""
    assert await _nixpkgs_flake_ref(None) == "nixpkgs"


async def test_a_flake_that_locks_no_nixpkgs_falls_back_to_the_registry() -> None:
    """``findInput`` answers nothing, and Nix falls back the same way."""
    assert await _nixpkgs_flake_ref(_FakeLockedFlake(None)) == "nixpkgs"


async def test_a_nixpkgs_input_that_is_not_a_flake_falls_back() -> None:
    """Nix checks ``isFlake`` before it takes the node, and so does this.

    An input declared ``flake = false`` is a source tree, not something with
    ``legacyPackages.<system>.bashInteractive`` to evaluate.
    """
    locked = _FakeLockedFlake(
        _FakeInput(locked="github:NixOS/nixpkgs/abc123", flake=False),
    )
    assert await _nixpkgs_flake_ref(locked) == "nixpkgs"


# --- the oracle -----------------------------------------------------------


@LINUX_CHROOT_BUILD
async def test_print_dev_env_json_matches_nix(
    child_env: dict[str, str],
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    nix_file = _write(tmp_path, "plain.nix", _PLAIN_DERIVATION, nixpkgs_path)
    theirs = await _nix_print_dev_env(nix_file, shared_nix_environment.store_uri, env=child_env)

    cmd = parse(
        ["print-dev-env", "--file", str(nix_file), "--json", *shared_nix_environment.pynix_store_args()],
    )
    await cmd.run()
    mine = json.loads(capsys.readouterr().out)

    _compare(mine, theirs)
    assert mine["variables"]["PYNIX_MARKER"]["value"] == "a marker with 'quotes' and $dollars"


@LINUX_CHROOT_BUILD
async def test_print_dev_env_json_matches_nix_for_structured_attrs(
    child_env: dict[str, str],
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    nix_file = _write(tmp_path, "structured.nix", _STRUCTURED_DERIVATION, nixpkgs_path)
    theirs = await _nix_print_dev_env(nix_file, shared_nix_environment.store_uri, env=child_env)

    cmd = parse(
        ["print-dev-env", "--file", str(nix_file), "--json", *shared_nix_environment.pynix_store_args()],
    )
    await cmd.run()
    mine = json.loads(capsys.readouterr().out)

    assert "structuredAttrs" in mine, "a __structuredAttrs derivation must report them"
    _compare(mine, theirs)


# --- the script, and what it restores --------------------------------------


@LINUX_CHROOT_BUILD
async def test_print_dev_env_prints_bash_that_restores_the_environment(
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Run the printed script under bash, and read the variables back out."""
    nix_file = _write(tmp_path, "plain.nix", _PLAIN_DERIVATION, nixpkgs_path)
    cmd = parse(["print-dev-env", "--file", str(nix_file), *shared_nix_environment.pynix_store_args()])
    await cmd.run()
    script = capsys.readouterr().out

    # A bash array, and a bash function, both restored. Nix flattens a Nix list
    # to a space-separated string, so PYNIX_LIST is not the array: the arrays in
    # a plain derivation come from stdenv, and `pkgsBuildHost` is one of them.
    probe = (
        '\necho "[$PYNIX_MARKER][$PYNIX_SHELL_HOOK_RAN][$PYNIX_LIST]"\n'
        'echo "[$(type -t runHook)][${#pkgsBuildHost[@]}]"\n'
    )
    rc_file = tmp_path / "rc"
    await AnyioPath(rc_file).write_text(script + probe)
    result = await run_process(["bash", str(rc_file)], check=False)
    assert result.returncode == 0, result.stderr.decode()
    output = result.stdout.decode()
    assert "[a marker with 'quotes' and $dollars][1][one two]" in output
    assert "[function][" in output
    assert "declare -a " in script


@LINUX_CHROOT_BUILD
async def test_the_original_derivation_is_untouched(
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The rewrite writes a new derivation; it does not edit the old one."""
    nix_file = _write(tmp_path, "plain.nix", _PLAIN_DERIVATION, nixpkgs_path)
    store_args = shared_nix_environment.pynix_store_args()

    await parse(["derivation", "show", "--file", str(nix_file), *store_args]).run()
    before = json.loads(capsys.readouterr().out)

    await parse(["print-dev-env", "--file", str(nix_file), "--json", *store_args]).run()
    capsys.readouterr()

    await parse(["derivation", "show", "--file", str(nix_file), *store_args]).run()
    after = json.loads(capsys.readouterr().out)

    assert before == after
    drv_path = next(iter(before["derivations"]))
    assert not drv_path.endswith("-env.drv")
    assert "get-env.sh" not in json.dumps(before)


@LINUX_CHROOT_BUILD
async def test_the_library_reads_the_environment_from_a_drv_path(
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A caller with only the ``.drv`` path gets what ``print-dev-env`` prints for the file."""
    nix_file = _write(tmp_path, "plain.nix", _PLAIN_DERIVATION, nixpkgs_path)
    store_args = shared_nix_environment.pynix_store_args()
    await parse(["derivation", "show", "--file", str(nix_file), *store_args]).run()
    drv_path = next(iter(json.loads(capsys.readouterr().out)["derivations"]))
    await parse(["print-dev-env", "--file", str(nix_file), "--json", *store_args]).run()
    printed = json.loads(capsys.readouterr().out)

    async with huggorm.AsyncSession(shared_nix_environment.store_uri) as session:
        environment = await build_environment(session.store(), _full(drv_path))

    assert environment.to_json() == printed


async def test_the_library_refuses_a_builder_that_is_not_bash(
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    nix_file = _write(tmp_path, "non-bash.nix", _NON_BASH_DERIVATION, nixpkgs_path)
    await parse(["derivation", "show", "--file", str(nix_file), *shared_nix_environment.pynix_store_args()]).run()
    drv_path = next(iter(json.loads(capsys.readouterr().out)["derivations"]))

    async with huggorm.AsyncSession(shared_nix_environment.store_uri) as session:
        with pytest.raises(DevEnvError, match="only works on derivations that use 'bash' as their builder"):
            await build_environment(session.store(), _full(drv_path))


async def test_a_derivation_whose_builder_is_not_bash_is_refused(
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    nix_file = _write(tmp_path, "non-bash.nix", _NON_BASH_DERIVATION, nixpkgs_path)
    cmd = parse(
        ["print-dev-env", "--file", str(nix_file), "--json", *shared_nix_environment.pynix_store_args()],
    )
    with pytest.raises(SystemExit):
        await cmd.run()
    assert "only works on derivations that use 'bash' as their builder" in capsys.readouterr().err


# --- develop, which execs ---------------------------------------------------


def _run_develop(
    nix_file: Path, store_uri: str, command: list[str], nixpkgs_path: str, *, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run ``pynix develop`` in a subprocess.

    A subprocess, and not ``astart()``: ``develop`` ends in ``os.execvp``, so
    running it in-process would replace the pytest interpreter with bash.
    """
    argv = [
        sys.executable,
        "-c",
        "import sys; from pynix import main; sys.argv = ['pynix', *sys.argv[1:]]; main()",
        "develop",
        "--file",
        str(nix_file),
        "--store",
        store_uri,
        "--",
        *command,
    ]
    return subprocess.run(  # noqa: S603 -- fixed argv, no shell, every path from the test itself
        argv,
        capture_output=True,
        text=True,
        check=False,
        env={**env, "NIX_PATH": f"nixpkgs={nixpkgs_path}"},
    )


def test_develop_runs_a_command_in_the_environment(
    child_env: dict[str, str],
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
) -> None:
    nix_file = _write(tmp_path, "plain.nix", _PLAIN_DERIVATION, nixpkgs_path)
    result = _run_develop(
        nix_file,
        shared_nix_environment.store_uri,
        ["bash", "-c", 'echo "[$PYNIX_MARKER][$PYNIX_SHELL_HOOK_RAN]"'],
        nixpkgs_path,
        env=child_env,
    )
    assert result.returncode == 0, result.stderr
    assert "[a marker with 'quotes' and $dollars][1]" in result.stdout


def test_develop_reports_the_exit_status_of_its_command(
    child_env: dict[str, str],
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
) -> None:
    """``exec`` is what makes the command's status the status of pynix."""
    nix_file = _write(tmp_path, "plain.nix", _PLAIN_DERIVATION, nixpkgs_path)
    result = _run_develop(
        nix_file, shared_nix_environment.store_uri, ["bash", "-c", "exit 42"], nixpkgs_path, env=child_env
    )
    assert result.returncode == 42, result.stderr


async def test_a_command_runs_under_the_interactive_shell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``develop.cc:713`` runs the rc file with the shell it chose, a command too.

    The bash on PATH is 3.2 on macOS, and it refuses stdenv's ``;&``.
    """
    shell = InteractiveShell(path="/nix/store/x-bash-interactive/bin/bash", from_nixpkgs=True, exec_prefix=[])
    asked: list[bool] = []
    ran: list[InteractiveShell | None] = []

    async def fake_build(_command: object, *, resolve_shell: bool = False) -> tuple[BuildEnvironment, object]:
        asked.append(resolve_shell)
        return _environment(), shell if resolve_shell else None

    monkeypatch.setattr(develop_impl, "build_dev_env", fake_build)
    monkeypatch.setattr(develop_impl, "_exec_bash", lambda _rc, **kw: ran.append(kw.get("shell")))
    monkeypatch.chdir(tmp_path)
    await develop_impl.run_develop(cast("Develop", parse(["develop", "--file", "x.nix", "--", "true"])))
    assert asked == [True]
    assert ran == [shell]


# --- the composition, without a store --------------------------------------


def _environment(**variables: str) -> BuildEnvironment:
    document: dict[str, object] = {
        "variables": {
            "outputs": {"type": "var", "value": "out"},
            "out": {"type": "var", "value": "/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-thing"},
            **{name: {"type": "exported", "value": value} for name, value in variables.items()},
        },
        "bashFunctions": {},
    }
    return BuildEnvironment.from_json(json.dumps(document))


def test_bash_names_variables_and_keys_in_order_as_nix_does() -> None:
    # develop.cc keeps both in a std::map, so `nix print-dev-env` sorts them whatever the JSON order.
    document: dict[str, object] = {
        "variables": {
            "zz": {"type": "var", "value": "1"},
            "aa": {"type": "associative", "value": {"zz": "1", "aa": "2", "mm": "3"}},
        },
        "bashFunctions": {},
    }
    bash = BuildEnvironment.from_json(json.dumps(document)).to_bash(frozenset())
    assert bash.index("declare -A aa=") < bash.index("zz=")
    assert "declare -A aa=(['aa']='2' ['mm']='3' ['zz']='1' )" in bash


def test_the_script_ends_in_exec_so_the_command_keeps_its_status(tmp_path: Path) -> None:
    script = compose_shell_script(_environment(), command=["make", "-j4"], outputs_dir=tmp_path / "outputs")
    assert script.endswith("exec 'make' '-j4'\n")


def test_the_script_removes_its_own_directory_before_the_command_runs(tmp_path: Path) -> None:
    """After ``exec`` nothing runs, so the cleanup line has to come first."""
    script = compose_shell_script(
        _environment(),
        command=["true"],
        outputs_dir=tmp_path / "outputs",
        cleanup=tmp_path / "rcdir",
    )
    lines = script.splitlines()
    assert lines.index(f"command rm -rf '{tmp_path / 'rcdir'}'") < lines.index("exec 'true'")


def test_an_interactive_script_reads_bashrc_first(tmp_path: Path) -> None:
    script = compose_shell_script(_environment(), command=[], outputs_dir=tmp_path / "outputs")
    assert script.startswith('[ -n "$PS1" ] && [ -e ~/.bashrc ] && source ~/.bashrc;\n')
    assert script.endswith("shopt -s expand_aliases\n")
    assert "exec " not in script


# --- the interactive shell, and the two lines it adds -----------------------


def _nixpkgs_shell() -> InteractiveShell:
    return InteractiveShell(path="/nix/store/bbbb-bash-interactive/bin/bash", from_nixpkgs=True, exec_prefix=[])


def test_an_interactive_script_overrides_shell_and_path(tmp_path: Path) -> None:
    """Otherwise the build's bash, which has no readline, becomes ``$SHELL``.

    ``develop.cc:688`` and ``:690``. The ``PATH`` line puts the chosen bash
    ahead of the build's, so ``command -v bash`` agrees with ``$SHELL``.
    """
    script = compose_shell_script(
        _environment(),
        command=[],
        outputs_dir=tmp_path / "outputs",
        shell=_nixpkgs_shell(),
    )
    assert 'SHELL="/nix/store/bbbb-bash-interactive/bin/bash"\n' in script
    assert 'PATH="/nix/store/bbbb-bash-interactive/bin${PATH:+:$PATH}"\n' in script


def test_the_fallback_shell_does_not_touch_path(tmp_path: Path) -> None:
    """``develop.cc:689`` guards the PATH line on the lookup succeeding.

    A bash found on PATH is on PATH already, so prepending its directory would
    reorder the caller's PATH for nothing.
    """
    shell = InteractiveShell(path="/usr/bin/bash", from_nixpkgs=False, exec_prefix=[])
    script = compose_shell_script(_environment(), command=[], outputs_dir=tmp_path / "outputs", shell=shell)
    assert 'SHELL="/usr/bin/bash"\n' in script
    assert 'PATH="/usr/bin${PATH:+:$PATH}"\n' not in script


def test_a_command_gets_no_shell_line(tmp_path: Path) -> None:
    """Nix appends its SHELL line after ``exec``, where nothing runs it.

    So ``nix develop --command`` leaves ``$SHELL`` at the build's bash, and
    matching that is what keeps the two commands the same. Measured: both
    report the build's ``bash-5.3p15`` for a command.
    """
    script = compose_shell_script(
        _environment(),
        command=["true"],
        outputs_dir=tmp_path / "outputs",
        shell=_nixpkgs_shell(),
    )
    assert "SHELL=" not in script
    assert script.endswith("exec 'true'\n")


# --- the prompt, from bash-prompt and its prefix and suffix ------------------


_PROMPT = BashPrompt(prompt="dev's \\w> ", prefix="(nix) ", suffix="$ ")


def _ps1_after(lines: str, ps1: str) -> str:
    """What *lines* leave in ``PS1``, run by bash with *ps1* set."""
    bash = shutil.which("bash")
    assert bash is not None
    shown = subprocess.run(  # noqa: S603 -- fixed argv, no shell, every word from the test itself
        [bash, "-c", 'PS1="$1"; eval "$2"; printf %s "$PS1"', "bash", ps1, lines],
        check=True,
        capture_output=True,
        text=True,
    )
    return shown.stdout


def test_the_prompt_lines_follow_the_environment_and_precede_shell(tmp_path: Path) -> None:
    """``develop.cc:621`` adds them after the epilogue; ``:688`` adds SHELL after them."""
    script = compose_shell_script(
        _environment(), command=[], outputs_dir=tmp_path / "outputs", shell=_nixpkgs_shell(), prompt=_PROMPT
    )
    epilogue = script.index("shopt -s expand_aliases\n")
    assert epilogue < script.index(_PROMPT.lines()) < script.index("SHELL=")


def test_the_prompt_replaces_then_the_prefix_and_suffix_wrap_it() -> None:
    assert _ps1_after(_PROMPT.lines(), "host$ ") == "(nix) dev's \\w> $ "


def test_a_prompt_setting_that_is_empty_leaves_ps1_alone() -> None:
    assert BashPrompt().lines() == ""
    assert _ps1_after(BashPrompt(suffix="!").lines(), "host$ ") == "host$ !"


def test_a_shell_with_no_ps1_gets_none() -> None:
    """``[ -n "$PS1" ]``: a non-interactive shell stays without a prompt."""
    assert _ps1_after(_PROMPT.lines(), "") == ""


def test_a_command_gets_no_prompt_line(tmp_path: Path) -> None:
    script = compose_shell_script(_environment(), command=["true"], outputs_dir=tmp_path / "outputs", prompt=_PROMPT)
    assert "PS1=" not in script


@pytest.fixture
def bash_prompt_back() -> Iterator[None]:
    """The three settings belong to the process, so each test puts them back."""
    names = ("bash-prompt", "bash-prompt-prefix", "bash-prompt-suffix")
    before = {name: huggorm.get_setting(name) or "" for name in names}
    yield
    for name, value in before.items():
        huggorm.set_setting(name, value)


@pytest.mark.usefixtures("bash_prompt_back")
async def test_a_flake_nix_config_sets_the_prompt(isolated_nix_environment: NixTestEnvironment, tmp_path: Path) -> None:
    """``bash-prompt`` is on the whitelist of ``ConfigFile::apply``, so it needs no trust."""
    flake = tmp_path / "prompt"
    flake.mkdir()
    (flake / "flake.nix").write_text(
        '{ nixConfig.bash-prompt = "flake> "; outputs = _: { x = 1; }; }\n', encoding="utf-8"
    )
    await parse(["eval", "--flake", f"path:{flake}#x", *isolated_nix_environment.pynix_store_args()]).run()
    assert BashPrompt.configured() == BashPrompt(prompt="flake> ")


# --- the prompt on a terminal, against nix develop ---------------------------

#: The three settings, in `nix.conf` syntax. A backslash and a quote, so a
#: program that quotes the prompt wrongly shows a different `PS1`.
_PROMPT_SETTINGS = "bash-prompt = dev's \\w> \nbash-prompt-prefix = (pfx) \nbash-prompt-suffix = $ \n"

#: No registry, in every case: a `--file` target finds `bashInteractive`
#: through `nixpkgs#bashInteractive`, and the global registry is a download.
#: Both programs then fall back to the bash of the environment.
#: `use-cgroups` from a host's nix.conf fails every local build of a user
#: (nixidae/nixidae#1037).
_NO_REGISTRY = "flake-registry = \nuse-cgroups = false\n"

#: The command typed into each shell. The terminal echoes it, so the pattern
#: below skips the echoed `%s`.
_PRINT_PS1 = "printf 'PS1<%s>END\\n' \"$PS1\"; exit"
_PS1 = re.compile(r"PS1<(?!%s>)(.*?)>END")

_FLAKE = """
{
  inputs.nixpkgs = { url = "path:@nixpkgs@"; flake = false; };
  nixConfig.bash-prompt = "flake's \\\\w> ";
  nixConfig.bash-prompt-prefix = "(pfx) ";
  outputs = { nixpkgs, ... }: {
    devShells.@system@.default = (import nixpkgs { system = "@system@"; }).stdenvNoCC.mkDerivation {
      name = "pynix-develop-prompt";
      dontUnpack = true;
      installPhase = "echo hi > $out";
    };
  };
}
"""


def _ps1_on_a_terminal(argv: list[str], env: dict[str, str], cwd: Path) -> str:
    """The `PS1` of the interactive shell that *argv* starts on a pty.

    A pty, because bash is interactive only on a terminal, and both programs
    set the prompt only for an interactive shell (`develop.cc:621`).
    """
    child = pexpect.spawn(argv[0], argv[1:], env=env, cwd=str(cwd), encoding="utf-8", timeout=300)
    try:
        child.sendline(_PRINT_PS1)
        child.expect(_PS1)
        match = child.match
        assert isinstance(match, re.Match)
        ps1 = str(match.group(1))
        child.expect(pexpect.EOF)
    finally:
        child.close(force=True)
    return ps1


@LINUX_CHROOT_BUILD
@pytest.mark.parametrize("source", ["NIX_CONFIG", "nix.conf", "nixConfig"])
async def test_the_prompt_on_a_terminal_matches_nix_develop(
    source: str,
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    tmp_path: Path,
) -> None:
    """Each source of the prompt settings gives the `PS1` that `nix develop` gives."""
    await require_matching_nix_cli()
    home = tmp_path / "home"
    await AnyioPath(home).mkdir()
    env = {**os.environ, "HOME": str(home), "NIX_PATH": f"nixpkgs={nixpkgs_path}", "NIX_CONFIG": _NO_REGISTRY}
    if source == "NIX_CONFIG":
        env["NIX_CONFIG"] += _PROMPT_SETTINGS
    elif source == "nix.conf":
        conf = tmp_path / "nix.conf"
        await AnyioPath(conf).write_text(_PROMPT_SETTINGS)
        env["NIX_USER_CONF_FILES"] = str(conf)

    if source == "nixConfig":
        flake = tmp_path / "flake"
        await AnyioPath(flake).mkdir()
        system = huggorm.get_setting("system") or ""
        text = _FLAKE.replace("@nixpkgs@", nixpkgs_path).replace("@system@", system)
        await AnyioPath(flake / "flake.nix").write_text(text)
        target = ["--flake", f"path:{flake}"]
        nix_target = [f"path:{flake}"]
    else:
        nix_file = _write(tmp_path, "plain.nix", _PLAIN_DERIVATION, nixpkgs_path)
        target = ["--file", str(nix_file)]
        nix_target = ["--file", str(nix_file)]

    store = shared_nix_environment.store_uri
    nix = ["nix", "--extra-experimental-features", "nix-command flakes", "develop", "--store", store, *nix_target]
    pynix = [sys.executable, "-c", "from pynix import main; main()", "develop", "--store", store, *target]
    theirs = await to_thread.run_sync(_ps1_on_a_terminal, nix, env, tmp_path)
    mine = await to_thread.run_sync(_ps1_on_a_terminal, pynix, env, tmp_path)

    # nix.conf syntax trims the space at the end of each value, and nixConfig keeps it.
    assert theirs.startswith("(pfx)"), f"the oracle did not apply the {source} settings: {theirs!r}"
    assert mine == theirs


def test_an_output_path_is_rewritten_to_the_outputs_directory(tmp_path: Path) -> None:
    outputs = tmp_path / "outputs"
    script = make_rc_script(_environment(), outputs_dir=outputs)
    assert f"out='{outputs / 'out'}'" in script
    assert "/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-thing" not in script


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("plain", "'plain'"),
        ("", "''"),
        ("a b", "'a b'"),
        ("it's", "'it'\\''s'"),
        ("$HOME", "'$HOME'"),
    ],
)
def test_quote_always_quotes_like_nix(word: str, expected: str) -> None:
    """``escapeShellArgAlways``, not ``shlex.quote``.

    shlex leaves a word that needs no quoting bare, which would make every
    printed script differ from ``nix print-dev-env`` on most of its lines.
    """
    assert quote(word) == expected
