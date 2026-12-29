#!/usr/bin/env bash
# Run the lint checks that every pull request needs.
set -euo pipefail

uv lock --check --project dependencies --no-python-downloads
CI_TEST_SUITE=public-entry-smoke node --test \
  --test-reporter=spec --test-reporter-destination=stdout \
  --test-reporter=./scripts/ci/runner/node-test-proof.mjs --test-reporter-destination=stdout \
  tests/public-entry-smoke.test.cjs
pre-commit run --all-files
bash scripts/ci/source/python-unused.sh
# Older functions above the limit may stay, but not grow.
base=$(git merge-base "${BASE_SHA:-refs/remotes/origin/main}" HEAD)
complexipy --diff "$base" --failed src scripts tests deploy
# Each Python file has one subject and at most 1,000 lines. These are left. Take
# out a name when its file is split.
long=(
  tests/api/conversation/test_catalog_counts.py
  tests/api/conversation/test_conversation_planner.py
  tests/api/conversation/test_flow.py
  tests/api/conversation/turn/test_apply.py
  tests/api/conversation/turn/test_ask.py
)
found=$(git ls-files -- '*.py' "${long[@]/#/:!}" | xargs wc -l |
  awk '$1 > 1000 && $2 != "total"')
if [[ -n $found ]]; then
  printf 'Split these files by subject, below 1,000 lines:\n%s\n' "$found" >&2
  exit 1
fi
lint-imports --no-cache
bash scripts/ci/source/shell-check.sh
git ls-files -z -- '*Dockerfile' | xargs -0 hadolint --config .hadolint.yaml --
# actionlint doesn't know `queue` yet: https://github.com/rhysd/actionlint/issues/654
actionlint -color=false -ignore '"queue" for "concurrency"'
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
"${k3s[@]}" -f deploy/k3s/my-site/site.yaml
observability=(helm lint --strict deploy/charts/observability)
"${observability[@]}" --namespace depositarai-shadow --kube-version 1.34.0 \
  -f "$fixtures/observability/values.yaml"
"${observability[@]}" --namespace depositarai-metrics --kube-version "$k3s_schema_version" \
  -f deploy/k3s/values-metrics.yaml --set-string productNamespace=fixture-product
"${observability[@]}" --namespace fixture-observability --kube-version "$k3s_schema_version" \
  -f deploy/k3s/values-observability.yaml -f "$fixtures/observability/values.yaml" \
  --set-string productNamespace=fixture-product
