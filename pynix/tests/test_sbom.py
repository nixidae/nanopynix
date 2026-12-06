"""``pynix sbom``.

The record and inventory rules are unit tests. The end-to-end tests run
``pynix`` in a subprocess against a small package set, and a validator of each
format reads what it prints.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import huggorm
import pytest
from cyclonedx.schema import SchemaVersion
from cyclonedx.validation.json import JsonStrictValidator
from huggorm.testing.environment import NixTestEnvironment, with_nixpkgs
from spdx_tools.spdx.parser.json.json_parser import parse_from_file
from spdx_tools.spdx.validation.document_validator import validate_full_spdx_document

from pynix._impl._sbom_cyclonedx import component, document
from pynix._impl._sbom_model import (
    Aggregate,
    License,
    Record,
    Source,
    cve_ids,
    from_deriver_name,
    from_store_path,
    inventory,
    parse_walk,
    serial_uuid,
    sri_digest,
)
from pynix._impl._sbom_spdx import package, spdx_id
from pynix._impl.sbom import created_at


@pytest.mark.parametrize(
    ("path", "name", "version"),
    [
        ("/nix/store/bqwmxjkrkmn1kqivq4pr053j68biq4k4-mailcap-2.1.54", "mailcap", "2.1.54"),
        ("/nix/store/bqwmxjkrkmn1kqivq4pr053j68biq4k4-mailcap-extra-2.1.54", "mailcap-extra", "2.1.54"),
        ("/nix/store/lcxn67gbjdcr6bjf1rcs03ywa7gcslr2-system-units", "system-units", None),
        ("/nix/store/13cll4sxzxxi2lxbpsg5nvfjyv7qsznr-groupdel.pam", "groupdel.pam", None),
        ("/nix/store/h4wfwic161kxrr74jlzla5lsm28hgary-glibc-2.44-25", "glibc", "2.44-25"),
    ],
)
def test_a_bare_store_path_names_itself_as_nix_does(path: str, name: str, version: str | None) -> None:
    record = from_store_path(path)
    assert (record.name, record.version) == (name, version)


@pytest.mark.parametrize(
    ("path", "deriver", "name", "version", "output"),
    [
        (
            "/nix/store/r04g2avwnxqafway7jq0m8c26pqqfrw5-libgit2-1.9.7-lib",
            "/nix/store/x5cdkpd8lwyacdcgwyzs1awkl5j3i16v-libgit2-1.9.7.drv",
            "libgit2",
            "1.9.7",
            "lib",
        ),
        (
            "/nix/store/r04g2avwnxqafway7jq0m8c26pqqfrw5-libgit2-1.9.7",
            "/nix/store/x5cdkpd8lwyacdcgwyzs1awkl5j3i16v-libgit2-1.9.7.drv",
            "libgit2",
            "1.9.7",
            "out",
        ),
        (
            "/nix/store/lcxn67gbjdcr6bjf1rcs03ywa7gcslr2-system-units",
            "/nix/store/x5cdkpd8lwyacdcgwyzs1awkl5j3i16v-system-units.drv",
            "system-units",
            None,
            "out",
        ),
        # A name the deriver does not start: the path's own name decides.
        (
            "/nix/store/r04g2avwnxqafway7jq0m8c26pqqfrw5-renamed-2.0",
            "/nix/store/x5cdkpd8lwyacdcgwyzs1awkl5j3i16v-libgit2-1.9.7.drv",
            "renamed",
            "2.0",
            None,
        ),
    ],
)
def test_an_unreadable_deriver_still_names_the_output(
    path: str, deriver: str, name: str, version: str | None, output: str | None
) -> None:
    record = from_deriver_name(path, deriver)
    assert (record.name, record.version, record.output_name) == (name, version, output)


def test_an_sri_hash_becomes_hex() -> None:
    digest = sri_digest("sha256-DV9gFUOC/uELEUocNOeF2LH0kgc64tOm97FHaHs2aqA=")
    assert digest is not None
    assert (digest.algorithm, digest.hex[:8]) == ("SHA-256", "0d5f6015")
    assert sri_digest("0d5f6015abc") is None
    assert sri_digest("blake3-AAAA") is None


def test_the_serial_number_follows_its_seed() -> None:
    assert serial_uuid("a") == serial_uuid("a")
    assert serial_uuid("a") != serial_uuid("b")


def _walk(*records: dict[str, object]) -> dict[str, Record]:
    return parse_walk(json.dumps(list(records)))


_APP = "/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-app-1.0"
_LIB = "/nix/store/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-lib-2.0"
_MAN = "/nix/store/cccccccccccccccccccccccccccccccc-lib-2.0-man"
_CC = "/nix/store/dddddddddddddddddddddddddddddddd-cc-3.0"


def _records() -> dict[str, Record]:
    return _walk(
        {"path": _APP, "pname": "app", "version": "1.0", "outputName": "out", "buildReferences": [_LIB, _CC]},
        {"path": _LIB, "pname": "lib", "version": "2.0", "outputName": "out", "buildReferences": [_CC]},
        {"path": _MAN, "pname": "lib", "version": "2.0", "outputName": "man", "buildReferences": [_CC]},
        {"path": _CC, "pname": "cc", "version": "3.0", "outputName": "out"},
    )


def test_the_runtime_inventory_holds_the_runtime_closure_alone() -> None:
    listed = inventory(_records(), _APP, {_APP: (_APP, _LIB), _LIB: ()}, buildtime=False)
    assert {record.name for record in listed.components} == {"app", "lib"}
    assert listed.dependencies == {_APP: frozenset({_LIB}), _LIB: frozenset()}


def test_buildtime_adds_the_build_closure_without_documentation() -> None:
    listed = inventory(_records(), _APP, {_APP: (_LIB,), _LIB: ()}, buildtime=True)
    assert {record.path for record in listed.components} == {_APP, _LIB, _CC}
    assert listed.dependencies[_APP] == frozenset({_LIB, _CC})


def test_a_path_with_no_version_is_not_a_component() -> None:
    unversioned = "/nix/store/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee-etc"
    listed = inventory(_records(), _APP, {_APP: (unversioned,), unversioned: ()}, buildtime=False)
    assert [record.path for record in listed.components] == [_APP]
    assert listed.dependencies[_APP] == frozenset()


def test_the_graph_passes_through_a_path_with_no_version() -> None:
    etc = "/nix/store/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee-etc"
    unit = "/nix/store/gggggggggggggggggggggggggggggggg-unit-app.service"
    runtime = {_APP: (etc,), etc: (etc, unit), unit: (_LIB, _APP), _LIB: ()}
    listed = inventory(_records(), _APP, runtime, buildtime=False)
    assert {record.path for record in listed.components} == {_APP, _LIB}
    assert listed.dependencies == {_APP: frozenset({_LIB}), _LIB: frozenset()}


def test_an_edge_to_a_merged_output_goes_to_the_output_that_stays() -> None:
    lib_bin = "/nix/store/ffffffffffffffffffffffffffffffff-lib-2.0-bin"
    records = _records() | _walk(
        {"path": lib_bin, "pname": "lib", "version": "2.0", "outputName": "bin"},
    )
    listed = inventory(records, _APP, {_APP: (lib_bin,), _LIB: (), lib_bin: ()}, buildtime=False)
    assert [record.path for record in listed.components if record.name == "lib"] == [_LIB]
    assert listed.dependencies[_APP] == frozenset({_LIB})


def test_an_edge_through_a_path_with_no_version_leaves_the_dependencies_incomplete() -> None:
    etc = "/nix/store/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee-etc"
    lib_bin = "/nix/store/ffffffffffffffffffffffffffffffff-lib-2.0-bin"
    records = _records() | _walk({"path": lib_bin, "pname": "lib", "version": "2.0", "outputName": "bin"})
    runtime = {_APP: (etc, lib_bin), etc: (_LIB,), _LIB: (_LIB,), lib_bin: ()}
    listed = inventory(records, _APP, runtime, buildtime=False)
    # A merged output is still listed: `lib`'s edges are complete.
    assert listed.completeness == {_APP: Aggregate.INCOMPLETE, _LIB: Aggregate.COMPLETE}


def test_the_build_edges_of_the_walk_are_of_unknown_completeness() -> None:
    listed = inventory(_records(), _APP, {_APP: (_LIB,), _LIB: ()}, buildtime=True)
    assert set(listed.completeness.values()) == {Aggregate.UNKNOWN}
    composed = _objects(document(listed, serial_number="urn:uuid:x", tool_version="0", patches={})["compositions"])
    assert [(entry["aggregate"], len(_strings(entry["dependencies"]))) for entry in composed] == [("unknown", 3)]


def test_every_dependency_names_an_object_of_the_document() -> None:
    listed = inventory(_records(), _APP, {_APP: (_LIB,), _LIB: ()}, buildtime=True)
    bom = document(listed, serial_number=serial_uuid("x").urn, tool_version="0", patches={})
    components = _objects(bom["components"])
    refs = {str(c["bom-ref"]) for c in components} | {"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-app-1.0"}
    assert "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-app-1.0" not in {str(c["bom-ref"]) for c in components}
    dependencies = _objects(bom["dependencies"])
    for dependency in dependencies:
        assert dependency["ref"] in refs
        assert set(_strings(dependency["dependsOn"])) <= refs


def test_an_spdx_id_keeps_only_the_allowed_characters() -> None:
    record = Record(path="/nix/store/aaaa-gtk+3_x-1.0", name="gtk+3")
    assert spdx_id(record) == "SPDXRef-aaaa-gtk-3-x-1.0"


@pytest.mark.parametrize(
    ("licenses", "declared"),
    [
        ((License(spdx_id="MIT", name="MIT License"),), "MIT"),
        ((License(spdx_id="MIT", name=None), License(spdx_id="Apache-2.0", name=None)), "NOASSERTION"),
        ((License(spdx_id=None, name="Unfree"),), "NOASSERTION"),
        ((), "NOASSERTION"),
    ],
)
def test_spdx_declares_one_license_and_no_list(licenses: tuple[License, ...], declared: str) -> None:
    assert package(Record(path="/nix/store/aaaa-x-1", name="x", licenses=licenses))["licenseDeclared"] == declared


def test_spdx_downloads_only_from_a_scheme_it_knows() -> None:
    mirror = Source(urls=("mirror://gnu/hello.tar.gz", "https://ftp.gnu.org/hello.tar.gz"), hash=None)
    assert package(Record(path="/nix/store/a-x", name="x", source=mirror))["downloadLocation"] == (
        "https://ftp.gnu.org/hello.tar.gz"
    )
    only_mirror = Source(urls=("mirror://gnu/hello.tar.gz",), hash=None)
    assert package(Record(path="/nix/store/a-x", name="x", source=only_mirror))["downloadLocation"] == "NOASSERTION"


def test_the_purls_a_source_declares_are_the_ancestors_of_its_package() -> None:
    source = Source(
        urls=(),
        hash=None,
        repository="https://github.com/psf/requests",
        purls=("pkg:github/psf/requests@v2.34.2", "pkg:pypi/requests@2.34.2", "not a purl"),
    )
    record = Record(
        path="/nix/store/a-requests-2.34.2", name="requests", purls=("pkg:pypi/requests@2.34.2",), source=source
    )
    assert _objects([component(record, {})["pedigree"]]) == [
        {
            "ancestors": [
                {
                    "type": "library",
                    "group": "psf",
                    "name": "requests",
                    "version": "v2.34.2",
                    "purl": "pkg:github/psf/requests@v2.34.2",
                }
            ]
        }
    ]
    assert "pedigree" not in component(Record(path="/nix/store/a-x", name="x", source=Source(urls=(), hash=None)), {})


def test_spdx_downloads_a_git_fetch_from_its_repository() -> None:
    git = Source(urls=(), hash=None, repository="https://example.org/x.git", rev="abc")
    assert package(Record(path="/nix/store/a-x", name="x", source=git))["downloadLocation"] == (
        "git+https://example.org/x.git@abc"
    )


def test_spdx_declares_a_compound_license_unless_it_names_no_spdx_id() -> None:
    expression = "MIT AND (Apache-2.0 WITH LLVM-exception)"
    assert package(Record(path="/nix/store/a-x", name="x", license_expression=expression))["licenseDeclared"] == (
        expression
    )
    local = "MIT OR LicenseRef-nixos-foo"
    assert package(Record(path="/nix/store/a-x", name="x", license_expression=local))["licenseDeclared"] == (
        "NOASSERTION"
    )


@pytest.mark.parametrize(
    ("text", "ids"),
    [
        ("CVE-2024-1234.patch", ("CVE-2024-1234",)),
        ("cve-2021-44228_and_CVE-2021-45046.diff", ("CVE-2021-44228", "CVE-2021-45046")),
        ("fix-build.patch", ()),
        ("CVE-24-1.patch", ()),
    ],
)
def test_cve_ids_come_from_a_name(text: str, ids: tuple[str, ...]) -> None:
    assert cve_ids(text) == ids


def test_the_creation_time_follows_source_date_epoch() -> None:
    now = datetime(2026, 10, 23, 12, 0, 0, tzinfo=UTC)
    assert created_at({"SOURCE_DATE_EPOCH": "0"}, now) == "1970-01-01T00:00:00Z"
    assert created_at({}, now) == "2026-10-23T12:00:00Z"


# --- end to end, in a subprocess --------------------------------------------

#: `app` references `libfoo` at runtime and its `man` not at all; `cc` is a build
#: input alone. `broken` has a `meta` that throws, and the SBOM still lists it.
_PACKAGES = """
with import <nixpkgs> { };
rec {
  cc = runCommand "pynix-sbom-cc-3.0" { pname = "pynix-sbom-cc"; version = "3.0"; } "mkdir $out";
  libfoo = runCommand "pynix-sbom-lib-2.0" {
    pname = "pynix-sbom-lib";
    version = "2.0";
    outputs = [ "out" "man" ];
    nativeBuildInputs = [ cc ];
    passthru.src = {
      urls = [ "https://example.org/lib-2.0.tar.gz" ];
      outputHash = "sha256-DV9gFUOC/uELEUocNOeF2LH0kgc64tOm97FHaHs2aqA=";
      # fetchPypi's shape. The second is the package's own purl, so no ancestor.
      meta.identifiers.v1.purls = [ "pkg:pypi/pynix-sbom-lib@2.0" "pkg:github/example/lib@2.0" ];
    };
    # The second names a CVE and a file no host has.
    passthru.patches = [ ./fix.patch "/nonexistent/CVE-2023-9999.diff" ./cve-2024-0001.patch ];
    # A status OpenVEX lacks leaves its statement out; a non-set entry is skipped.
    passthru.vex = {
      "CVE-2025-0002" = {
        status = "not_affected";
        justification = "vulnerable_code_not_in_execute_path";
        detail = "lib never calls the parser";
      };
      "GO-2026-0003".status = "under_investigation";
      "CVE-2025-0004".status = "wontfix";
      "CVE-2025-0005" = "not a set";
    };
    meta.license = [ lib.licenses.mit lib.licenses.asl20 ];
    meta.homepage = [ "https://example.org/lib" "https://mirror.example.org/lib" ];
    meta.changelog = "https://example.org/lib/NEWS";
    meta.downloadPage = "https://example.org/lib/download";
    meta.longDescription = "A library that the app links.";
    meta.mainProgram = "foo";
    meta.maintainers = [ { name = "Ada"; email = "ada@example.org"; github = "ada"; } ];
    meta.identifiers.purlParts = { type = "github"; spec = "example/lib@2.0"; };
  } "mkdir $out $man";
  # `meta` on `out` too: mkDerivation puts an input's `out` into `drvAttrs`.
  raw = pname: version: meta:
    let
      d = derivation {
        name = "${pname}-${version}";
        inherit pname version;
        system = builtins.currentSystem;
        builder = runtimeShell;
        args = [ "-c" "echo > $out" ];
      } // { inherit meta; };
    in
    d // { out = d; };
  broken = raw "pynix-sbom-broken" "4.0" (throw "this meta throws");
  insecure = raw "pynix-sbom-insecure" "7.0" {
    knownVulnerabilities = [ "CVE-2022-1111: a peer reads memory" "An unnamed flaw" ];
  };
  deep = raw "pynix-sbom-deep" "5.0" {
    license = [ lib.licenses.mit (throw "this license throws") ];
    homepage = [ ];
    description = "Its meta reaches the walk";
  };
  compound = runCommand "pynix-sbom-compound-6.0" {
    pname = "pynix-sbom-compound";
    version = "6.0";
    meta.license = with lib.licenses; AND [ mit (WITH asl20 llvm-exception) ];
    # fetchgit's shape: a repository and a revision, no archive.
    passthru.src = { gitRepoUrl = "https://example.org/compound.git"; rev = "abc123"; };
  } "mkdir $out";
  app = runCommand "pynix-sbom-app-1.0" {
    pname = "pynix-sbom-app";
    version = "1.0";
    nativeBuildInputs = [ cc broken deep compound insecure ];
    buildInputs = [ libfoo ];
    meta.license = lib.licenses.gpl3Plus;
    meta.description = "The target";
    # What `toPerlModule` sets: a CPE dictionary does not guess for it.
    passthru.perlModule = null;
  } "mkdir $out; echo ${libfoo} > $out/lib";
}
"""


def _sbom(store_uri: str, nix_file: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    argv = [
        sys.executable,
        "-c",
        "import sys; from pynix import main; sys.argv = ['pynix', *sys.argv[1:]]; main()",
        "sbom",
        "--file",
        str(nix_file),
        "--attr",
        "app",
        "--store",
        store_uri,
        *args,
    ]
    return subprocess.run(  # noqa: S603 -- fixed argv, no shell, every path from the test itself
        argv, capture_output=True, text=True, check=False, env=env
    )


@pytest.fixture
def packages(tmp_path: Path, nixpkgs_path: str) -> Path:
    (tmp_path / "fix.patch").write_text("--- a\n+++ b\n", encoding="utf-8")
    (tmp_path / "cve-2024-0001.patch").write_text("--- c\n+++ d\n", encoding="utf-8")
    path = tmp_path / "packages.nix"
    path.write_text(with_nixpkgs(_PACKAGES, nixpkgs_path), encoding="utf-8")
    return path


def _objects(value: object) -> list[dict[str, object]]:
    """A parsed JSON array of objects, which the document holds by its shape."""
    assert isinstance(value, list)
    assert all(isinstance(item, dict) for item in value)
    return cast("list[dict[str, object]]", value)


def _strings(value: object) -> list[str]:
    """A parsed JSON array of strings, which the document holds by its shape."""
    assert isinstance(value, list)
    assert all(isinstance(item, str) for item in value)
    return cast("list[str]", value)


def _components(bom: dict[str, object]) -> dict[str, dict[str, object]]:
    listed = _objects(bom["components"])
    return {str(component["name"]): component for component in listed}


def test_cyclonedx_lists_the_runtime_closure(
    child_env: dict[str, str], shared_nix_environment: NixTestEnvironment, packages: Path
) -> None:
    result = _sbom(shared_nix_environment.store_uri, packages, env=child_env)
    assert result.returncode == 0, result.stderr
    assert JsonStrictValidator(SchemaVersion.V1_7).validate_str(result.stdout) is None
    bom = json.loads(result.stdout)
    assert bom["metadata"]["component"]["name"] == "pynix-sbom-app"
    assert bom["metadata"]["component"]["licenses"] == [{"license": {"id": "GPL-3.0-or-later"}}]
    lib = _components(bom)["pynix-sbom-lib"]
    assert lib["licenses"] == [{"license": {"id": "MIT"}}, {"license": {"id": "Apache-2.0"}}]
    assert lib["externalReferences"] == [
        {
            "type": "source-distribution",
            "url": "https://example.org/lib-2.0.tar.gz",
            "hashes": [
                {"alg": "SHA-256", "content": "0d5f60154382fee10b114a1c34e785d8b1f492073ae2d3a6f7b147687b366aa0"}
            ],
        },
        {"type": "website", "url": "https://example.org/lib"},
        {"type": "website", "url": "https://mirror.example.org/lib"},
        {"type": "release-notes", "url": "https://example.org/lib/NEWS"},
        {"type": "distribution", "url": "https://example.org/lib/download"},
    ]
    assert lib["evidence"] == {
        "identity": [
            {
                "field": "purl",
                "methods": [
                    {"technique": "manifest-analysis", "confidence": 1.0, "value": "pkg:github/example/lib@2.0"}
                ],
            }
        ]
    }
    # A runtime path is valid, so the store gives its NAR hash.
    assert [h["alg"] for h in _objects(lib["hashes"])] == ["SHA-256"]
    properties: dict[str, list[str]] = {}
    for prop in _objects(lib["properties"]):
        properties.setdefault(str(prop["name"]), []).append(str(prop["value"]))
    assert properties["nix:outputName"] == ["out"]
    assert properties["nix:drvPath"][0].endswith("-pynix-sbom-lib-2.0.drv")
    assert properties["nix:outputPath"][0].endswith("-pynix-sbom-lib-2.0")
    assert int(properties["nix:narSize"][0]) > 0
    assert re.fullmatch(r".*/packages\.nix:\d+", properties["nix:position"][0])
    assert properties["nix:mainProgram"] == ["foo"]
    assert properties["nix:longDescription"] == ["A library that the app links."]
    assert properties["nix:maintainer"] == ["Ada <ada@example.org> (github:ada)"]
    nvd = {"name": "NVD", "url": "https://nvd.nist.gov/vuln/detail/CVE-2023-9999"}
    assert lib["pedigree"] == {
        "ancestors": [
            {"type": "library", "name": "pynix-sbom-lib", "version": "2.0", "purl": "pkg:pypi/pynix-sbom-lib@2.0"}
        ],
        "patches": [
            {"type": "unofficial", "diff": {"text": {"contentType": "text/plain", "content": "--- a\n+++ b\n"}}},
            {"type": "unofficial", "resolves": [{"type": "security", "id": "CVE-2023-9999", "source": nvd}]},
            {
                "type": "unofficial",
                "diff": {"text": {"contentType": "text/plain", "content": "--- c\n+++ d\n"}},
                "resolves": [
                    {
                        "type": "security",
                        "id": "CVE-2024-0001",
                        "source": {"name": "NVD", "url": "https://nvd.nist.gov/vuln/detail/CVE-2024-0001"},
                    }
                ],
            },
        ],
    }
    states = {v["id"]: (v["analysis"]["state"], v["affects"]) for v in bom["vulnerabilities"]}
    assert states == {
        "CVE-2023-9999": ("resolved", [{"ref": lib["bom-ref"]}]),
        "CVE-2024-0001": ("resolved_with_pedigree", [{"ref": lib["bom-ref"]}]),
        "CVE-2025-0002": ("not_affected", [{"ref": lib["bom-ref"]}]),
        "GO-2026-0003": ("in_triage", [{"ref": lib["bom-ref"]}]),
    }
    stated = {v["id"]: v for v in bom["vulnerabilities"]}
    assert stated["CVE-2025-0002"]["analysis"] == {
        "state": "not_affected",
        "justification": "code_not_reachable",
        "detail": "lib never calls the parser",
    }
    assert stated["CVE-2025-0002"]["properties"] == [
        {"name": "nix:vexStatus", "value": "not_affected"},
        {"name": "nix:vexJustification", "value": "vulnerable_code_not_in_execute_path"},
    ]
    assert "source" not in stated["GO-2026-0003"]
    assert set(_components(bom)) == {"pynix-sbom-lib"}
    app_ref = bom["metadata"]["component"]["bom-ref"]
    assert {d["ref"]: d["dependsOn"] for d in bom["dependencies"]}[app_ref] == [lib["bom-ref"]]


def test_a_cpe_dictionary_suggests_a_cpe_as_evidence(
    child_env: dict[str, str], shared_nix_environment: NixTestEnvironment, packages: Path
) -> None:
    dictionary = packages.parent / "cpes.csv"
    dictionary.write_text('"vendor","product"\n"example","pynix-sbom-lib"\n"example","pynix-sbom-app"\n')
    result = _sbom(shared_nix_environment.store_uri, packages, "--cpe-dictionary", str(dictionary), env=child_env)
    assert result.returncode == 0, result.stderr
    bom = json.loads(result.stdout)
    lib = _components(bom)["pynix-sbom-lib"]
    assert "cpe" not in lib
    guess = {"technique": "other", "confidence": 0.5, "value": "cpe:2.3:a:example:pynix-sbom-lib:2.0:*:*:*:*:*:*:*"}
    assert {"field": "cpe", "methods": [guess]} in _objects(_objects([lib["evidence"]])[0]["identity"])
    # The target is a Perl module.
    assert "evidence" not in bom["metadata"]["component"]


def test_cyclonedx_buildtime_adds_build_inputs_and_survives_a_throwing_meta(
    child_env: dict[str, str], shared_nix_environment: NixTestEnvironment, packages: Path
) -> None:
    result = _sbom(shared_nix_environment.store_uri, packages, "--buildtime", env=child_env)
    assert result.returncode == 0, result.stderr
    assert JsonStrictValidator(SchemaVersion.V1_7).validate_str(result.stdout) is None
    bom = json.loads(result.stdout)
    components = _components(bom)
    assert {"pynix-sbom-lib", "pynix-sbom-cc", "pynix-sbom-broken", "pynix-sbom-deep"} <= set(components)
    insecure = [{"ref": components["pynix-sbom-insecure"]["bom-ref"]}]
    affected = [v for v in bom["vulnerabilities"] if v["analysis"]["state"] == "exploitable"]
    assert affected == [
        {"description": "An unnamed flaw", "analysis": {"state": "exploitable"}, "affects": insecure},
        {
            "id": "CVE-2022-1111",
            "source": {"name": "NVD", "url": "https://nvd.nist.gov/vuln/detail/CVE-2022-1111"},
            "analysis": {"state": "exploitable", "detail": "CVE-2022-1111: a peer reads memory"},
            "affects": insecure,
        },
    ]
    assert "licenses" not in components["pynix-sbom-broken"]
    assert "licenses" not in components["pynix-sbom-deep"]
    assert components["pynix-sbom-deep"]["description"] == "Its meta reaches the walk"
    assert components["pynix-sbom-compound"]["licenses"] == [{"expression": "MIT AND (Apache-2.0 WITH LLVM-exception)"}]
    assert components["pynix-sbom-compound"]["externalReferences"] == [
        {"type": "vcs", "url": "https://example.org/compound.git", "comment": "revision abc123"}
    ]
    assert all(not str(c["bom-ref"]).endswith("-man") for c in components.values())


def test_spdx_is_valid_and_states_the_graph(
    child_env: dict[str, str], shared_nix_environment: NixTestEnvironment, packages: Path, tmp_path: Path
) -> None:
    result = _sbom(shared_nix_environment.store_uri, packages, "--format", "spdx", "--buildtime", env=child_env)
    assert result.returncode == 0, result.stderr
    written = tmp_path / "sbom.spdx.json"
    written.write_text(result.stdout, encoding="utf-8")
    assert validate_full_spdx_document(parse_from_file(str(written))) == []
    spdx = json.loads(result.stdout)
    ids = {p["name"]: p["SPDXID"] for p in spdx["packages"]}
    lib = next(p for p in spdx["packages"] if p["name"] == "pynix-sbom-lib")
    assert lib["downloadLocation"] == "https://example.org/lib-2.0.tar.gz"
    assert lib["licenseDeclared"] == "NOASSERTION"
    edges = {(r["spdxElementId"], r["relationshipType"], r["relatedSpdxElement"]) for r in spdx["relationships"]}
    assert ("SPDXRef-DOCUMENT", "DESCRIBES", ids["pynix-sbom-app"]) in edges
    assert (ids["pynix-sbom-app"], "DEPENDS_ON", ids["pynix-sbom-lib"]) in edges
    assert (ids["pynix-sbom-app"], "DEPENDS_ON", ids["pynix-sbom-cc"]) in edges


#: A flake evaluates pure, and pure evaluation refuses any absolute path that
#: was not allowed: the walk of the SBOM included (nixidae/nixidae#1315).
_FLAKE = """
{
  outputs = _: {
    packages.SYSTEM.default = derivation {
      name = "pynix-sbom-flake-1.0";
      pname = "pynix-sbom-flake";
      version = "1.0";
      system = "SYSTEM";
      builder = "/bin/sh";
      args = [ "-c" "echo > $out" ];
    };
  };
}
"""


def test_a_flake_target_gets_an_sbom(
    child_env: dict[str, str], shared_nix_environment: NixTestEnvironment, tmp_path: Path
) -> None:
    (tmp_path / "flake.nix").write_text(_FLAKE.replace("SYSTEM", huggorm.current_system()), encoding="utf-8")
    argv = [
        sys.executable,
        "-c",
        "import sys; from pynix import main; sys.argv = ['pynix', *sys.argv[1:]]; main()",
        "sbom",
        "--flake",
        f"path:{tmp_path}",
        "--store",
        shared_nix_environment.store_uri,
    ]
    result = subprocess.run(  # noqa: S603 -- fixed argv, no shell, every path from the test itself
        argv, capture_output=True, text=True, check=False, env=child_env
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["metadata"]["component"]["name"] == "pynix-sbom-flake"
