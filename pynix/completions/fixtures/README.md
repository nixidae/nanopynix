# Completion fixtures

Nix files that pynix's shell completion is tested against, one shape each.
Some do not parse or evaluate on purpose, so nixfmt, statix and treefmt skip
this folder.

| File | Shape |
| --- | --- |
| `attrs.nix` | nested sets, a derivation, values that throw or abort when forced |
| `quoted.nix` | names that are not identifiers: a dot, a space, a quote, empty |
| `function.nix` | a function whose arguments all have defaults |
| `function-required.nix` | a function with an argument that has no default |
| `list.nix`, `string.nix` | a value that has no attributes |
| `syntax-error.nix`, `throws.nix` | a file that does not parse, a file that throws |
| `partial.nix` | one attribute throws, and its siblings still complete |
| `directory/` | `--file DIR` reads `DIR/default.nix` |
| `flake/` | a flake without inputs, for `--flake` |
| `tasks/` | a `tasks.nix`, with directories below it for the walk up |
| `paths/` | file names: a space, a nested directory, a non-Nix file |

Try one by hand from this folder, in the nanopynix dev shell:

```sh
_ARGCOMPLETE=1 COMP_LINE='pynix build --file attrs.nix --attr be' COMP_POINT=37 \
  pynix 8>&1 1>/dev/null | tr '\013' '\n'
```
