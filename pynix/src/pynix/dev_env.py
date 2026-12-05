"""The build environment of a derivation named by its ``.drv`` path: a library API.

``pynix develop`` and ``pynix print-dev-env`` evaluate a target to find its
derivation. A caller that already holds the ``.drv`` path (an SBOM's
``nix:drvPath``) has nothing to evaluate, and calls
:func:`build_environment` with the path itself. The steps are those of
``src/nix/develop.cc``: rewrite the derivation so that its builder is
``get-env.sh``, build it, and read the JSON it wrote.

:func:`make_rc_script` turns the result into the bash that restores it.
"""

from __future__ import annotations

from anyio import Path as AnyioPath
from huggorm import AsyncStore
from huggorm.devshell import awrite_dev_shell_derivation
from huggorm.errors import NixError

from pynix._dev_env import (
    GET_ENV_SH as GET_ENV_SH,
    BuildEnvironment as BuildEnvironment,
    DevEnvError as DevEnvError,
    make_rc_script as make_rc_script,
)
from pynix._store_layout import StoreLayout


async def build_environment(
    store: AsyncStore, drv_path: str, *, build_store: AsyncStore | None = None
) -> BuildEnvironment:
    """The build environment of *drv_path*, a derivation that *store* holds.

    *build_store* builds the environment, and *store* when it is None.
    Raises :class:`DevEnvError` when the derivation cannot dump its
    environment (its builder is not bash), the build fails, or the build
    writes nothing. The message of a Nix error keeps Nix's colours, and the
    error is the cause.
    """
    builder = store if build_store is None else build_store
    try:
        shell_drv = await awrite_dev_shell_derivation(
            store, await store.parse_store_path(drv_path), await AnyioPath(GET_ENV_SH).read_bytes()
        )
    except NixError as exc:
        raise DevEnvError(str(exc)) from exc
    shell_drv_path = await store.print_store_path(shell_drv)
    if (error := await build_error(store, builder, shell_drv_path)) is not None:
        raise DevEnvError(f"failed to build the development environment: {error}") from error

    # `get-env.sh` writes to whichever output it is given, so take the first
    # output that has anything in it. develop.cc:303 does the same.
    layout = await StoreLayout.of(builder)
    for output in (await store.query_derivation_output_map(shell_drv)).values():
        candidate = AnyioPath(layout.to_disk(await store.print_store_path(output)))
        if await candidate.is_file() and (await candidate.stat()).st_size:
            return BuildEnvironment.from_json(await candidate.read_text())
    raise DevEnvError(f"the build environment of {drv_path} is empty")


async def build_error(eval_store: AsyncStore, build_store: AsyncStore, drv_path: str) -> NixError | None:
    """Build every output of *drv_path*, and give the first failure, or None."""
    derived = await build_store.parse_derived_path(f"{drv_path}^*")
    separate_eval_store = eval_store if eval_store is not build_store else None
    results = await build_store.build_paths_with_results([derived], eval_store=separate_eval_store)
    return next((error for result in results if (error := result.error()) is not None), None)
