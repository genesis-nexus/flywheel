# Build from the root of a trusted Flywheel checkout, not an agent candidate.
# Same Python manifest as tests/build_validation.py.
FROM docker.io/library/python@sha256:5f0cc9bc924d72614831d2b1575de5d7c4114609a0d42ca60dfc2f0abca10dd6
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/checks
COPY tests/brief_template.py tests/build_capacity.py tests/build_contract.py tests/repository_context_benchmark.py tests/hermes_coding.py /opt/checks/tests/
COPY runner/images/self-build-check.py /opt/checks/self-build-check.py
RUN chmod 0555 /opt/checks/self-build-check.py
