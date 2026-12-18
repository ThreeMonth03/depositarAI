#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/tools.env
source scripts/ci/tools.env
image=$buildkit_image
python3 -B scripts/ci/registry.py pull "$image"
docker buildx create --name depositar-api-ci --driver docker-container \
  --driver-opt "image=$image" --buildkitd-flags ''
timeout 45s docker buildx inspect --bootstrap depositar-api-ci
printf 'name=depositar-api-ci\n' >> "$GITHUB_OUTPUT"
