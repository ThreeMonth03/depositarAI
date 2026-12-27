# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# The publisher reads this stage for its builder.
FROM docker.io/moby/buildkit:v0.28.1@sha256:a82d1ab899cda51aade6fe818d71e4b58c4079e047a0cf29dbb93b2b0465ea69 AS buildkit-base

FROM mcr.microsoft.com/playwright:v1.66.0-noble@sha256:34fd38488e4367bb217f88795119f8f07eb2822ee8684d7f24d3430945319bbe AS playwright-base

FROM eclipse-temurin:21-jdk-jammy@sha256:22f88be5b263ffcbe2e2d70eeea13478a6010736146194f0bfb7f68d91d5bbf1 AS temurin-base
# The compiler needs no files for jlink.
RUN rm -r /opt/java/openjdk/jmods

FROM ubuntu:24.04@sha256:561618e2c15bf2397621dd04f96926663a3b5616c189cf7e38db7e82f5c538ea AS ubuntu-base

LABEL org.opencontainers.image.source="https://github.com/ThreeMonth03/depositarAI"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/noble.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages ci

RUN --mount=type=bind,source=scripts/ci/install,target=/tmp/ci-tools \
    bash /tmp/ci-tools/install-ci-image-tools.sh \
    && docker compose version && docker buildx version && luacheck --version

# Programs and data that only tests use.
COPY --from=temurin-base /opt/java/openjdk/ /opt/java/openjdk/
RUN --mount=type=bind,source=deploy/docker/extractor,target=/build \
    bash /build/install-jars.sh /opt/depositarai-extractor/lib /jar-cache

RUN --mount=type=bind,source=scripts/ci/install,target=/tmp/ci-tools \
    bash /tmp/ci-tools/install-tool.sh observability-fixtures \
        /opt/observability

# Keep the revision directory that Playwright uses to find its headless shell.
RUN --mount=from=playwright-base,source=/ms-playwright,target=/tmp/browsers \
    mkdir /opt/browsers \
    && cp -a /tmp/browsers/chromium_headless_shell-* /opt/browsers/

# The loopback fixtures start sshd with ephemeral test keys.
RUN install -d -m 0755 /run/sshd

# Core unit fixtures execute Python with a minimal environment.
RUN printf '%s\n' /opt/python/lib > /etc/ld.so.conf.d/ci-python.conf \
    && ldconfig

ENV PATH="/opt/java/openjdk/bin:/opt/python/bin:/opt/node/bin:/opt/observability:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    OBSERVABILITY_FIXTURE_MMDB=/opt/observability/country.mmdb \
    LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1
RUN groupadd --gid 10001 ci && useradd --uid 10001 --gid ci --create-home ci
USER 10001:10001
ENTRYPOINT ["/bin/bash", "-ec", "umask 022; exec \"$@\"", "--"]
CMD ["/bin/bash"]
