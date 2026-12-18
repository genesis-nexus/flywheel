"""Offline comparison for the codecontext package.

The generator lives in `src/codecontext`; this package keeps the fixtures, the
baselines, the cases and the scoring. It puts `src` on the path only when the
package is not already importable, so a run inside a venv that has the built
wheel exercises the installed artifact.
"""
import sys
from pathlib import Path

try:
    import codecontext  # noqa: F401
except ImportError:  # a checkout without the package installed
    SRC = Path(__file__).resolve().parents[2] / "src"
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
