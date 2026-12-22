#!/usr/bin/env bash
# Run the lint checks that every pull request needs.
set -euo pipefail

python3 -B -m scripts.ci.tool_policy
uv lock --check --project dependencies --no-python-downloads
python3 -B -m scripts.ci.exception_lifecycle --dependency-versions --base "${BASE_SHA:-origin/main}"
CI_TEST_SUITE=office-smoke node --test \
  --test-reporter=spec --test-reporter-destination=stdout \
  --test-reporter=./scripts/ci/node-test-proof.mjs --test-reporter-destination=stdout \
  tests/office-smoke.test.cjs
bash scripts/ci/python-lint.sh check
python3 -B -m scripts.ci.python_size cognitive-complexity
python3 -B -m scripts.ci.python_size module-length
python3 -B -m scripts.ci.python_size argument-count
lint-imports --no-cache
bash scripts/ci/shell-check.sh
python3 -B -m scripts.ci.dockerfile_style
actionlint -color=false
bash scripts/ci/yaml-check.sh
bash scripts/ci/lua-check.sh
python3 -B -m scripts.ci.bake_policy
zizmor --offline --collect=workflows,actions .github

# shellcheck source=scripts/ci/tools.env
source scripts/ci/tools.env
fixtures=tests/deployment
k3s=(helm lint --strict deploy/k3s/chart --namespace depositarai-shadow
  --kube-version "$k3s_schema_version" -f "$fixtures/k3s/values.yaml")
"${k3s[@]}"
"${k3s[@]}" -f deploy/k3s/values-shadow-cpu.yaml
"${k3s[@]}" -f deploy/k3s/values-shadow-cpu.yaml -f "$fixtures/k3s/values-staging.yaml"
observability=(helm lint --strict deploy/charts/observability)
"${observability[@]}" --namespace depositarai-shadow --kube-version 1.34.0 \
  -f "$fixtures/observability/values.yaml"
"${observability[@]}" --namespace depositarai-metrics --kube-version "$k3s_schema_version" \
  -f deploy/k3s/values-metrics.yaml
"${observability[@]}" --namespace fixture-observability --kube-version "$k3s_schema_version" \
  -f deploy/k3s/values-observability.yaml -f "$fixtures/observability/values.yaml" \
  --set-string productNamespace=fixture-product
