#!/usr/bin/env bash
python3 -B scripts/ci/registry.py build --builder depositar-api-ci \
  --output type=cacheonly \
  --cache-to "type=local,dest=$RUNNER_TEMP/depositar-api-layer-cache,mode=max" \
  --target tests -f deploy/docker/api/Dockerfile .
