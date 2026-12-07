# Independent verifier for the starter tasks. Built by `python -m benchmarks.coding_harness build-verifier`.
# Each task's hidden check lives under /opt/checks/<task id>/ and never enters the agent container.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY checks/ /opt/checks/
