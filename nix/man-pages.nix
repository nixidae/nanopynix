# The manual pages of `pynix`, for nixvenv's `mkApp` to join through
# `extraPaths`. `render-manpages.py` reads pynix's own parser, so this stays
# beside it.
{
  lib,
  runCommand,
  installShellFiles,
}:

{
  name,
  pythonSet,
  # A store path to a roff snippet: the hand-written EXAMPLES section of the
  # root page.
  examples ? null,
}:

let
  # **Rendered by argparse-manpage, from the parser of the program.** A manual
  # page reads the command tree, so unlike the completion scripts this imports
  # the program. `manVenv` is the application's venv plus `argparse-manpage`,
  # from the same set, so the closure of the application does not grow.
  manVenv = pythonSet.mkVirtualEnv "${name}-manpage-env" {
    ${name} = [ ];
    argparse-manpage = [ ];
  };
in
# The snippet passes quoted, not through `escapeShellArg`. `escapeShellArg`
# rebuilds the string with `match`, and the rebuilt string no longer
# references the file. The file then never becomes an input, and the sandbox
# hides it from the renderer.
runCommand "${name}-manpages"
  {
    nativeBuildInputs = [
      installShellFiles
    ];
  }
  ''
    ${manVenv}/bin/python ${./render-manpages.py} "$PWD/rendered"${
      lib.optionalString (examples != null) " '${examples}'"
    }
    count=$(ls rendered/*.1 | wc -l)
    test "$count" -ge 1
    installManPage rendered/*.1
  ''
