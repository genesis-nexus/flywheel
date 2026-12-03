# Flywheel source map

- `intake/` normalizes work requests. `apps/flywheel/src/` owns run state and approvals.
- `runtime/native-build/supervisor.py` prepares the checkout and asks the configured patch broker for a candidate.
- `runtime/native-build/broker.py` implements the default private broker transport.
- `runtime/build-validation/` validates base and candidate evidence. `tests/build_backend.py` covers worker protocol behavior.
- `benchmarks/repository_context/` exercises source retrieval and request metering offline.

For repository navigation, start with the source map, search for literal text, and read the relevant lines at the assigned revision. When the operator enables SQLite, use relationship lookup for callers, definitions and callback wiring. The same tools are available locally through `python -m runtime.repository_tools` with an operator-granted source profile.
