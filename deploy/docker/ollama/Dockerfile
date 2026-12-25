# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

FROM ollama/ollama:0.40.25@sha256:d77166071334b4e4f1047054cbf9492e444b2d34dcd4b4dea571ef3aeeed896d AS ollama-base
# The 0.40.25 tag still ships the vulnerable login and passwd of Noble.
FROM ollama-base AS patched-ollama
RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/noble.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages runtime

# Two images with the same content. If a new version changes the vectors, only the
# embedding model stays on the old one.
FROM patched-ollama AS filtered-embedding
USER 1000:1000
FROM patched-ollama AS scope-model
USER 1000:1000
