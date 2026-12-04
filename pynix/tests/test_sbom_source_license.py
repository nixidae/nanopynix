"""Licenses read from a package's source repository: which fetch each record names, and what its license files say."""

from __future__ import annotations

import sys
from pathlib import Path

from huggorm.testing.environment import NixTestEnvironment

from pynix import _util
from pynix._impl._sbom_model import Inventory, License, Record, Source
from pynix._impl._sbom_source_license import (
    MIN_SCORE,
    Fetch,
    concluded,
    detect,
    fetch_of,
    with_source_licenses,
)


def _record(name: str, source: Source | None, licenses: tuple[License, ...] = ()) -> Record:
    return Record(
        path=f"/nix/store/00000000000000000000000000000000-{name}", name=name, source=source, licenses=licenses
    )


def test_a_release_download_names_its_repository_at_the_releases_tag() -> None:
    url = "https://github.com/opentofu/terraform-provider-random/releases/download/v3.9.1/terraform-provider-random_3.9.1_linux_amd64.zip"
    fetch = fetch_of(_record("terraform-provider-hashicorp-random", Source(urls=(url,), hash=None)))

    assert fetch is not None
    assert dict(fetch.attrs) == {
        "type": "github",
        "owner": "opentofu",
        "repo": "terraform-provider-random",
        "ref": "v3.9.1",
    }
    assert fetch.where == "https://github.com/opentofu/terraform-provider-random@v3.9.1"


def test_an_archive_names_its_repository_at_its_revision() -> None:
    url = "https://github.com/OpenNMT/CTranslate2/archive/refs/tags/v4.8.4.tar.gz"
    fetch = fetch_of(_record("ctranslate2", Source(urls=(url,), hash=None)))

    assert fetch is not None
    assert dict(fetch.attrs)["ref"] == "v4.8.4"


def test_a_git_fetch_names_its_repository_on_any_forge() -> None:
    on_github = _record(
        "ctranslate2",
        Source(urls=(), hash=None, repository="https://github.com/OpenNMT/CTranslate2.git", rev="refs/tags/v4.8.4"),
    )
    elsewhere = _record(
        "tool", Source(urls=(), hash=None, repository="https://gitlab.com/group/tool.git", rev="a" * 40)
    )

    assert (found := fetch_of(on_github)) is not None
    assert dict(found.attrs) == {"type": "github", "owner": "OpenNMT", "repo": "CTranslate2", "ref": "v4.8.4"}
    assert (other := fetch_of(elsewhere)) is not None
    assert dict(other.attrs) == {"type": "git", "url": "https://gitlab.com/group/tool.git", "rev": "a" * 40}


def test_a_record_without_a_known_source_names_no_fetch() -> None:
    assert (
        fetch_of(_record("glibc", Source(urls=("https://ftp.gnu.org/gnu/glibc/glibc-2.44.tar.xz",), hash=None))) is None
    )
    assert fetch_of(_record("source", None)) is None


def test_a_conclusion_takes_each_license_identified_with_confidence_once() -> None:
    assert concluded([("MIT", 0.99), ("MIT", 0.95), ("Apache-2.0", MIN_SCORE), ("GPL-2.0-only", 0.5)]) == (
        "Apache-2.0",
        "MIT",
    )


def _detector(tmp_path: Path) -> str:
    """askalono's `identify` as far as the code reads it: the license a file names in its first line."""
    program = tmp_path / "askalono"
    program.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "path = sys.argv[-1]\n"
        "first = open(path).readline().strip()\n"
        "if not first.startswith('SPDX:'):\n"
        "    print(json.dumps({'path': path, 'error': 'Confidence threshold not high enough'}))\n"
        "    sys.exit(1)\n"
        "print(json.dumps({'path': path, 'result': {'score': 0.99, 'license': {'name': first[5:]}}}))\n"
    )
    program.chmod(0o755)
    return str(program)


def _tree(root: Path) -> Path:
    root.mkdir()
    (root / "LICENSE").write_text("SPDX:MPL-2.0\n")
    (root / "README.md").write_text("SPDX:GPL-3.0-only\n")
    (root / "vendor").mkdir()
    (root / "vendor" / "LICENSE").write_text("SPDX:BSD-3-Clause\n")
    return root


async def test_a_file_askalono_cannot_name_counts_for_nothing(tmp_path: Path) -> None:
    files = {"LICENSE": b"SPDX:MPL-2.0\n", "COPYING": b"no license text\n"}
    assert await detect(_detector(tmp_path), files) == ("MPL-2.0",)


class _Local:
    """An adapter that names a directory on this host, as `fetchTree` reads a path."""

    def __init__(self, tree: Path) -> None:
        self.tree = tree

    def fetch(self, record: Record) -> Fetch | None:
        if record.name != "provider":
            return None
        return Fetch(attrs=(("path", str(self.tree)), ("type", "path")), where=f"{self.tree}@local")


async def test_a_record_with_no_license_takes_its_sources_as_a_conclusion(
    shared_nix_environment: NixTestEnvironment, tmp_path: Path
) -> None:
    tree = _tree(tmp_path / "tree")
    provider = _record("provider", None)
    licensed = _record("other", None, (License(spdx_id="MIT", name=None),))
    listed = Inventory(target=_record("target", None), components=(provider, licensed))
    async with _util.huggorm_build_session(shared_nix_environment.store_uri, pure=False) as opened:
        _session, _store, eval_store, state = opened
        found = await with_source_licenses(
            listed, state=state, store=eval_store, detector=_detector(tmp_path), adapters=(_Local(tree),)
        )

    by_name = {r.name: r for r in found.components}
    # Only the root's LICENSE counts: not README.md, not vendor/LICENSE. The
    # chroot store keeps the tree outside /nix/store, so this reads it through
    # the store, as a remote store is read.
    assert by_name["provider"].licenses == (License(spdx_id="MPL-2.0", name=None),)
    assert by_name["provider"].license_concluded_from == f"{tree}@local"
    assert by_name["other"] == licensed
