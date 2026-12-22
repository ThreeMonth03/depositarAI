#!/usr/bin/env bash
set -euo pipefail
cache="${RUNNER_TEMP:?}/depositar-api-layer-cache"
# For a missing directory, Bake asks for access to its parent instead.
mkdir -p "$cache"
python3 -B scripts/ci/registry.py bake api-tests --builder depositar-api-ci \
  --allow "fs.write=$cache" --set api-tests.output=type=cacheonly \
  --set "api-tests.cache-to=type=local,dest=$cache,mode=max"
