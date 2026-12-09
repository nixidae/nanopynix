"""``pynix task``: run an attribute of the nearest ``tasks.nix``. nixidae/nixidae#1884.

A run ends in ``exec``, so the end-to-end runs are subprocesses, as in
``test_run.py``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest
from huggorm.testing.environment import NixTestEnvironment

from pynix import parse
from pynix._attr_completion import complete_task, complete_task_args
from pynix._tasks_file import find_tasks_file

#: Derivations that never build: listing and completion only evaluate.
_UNBUILT_TASKS = """{ greeting ? "hello" }:
let
  task = name: derivation { inherit name; builder = "/bin/sh"; system = builtins.currentSystem; };
in
{
  fmt = task "fmt" // { meta.description = "Format the tree, ${greeting}"; };
  lint = {
    ruff = task "ruff";
    zuban = task "zuban";
  };
  notATask = "a string";
}
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A repository root with ``tasks.nix``, and a directory below it."""
    (tmp_path / ".jj").mkdir()
    (tmp_path / "tasks.nix").write_text(_UNBUILT_TASKS, encoding="utf-8")
    (tmp_path / "sub" / "deeper").mkdir(parents=True)
    return tmp_path


def test_the_file_in_the_start_directory_wins(project: Path) -> None:
    (project / "sub" / "tasks.nix").write_text("{ }\n", encoding="utf-8")
    assert find_tasks_file(project / "sub") == project / "sub" / "tasks.nix"


def test_the_search_walks_up_to_the_nearest_file(project: Path) -> None:
    assert find_tasks_file(project / "sub" / "deeper") == project / "tasks.nix"


@pytest.mark.parametrize("marker", [".git", ".jj"])
def test_the_search_stops_at_the_root_of_a_repository(tmp_path: Path, marker: str) -> None:
    (tmp_path / "tasks.nix").write_text("{ }\n", encoding="utf-8")
    inner = tmp_path / "inner"
    inner.mkdir()
    # A worktree's `.git` is a file, and it marks a root as a directory does.
    (inner / marker).write_text("", encoding="utf-8")
    assert find_tasks_file(inner) is None


def test_the_task_name_and_every_argument_after_it_are_the_tasks() -> None:
    command = parse(["task", "--print-build-logs", "fmt", "--check", "-v", "--print-build-logs"])
    assert command.print_build_logs is True  # type: ignore[attr-defined]  # parse returns the base class
    assert command.name == "fmt"  # type: ignore[attr-defined]  # see above
    assert command.args == ["--check", "-v", "--print-build-logs"]  # type: ignore[attr-defined]  # see above


async def test_no_name_lists_each_task_with_its_description(
    project: Path,
    shared_nix_environment: NixTestEnvironment,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A group is walked into, and a value that is neither a derivation nor a set is no task."""
    monkeypatch.chdir(project / "sub")
    await parse(["task", *shared_nix_environment.pynix_store_args()]).run()
    assert json.loads(capsys.readouterr().out) == {
        "fmt": "Format the tree, hello",
        "lint.ruff": None,
        "lint.zuban": None,
    }


@pytest.mark.forked
def test_completion_offers_the_tasks_of_the_nearest_file(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A string is no task, so ``notATask`` is not offered."""
    monkeypatch.chdir(project / "sub" / "deeper")
    assert set(complete_task(prefix="")) == {"fmt", "lint"}
    assert set(complete_task(prefix="lint.")) == {"lint.ruff", "lint.zuban"}


def test_completion_without_a_file_offers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    assert list(complete_task(prefix="")) == []


def test_the_arguments_of_a_task_complete_file_names_after_the_name(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the name, the arguments answer nothing, so no file sits beside the task names."""
    monkeypatch.chdir(project / "sub")
    assert list(complete_task_args(prefix="", parsed_args=argparse.Namespace())) == []
    assert list(complete_task_args(prefix="de", parsed_args=argparse.Namespace(name="fmt"))) == ["deeper/"]


# --- end to end, in a subprocess --------------------------------------------


def _tasks_nix(nixpkgs_path: str) -> str:
    """A function file whose one argument has a default: ``import <nixpkgs>``, pinned."""
    return f"""{{ pkgs ? import {nixpkgs_path} {{ config = {{ }}; overlays = [ ]; }} }}:
{{
  show = pkgs.writeShellScriptBin "show" ''echo "$PWD" "$@"'';
  fails = pkgs.writeShellScriptBin "fails" "exit 42";
}}
"""


def _task(store_uri: str, cwd: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    argv = [
        sys.executable,
        "-c",
        "import sys; from pynix import main; sys.argv = ['pynix', *sys.argv[1:]]; main()",
        "task",
        "--store",
        store_uri,
        *args,
    ]
    return subprocess.run(  # noqa: S603 -- fixed argv, no shell, every path from the test itself
        argv, capture_output=True, text=True, check=False, env=env, cwd=cwd
    )


def test_a_task_runs_in_the_current_directory_with_its_arguments(
    child_env: dict[str, str],
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    project: Path,
) -> None:
    (project / "tasks.nix").write_text(_tasks_nix(nixpkgs_path), encoding="utf-8")
    cwd = project / "sub"
    result = _task(shared_nix_environment.store_uri, cwd, "show", "a", "--flag", env=child_env)
    assert (result.returncode, result.stdout) == (0, f"{cwd} a --flag\n"), result.stderr


def test_a_task_returns_the_exit_status_of_its_program(
    child_env: dict[str, str],
    shared_nix_environment: NixTestEnvironment,
    nixpkgs_path: str,
    project: Path,
) -> None:
    (project / "tasks.nix").write_text(_tasks_nix(nixpkgs_path), encoding="utf-8")
    result = _task(shared_nix_environment.store_uri, project, "fails", env=child_env)
    assert result.returncode == 42, result.stderr


def test_no_tasks_file_is_an_error(
    child_env: dict[str, str], shared_nix_environment: NixTestEnvironment, tmp_path: Path
) -> None:
    (tmp_path / ".git").mkdir()
    result = _task(shared_nix_environment.store_uri, tmp_path, "fmt", env=child_env)
    assert result.returncode == 1
    assert f"no tasks.nix in {tmp_path}" in " ".join(result.stderr.split())
