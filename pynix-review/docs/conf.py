from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "nix" / "shared"))

from sphinx_shared import (
    author as author,
    exclude_patterns as exclude_patterns,
    extensions as extensions,
    html_theme as html_theme,
    intersphinx_mapping as intersphinx_mapping,
    myst_enable_extensions as myst_enable_extensions,
    smartquotes as smartquotes,
    templates_path as templates_path,
)

project = "pynix-review"
copyright = "2026, Carl Andersson"  # noqa: A001 -- the name Sphinx reads
