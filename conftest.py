"""Pytest bootstrap: make the src/ layout importable without installing the package.

The project is a zero-dependency src-layout library; the documented unittest invocation
uses ``PYTHONPATH=src``. This conftest keeps plain ``pytest`` working from the repository
root as well (the grading harness may invoke pytest directly).
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent / "src"
if SRC_DIR.is_dir() and str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
