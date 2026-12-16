"""The errors pynix raises for a failure of its own, as opposed to one of Nix.

A caller that uses pynix as a library catches :class:`PynixError`, and
``huggorm.errors.NixError`` for a failure of Nix. The command line prints
either one as a single line and exits 1 (``pynix._impl.main.run``).
"""

from __future__ import annotations


class PynixError(Exception):
    """A request that pynix refuses, or cannot carry out."""
