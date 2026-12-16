"""``pynix.api``: the evaluation of ``pynix eval``, as a function that returns."""

from __future__ import annotations

from pathlib import Path

import pytest
from huggorm.testing.environment import NixTestEnvironment

from pynix.api import EvaluationTarget, EvaluationTargetError, evaluate_json, evaluated, evaluated_expression


def _target(*, file: str | None = None, attr: str | None = None, expr: str | None = None) -> EvaluationTarget:
    return EvaluationTarget(file=file, attr=attr, flake=None, expr=expr)


async def test_evaluate_json_returns_the_value(shared_nix_environment: NixTestEnvironment, tmp_path: Path) -> None:
    nix_file = tmp_path / "app.nix"
    nix_file.write_text("{ web = { replicas = 2; }; }")

    found = await evaluate_json(_target(file=str(nix_file), attr="web"), store=shared_nix_environment.store_uri)

    assert found == {"replicas": 2}


async def test_apply_runs_before_the_value_returns(shared_nix_environment: NixTestEnvironment) -> None:
    found = await evaluate_json(_target(expr="20"), store=shared_nix_environment.store_uri, apply="x: x + 1")

    assert found == 21


async def test_evaluated_hands_out_the_value_inside_the_block(shared_nix_environment: NixTestEnvironment) -> None:
    async with evaluated(_target(expr='"hello"'), store=shared_nix_environment.store_uri) as value:
        assert await value.coerce_to_string() == "hello"


async def test_evaluated_expression_is_impure(shared_nix_environment: NixTestEnvironment) -> None:
    """An expression from stdin may read the environment, as ``nix eval --file -`` may."""
    async with evaluated_expression('builtins.getEnv "HOME" != null', store=shared_nix_environment.store_uri) as value:
        assert await value.to_json() == "true"


async def test_a_target_with_no_source_raises() -> None:
    with pytest.raises(EvaluationTargetError, match="--file, --flake or --expr"):
        await evaluate_json(_target())


async def test_a_contradicting_target_raises_and_does_not_exit(tmp_path: Path) -> None:
    with pytest.raises(EvaluationTargetError, match="--expr cannot be combined"):
        await evaluate_json(_target(file=str(tmp_path / "x.nix"), expr="1"))
