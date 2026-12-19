# syntax=docker/dockerfile:1
# Build context MUST be components/
#
# Packages the pinned Rust toolchain (with wasm32-unknown-unknown), wasm-tools,
# the pre-fetched Cargo registry, the workspace sources and the release
# `aberration-host` binary required by the sealed component sandbox.
FROM rust:slim-trixie AS builder

ARG WASM_TOOLS_VERSION=1.264.0

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc \
        libc6-dev \
        util-linux \
    && rm -rf /var/lib/apt/lists/*

RUN rustup target add wasm32-unknown-unknown \
    && cargo install wasm-tools --locked --version "${WASM_TOOLS_VERSION}"

WORKDIR /components
COPY Cargo.toml Cargo.lock ./
COPY guest ./guest
COPY wit ./wit
COPY template ./template
COPY host ./host
COPY builtin ./builtin
COPY agent ./agent

# Build the host binary and keep the locked crate registry for offline draft builds.
RUN cargo fetch --locked \
    && cargo build --release --offline --locked -p aberration-host \
    && install -m 0755 target/release/aberration-host /usr/local/bin/aberration-host \
    && rm -rf target

ENV COMPONENTS_DIR=/components \
    COMPONENT_HOST=/usr/local/bin/aberration-host \
    COMPONENT_BUILD_DIR=/var/lib/aberration/component-builds

RUN install -d -m 0755 "${COMPONENT_BUILD_DIR}"
