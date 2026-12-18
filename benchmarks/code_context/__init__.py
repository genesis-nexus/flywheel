"""Offline comparison for the codecontext package.

The generator lives in `src/codecontext`; this package keeps the fixtures, the
baselines, the cases and the scoring. It puts `src` on the path so the comparison
runs from a checkout without installing the package.
"""
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
