"""``pynix flake check`` (nixidae/nixidae#111), held to ``nix flake check``.

The oracle is the set of error blocks each command prints, whole: the
message, every frame, each position and the code there, compared as a
set. Without ``--keep-going`` both stop at the first failure in symbol
order.
"""

from __future__ import annotations

import re
from pathlib import Path

import anyio
import huggorm
import pytest
from huggorm.testing.environment import LINUX_CHROOT_BUILD, NixTestEnvironment
from structlog.testing import capture_logs

from pynix import parse
from support.ansi import strip_ansi
from support.child_env import child_environment
from support.nix_oracle import differs_on_determinate, require_matching_nix_cli
from test_support.subprocess_output import run_process

_SUMMARY = "error: some errors were encountered during the evaluation"


def _system() -> str:
    system = huggorm.get_setting("system")
    assert system is not None
    return system


def _drv(name: str, script: str) -> str:
    return f'derivation {{ name = "{name}"; system = "{_system()}"; builder = "/bin/sh"; args = [ "-c" "{script}" ]; }}'


def _flake(tmp_path: Path, name: str, outputs: str) -> Path:
    flake = tmp_path / name
    flake.mkdir()
    (flake / "flake.nix").write_text(f"{{ outputs = _: {outputs}; }}\n", encoding="utf-8")
    return flake


@pytest.fixture
def good(tmp_path: Path) -> Path:
    system = _system()
    return _flake(
        tmp_path,
        "good",
        f"""{{
  checks.{system}.ok = {_drv(f"ok-{tmp_path.name}", "echo > $out")};
  packages.{system}.default = {_drv("pkg", "echo > $out")};
  packages.no-such-system.default = 1;
  overlays.default = final: prev: {{ }};
  apps.{system}.default = {{ type = "app"; program = "/bin/sh"; meta.description = "a shell"; }};
}}""",
    )


@pytest.fixture
def broken(tmp_path: Path) -> Path:
    system = _system()
    return _flake(
        tmp_path,
        "broken",
        f"""{{
  packages.{system} = {{ broken = throw "boom"; notdrv = 1; }};
  overlays.default = x: x;
  checks.nosystem = {{ }};
}}""",
    )


@pytest.fixture
def failing(tmp_path: Path) -> Path:
    return _flake(
        tmp_path,
        "failing",
        f"{{ checks.{_system()}.bad = {_drv(f'bad-{tmp_path.name}', 'echo failing; exit 3')}; }}",
    )


async def _check(environment: NixTestEnvironment, flake: Path, *flags: str) -> int:
    try:
        await parse(["flake", "check", *flags, f"path:{flake}", *environment.pynix_store_args()]).run()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _failures(stderr: str, *, positions: bool = False) -> set[str]:
    """Each "while checking" frame and each error message. A message keeps
    its ", at <position>" only with *positions*: the store path in it is
    known only to a test that runs both programs."""
    message_pattern = r"\s*error: (.+)$" if positions else r"\s*error: (.+?)(?:, at /.*)?$"
    found: set[str] = set()
    for line in strip_ansi(stderr).splitlines():
        if frame := re.match(r"\s*… (while checking .*)$", line):
            found.add(frame[1])
        elif (message := re.match(message_pattern, line)) and line.strip() != _SUMMARY:
            found.add(message[1])
    return found


def _blocks(stderr: str) -> set[str]:
    """Each error as it prints, from its ``error:`` line to the next line
    that starts in column 0."""
    blocks: list[list[str]] = []
    for line in strip_ansi(stderr).splitlines():
        if line.startswith("error:"):
            blocks.append([line])
        elif blocks and (not line or line[0].isspace()):
            blocks[-1].append(line)
        elif line:
            blocks.append([])
    return {"\n".join(block).rstrip() for block in blocks if block}


async def _nix_check(environment: NixTestEnvironment, flake: Path, *flags: str) -> tuple[int, str]:
    """``nix flake check`` with this test's settings, not the host's: a runner's
    /etc/nix/nix.conf sets ``show-trace``, which changes what Nix prints."""
    await require_matching_nix_cli()
    result = await run_process(
        [
            "nix",
            "--extra-experimental-features",
            "nix-command flakes",
            "flake",
            "check",
            *flags,
            "--store",
            environment.store_uri,
            f"path:{flake}",
        ],
        env=child_environment(environment.root / "child-env"),
    )
    return result.returncode, result.stderr


_BROKEN_FAILURES = {
    "while checking the derivation 'packages.{system}.broken'",
    "boom",
    "while checking the derivation 'packages.{system}.notdrv'",
    "flake attribute 'packages.{system}.notdrv' is not a derivation",
    "while checking the overlay 'overlays.default'",
    "overlay does not take an argument named 'final'",
    "'nosystem' is not a valid system type",
}


@LINUX_CHROOT_BUILD
@pytest.mark.parametrize("flags", [[], ["--no-build"]], ids=["build", "no-build"])
async def test_a_good_flake_passes(
    shared_nix_environment: NixTestEnvironment, good: Path, capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    with capture_logs() as logs:
        assert await _check(shared_nix_environment, good, *flags) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error" not in captured.err
    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert warnings == [
        {
            "event": "the check omitted these incompatible systems; use --all-systems to check all",
            "systems": ["no-such-system"],
            "log_level": "warning",
        }
    ]


@pytest.mark.parametrize("flags", [[], ["--no-build"]], ids=["build", "no-build"])
async def test_a_broken_output_reports_every_failure_with_keep_going(
    shared_nix_environment: NixTestEnvironment, broken: Path, capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    assert await _check(shared_nix_environment, broken, "--keep-going", *flags) == 1
    err = capsys.readouterr().err
    assert _failures(err) == {failure.format(system=_system()) for failure in _BROKEN_FAILURES}
    # `checks.nosystem` starts line 4, column 3 of the flake `_flake` writes.
    assert re.search(
        r"'nosystem' is not a valid system type, at /\S+/flake\.nix:4:3$", strip_ansi(err), re.MULTILINE
    ), err
    assert strip_ansi(err).rstrip().endswith(_SUMMARY)


@pytest.mark.parametrize("flags", [[], ["--no-build"]], ids=["build", "no-build"])
async def test_a_broken_output_ends_the_check_without_keep_going(
    shared_nix_environment: NixTestEnvironment, broken: Path, capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    """The first failure carries the frame of its output too, as Nix's does."""
    assert await _check(shared_nix_environment, broken, *flags) == 1
    err = strip_ansi(capsys.readouterr().err)
    assert err.count("error:") == 2, err
    assert re.search(r"… while checking flake output '\w+'", err), err
    assert _SUMMARY not in err


@pytest.mark.fresh_evaluator
async def test_keep_going_ends_with_its_command(
    shared_nix_environment: NixTestEnvironment, broken: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``keep-going`` is a process global. A check without ``--keep-going``
    after one with it stops at the first failure (nixidae/nixidae#1305)."""
    assert await _check(shared_nix_environment, broken, "--keep-going", "--no-build") == 1
    assert _SUMMARY in strip_ansi(capsys.readouterr().err)
    assert await _check(shared_nix_environment, broken, "--no-build") == 1
    assert _SUMMARY not in strip_ansi(capsys.readouterr().err)


@LINUX_CHROOT_BUILD
@pytest.mark.parametrize("flags", [[], ["--keep-going"]], ids=["first", "keep-going"])
async def test_a_failing_check_fails_with_its_attribute_path(
    shared_nix_environment: NixTestEnvironment, failing: Path, capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    assert await _check(shared_nix_environment, failing, *flags) == 1
    err = strip_ansi(capsys.readouterr().err)
    assert re.search(
        rf"^error: failed to build attribute 'checks\.{re.escape(_system())}\.bad', build of '/\S+-bad-\S+\.drv\^\*' "
        r"failed: Cannot build '",
        err,
        re.MULTILINE,
    ), err


async def test_no_build_passes_a_failing_check(shared_nix_environment: NixTestEnvironment, failing: Path) -> None:
    assert await _check(shared_nix_environment, failing, "--no-build") == 0


async def test_no_build_writes_no_derivation(shared_nix_environment: NixTestEnvironment, failing: Path) -> None:
    with capture_logs() as logs:
        assert await _check(shared_nix_environment, failing, "--no-build", "--verbosity", "talkative") == 0
    evaluated = [entry["drv_path"] for entry in logs if entry["event"] == "pynix flake check: derivation evaluated"]
    assert len(evaluated) == 1, logs
    drv = evaluated[0]
    assert not shared_nix_environment.physical_path(drv).exists()
    assert huggorm.read_only_mode() is False


async def test_all_systems_checks_the_other_systems(
    shared_nix_environment: NixTestEnvironment, good: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The other system's package is checked, and it is not a derivation."""
    assert await _check(shared_nix_environment, good, "--all-systems", "--no-build", "--keep-going") == 1
    assert "flake attribute 'packages.no-such-system.default' is not a derivation" in _failures(capsys.readouterr().err)


@differs_on_determinate(1334)
async def test_the_failures_are_the_ones_nix_reports(
    shared_nix_environment: NixTestEnvironment, broken: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    await require_matching_nix_cli()
    result = await run_process(
        [
            "nix",
            "--extra-experimental-features",
            "nix-command flakes",
            "flake",
            "check",
            "--keep-going",
            "--no-build",
            "--store",
            shared_nix_environment.store_uri,
            f"path:{broken}",
        ],
    )
    assert await _check(shared_nix_environment, broken, "--keep-going", "--no-build") == result.returncode == 1
    assert _failures(capsys.readouterr().err, positions=True) == _failures(result.stderr, positions=True)


@differs_on_determinate(1334)
async def test_hydra_jobs_import_no_derivation(
    shared_nix_environment: NixTestEnvironment, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``enableImportFromDerivation.setDefault(name != "hydraJobs")``
    (``flake.cc:600``): an import from a derivation under ``hydraJobs``
    fails before it builds. Under ``--no-build`` it fails earlier, on the
    ``.drv`` file that read-only mode does not write, so only a build
    tells the two apart."""
    await require_matching_nix_cli()
    ifd = f"import ({_drv(f'ifd-{tmp_path.name}', 'echo 1 > $out')})"
    flake = _flake(tmp_path, "ifd", f"{{ hydraJobs.ifd = {ifd}; }}")
    result = await run_process(
        [
            "nix",
            "--extra-experimental-features",
            "nix-command flakes",
            "flake",
            "check",
            "--keep-going",
            "--store",
            shared_nix_environment.store_uri,
            f"path:{flake}",
        ],
    )
    assert await _check(shared_nix_environment, flake, "--keep-going") == result.returncode == 1
    failures = _failures(capsys.readouterr().err)
    assert failures == _failures(result.stderr)
    assert any("'allow-import-from-derivation' is disabled" in failure for failure in failures), failures


@LINUX_CHROOT_BUILD
async def test_out_link_links_every_check(shared_nix_environment: NixTestEnvironment, tmp_path: Path) -> None:
    """``CmdFlakeCheck`` builds every check when it links them, the valid
    ones too: the first check here builds both, and the second has none
    missing."""
    system = _system()
    flake = _flake(
        tmp_path,
        "linked",
        f"{{ checks.{system} = {{ a = {_drv(f'a-{tmp_path.name}', 'echo > $out')};"
        f" b = {_drv(f'b-{tmp_path.name}', 'echo > $out')}; }}; }}",
    )
    prefix = tmp_path / "res"
    assert await _check(shared_nix_environment, flake) == 0
    assert not await anyio.Path(prefix).exists()
    assert await _check(shared_nix_environment, flake, "--out-link", str(prefix)) == 0
    linked = [await anyio.Path(prefix).readlink(), await anyio.Path(f"{prefix}-1").readlink()]
    assert {p.name.split("-", 1)[1] for p in linked} == {f"a-{tmp_path.name}", f"b-{tmp_path.name}"}
    assert not await anyio.Path(f"{prefix}-2").exists()


@LINUX_CHROOT_BUILD
async def test_print_out_paths_prints_every_check(
    shared_nix_environment: NixTestEnvironment, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``printOutPathsMaybe`` writes each output path on a line of its own,
    and the flag builds every check, as ``--out-link`` does."""
    system = _system()
    flake = _flake(
        tmp_path,
        "printed",
        f"{{ checks.{system} = {{ a = {_drv(f'a-{tmp_path.name}', 'echo > $out')};"
        f" b = {_drv(f'b-{tmp_path.name}', 'echo > $out')}; }}; }}",
    )
    assert await _check(shared_nix_environment, flake) == 0
    assert capsys.readouterr().out == ""
    assert await _check(shared_nix_environment, flake, "--print-out-paths") == 0
    printed = capsys.readouterr().out.splitlines()
    assert {Path(p).name.split("-", 1)[1] for p in printed} == {f"a-{tmp_path.name}", f"b-{tmp_path.name}"}


async def test_print_out_paths_refuses_no_build(
    shared_nix_environment: NixTestEnvironment, failing: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await _check(shared_nix_environment, failing, "--no-build", "--print-out-paths") == 1
    assert "--no-build builds nothing, so --print-out-paths has nothing to print" in capsys.readouterr().err


async def test_out_link_refuses_no_build(
    shared_nix_environment: NixTestEnvironment, failing: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await _check(shared_nix_environment, failing, "--no-build", "-o", "res") == 1
    assert "--no-build builds nothing, so --out-link has nothing to link" in capsys.readouterr().err


@LINUX_CHROOT_BUILD
async def test_a_given_import_from_derivation_setting_wins(
    shared_nix_environment: NixTestEnvironment,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``setDefault`` changes no setting that someone gave. A real override
    would mark the setting for every later test in this process, so the
    mark is what this replaces."""
    real = huggorm.list_settings

    def marked(overridden_only: bool = False) -> dict[str, str]:
        return {**real(overridden_only), "allow-import-from-derivation": "true"} if overridden_only else real()

    monkeypatch.setattr(huggorm, "list_settings", marked)
    ifd = f"import ({_drv(f'ifd-{tmp_path.name}', 'echo 1 > $out')})"
    flake = _flake(tmp_path, "ifd", f"{{ hydraJobs.ifd = {ifd}; }}")
    assert await _check(shared_nix_environment, flake, "--keep-going") == 1
    assert "expected a set but found an integer" in _failures(capsys.readouterr().err)


@differs_on_determinate(1334)
async def test_each_error_prints_as_nix_prints_it(
    shared_nix_environment: NixTestEnvironment,
    broken: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Under ``--keep-going`` each failure has its innermost frame, at its
    position, with the code there (nixidae/nixidae#1300)."""
    code, nix_err = await _nix_check(shared_nix_environment, broken, "--keep-going", "--no-build")
    assert await _check(shared_nix_environment, broken, "--keep-going", "--no-build") == code == 1
    blocks = _blocks(capsys.readouterr().err)
    assert blocks == _blocks(nix_err)
    assert any("flake.nix:2:" in block for block in blocks), blocks


@pytest.mark.fresh_evaluator
@differs_on_determinate(1334)
async def test_the_first_failure_is_the_one_nix_stops_at(
    shared_nix_environment: NixTestEnvironment,
    broken: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``broken`` names its outputs out of alphabetical order, so a walk
    in name order stops at another failure than Nix's. Symbol order is the
    order an evaluator first read each name, so this needs a fresh one."""
    code, nix_err = await _nix_check(shared_nix_environment, broken, "--no-build")
    assert await _check(shared_nix_environment, broken, "--no-build") == code == 1
    blocks = _blocks(capsys.readouterr().err)
    assert blocks == _blocks(nix_err)
    assert len(blocks) == 1, blocks


@pytest.mark.parametrize("show_trace", [False, True], ids=["short", "show-trace"])
@differs_on_determinate(1334)
async def test_a_deep_failure_prints_every_frame_as_nix_does(
    shared_nix_environment: NixTestEnvironment,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    show_trace: bool,
) -> None:
    """Four frames of the check's own, each at a position, around Nix's
    frames and one of ``builtins.addErrorContext``. Nix shortens such a
    trace without ``show-trace``, and the render is Nix's, so it shortens
    pynix's the same way."""
    flake = _flake(
        tmp_path,
        "deep",
        '{\n  hydraJobs.a.b.c = builtins.addErrorContext "while doing the thing" (throw "deep");\n}',
    )
    flags = ["--option", "show-trace", "true"] if show_trace else []
    code, nix_err = await _nix_check(shared_nix_environment, flake, "--no-build", *flags)
    if show_trace:
        monkeypatch.setenv("PYNIX_NIX_SHOW_TRACE", "true")
    assert await _check(shared_nix_environment, flake, "--no-build") == code == 1
    blocks = _blocks(capsys.readouterr().err)
    assert blocks == _blocks(nix_err)
    (block,) = blocks
    # Measured: without `show-trace` Nix keeps two of the four
    # (`error.cc:391` counts a positioned frame twice).
    assert block.count("… while checking") == (4 if show_trace else 2), block
