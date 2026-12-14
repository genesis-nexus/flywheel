# Agent image for the mini-swe-agent coding worker (profile "agent": "mini-swe-agent").
# Build: docker build -t flywheel-mini-swe-agent:2.4.6 runner/images/mini-swe-agent
# Pin the resulting image by digest in the worker profile for production use.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir mini-swe-agent==2.4.6
# The runner starts the container as 65532:65532 with a read-only root and HOME=/tmp.
WORKDIR /work
