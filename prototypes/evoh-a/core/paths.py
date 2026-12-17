"""Small host-side scratch override for Prototype A, without changing run layout."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile


def tmp_root() -> Path:
    """Create the configured scratch parent (EVOH_TMP_ROOT, else Python's temp directory)."""
    root = Path(os.environ.get("EVOH_TMP_ROOT") or tempfile.gettempdir()).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root
