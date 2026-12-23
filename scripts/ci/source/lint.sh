#!/usr/bin/env bash
# Run the lint checks that every pull request needs.
set -euo pipefail

python3 -B -m scripts.ci.source.tool_policy
uv lock --check --project dependencies --no-python-downloads
python3 -B -m scripts.ci.source.exception_lifecycle --dependency-versions --base "${BASE_SHA:-refs/remotes/origin/main}"
CI_TEST_SUITE=office-smoke node --test \
  --test-reporter=spec --test-reporter-destination=stdout \
  --test-reporter=./scripts/ci/runner/node-test-proof.mjs --test-reporter-destination=stdout \
  tests/office-smoke.test.cjs
bash scripts/ci/source/python-lint.sh check
python3 -B -m scripts.ci.source.python_size cognitive-complexity
python3 -B -m scripts.ci.source.python_size module-length
python3 -B -m scripts.ci.source.python_size argument-count
lint-imports --no-cache
bash scripts/ci/source/shell-check.sh
python3 -B -m scripts.ci.source.dockerfile_style
actionlint -color=false
bash scripts/ci/source/yaml-check.sh
bash scripts/ci/source/lua-check.sh
python3 -B -m scripts.ci.source.bake_policy
zizmor --offline --collect=workflows,actions .github
# Links between our own files, also where a page writes them as GitHub addresses.
# Each alert links to its heading in the operations guide.
git ls-files '*.md' '*alert*.yaml' | lychee --offline --include-fragments --no-progress --files-from - \
  --remap "https://github.com/ThreeMonth03/depositarAI/(?:blob|tree)/main/ file://$PWD/"

# shellcheck source=scripts/ci/install/tools.env
source scripts/ci/install/tools.env
fixtures=tests/deployment
k3s=(helm lint --strict deploy/k3s/chart --namespace depositarai-shadow
  --kube-version "$k3s_schema_version" -f "$fixtures/k3s/values.yaml")
"${k3s[@]}"
"${k3s[@]}" -f deploy/k3s/values-shadow-cpu.yaml -f "$fixtures/k3s/values-staging.yaml"
observability=(helm lint --strict deploy/charts/observability)
"${observability[@]}" --namespace depositarai-shadow --kube-version 1.34.0 \
  -f "$fixtures/observability/values.yaml"
"${observability[@]}" --namespace depositarai-metrics --kube-version "$k3s_schema_version" \
  -f deploy/k3s/values-metrics.yaml
"${observability[@]}" --namespace fixture-observability --kube-version "$k3s_schema_version" \
  -f deploy/k3s/values-observability.yaml -f "$fixtures/observability/values.yaml" \
  --set-string productNamespace=fixture-product
