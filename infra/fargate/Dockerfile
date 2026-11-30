FROM rust:1.90-bookworm AS builder
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY crates crates
COPY apps apps
COPY db db
COPY templates templates
COPY ui ui
RUN cargo build --locked --release -p flywheel

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=builder /src/target/release/flywheel /usr/local/bin/flywheel
USER 65532:65532
ENTRYPOINT ["flywheel"]
CMD ["task"]
