#!/usr/bin/env bash
# Test the k3s chart offline. A set COVERAGE_FILE also records line coverage.
set -euo pipefail

if ! command -v helm >/dev/null || ! command -v kubeconform >/dev/null; then
  echo 'Helm or kubeconform is missing. Run make ci-dev LANES=k3s-fixtures.' >&2
  exit 2
fi
[[ -d "${K3S_STAGING_SCHEMAS:?Set K3S_STAGING_SCHEMAS}" ]]
coverage=()
if [[ -n "${COVERAGE_FILE:-}" ]]; then
  coverage=(-m coverage run --parallel-mode)
fi
python3 -B "${coverage[@]}" -m scripts.ci.unittest_proof k3s-fixtures -v \
  tests.deployment.k3s.test_affinity tests.deployment.k3s.test_preflight \
  tests.deployment.k3s.test_chart tests.deployment.k3s.test_visibility \
  tests.deployment.k3s.test_runbook tests.deployment.k3s.test_refresh_budget \
  tests.deployment.k3s.test_capacity tests.deployment.k3s.test_release \
  tests.deployment.k3s.test_scratch_cleanup
