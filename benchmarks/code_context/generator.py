"""The generator now lives in the standalone package; this is a re-export.

Keeping the name here means the comparison keeps importing the same callables it
always did, while there is only one implementation to maintain.
"""
from codecontext.generator import (  # noqa: F401
    Candidate, ROLE_WEIGHT, SPAN, build, build_map, collect, enclosing, identifiers, is_definition,
    render, tests_for, words,
)
