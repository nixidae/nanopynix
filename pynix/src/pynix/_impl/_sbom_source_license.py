"""Licenses read from a package's source repository, for records whose ``meta`` names none.

An adapter turns a record into a ``builtins.fetchTree`` input from what the
record already holds: a GitHub release download names the repository and
the tag, a GitHub archive names the repository and the revision, a git
fetch names both. The fetch is unlocked, so it needs an impure evaluation
state, and the tree lands in that state's store. askalono then matches each
license file at the tree's root against the SPDX license texts.

What this finds is a conclusion from the source, not a declaration by the
package: a record says so in :attr:`Record.license_concluded_from`.

huggorm binds no fetcher yet (nixidae/nixidae#1847), so the fetch goes
through an evaluation.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from importlib import resources
from pathlib import Path
from typing import Final, Protocol, cast

import anyio
import structlog
from huggorm import AsyncEvalState, AsyncStore
from huggorm.errors import NixError

from pynix._impl._sbom_model import Inventory, License, Record
from pynix._store_layout import StoreLayout

log = structlog.get_logger(__name__)

#: askalono's score below which a file is no license text. Its own threshold is 0.8;
#: a license file in a repository's root is the license text itself, near 1.
MIN_SCORE: Final = 0.9
_LICENSE_FILE: Final = re.compile(r"(?i)^(licen[cs]e|copying|unlicense)([-._].*)?$")
_GITHUB_RELEASE: Final = re.compile(r"https://github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/")
_GITHUB_ARCHIVE: Final = re.compile(
    r"https://github\.com/([^/]+)/([^/]+)/archive/(?:refs/tags/)?(.+?)\.(?:tar\.gz|tgz|zip)$"
)
_GITHUB_REPOSITORY: Final = re.compile(r"https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$")


@dataclass(frozen=True, slots=True)
class Fetch:
    """A ``builtins.fetchTree`` input, and the repository and revision it names, for the record."""

    attrs: tuple[tuple[str, str], ...]
    #: ``<repository>@<revision>``: where the license was read.
    where: str


class Adapter(Protocol):
    """How one kind of record names its source."""

    def fetch(self, record: Record) -> Fetch | None:
        """The fetch of *record*'s source, or None when this adapter does not know it."""
        ...


def _github(owner: str, repo: str, ref: str) -> Fetch:
    return Fetch(
        attrs=(("owner", owner), ("ref", ref), ("repo", repo), ("type", "github")),
        where=f"https://github.com/{owner}/{repo}@{ref}",
    )


class GitHubRelease:
    """A prebuilt download from a GitHub release: its tag is the source's (OpenTofu providers)."""

    def fetch(self, record: Record) -> Fetch | None:
        for url in record.source.urls if record.source else ():
            if found := _GITHUB_RELEASE.match(url):
                return _github(*found.groups())
        return None


class GitHubArchive:
    """A GitHub archive of a revision (``fetchFromGitHub``, ``fetchzip``)."""

    def fetch(self, record: Record) -> Fetch | None:
        for url in record.source.urls if record.source else ():
            if found := _GITHUB_ARCHIVE.match(url):
                return _github(*found.groups())
        return None


class GitRepository:
    """A git fetch: its repository and revision, on any forge."""

    def fetch(self, record: Record) -> Fetch | None:
        source = record.source
        if source is None or not source.repository or not source.rev:
            return None
        rev = source.rev.removeprefix("refs/tags/")
        if found := _GITHUB_REPOSITORY.match(source.repository):
            return _github(found[1], found[2], rev)
        key = "rev" if re.fullmatch(r"[0-9a-f]{40}", rev) else "ref"
        return Fetch(
            attrs=(("type", "git"), ("url", source.repository), (key, rev)),
            where=f"{source.repository}@{rev}",
        )


ADAPTERS: Final[tuple[Adapter, ...]] = (GitHubRelease(), GitHubArchive(), GitRepository())


def baked_detector() -> str | None:
    """The askalono pynix's Nix build names, or None for a pynix built another way."""
    baked = resources.files("pynix._impl").joinpath("license_detector.json")
    if not baked.is_file():
        return None
    return cast("dict[str, str]", json.loads(baked.read_text()))["program"]


def wants_license(record: Record) -> bool:
    return not record.licenses and not record.license_expression


def fetch_of(record: Record, adapters: Sequence[Adapter] = ADAPTERS) -> Fetch | None:
    """The fetch the first adapter that knows *record*'s source names."""
    return next((f for adapter in adapters if (f := adapter.fetch(record)) is not None), None)


def concluded(identified: Iterable[tuple[str, float]]) -> tuple[str, ...]:
    """The distinct licenses askalono identified with a score of :data:`MIN_SCORE` or more."""
    return tuple(sorted({name for name, score in identified if score >= MIN_SCORE}))


async def _fetch(state: AsyncEvalState, fetch: Fetch) -> str | None:
    expression = f"(builtins.fetchTree (builtins.fromJSON {json.dumps(json.dumps(dict(fetch.attrs)))})).outPath"
    try:
        value = await state.eval_expr(expression)
        await state.force(value)
        return await value.string_value()
    except NixError:
        log.debug("sbom_source_fetch_failed", where=fetch.where, exc_info=True)
        return None


async def _identify(detector: str, path: Path) -> tuple[str, float] | None:
    done = await anyio.run_process([detector, "--format", "json", "identify", str(path)], check=False)
    if done.returncode != 0:
        return None
    result = cast("dict[str, object]", json.loads(done.stdout)).get("result")
    if not isinstance(result, dict):
        return None
    found = cast("dict[str, object]", result)
    license_ = cast("dict[str, object]", found["license"])
    return str(license_["name"]), float(cast("float", found["score"]))


async def detect(detector: str, tree: str) -> tuple[str, ...]:
    """The licenses of the license files at the root of *tree*."""
    root = anyio.Path(tree)
    identified: list[tuple[str, float]] = []
    async for entry in root.iterdir():
        if (
            _LICENSE_FILE.match(entry.name)
            and await entry.is_file()
            and (found := await _identify(detector, Path(str(entry)))) is not None
        ):
            identified.append(found)
    return concluded(identified)


async def with_source_licenses(  # noqa: PLR0913 -- keyword-only after the inventory
    inventory: Inventory,
    *,
    state: AsyncEvalState,
    store: AsyncStore,
    detector: str,
    adapters: Sequence[Adapter] = ADAPTERS,
) -> Inventory:
    """*inventory*, with a license read from its source for each component whose ``meta`` names none.

    *state* must allow an unlocked ``fetchTree``: an impure state. *store* is
    its store, which the fetch writes to: its directory on this host is read.
    """
    wanted = {r.path: f for r in inventory.components if wants_license(r) and (f := fetch_of(r, adapters))}
    to_disk = (await StoreLayout.of(store)).to_disk
    found: dict[Fetch, tuple[str, ...]] = {}
    for fetch in sorted(set(wanted.values()), key=lambda f: f.where):
        if (tree := await _fetch(state, fetch)) is not None:
            found[fetch] = await detect(detector, to_disk(tree))

    def concluded_record(record: Record) -> Record:
        fetch = wanted.get(record.path)
        if fetch is None or not (ids := found.get(fetch)):
            return record
        return replace(
            record,
            licenses=tuple(License(spdx_id=i, name=None) for i in ids),
            license_concluded_from=fetch.where,
        )

    return replace(inventory, components=tuple(concluded_record(r) for r in inventory.components))
