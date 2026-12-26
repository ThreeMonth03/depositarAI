# syntax=docker/dockerfile:1.18.0@sha256:dabfc0969b935b2080555ace70ee69a5261af8a8f1b4df97b9e7fbcf6722eddf
# check=error=true

# The Ollama 0.40.21 and 0.40.22 tags still ship the vulnerable Noble packages.
FROM ollama/ollama:0.40.24@sha256:f9a92abdf334d4b28a0f4549ba42b155382ed8cfb154e9a88411daa61fad8c60 AS filtered-embedding-base
FROM filtered-embedding-base AS filtered-embedding
RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/noble.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages runtime
USER 1000:1000

FROM ollama/ollama:0.40.24@sha256:f9a92abdf334d4b28a0f4549ba42b155382ed8cfb154e9a88411daa61fad8c60 AS scope-model-base
FROM scope-model-base AS scope-model
RUN --mount=type=bind,source=scripts/ci/install/install-os-packages.sh,target=/tmp/install-os-packages.sh \
    --mount=type=bind,source=scripts/ci/install/os-packages/noble.packages,target=/tmp/os-packages \
    sh /tmp/install-os-packages.sh /tmp/os-packages runtime
USER 1000:1000
