# Agent image for OpenCode (profile "agent": "opencode"). UNTESTED: not built in CI.
# Build: docker build --build-arg OPENCODE_VERSION=<exact version> -t flywheel-opencode:local runner/images/opencode
# The adapter writes the provider config that opencode.ai/docs/providers shows for custom
# OpenAI-compatible endpoints. Its schema has changed between releases: pin the version you tested.
FROM node:22-bookworm-slim
ARG OPENCODE_VERSION
RUN test -n "$OPENCODE_VERSION" && apt-get update && apt-get install -y --no-install-recommends python3 git ca-certificates ripgrep \
    && rm -rf /var/lib/apt/lists/* && npm install -g "opencode-ai@${OPENCODE_VERSION}" && rm -rf /tmp/*
# ACP pin ("driver": "acp"): `opencode acp` ships in opencode-ai, so the adapter version is OPENCODE_VERSION.
# The guest records both values in the run record and refuses another protocol version.
ENV FLYWHEEL_ACP_PROTOCOL=1 FLYWHEEL_ACP_ADAPTER=opencode-ai@${OPENCODE_VERSION}
WORKDIR /work
