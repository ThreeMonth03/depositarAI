#!/usr/bin/env bash
set -euo pipefail
trap 'echo "::warning::The API images build without the BuildKit cache."; exit 0' ERR
# shellcheck source=scripts/ci/tools.env
source scripts/ci/tools.env
image=$buildkit_image
bash scripts/ci/install-buildx.sh "${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins"
python3 -B scripts/ci/registry.py pull "$image"
docker buildx create --name depositar-api-ci --driver docker-container \
  --driver-opt "image=$image" --buildkitd-flags ''
timeout 45s docker buildx inspect --bootstrap depositar-api-ci
printf 'name=depositar-api-ci\n' >> "$GITHUB_OUTPUT"
