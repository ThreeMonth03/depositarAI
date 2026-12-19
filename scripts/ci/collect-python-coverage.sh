#!/usr/bin/env bash
set -euo pipefail

source scripts/ci/start-python-coverage.sh "$RUNNER_TEMP/python-coverage-checkout"
for selection in search-and-web api-checkout web-contract web-trace; do
  bash scripts/ci/run-pytest.sh "--$selection"
done
K3S_STAGING_SCHEMAS="$CI_ENV/fixtures/k3s-staging-schemas" make static-k3s-fixtures
