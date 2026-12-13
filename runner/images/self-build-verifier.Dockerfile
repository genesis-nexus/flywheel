# Verifier image for Flywheel self-build profiles ("verification": "custom",
# "check": "/opt/checks/self-build-check.py"). See docs/Self-Build.md.
# Build from the repository root at the revision whose tests you want to pin:
#   docker build -f runner/images/self-build-verifier.Dockerfile -t flywheel-self-build-verifier:<revision> .
# The image holds a pinned copy of tests/ and the check script under /opt/checks. The source under test
# always comes from the reconstructed candidate tree; nothing from the candidate is installed here.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY tests/ /opt/checks/tests/
COPY runner/checks/docs_refs.py runner/checks/scope_diff.py /opt/checks/checks/
COPY runner/images/self-build-check.py /opt/checks/self-build-check.py
RUN find /opt/checks -name __pycache__ -prune -exec rm -rf {} + \
    && chmod -R a+rX,go-w /opt/checks && chmod 0555 /opt/checks/self-build-check.py
