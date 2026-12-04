"""Write the packages one store path names inside itself to ``$out``, as JSON.

The builder of a scan derivation (``pynix._impl._sbom_store_scan``): one
scan per store path, kept in the Nix store as the derivation's output.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import _sbom_embedded as embedded


def main() -> None:
    (path,) = sys.argv[1:]
    packages = embedded.scan(Path(path), path)
    out = Path(os.environ["out"])  # noqa: SIM112 -- Nix names the output variable
    out.write_text(json.dumps([embedded.package_json(p) for p in packages], sort_keys=True))


main()
