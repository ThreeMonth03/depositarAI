# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM ubuntu:24.04@sha256:561618e2c15bf2397621dd04f96926663a3b5616c189cf7e38db7e82f5c538ea AS ubuntu-base

LABEL org.opencontainers.image.source="https://github.com/ThreeMonth03/depositarAI"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Pin the requested packages to the signed snapshot, which also fixes the
# dependency indexes. Bootstrap the CA bundle using the Ubuntu archive signature.
RUN sed -Ei 's|https?://[^ ]+/ubuntu/?|https://snapshot.ubuntu.com/ubuntu/20261217T000000Z/|g' \
        /etc/apt/sources.list.d/ubuntu.sources \
    && apt-get -o Acquire::Check-Valid-Until=false \
        -o Acquire::https::snapshot.ubuntu.com::Verify-Peer=false \
        -o APT::Update::Error-Mode=any update \
    && apt-get -o Acquire::https::snapshot.ubuntu.com::Verify-Peer=false \
        install -y --no-install-recommends ca-certificates=20261130ubuntu0.24.04.1 \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential=12.10ubuntu1 curl=8.5.0-2ubuntu10.16 \
        gh=2.45.0-1ubuntu0.3 git=1:2.43.0-1ubuntu7.5 \
        iproute2=6.1.0-1ubuntu6.4 jq=1.7.1-3ubuntu0.24.04.3 \
        openssh-client=1:9.6p1-3ubuntu13.20 openssh-server=1:9.6p1-3ubuntu13.20 \
        openssl=3.0.13-0ubuntu3.18 procps=2:4.0.4-4ubuntu3.3 \
        python3=3.12.3-0ubuntu2.1 python3-venv=3.12.3-0ubuntu2.1 \
        python3-yaml=6.0.1-2build2 unzip=6.0-28ubuntu4.1 \
        util-linux=2.39.3-9ubuntu6.7 xz-utils=5.6.1+really5.4.5-1ubuntu0.4 \
        zstd=1.5.5+dfsg2-2ubuntu0.1 libbz2-1.0=1.0.8-5.1ubuntu0.1 \
        libexpat1=2.6.1-2ubuntu0.9 libffi8=3.4.6-1build1 \
        libgdbm6t64=1.23-5.1build1 libgdbm-compat4t64=1.23-5.1build1 \
        liblzma5=5.6.1+really5.4.5-1ubuntu0.4 libncursesw6=6.4+20240113-1ubuntu2.2 \
        libreadline8t64=8.2-4build1 libsqlite3-0=3.45.1-1ubuntu2.12 \
        libssl3t64=3.0.13-0ubuntu3.18 libtcl8.6=8.6.14+dfsg-1build1 \
        libtk8.6=8.6.14-1build1 \
    && rm -rf /var/lib/apt/lists/*

COPY scripts/ci/tools.env /tmp/ci-tools/tools.env
COPY scripts/ci/install-*.sh /tmp/ci-tools/
RUN bash -euo pipefail /tmp/ci-tools/install-ci-image-tools.sh \
    && docker compose version && docker buildx version && luacheck --version \
    && rm -rf /tmp/ci-tools

# The offline timer fixture invokes systemctl with a temporary --root.
# The SSH loopback fixtures start sshd themselves with ephemeral test keys.
RUN apt-get -o Acquire::Check-Valid-Until=false \
        -o APT::Update::Error-Mode=any update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        systemd=255.4-1ubuntu8.19 \
    && install -d -m 0755 /run/sshd \
    && rm -rf /var/lib/apt/lists/*

# Core unit fixtures execute Python with a minimal environment.
RUN printf '%s\n' /opt/python/lib > /etc/ld.so.conf.d/ci-python.conf \
    && ldconfig

ENV PATH="/opt/python/bin:/opt/node/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1
RUN groupadd --gid 10001 ci && useradd --uid 10001 --gid ci --create-home ci
USER 10001:10001
ENTRYPOINT ["/bin/bash", "-ec", "umask 022; exec \"$@\"", "--"]
CMD ["/bin/bash"]
