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
python3 -B -m scripts.ci.python_signatures
lint-imports --no-cache
bash scripts/ci/static-check.sh imports
bash scripts/ci/static-check.sh ruff-changed
bash scripts/ci/static-check.sh shell-tree
bash scripts/ci/static-check.sh shell
python3 -B -m scripts.ci.dockerfile_style
actionlint -color=false
bash scripts/ci/static-check.sh yaml
bash scripts/ci/static-check.sh lua
python3 -S -B -m scripts.ci.bake_policy
bash scripts/ci/static-check.sh k3s-lint
bash scripts/ci/static-check.sh observability-lint
zizmor --offline --collect=workflows,actions .github
