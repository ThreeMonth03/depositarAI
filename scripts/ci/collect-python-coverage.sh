#!/usr/bin/env bash
set -euo pipefail
: "${CI_ENV:?CI_ENV must name the provisioned CI environment}" "${RUNNER_TEMP:?RUNNER_TEMP must name the job temporary directory}"

shard="$RUNNER_TEMP/python-coverage-checkout"
if [[ -n "${COVERAGE_FILE:-}" ]]; then
  shard=$(dirname -- "$COVERAGE_FILE")
fi
source scripts/ci/start-python-coverage.sh "$shard"
measure() {
  local selection=$1
  shift
  local base="$COVERAGE_FILE.$selection"
  COVERAGE_FILE="$base" "$@"
  compgen -G "$base.*" >/dev/null
  printf 'Coverage shard: %s\n' "$selection"
}

for selection in search-and-web api-checkout web-contract web-trace; do
  measure "$selection" bash scripts/ci/run-pytest.sh "--$selection"
done
K3S_STAGING_SCHEMAS="$CI_ENV/fixtures/k3s-staging-schemas" \
  measure k3s-fixtures make static-k3s-fixtures
