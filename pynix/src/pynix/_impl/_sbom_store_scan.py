"""Scans of store paths, kept in a Nix store as derivation outputs.

Each scanned path gets one derivation: the scanner program
(``nix/sbom-scanner``) run on the path, its JSON as the output. The
derivation names the scanner's store path and the scanned path, so its
output path is the cache key, and any store or substituter that holds the
output answers. The build runs on the store that holds the scanned path:
no NAR crosses the network, only the scan.

pynix's Nix build writes ``sbom_scanner.json`` next to this module. A pynix
without it (an editable install) has no scanner, and :func:`baked_scanner`
answers None.
"""

from __future__ import annotations

import io
import json
import posixpath
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import PurePosixPath
from typing import Final, cast

import anyio
import structlog
from huggorm import AsyncStore, FileType, SourceAccessor
from huggorm.errors import NixError

from pynix._impl._sbom_embedded import Package, package_of_json

log = structlog.get_logger(__name__)

#: Scan builds started at once on the build store.
BUILDS: Final = 32


@dataclass(frozen=True, slots=True)
class AccessorTree:
    """A store path read through its store's accessor: on a remote store,
    the path's NAR, fetched once and held in memory."""

    accessor: SourceAccessor
    store_path: str

    def _inside(self, path: PurePosixPath) -> str:
        relative = path.relative_to(self.store_path)
        return "/" + relative.as_posix() if relative.parts else "/"

    def regular_files(self) -> Iterator[tuple[PurePosixPath, bool]]:
        pending = [""]
        while pending:
            relative = pending.pop()
            current = "/" + relative
            entry = self.accessor.lstat(current)
            if entry.type() == FileType.REGULAR:
                yield PurePosixPath(self.store_path, relative), entry.is_executable()
            elif entry.type() == FileType.DIRECTORY:
                pending.extend(
                    f"{relative}/{name}".lstrip("/") for name in sorted(self.accessor.read_directory(current))
                )

    def read(self, path: PurePosixPath) -> bytes:
        return self.accessor.read_file(self._inside(path))

    def open(self, path: PurePosixPath) -> io.BufferedIOBase:
        return io.BytesIO(self.read(path))


@dataclass(frozen=True, slots=True)
class Scanner:
    """The scanner program, by its store path, and the system it runs on."""

    root: str
    program: str
    system: str


def baked_scanner() -> Scanner | None:
    """The scanner pynix's Nix build names, or None for a pynix built another way."""
    baked = resources.files("pynix._impl").joinpath("sbom_scanner.json")
    if not baked.is_file():
        return None
    data = cast("dict[str, str]", json.loads(baked.read_text()))
    return Scanner(root=data["root"], program=data["program"], system=data["system"])


def scan_derivation(scanner: Scanner, path: str) -> dict[str, object]:
    """The derivation that scans *path*, in Nix's JSON format, version 4."""
    name = f"sbom-scan-{posixpath.basename(path)}"[:211]
    return {
        "version": 4,
        "name": name,
        "system": scanner.system,
        "builder": scanner.program,
        "args": [path],
        # `out` empty: Nix fills in the output path, here and in `outputs`.
        # `preferLocalBuild`: the scan reads a path the store holds, so a
        # remote builder would only copy it there first.
        "env": {
            "name": name,
            "builder": scanner.program,
            "system": scanner.system,
            "out": "",
            "preferLocalBuild": "1",
        },
        "inputs": {"srcs": sorted({posixpath.basename(scanner.root), posixpath.basename(path)}), "drvs": {}},
        "outputs": {"out": {}},
    }


def parse_scan(text: bytes) -> tuple[Package, ...]:
    """The packages one scan output lists."""
    return tuple(package_of_json(p) for p in cast("list[dict[str, object]]", json.loads(text)))


class StoreScans:
    """An embedded-scan cache (``pynix.bom.EmbeddedCache``) in *store*, the store that holds the scanned paths.

    :meth:`known` builds the scan of each path it is asked for, so it
    answers for every path *store* can build one for. :meth:`keep` has
    nothing to do. A path whose scan fails to build gets no answer, and the
    caller reads it itself.

    *source* holds the scanner's closure, and gives it to *store* once.
    """

    def __init__(self, store: AsyncStore, source: AsyncStore, scanner: Scanner) -> None:
        self.store = store
        self.source = source
        self.scanner = scanner
        self._copied = False

    async def _give_scanner(self) -> None:
        if self._copied:
            return
        root = await self.source.parse_store_path(self.scanner.root)
        if self.source is not self.store:
            await self.source.copy_closure(self.store, [root], check_sigs=False)
        self._copied = True

    async def _scan(self, path: str) -> tuple[Package, ...] | None:
        try:
            return await self._build(path)
        except NixError:
            log.debug("sbom_scan_build_failed", path=path, exc_info=True)
            return None

    async def _build(self, path: str) -> tuple[Package, ...] | None:
        drv = await self.store.add_derivation(json.dumps(scan_derivation(self.scanner, path)))
        target = await self.store.parse_derived_path(f"{await self.store.print_store_path(drv)}^out")
        (result,) = await self.store.build_paths_with_results([target])
        success = result.success()
        if success is None:
            return None
        accessor = await self.store.get_fs_accessor(success.built_outputs()["out"].out_path())
        if accessor is None:
            return None
        return parse_scan(accessor.read_file("/"))

    async def known(self, paths: Sequence[str], scanner: str) -> Mapping[str, tuple[Package, ...]]:
        del scanner  # the scanner's store path keys each scan; SCANNER adds nothing
        await self._give_scanner()
        found: dict[str, tuple[Package, ...]] = {}
        builds = anyio.CapacityLimiter(BUILDS)

        async def scan(path: str) -> None:
            async with builds:
                packages = await self._scan(path)
            if packages is not None:
                found[path] = packages

        async with anyio.create_task_group() as group:
            for path in paths:
                group.start_soon(scan, path)
        return found

    async def keep(self, scans: Mapping[str, tuple[Package, ...]], scanner: str) -> None:
        del scans, scanner
