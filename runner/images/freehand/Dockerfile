# Agent image for Freehand (profile "agent": "freehand"). UNTESTED: not built in CI.
# Build: docker build --build-arg FREEHAND_VERSION=<exact version> -t flywheel-freehand:local runner/images/freehand
# Freehand has no sandbox of its own. This container (offline or model-only network, no capabilities,
# read-only root) is the boundary.
FROM python:3.12-slim-bookworm
ARG FREEHAND_VERSION
RUN test -n "$FREEHAND_VERSION" && apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir "freehand-ai==${FREEHAND_VERSION}"
WORKDIR /work
