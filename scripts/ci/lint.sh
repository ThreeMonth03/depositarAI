#!/usr/bin/env bash
# Run the lint checks that every pull request needs.
set -euo pipefail

python3 -B -m scripts.ci.unittest_proof tool-policy -v tests.ci.test_tool_policy
python3 -B -m scripts.ci.tool_policy
uv lock --check --project dependencies --no-python-downloads
python3 -B -m scripts.ci.unittest_proof dependency-versions -v tests.ci.test_dependency_versions
python3 -B -m scripts.ci.exception_lifecycle --dependency-versions --base "${BASE_SHA:-origin/main}"
python3 -B -m scripts.ci.unittest_proof python-gates -v tests.ci.test_python_lint_gate tests.ci.test_python_gates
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
python3 -B -m scripts.ci.unittest_proof shellcheck-changed -v tests.ci.test_shellcheck_changed
bash scripts/ci/static-check.sh shell
python3 -B -m scripts.ci.unittest_proof dockerfile-style -v tests.ci.test_dockerfile_style
python3 -B -m scripts.ci.dockerfile_style
actionlint -color=false
python3 -B -m scripts.ci.unittest_proof yaml-lint -v tests.ci.test_yaml_lint
bash scripts/ci/static-check.sh yaml
python3 -B -m scripts.ci.unittest_proof lua-lint -v tests.ci.test_lua_lint tests.ci.test_lint_coverage
bash scripts/ci/static-check.sh lua
zizmor --offline --collect=workflows,actions .github
