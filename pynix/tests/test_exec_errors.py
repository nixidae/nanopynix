"""A program that cannot run is one error line, not a traceback (nixidae/nixidae#1469)."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import NoReturn

import pytest

from pynix._impl import develop, run


def _refuse(path: str, _argv: list[str]) -> NoReturn:
    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)


@pytest.mark.parametrize("prefix", [(), ("pynix-store-exec",)], ids=["direct", "helper"])
def test_run_names_the_program_it_could_not_execute(
    prefix: tuple[str, ...], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(os, "execv", _refuse)
    monkeypatch.setattr(os, "execvp", _refuse)
    resolved = run.ResolvedProgram(program="/nix/store/aaaa-hello/bin/hello", exec_prefix=list(prefix))

    with pytest.raises(SystemExit) as exited:
        run.exec_program(resolved, [])

    assert exited.value.code == 1
    assert "unable to execute" in capsys.readouterr().err


def test_develop_names_the_shell_it_could_not_execute(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(os, "execvp", _refuse)

    with pytest.raises(SystemExit) as exited:
        develop._exec_bash(tmp_path / "rc", interactive=False)

    assert exited.value.code == 1
    assert "unable to execute 'bash'" in capsys.readouterr().err
