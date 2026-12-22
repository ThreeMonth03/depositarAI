#!/usr/bin/env bash
set -euo pipefail
staging_source=$(mktemp -d "$RUNNER_TEMP/catalog-stage.XXXXXX")
trap 'rm -rf -- "$staging_source"' EXIT
git archive --output="$staging_source/.source.tar" HEAD
tar -xf "$staging_source/.source.tar" -C "$staging_source"
CI_CATALOG_STAGING_REVISION=$(git rev-parse HEAD)
export CI_CATALOG_STAGING_REVISION
CI_CATALOG_STAGING_SOURCE="$staging_source" bash scripts/test-search-api.sh
