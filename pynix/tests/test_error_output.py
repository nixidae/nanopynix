"""``error_exit`` puts a message of Nix on stderr, and keeps its colour.

The subject is one line of :func:`pynix._util.error_exit`. Every test here
toggles that line, rather than asserting the shape of the output alone: the
control renders the same message the way the function rendered it before, and
shows the damage that the current form avoids.
"""

from __future__ import annotations

import io

import pytest
from huggorm.errors import EvalError, NixError, SysError
from rich.console import Console
from rich.text import Text

from pynix import _util
from pynix._error_hints import USE_CGROUPS_HINT, sandbox_path_hint
from pynix._impl import main
from pynix._util import StorePathError

# What Nix sends for `error: value is a string`, with its own colour. `\x1b[`
# starts each escape, `31;1m` is bold red, and `0m` ends the run.
NIX_MESSAGE = "\x1b[31;1merror:\x1b[0m \x1b[35;1mvalue is a string\x1b[0m"
PLAIN_WORDS = "error: value is a string"


def _render(message: str | Text, *, terminal: bool, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run ``error_exit`` against a console this test owns, and return what it wrote."""
    buffer = io.StringIO()
    monkeypatch.setattr(_util, "error_console", Console(file=buffer, force_terminal=terminal, width=200))
    with pytest.raises(SystemExit):
        _util.error_exit(message)
    return buffer.getvalue()


def test_a_message_of_nix_keeps_its_colour_on_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The colour arrives as a style of rich, and the words stay whole."""
    written = _render(NIX_MESSAGE, terminal=True, monkeypatch=monkeypatch)

    # `Text.from_ansi` is the reader here, and not the subject: it turns the
    # escapes back into styles, so `.plain` is what a terminal shows.
    assert PLAIN_WORDS in Text.from_ansi(written).plain
    # Bold magenta, which is what `35;1m` of Nix means. rich writes its own
    # form of the same style, with the attribute first.
    assert "\x1b[1;35m" in written


def test_interpolation_breaks_the_same_message() -> None:
    """The control, and the reason ``error_exit`` takes a ``Text``.

    ``ReprHighlighter`` matches the ``[`` and the ``35`` of the escape and
    styles each one, so the escape byte of Nix ends up in front of a style of
    rich and the words break apart. This is the shape ``error_exit`` used, and
    it must stay a failure.
    """
    buffer = io.StringIO()
    Console(file=buffer, force_terminal=True, width=200).print(f"[red]Error:[/red] {NIX_MESSAGE}")
    written = buffer.getvalue()

    # The escape byte survives with nothing after it, because rich took the
    # bracket for itself.
    assert "\x1b\x1b[1m[" in written
    assert PLAIN_WORDS not in written


def test_no_terminal_drops_the_colour_and_keeps_the_words(monkeypatch: pytest.MonkeyPatch) -> None:
    """`pynix ... 2> file` reads the words, and no escape."""
    written = _render(NIX_MESSAGE, terminal=False, monkeypatch=monkeypatch)

    assert PLAIN_WORDS in written
    assert "\x1b" not in written


def test_a_message_of_pynix_is_not_read_as_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bracket in a message pynix wrote reaches the reader.

    ``NixError`` renders as ``[TypeError] ...``, and a caller passes that to
    ``error_exit``. A ``Text`` is never markup, so the tag stays text whatever
    rich would otherwise make of it.
    """
    written = _render("[TypeError] value is a string", terminal=False, monkeypatch=monkeypatch)

    assert "[TypeError] value is a string" in written


def test_error_exit_chains_the_cause() -> None:
    """``--debug`` keeps the real reason. See the *cause* parameter."""
    original = ValueError("the real reason")

    with pytest.raises(SystemExit) as caught:
        _util.error_exit("something went wrong", cause=original)

    assert caught.value.__cause__ is original


def test_error_exit_writes_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    """The module console, and not the one a test substitutes.

    Every other test here replaces ``error_console``, so nothing else proves
    that the real one goes to stderr. stdout carries the answer of a command.
    """
    with pytest.raises(SystemExit):
        _util.error_exit("something went wrong")
    captured = capsys.readouterr()

    assert "something went wrong" in captured.err
    assert captured.out == ""


def test_a_failure_of_nix_is_printed_in_the_words_of_nix(monkeypatch: pytest.MonkeyPatch) -> None:
    """One marker, and not three.

    `str(exc)` read `[EvalError] error: ...`: the class came from
    `NixError`, `error:` comes from Nix, and `Error:` came from `error_exit`.
    `pynix._impl.main.run` prints `exc.colored`, which is the line the `nix`
    CLI prints for the same failure.
    """
    buffer = io.StringIO()
    monkeypatch.setattr(main, "error_console", Console(file=buffer, force_terminal=False, width=200))

    async def _fail() -> None:
        raise EvalError(NIX_MESSAGE)

    with pytest.raises(SystemExit):
        main.run(_fail)

    written = buffer.getvalue()
    assert PLAIN_WORDS in written
    assert "[EvalError]" not in written
    assert "Error:" not in written


def test_a_failure_of_nix_keeps_its_colour_on_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same reader as `error_exit` uses, for the same reason."""
    buffer = io.StringIO()
    monkeypatch.setattr(main, "error_console", Console(file=buffer, force_terminal=True, width=200))

    async def _fail() -> None:
        raise EvalError(NIX_MESSAGE)

    with pytest.raises(SystemExit):
        main.run(_fail)

    written = buffer.getvalue()
    assert PLAIN_WORDS in Text.from_ansi(written).plain
    assert "\x1b[1;35m" in written


def test_a_failure_that_is_not_nix_keeps_its_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    """`NixError` and nothing wider. A `TypeError` here is a defect of this repository."""
    buffer = io.StringIO()
    monkeypatch.setattr(main, "error_console", Console(file=buffer, force_terminal=False, width=200))

    async def _fail() -> None:
        raise TypeError("a defect")

    with pytest.raises(TypeError, match="a defect"):
        main.run(_fail)

    assert buffer.getvalue() == ""


def test_a_refusal_of_pynix_is_one_line_and_exit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    """A library function raises `PynixError`; only the entry point turns it into an exit."""
    buffer = io.StringIO()
    monkeypatch.setattr(_util, "error_console", Console(file=buffer, force_terminal=False, width=200))

    async def _fail() -> None:
        _util._split_store_path("/tmp/x", "/nix/store")

    with pytest.raises(SystemExit) as exit_info:
        main.run(_fail)

    assert exit_info.value.code == 1
    assert isinstance(exit_info.value.__cause__, StorePathError)
    assert buffer.getvalue() == "Error: /tmp/x is not inside /nix/store\n"


# What `pynix build` against a store of the user reported on a host with
# `use-cgroups = true` (nixidae/nixidae#1037).
CGROUP_MESSAGE = (
    'error: creating cgroup "/sys/fs/cgroup/user.slice/user-1000.slice/session-263.scope/nix-build-pid-1630457-0": '
    "Permission denied"
)


# What `pynix build --namespaced` reported for a sandbox path that only root
# can read (nixidae/nixidae#1072): a plain `NixError`, with the trace.
SANDBOX_MESSAGE = (
    "error:\n"
    "       … while setting up the build environment\n"
    "\n"
    '       error: getting attributes of path "/var/cache/ccache/cache": Permission denied'
)


def _run_failing(exc: Exception, monkeypatch: pytest.MonkeyPatch) -> str:
    buffer = io.StringIO()
    monkeypatch.setattr(main, "error_console", Console(file=buffer, force_terminal=False, width=400))

    async def _fail() -> None:
        raise exc

    with pytest.raises(SystemExit):
        main.run(_fail)
    return buffer.getvalue()


def test_a_build_cgroup_failure_keeps_the_words_of_nix_and_adds_the_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    written = _run_failing(SysError(CGROUP_MESSAGE), monkeypatch)

    assert written.splitlines() == [CGROUP_MESSAGE, USE_CGROUPS_HINT]


def test_a_sandbox_path_the_user_cannot_read_gets_the_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    written = _run_failing(NixError(SANDBOX_MESSAGE), monkeypatch)

    assert written.splitlines() == [*SANDBOX_MESSAGE.splitlines(), sandbox_path_hint("/var/cache/ccache/cache")]


@pytest.mark.parametrize(
    "exc",
    [
        # `daemon.cc:277`: the cgroup of the daemon, not of a build.
        SysError(
            "error: creating cgroup '/sys/fs/cgroup/system.slice/nix-daemon.service/supervisor': Permission denied"
        ),
        SysError('error: opening file "/nix/store/x": Permission denied'),
        EvalError(CGROUP_MESSAGE),
        # An absent path: `path?` is the way past it, and that is not this hint.
        NixError(SANDBOX_MESSAGE.replace("Permission denied", "No such file or directory")),
        # The same words outside the setup of a build.
        SysError('error: getting attributes of path "/var/cache/ccache/cache": Permission denied'),
    ],
)
def test_another_failure_gets_no_hint(exc: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "hint:" not in _run_failing(exc, monkeypatch)
