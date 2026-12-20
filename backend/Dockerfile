# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.13.15 AS uv
FROM python:3.14-slim-trixie AS builder

# Build context MUST be backend/

# Install system dependencies; uv fetches a Git dependency (Timestral) with git.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc \
        git \
        python3-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy uv
COPY --from=uv /uv /uvx /bin/

# - Silence uv complaining about not being able to use hard links,
# - Tell uv to byte-compile packages for faster application startups,
# - Prevent uv from accidentally downloading isolated Python builds,
# - Use the Python interpreter supplied by the base image,
# - Declare `/app` as the target for `uv sync`.
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python \
    UV_PROJECT_ENVIRONMENT=/app

# Set project path
WORKDIR /code

# Set project-specific variables
ARG SERVICE_NAME
ARG SERVICE_ROOT

# Synchronize DEPENDENCIES without the application itself.
# This layer is cached until uv.lock or pyproject.toml change, which are
# only temporarily mounted into the build container since we don't need
# them in the production one.
# A service's image carries every optional extra of its own package: the forecast
# service's Timestral model (CPU torch); no other service declares one.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=${SERVICE_ROOT}/pyproject.toml,target=${SERVICE_ROOT}/pyproject.toml \
    uv sync \
        --frozen \
        --no-dev \
        --no-install-workspace \
        --all-extras \
        --package ${SERVICE_NAME}

# Copy source code (will NOT be copied into the runtime container)
COPY pyproject.toml uv.lock /code/
COPY libs/ /code/libs/
COPY ${SERVICE_ROOT} /code/${SERVICE_ROOT}

# Install project itself
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync \
        --frozen \
        --no-dev \
        --no-editable \
        --all-extras \
        --package ${SERVICE_NAME}

# Leave out what no service runs; only /app reaches the runtime image.
# - The packages' own test suites (directories named "tests"), which nothing imports.
# - For RADAR, matplotlib and the packages that only it needs, as uv.lock resolves them.
#   PyOD declares matplotlib for its plotting helpers and for detectors RADAR does not
#   offer (off_key_core.models.static).
RUN find /app/lib -depth -type d -name tests -path '*/site-packages/*' -exec rm -rf {} + \
    && if [ "$SERVICE_NAME" = "off-key-radar" ]; then \
        export_args="--frozen --no-dev --package $SERVICE_NAME --no-emit-workspace --no-header --no-hashes --no-annotate" \
        && uv export $export_args > /tmp/locked.txt \
        && uv export $export_args --prune matplotlib > /tmp/kept.txt \
        && uv pip uninstall --python /app/bin/python $(grep -vxFf /tmp/kept.txt /tmp/locked.txt | cut -d= -f1); \
    fi

# Verify the shipped metadata against the actual RADAR dependency environment, then
# import every RADAR module and offered component from it, so a change that needs a
# package the image leaves out fails this build instead of a running monitor.
RUN --mount=type=bind,source=scripts/check_radar_image.py,target=/tmp/check_radar_image.py \
    if [ "$SERVICE_NAME" = "off-key-radar" ]; then \
        /app/bin/python -m off_key_radar.catalog --check \
        && /app/bin/python /tmp/check_radar_image.py; \
    fi

# The forecast image exists for its pretrained models: fail this build when they
# are not installed or cannot compute, instead of a service that offers only baselines.
RUN --mount=type=bind,source=scripts/check_forecast_image.py,target=/tmp/check_forecast_image.py \
    if [ "$SERVICE_NAME" = "off-key-forecast" ]; then \
        /app/bin/python /tmp/check_forecast_image.py; \
    fi

# Partition the already-verified venv, preserving every installed runtime file.
# Source edits then replace only workspace packages in the final image; the much
# larger third-party dependency layer keeps its digest and stays on each node.
RUN --mount=type=bind,source=scripts/split_runtime_layers.py,target=/tmp/split_runtime_layers.py \
    python /tmp/split_runtime_layers.py /app /code /application

########################################################################################################################
FROM rust:slim-trixie AS components-host

ARG WASM_TOOLS_VERSION=1.264.0

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc \
        libc6-dev \
    && rm -rf /var/lib/apt/lists/* \
    && rustup target add wasm32-unknown-unknown \
    && cargo install wasm-tools --locked --version "${WASM_TOOLS_VERSION}"

WORKDIR /components
COPY --from=components Cargo.toml Cargo.lock ./
COPY --from=components guest ./guest
COPY --from=components wit ./wit
COPY --from=components template ./template
COPY --from=components host ./host
COPY --from=components builtin ./builtin
COPY --from=components agent ./agent

RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/components/target \
    cargo build --release --locked -p aberration-host \
    && install -m 0755 target/release/aberration-host /usr/local/bin/aberration-host \
    && cargo build --release --locked --target wasm32-unknown-unknown \
        -p half-space-trees -p moving-mad -p rolling-mean -p zscore-rule \
    && install -d -m 0755 /usr/local/share/aberration/components \
    && for name in half-space-trees moving-mad rolling-mean zscore-rule; do \
        crate=$(printf '%s' "$name" | tr '-' '_'); \
        wasm-tools component new "target/wasm32-unknown-unknown/release/${crate}.wasm" \
            -o "/usr/local/share/aberration/components/${name}.wasm"; \
    done

########################################################################################################################
FROM python:3.14-slim-trixie AS runtime

# Optional: add the application virtualenv to search path.
ENV PATH=/app/bin:$PATH

# User creation is independent of release labels, so it stays cached across commits.
RUN <<EOT
groupadd -r app
useradd -r -d /app -g app -N app
EOT

ARG SERVICE_NAME

# The forecast service keeps downloaded weights in /models. A volume mounted there
# takes this directory's owner, so the unprivileged service can write to it.
RUN if [ "$SERVICE_NAME" = "off-key-forecast" ]; then install -d -o app -g app /models; fi

ARG IMAGE_VERSION=dev
ARG GIT_COMMIT=unknown
# The Dojo worker names the revision that replayed each run.
ENV OFF_KEY_REVISION=${GIT_COMMIT}

LABEL org.opencontainers.image.source="https://github.com/DataDrivenSustainabilitySolutions/off-key" \
      org.opencontainers.image.title="${SERVICE_NAME}" \
      org.opencontainers.image.description="Runtime image for the ${SERVICE_NAME} service in the Off-Key platform" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${IMAGE_VERSION}" \
      org.opencontainers.image.revision="${GIT_COMMIT}"

# Copy the pre-built `/app` directory to the runtime container
# Change the ownership to user app and group app in one step.
COPY --from=builder --chown=app:app /app /app
COPY --from=builder --chown=app:app /application /app

USER app

WORKDIR /app

FROM runtime AS radar
COPY --from=components-host /usr/local/bin/aberration-host /usr/local/bin/aberration-host
COPY --from=components-host /usr/local/share/aberration/components /usr/local/share/aberration/components
ENV COMPONENT_HOST=/usr/local/bin/aberration-host \
    COMPONENT_LIBRARY_DIR=/usr/local/share/aberration/components

# Keep the default target free of the components build context for core and forecast.
FROM runtime AS default
