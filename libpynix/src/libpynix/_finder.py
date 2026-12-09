"""argcomplete's finder, with the rule for a positional that takes the rest of the line.

Imported only by :func:`libpynix.command.complete`, so a run that is not a
completion never loads argcomplete.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from typing import Any, override

from argcomplete.finders import CompletionFinder


def _remainder(parser: argparse.ArgumentParser, parsed_args: argparse.Namespace) -> argparse.Action | None:
    """The remainder positional of *parser*, once the words already typed have reached it.

    It has been reached when every positional before it holds a value. One
    with no positional before it is reached when it holds a word.
    """
    positionals = [action for action in parser._actions if not action.option_strings]  # noqa: SLF001 -- argparse names no public way to list the actions of a parser
    for index, action in enumerate(positionals):
        if action.nargs != argparse.REMAINDER:
            continue
        before = positionals[:index]
        if before:
            return action if all(hasattr(parsed_args, earlier.dest) for earlier in before) else None
        return action if getattr(parsed_args, action.dest, None) else None
    return None


class Finder(CompletionFinder):
    """After a remainder positional starts, every word is its own: no option of the program is offered.

    ``pynix task fmt --<Tab>`` offered ``--store`` and ``--verbosity``, and a
    caller who took one gave it to the task, not to pynix.
    """

    @override
    def collect_completions(
        self, active_parsers: list[argparse.ArgumentParser], parsed_args: argparse.Namespace, cword_prefix: str
    ) -> list[str]:
        action = _remainder(active_parsers[-1], parsed_args)
        if action is None:
            return super().collect_completions(active_parsers, parsed_args, cword_prefix)
        # argcomplete's convention: `completer` is set on the action, and argparse declares no such attribute.
        completer: Any = getattr(action, "completer", None)
        if completer is None:
            return []
        answer = completer(prefix=cword_prefix, action=action, parser=active_parsers[-1], parsed_args=parsed_args)
        described = answer if isinstance(answer, Mapping) else dict.fromkeys(answer, "")
        found = [candidate for candidate in described if self.validator(candidate, cword_prefix)]
        for candidate in found:
            self._display_completions[candidate] = described[candidate]
        return found
