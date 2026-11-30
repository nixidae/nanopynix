"""`pynix`, the program: lazy imports first, then pynix.

Outside the `pynix` package, because Python runs `pynix/__init__.py` before any
module in it, and that file imports the whole CLI. Installed in
`pynix/__init__.py`, the hook made every later import of a program that uses
pynix as a library lazy too: solid-kubernetes' CLI imports `pynix.fod`, and
OpenTelemetry's `_pb2` modules, which import their dependencies only to
register them, failed there (nixidae/nixidae#1714).
"""

from __future__ import annotations

import deferimport

# Every module that loads after this line imports lazily, so a plain import
# at the top of a module costs nothing until a name is used. A runtime type
# checker needs real objects, and `DEFERIMPORT=eager` makes this a no-op.
#
# Denied, so eager: rapidfuzz picks its native module inside
# `with contextlib.suppress(ImportError):`, where an import goes lazy, so its
# fallback never ran and the first call raised. pynix/tests/test_lazy_imports.py
# resolves every lazy import to find the next one.
deferimport.install("deny=rapidfuzz")

from pynix import main  # noqa: E402 -- after the install, so pynix's imports go lazy

__all__ = ["main"]
