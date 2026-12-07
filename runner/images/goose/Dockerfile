# Agent image for goose (profile "agent": "goose"). UNTESTED: not built in CI.
# Build: docker build --build-arg GOOSE_VERSION=<exact release tag> -t flywheel-goose:local runner/images/goose
# Uses the installer script from the goose repository. Check it and prefer a checksummed release asset.
FROM debian:bookworm-slim
ARG GOOSE_VERSION
RUN test -n "$GOOSE_VERSION" && apt-get update && apt-get install -y --no-install-recommends python3 git curl bzip2 xz-utils libxcb1 libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://github.com/block/goose/releases/download/stable/download_cli.sh \
       | GOOSE_VERSION="$GOOSE_VERSION" GOOSE_BIN_DIR=/usr/local/bin CONFIGURE=false bash
WORKDIR /work
