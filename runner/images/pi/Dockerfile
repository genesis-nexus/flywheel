# Agent image for the Pi coding harness (profile "agent": "pi"). UNTESTED: not built in CI.
# Build: docker build --build-arg PI_VERSION=<exact version> -t flywheel-pi:local runner/images/pi
# The package name comes from docs.pi.dev (SDK page). Check it and pin an exact version.
FROM node:22-bookworm-slim
ARG PI_VERSION
# For "driver": "acp" also install the adapter in the same RUN: pi-acp@<exact version> (npm). UNTESTED.
RUN test -n "$PI_VERSION" && apt-get update && apt-get install -y --no-install-recommends python3 git ca-certificates \
    && rm -rf /var/lib/apt/lists/* && npm install -g "@earendil-works/pi-coding-agent@${PI_VERSION}" && rm -rf /tmp/*
# The runner starts the container as 65532:65532 with a read-only root and HOME=/tmp.
WORKDIR /work
