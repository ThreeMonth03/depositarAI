#!/usr/bin/env bash
set -euo pipefail
image=docker.io/moby/buildkit:v0.28.1@sha256:a82d1ab899cda51aade6fe818d71e4b58c4079e047a0cf29dbb93b2b0465ea69
python3 -B scripts/ci/registry.py pull "$image"
docker buildx create --name depositar-api-ci --driver docker-container \
  --driver-opt "image=$image" --buildkitd-flags ''
timeout 45s docker buildx inspect --bootstrap depositar-api-ci
printf 'name=depositar-api-ci\n' >> "$GITHUB_OUTPUT"
