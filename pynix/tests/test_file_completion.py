"""What ``--file`` offers before the ``#``, and what a ``~`` does to it.

`pynix/completions/tests/test_nix_equivalence.py` compares the ordinary case
against `nix` itself, and that is the gate. This module states the two things
that comparison cannot: a tilde comes back as a tilde, where `nix` answers the
expanded path, and the expansion still reaches the evaluator. Issue #279.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from pynix._attr_completion import _file_on_the_line, complete_attr, complete_file


def test_a_path_prefix_offers_the_file_and_the_directory(tmp_path: Path) -> None:
    """``Args::completePath`` keeps every glob match, and so does this. A directory ends with ``/``."""
    (tmp_path / "target.nix").write_text("{ }\n", encoding="utf-8")
    (tmp_path / "target-directory").mkdir()
    (tmp_path / "other.nix").write_text("{ }\n", encoding="utf-8")

    offered = set(complete_file(prefix=str(tmp_path / "targe")))

    assert offered == {str(tmp_path / "target.nix"), f"{tmp_path / 'target-directory'}/"}


def test_a_prefix_that_names_nothing_offers_nothing(tmp_path: Path) -> None:
    assert list(complete_file(prefix=str(tmp_path / "absent"))) == []


def test_a_tilde_comes_back_as_a_tilde(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one place this does not answer what ``nix`` answers.

    `nix` offers the expanded path, and its own bash completion puts that into
    ``COMPREPLY``, which bash does not filter. argcomplete keeps a candidate
    only when ``candidate.startswith(prefix)``, so an expanded answer to a
    tilde prefix costs the caller every candidate.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "project.nix").write_text("{ }\n", encoding="utf-8")

    assert set(complete_file(prefix="~/proj")) == {"~/project.nix"}


def test_a_bare_tilde_offers_the_home_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The head of the prefix is ``~`` with no separator after it. Home is a directory, so it ends with ``/``."""
    monkeypatch.setenv("HOME", str(tmp_path))

    assert set(complete_file(prefix="~")) == {"~/"}


@pytest.mark.forked
def test_a_tilde_reaches_the_evaluator_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the ``#`` the path is evaluated, and no directory holds a tilde.

    A shell expands a ``~`` before it runs a command, so a real run never shows
    Nix the tilde. A completion runs before that expansion.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "attrs.nix").write_text('{ alpha = "a"; beta = "b"; }\n', encoding="utf-8")

    offered = set(complete_file(prefix="~/attrs.nix#al"))

    assert offered == {"~/attrs.nix#alpha"}


@pytest.mark.forked
def test_a_warning_of_the_evaluator_stays_off_the_command_line(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """No one forwards the logs of a completion, and what Nix writes to fd 2 lands in the command line."""
    target = tmp_path / "warns.nix"
    target.write_text('builtins.warn "pynix-completion-warning" { alpha = 1; }\n', encoding="utf-8")

    offered = set(complete_file(prefix=f"{target}#al"))

    assert offered == {f"{target}#alpha"}
    assert "pynix-completion-warning" not in capfd.readouterr().err


@pytest.mark.parametrize(
    "after",
    ["--file {target}", "--file={target}", "-f {target}", "--impure --file {target}"],
)
@pytest.mark.forked
def test_a_file_after_the_cursor_reaches_the_attribute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: str
) -> None:
    """``nix build al<TAB> --file F`` answers, so ``--attr al<TAB> --file F`` does too.

    argcomplete parses only the words before the cursor.
    """
    target = tmp_path / "attrs.nix"
    target.write_text("{ alpha = 1; alphabet = 2; beta = 3; }\n", encoding="utf-8")
    typed = "pynix build --attr al"
    monkeypatch.setenv("COMP_LINE", f"{typed} {after.format(target=target)}")
    monkeypatch.setenv("COMP_POINT", str(len(typed)))

    assert set(complete_attr(prefix="al", parsed_args=argparse.Namespace())) == {"alpha", "alphabet"}


def test_the_rest_of_the_word_under_the_cursor_is_not_a_file_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cursor inside ``--fi|le`` leaves ``le`` after it, and that is no flag."""
    monkeypatch.setenv("COMP_LINE", "pynix build --attr --file x.nix")
    monkeypatch.setenv("COMP_POINT", str(len("pynix build --attr --fi")))

    assert _file_on_the_line(argparse.Namespace()) is None
