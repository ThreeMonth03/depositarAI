# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# The pinned Redis image ships BusyBox from before the Alpine 3.22 fix.
FROM redis:8.2.13-alpine@sha256:c2f846a0f0768d6b8049518442de3de14b71e07e12a1450fcb2573602ac0dcf3 AS redis-base
FROM redis-base AS session-redis
RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/alpine.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages redis
# The user "redis" of the base image. The chart and the tests set their own.
USER 999:1000
