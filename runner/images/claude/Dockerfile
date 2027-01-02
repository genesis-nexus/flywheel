# Agent image for Claude Code (profile "agent": "claude"). UNTESTED: not built in CI.
# Build: docker build --build-arg CLAUDE_VERSION=<exact version> -t flywheel-claude:local runner/images/claude
# Auth: the runner writes the plan token into a private 0600 env-file and passes it with --env-file
# (profile "token_env" and "token_file"), so no credential is written into the image, the generated config,
# the run record or the telemetry log. The account is the operator's own Claude plan; nothing here pools or
# shares a plan login.
# Toolchain: python3, git and ripgrep are installed and node comes from the base image, so the Python and
# Node suites run. cargo, rustc and make are absent: the Rust core's tests cannot run in this image.
FROM node:22-bookworm-slim
ARG CLAUDE_VERSION
RUN test -n "$CLAUDE_VERSION" && apt-get update && apt-get install -y --no-install-recommends python3 git ca-certificates ripgrep \
    && rm -rf /var/lib/apt/lists/* && npm install -g "@anthropic-ai/claude-code@${CLAUDE_VERSION}" && rm -rf /tmp/*
WORKDIR /work
