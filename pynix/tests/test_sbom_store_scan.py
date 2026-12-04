"""Scans kept in a Nix store as derivation outputs: the derivation, its output, and a build that fails."""

from __future__ import annotations

import json
from pathlib import Path

from huggorm import AsyncStore
from test_sbom_embedded_store import DUMMY, _tools

from pynix._impl._sbom_embedded import scan
from pynix._impl._sbom_store_scan import Scanner, StoreScans, parse_scan, scan_derivation
from pynix.bom import package_json


async def _scanner(store: AsyncStore, tmp_path: Path) -> Scanner:
    tree = tmp_path / "scanner"
    (tree / "lib").mkdir(parents=True)
    (tree / "lib" / "scan.py").write_text("")
    root = await store.print_store_path(await store.add_path_to_store("pynix-sbom-scanner", str(tree)))
    return Scanner(root=root, program=f"{root}/lib/scan.py", system="x86_64-linux")


async def test_the_scan_derivation_runs_the_scanner_on_the_path_and_reads_both(tmp_path: Path) -> None:
    store = AsyncStore(DUMMY)
    scanner = await _scanner(store, tmp_path)
    path = await store.print_store_path(await store.add_path_to_store("tools-1.0", str(_tools(tmp_path / "t"))))

    drv = await store.read_derivation(await store.add_derivation(json.dumps(scan_derivation(scanner, path))))

    assert await drv.builder() == scanner.program
    assert list(await drv.args()) == [path]
    assert sorted([await store.print_store_path(p) for p in await drv.input_srcs()]) == sorted([scanner.root, path])


async def test_a_new_scanner_is_a_new_derivation(tmp_path: Path) -> None:
    store = AsyncStore(DUMMY)
    scanner = await _scanner(store, tmp_path)
    moved = Scanner(root=scanner.root, program=f"{scanner.root}/lib/other.py", system=scanner.system)
    path = "/nix/store/00000000000000000000000000000000-tools-1.0"

    assert scan_derivation(scanner, path) != scan_derivation(moved, path)


def test_a_scan_output_reads_back_as_the_scan(tmp_path: Path) -> None:
    tree = _tools(tmp_path / "tools")
    packages = scan(tree, "/nix/store/00000000000000000000000000000000-tools-1.0")
    output = json.dumps([package_json(p) for p in packages], sort_keys=True).encode()

    assert packages
    assert parse_scan(output) == packages


async def test_a_path_whose_scan_fails_to_build_gets_no_answer(tmp_path: Path) -> None:
    store = AsyncStore(DUMMY)
    scanner = await _scanner(store, tmp_path)
    path = await store.print_store_path(await store.add_path_to_store("tools-1.0", str(_tools(tmp_path / "t"))))

    assert await StoreScans(store, store, scanner).known([path], "") == {}
