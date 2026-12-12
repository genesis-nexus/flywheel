# Agent image for the Pi coding harness (profile "agent": "pi"). UNTESTED: not built in CI.
# Build: docker build --build-arg PI_VERSION=<exact version> -t flywheel-pi:local runner/images/pi
# The package name comes from docs.pi.dev (SDK page). Check it and pin an exact version.
FROM node:22-bookworm-slim
ARG PI_VERSION
ARG PI_ACP_VERSION
# For "driver": "acp" also pass --build-arg PI_ACP_VERSION=<exact version> (installs the pi-acp adapter).
RUN test -n "$PI_VERSION" && apt-get update && apt-get install -y --no-install-recommends python3 git ca-certificates \
    && rm -rf /var/lib/apt/lists/* && npm install -g "@earendil-works/pi-coding-agent@${PI_VERSION}" ${PI_ACP_VERSION:+"pi-acp@${PI_ACP_VERSION}"} && rm -rf /tmp/*
# ACP pin: the guest records both values in the run record and refuses another protocol version. Without
# PI_ACP_VERSION the adapter is absent and an ACP run fails with "ACP agent command 'pi-acp' is not installed".
ENV FLYWHEEL_ACP_PROTOCOL=1 FLYWHEEL_ACP_ADAPTER=${PI_ACP_VERSION:+pi-acp@${PI_ACP_VERSION}}
# The runner starts the container as 65532:65532 with a read-only root and HOME=/tmp.
WORKDIR /work
