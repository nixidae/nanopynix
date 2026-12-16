"""``pynix.api``: what ``pynix eval`` and ``pynix build`` do, as functions that return."""

from __future__ import annotations

from pathlib import Path

import pytest
from anyio import Path as AnyioPath
from huggorm.testing.environment import LINUX_CHROOT_BUILD, NixTestEnvironment

from pynix.api import (
    BuildTargetError,
    EvaluationTarget,
    EvaluationTargetError,
    build,
    evaluate_json,
    evaluated,
    evaluated_expression,
)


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


def _derivation(name: str, text: str) -> str:
    return f"""derivation {{
      name = "{name}";
      system = builtins.currentSystem;
      builder = "/bin/sh";
      args = [ "-c" "echo {text} > $out" ];
    }}"""


@LINUX_CHROOT_BUILD
async def test_build_returns_each_target_with_its_outputs(
    shared_nix_environment: NixTestEnvironment, tmp_path: Path
) -> None:
    nix_file = tmp_path / "pkgs.nix"
    nix_file.write_text(
        f"{{ a = {_derivation('pynix-api-a', tmp_path.name)}; b = {_derivation('pynix-api-b', tmp_path.name)}; }}"
    )

    built = await build(
        [_target(file=str(nix_file), attr="a"), _target(file=str(nix_file), attr="b")],
        store=shared_nix_environment.store_uri,
    )

    assert [target.attr for target in built] == ["a", "b"]
    assert built[0].drv_path.endswith("-pynix-api-a.drv")
    out = built[1].outputs["out"]
    assert out.endswith("-pynix-api-b")
    assert await AnyioPath(shared_nix_environment.physical_path(out)).read_text() == f"{tmp_path.name}\n"


async def test_build_of_nothing_raises() -> None:
    with pytest.raises(BuildTargetError, match="nothing to build"):
        await build([])


async def test_build_of_a_target_with_no_source_raises() -> None:
    with pytest.raises(EvaluationTargetError, match="either --file or --flake is required"):
        await build([_target()])
