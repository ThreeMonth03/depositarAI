#!/usr/bin/env bash
python3 -B scripts/ci/registry.py bake api-tests --builder depositar-api-ci \
  --allow "fs.write=${RUNNER_TEMP:?}/depositar-api-layer-cache" \
  --set api-tests.output=type=cacheonly \
  --set "api-tests.cache-to=type=local,dest=$RUNNER_TEMP/depositar-api-layer-cache,mode=max"
