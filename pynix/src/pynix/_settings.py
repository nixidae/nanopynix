"""Where a repeated ``pynix`` option gets its default from.

Four layers, and the first one that names a value wins:

1. the flag on the command line
2. the environment, as ``PYNIX_<OPTION>`` and ``PYNIX_NIX_<SETTING>``, then
   ``NIX_REMOTE`` for ``store``
3. ``$XDG_CONFIG_HOME/pynix/config.toml``
4. the built-in default

**``pynix._impl.settings`` decides all four, and the parser decides none of
them.** argparse says which options the caller actually named; those win, and
the environment and the file are the layers below them. The order is stated
once, in :func:`pynix._impl.settings.pynix_defaults`.

An option the caller did not name is simply **absent**, because every option is
declared with ``argparse.SUPPRESS``. That is how "absent" is told apart from
"explicitly false", and it is why the ``UNSET`` sentinel that clypi needed is
gone. Issue #214.

The file holds two tables. ``[defaults]`` holds the options that cross the
commands, and ``[nix]`` holds the Nix settings::

    [defaults]
    store = "daemon"
    verbosity = "notice"
    print-build-logs = true

    [nix]
    substituters = ["https://cache.nixos.org/", "https://mine.example/"]
    max-jobs = 8

A ``[nix]`` setting takes the ``nix.conf`` spelling as well as a TOML array,
as ``PYNIX_NIX_*`` does.

**The blocking file read is deliberate.** The read happens in
:meth:`ConfiguredCommand.__init__`, which ``main()`` calls when it builds the
command, and ``main()`` builds the command before it starts any event loop.
There is no loop to block, and ``anyio.Path`` would have nowhere to run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from libpynix import Command, opt, setting_option, verbosity_steps_option
from libpynix._typecheck import no_runtime_type_check
from pynix import _impl
from pynix._verbosity import DEFAULT_VERBOSITY, complete_verbosity, stepped, verbosity_of


@no_runtime_type_check  # a declaration returns a Spec, and the annotation names the value it will hold
def option(help: str, **kwargs: Any) -> Any:  # noqa: A002 -- argparse names the parameter `help`
    """Declare an option whose default comes from the environment or the file.

    Nothing about this declaration depends on the machine that runs it, which
    is what lets ``docs/pynix/reference.md`` stay the same file everywhere.

    A command that declares one of these must inherit :class:`ConfiguredCommand`,
    which is what fills it in. ``tests/meta/test_configured_commands.py`` states
    that rule.
    """
    return opt(help=help, configured=True, **kwargs)


class PynixCommand(Command):
    """The base of every pynix command, which owns which stream carries what.

    **stdout carries the answer of a command, and nothing else.** A caller
    writes ``pynix derivation show ... | jq``, so anything else on stdout
    arrives as data and breaks the reader. Everything a person reads --
    a log of Nix, an error, a usage message about a failure -- goes to stderr.

    **argparse already does this, and clypi did not.** ``ArgumentParser.error``
    writes the usage line and the message to stderr and exits 2, and ``--help``
    writes to stdout because the caller asked for it. ``clypi.Command.print_help``
    wrote to stdout for both cases, so this class carried an override; issue
    #214 deleted it. Measured before that override existed: ``pynix derivation
    show <path>``, which names no option that command takes, put 2165 bytes of
    usage table and a red error box on stdout and left stderr empty.

    The class stays, because every command still shares a base and the rule
    still has to be written down somewhere.
    """

    #: What ``--verbosity`` names, on a command that declares the option, and
    #: ``None`` on every other. ``main`` configures logging with it before the
    #: command runs, so pynix's own events honour it from the start
    #: (nixidae/nixidae#1224).
    verbosity: str | None = None

    # Every command that runs, as `nix` takes it on every command. Not on a
    # group: a group never runs, so a pair given there would reach nothing.
    option: list[tuple[str, str]] = setting_option()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.subcommands:
            cls.specs = {field: spec for field, spec in cls.specs.items() if field != "option"}


def option_pairs(command: Command) -> list[tuple[str, str]]:
    """The ``--option`` pairs of *command*: none for a group, which declares no ``--option``."""
    if isinstance(command, PynixCommand) and not command.subcommands:
        return command.option
    return []


@contextmanager
def running(command: Command) -> Iterator[None]:
    """The ``--option`` pairs and the verbosity of *command*, in scope while it runs.

    ``main`` and the in-process test harness wrap ``run`` in this; the session
    helpers read both, so no command passes them on by hand.

    The configured Nix settings and the pairs are applied here too, once
    around the whole command. A session applies them again, and that is
    harmless. ``key``, ``hash``, ``nar`` and ``fmt`` open no session, so this
    is where ``--extra-experimental-features cnsa`` reaches them.
    """
    verbosity = command.verbosity if isinstance(command, PynixCommand) else None
    with (
        _impl.settings.command_options_of(option_pairs(command)),
        _impl.settings.command_verbosity_of(verbosity),
        _impl.main.applied_nix_settings(),
    ):
        yield


class ConfiguredCommand(PynixCommand):
    """A command whose configuration-backed options resolve when it is built.

    The resolution happens in ``__init__`` rather than in each ``run``, so
    ``self.store`` always holds a value and no command has to ask where it came
    from.

    **The whole precedence lives in** :func:`pynix._impl.settings.pynix_defaults`.
    What the caller typed wins; the environment and the file are the layers
    below it. The parser's only job is to say which options the caller named,
    and ``argparse.SUPPRESS`` is how it says so: an option nobody named is not
    in *values* at all.
    """

    # Every command that runs, as `nix` takes `--verbose` on every command
    # (nixidae/nixidae#1324). None, not a literal level: Nix's compiled-in
    # default (info) stands when no layer names one.
    verbosity: str | None = option(
        "Nix log verbosity: error, warn, notice, info, talkative, chatty, debug, vomit, or 0-7.",
        complete=complete_verbosity,
    )

    # Nix's `-v`, `--quiet` and `--debug`, hidden: they apply on top of
    # `--verbosity`, whatever their place on the line.
    verbosity_steps: list[str] = verbosity_steps_option()

    def __init__(self, **values: Any) -> None:
        super().__init__(**values)
        owned = _impl.settings.configured_fields(type(self))
        named: dict[str, Any] = {field: values[field] for field in owned if field in values}
        #: The options the caller named on the command line. Neither an
        #: environment variable nor the configuration file puts a name in here,
        #: which is what makes this the right question for
        #: ``pynix._impl.build._resolve_namespaced``.
        #:
        #: Public, and not ``_explicit``: the one caller is in another module
        #: now, because the body of ``Build.run`` moved out of the command
        #: module. See ``pynix._impl``.
        #:
        #: Declared here, and not in the class body: an annotated name in the
        #: body is a command-line option, and `frozenset[str]` is not one.
        self.explicit_options: frozenset[str] = frozenset(named)
        resolved = _impl.settings.pynix_defaults(**named)
        for field in owned:
            setattr(self, field, resolved[field])
        if self.verbosity_steps:
            start = DEFAULT_VERBOSITY if self.verbosity is None else verbosity_of(self.verbosity)
            self.verbosity = str(int(stepped(start, self.verbosity_steps)))


# `--file`, `--flake` and `--attr` are not here. They mean the same thing in
# every program that evaluates Nix, and `libpynix.nix_options` declares them
# for all of them since issue #222. That module also keeps the rule this file
# used to state: a declaration lives away from `pynix.target`, which is where
# the code that *reads* one lives, because a command module imports whatever
# declares its options and `pynix.target` pulls `structlog` and the exception
# tree of nanopynix -- 101 ms that a start which evaluates nothing was paying.
# Issue #123.
@no_runtime_type_check  # see option
def store_option(help: str = "Store URI to use.") -> str:  # noqa: A002 -- see option
    value: str = option(help)
    return value


@no_runtime_type_check  # see option
def eval_store_option() -> str | None:
    value: str | None = option("Store URI to evaluate with. Defaults to --store.")
    return value


@no_runtime_type_check  # see option
def print_build_logs_option() -> bool:
    value: bool = option(
        "Print build log lines to stderr.",
        # The negative exists because the default can be true, and an option
        # that a configuration file turns on must stay possible to turn off.
        # `argparse.BooleanOptionalAction` writes both halves.
        negatable=True,
    )
    return value


@no_runtime_type_check  # see option
def darwin_builder_snapshot_option() -> str | None:
    value: str | None = option(
        "The directory of the --darwin-builder snapshot: a booted macOS guest that "
        "`darwin_builder.py save` wrote, with snapshot.json naming QEMU and its arguments."
    )
    return value


@no_runtime_type_check  # see option
def linux_builder_guest_option() -> str | None:
    value: str | None = option(
        "The manifest of the --linux-builder guest: the store path that "
        "`nix build --file nanopynix internal.linuxBuilder.manifest` prints. For debugging: "
        "PYNIX_LINUX_BUILDER_DEBUG=1 sends the guest journal to console.log and keeps the VM's "
        "directory; PYNIX_LINUX_BUILDER_NESTED=1 or 0 forces nested virtualization on or off."
    )
    return value
