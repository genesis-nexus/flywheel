# Agent image for Claude Code (profile "agent": "claude"). Not built in CI.
# Build: docker build -t flywheel-claude:local runner/images/claude   (CLAUDE_VERSION defaults below)
# Built and exercised by hand: `claude -p` inside it as user 65532, read-only root, no capabilities and
# an --env-file holding the plan token, answered normally.
# Auth: the runner writes the plan token into a private 0600 env-file and passes it with --env-file
# (profile "token_env" and "token_file"), so no credential is written into the image, the generated config,
# the run record or the telemetry log. The account is the operator's own Claude plan; nothing here pools or
# shares a plan login.
# Toolchain: python3, git and ripgrep are installed and node comes from the base image, so the Python and
# Node suites run. cargo, rustc and make are absent: the Rust core's tests cannot run in this image.
FROM node:22-bookworm-slim
# Pinned, with a default so a plain `docker build` produces a usable image rather than failing on an
# empty version. Pass --build-arg CLAUDE_VERSION=<x.y.z> to move it.
ARG CLAUDE_VERSION=2.1.341
# The container root is read-only and the run is unattended: no background update check, no telemetry
# or other traffic beyond the model calls themselves.
ENV DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
RUN test -n "$CLAUDE_VERSION" && apt-get update && apt-get install -y --no-install-recommends python3 git ca-certificates ripgrep \
    && rm -rf /var/lib/apt/lists/* && npm install -g "@anthropic-ai/claude-code@${CLAUDE_VERSION}" && rm -rf /tmp/*
WORKDIR /work
