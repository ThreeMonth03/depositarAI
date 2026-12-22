#!/usr/bin/env bash
set -euo pipefail
cache="${RUNNER_TEMP:?}/depositar-api-layer-cache"
# For a missing directory, Bake asks for access to its parent instead.
mkdir -p "$cache"
python3 -B scripts/ci/registry.py bake conversation-api --builder depositar-api-ci \
  --allow "fs.write=$cache" --set conversation-api.output=type=cacheonly \
  --set "conversation-api.cache-to=type=local,dest=$cache,mode=max"
