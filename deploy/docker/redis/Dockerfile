# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# The pinned Redis image ships BusyBox from before the Alpine 3.22 fix.
FROM redis:8.12.2-alpine@sha256:7c001f908c1ff6b7cb87fabf75dce17abea4de0f4a4a1e26d94a43a7c2a4ddb2 AS redis-base
FROM redis-base AS session-redis
RUN --mount=type=bind,source=scripts/ci/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/os-packages/alpine.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages redis
