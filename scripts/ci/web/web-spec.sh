#!/usr/bin/env bash
# Build the website and run its browser specs in the CI image: all of them, or
# the named ones, for example: bash scripts/ci/web/web-spec.sh tests/privacy.spec.ts
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.."
# make test does not go through ci.sh, which sets this for the lanes.
export PYTHONPATH="$PWD/src"
cd web
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
# If the build fails, make test must not copy the pictures of an earlier run.
rm -rf test-results
export WEB_SPEC=1 PLAYWRIGHT_BROWSERS_PATH="${CI_ENV:?}/browsers" \
  DEPOSITAR_APP_EVENTS=0 DEPOSITAR_TEST_TRACE_RUNTIME=1 \
  WEB_TRACE_ROOT="$scratch/trace-fixture" WEB_TRACE_TTL_SECONDS=259200
# Vite's default loader writes to node_modules, which make test mounts read-only.
npm run build -- --configLoader native
# Named specs run one after the other, so no spec has to run before them.
if (($#)); then set -- --workers 1 --no-deps "$@"; fi
npm test -- "$@"
