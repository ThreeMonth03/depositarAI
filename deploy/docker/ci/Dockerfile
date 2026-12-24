# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM ubuntu:24.04@sha256:561618e2c15bf2397621dd04f96926663a3b5616c189cf7e38db7e82f5c538ea AS ubuntu-base

LABEL org.opencontainers.image.source="https://github.com/ThreeMonth03/depositarAI"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/noble.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages ci

COPY scripts/ci/install/tools.env /tmp/ci-tools/tools.env
COPY scripts/ci/install/install-*.sh /tmp/ci-tools/
RUN bash -euo pipefail /tmp/ci-tools/install-ci-image-tools.sh \
    && docker compose version && docker buildx version && luacheck --version \
    && rm -rf /tmp/ci-tools

# The loopback fixtures start sshd with ephemeral test keys.
# Programs and data that only tests use.
RUN --mount=type=bind,source=scripts/ci/install,target=/tmp/ci-tools \
    bash /tmp/ci-tools/install-tool.sh chromium /opt/browsers \
    && bash /tmp/ci-tools/install-tool.sh k3s-schemas /opt/k3s-schemas \
    && bash /tmp/ci-tools/install-tool.sh observability-fixtures /opt/observability

# The loopback fixtures start sshd with ephemeral test keys.
RUN install -d -m 0755 /run/sshd

# Core unit fixtures execute Python with a minimal environment.
RUN printf '%s\n' /opt/python/lib > /etc/ld.so.conf.d/ci-python.conf \
    && ldconfig

ENV PATH="/opt/python/bin:/opt/node/bin:/opt/observability:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers K3S_STAGING_SCHEMAS=/opt/k3s-schemas \
    OBSERVABILITY_FIXTURE_MMDB=/opt/observability/country.mmdb \
    LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1
RUN groupadd --gid 10001 ci && useradd --uid 10001 --gid ci --create-home ci
USER 10001:10001
ENTRYPOINT ["/bin/bash", "-ec", "umask 022; exec \"$@\"", "--"]
CMD ["/bin/bash"]
