{
  lib,
  runCommand,
  devEnv,
  ruff,
  zuban,
}:
let
  # Rooted at pynix: `ruff.toml` extends pynix's shared rules.
  src = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ../mypy.ini
      ../pytest.ini
      ../ruff.toml
      ../../nix/shared/ruff.toml
      ../../nix/shared/ruff-anyio.toml
      ../pynix-review/pyproject.toml
      # Every Python file, as `ruff check` in the tree reads them.
      (lib.fileset.fileFilter (file: file.hasExt "py") ../.)
    ];
  };

  check =
    name: script:
    runCommand "pynix-review-${name}"
      {
        nativeBuildInputs = [
          devEnv
          ruff
          zuban
        ];
      }
      ''
        cp -r ${src}/. .
        chmod -R u+w .
        cd pynix-review
        export HOME=$TMPDIR
        ${script}
        touch $out
      '';
in
{
  pytest = check "pytest" "pytest -p no:cacheprovider -v --no-header";
  lint = check "lint" "ruff check --no-cache";
  format = check "format" "ruff format --check --no-cache";
  types = check "types" "zuban mypy";
}
