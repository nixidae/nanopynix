"""The suite runs under beartype's import hook, with deferimport off.

A suite that loses the hook still reports every test as passed, so these tests
are the only place that notices. ``nanopynix_testing.beartype_hook`` gives the
mechanism.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import sys
import typing

import deferimport
import pytest
from beartype.roar import BeartypeCallHintParamViolation

import pynix
from pynix._option_paths import split_path


def test_the_import_hook_is_installed() -> None:
    assert "beartype.claw" in sys.modules


def test_a_wrong_argument_raises() -> None:
    with pytest.raises(BeartypeCallHintParamViolation):
        split_path(42)  # type: ignore[arg-type]  # the wrong type is the point of the test


def test_imports_are_eager_under_beartype() -> None:
    assert deferimport.installed() is None


def test_every_protocol_is_runtime_checkable() -> None:
    # beartype checks a Protocol in a hint with isinstance, so a hint naming
    # one that is not runtime-checkable makes its function undecoratable: a
    # BeartypeClawDecorWarning on stderr of every pynix command.
    missing = []
    for module in pkgutil.walk_packages(pynix.__path__, "pynix."):
        for _, cls in inspect.getmembers(importlib.import_module(module.name), inspect.isclass):
            # `_is_runtime_protocol` is what @runtime_checkable sets; typing has no public reader.
            if typing.is_protocol(cls) and not cls._is_runtime_protocol and cls.__module__ == module.name:
                missing.append(f"{cls.__module__}.{cls.__qualname__}")
    assert missing == []
