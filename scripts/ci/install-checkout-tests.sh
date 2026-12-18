#!/usr/bin/env bash
set -euo pipefail

python3 -m venv "$RUNNER_TEMP/depositar-tests"
test_bin="$RUNNER_TEMP/depositar-tests/bin"
bash scripts/ci/install-uv.sh "$test_bin"
groups=(--only-group checkout)
if [[ -n "$EXTRA_GROUP" ]]; then
  groups+=(--only-group "$EXTRA_GROUP")
fi
"$test_bin/uv" export --quiet --project dependencies --frozen --no-python-downloads \
  "${groups[@]}" -o "$RUNNER_TEMP/test-requirements.txt"
"$test_bin/python" -m pip install --disable-pip-version-check \
  --require-hashes --only-binary=:all: -r "$RUNNER_TEMP/test-requirements.txt"
"$test_bin/python" -m pip install --no-build-isolation --no-index --no-deps -e .
