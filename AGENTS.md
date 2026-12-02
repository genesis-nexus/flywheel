# Flywheel source map

- `intake/` normalizes work requests. `apps/flywheel/src/` owns run state and approvals.
- `runtime/native-build/supervisor.py` prepares the checkout and asks the configured patch broker for a candidate.
- `runtime/native-build/broker.py` implements the default private broker transport.
- `runtime/build-validation/` validates base and candidate evidence. `tests/build_backend.py` covers worker protocol behavior.
- `benchmarks/repository_context/` exercises source retrieval and request metering offline.
