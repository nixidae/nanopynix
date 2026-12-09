{ greeting ? "hello" }:
let
  task = name: derivation { inherit name; builder = "/bin/sh"; system = builtins.currentSystem; };
in
{
  fmt = task "fmt" // { meta.description = "Format, ${greeting}"; };
  format-check = task "format-check";
  lint = { ruff = task "ruff"; zuban = task "zuban"; };
  notATask = "a string";
}
