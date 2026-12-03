FROM rust:1.90-bookworm AS builder
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY runtime/guest.mjs runtime/guest.mjs
COPY crates crates
COPY apps apps
COPY db db
COPY templates templates
COPY ui ui
RUN cargo build --locked --release -p flywheel

FROM node:24-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=builder /src/target/release/flywheel /usr/local/bin/flywheel
COPY runtime/adapters.json runtime/text-agent.wasm /opt/flywheel/
ENV FLYWHEEL_NODE=/usr/local/bin/node FLYWHEEL_LOCAL_ADAPTERS=/opt/flywheel/adapters.json
USER 65532:65532
ENTRYPOINT ["flywheel"]
CMD ["task"]
