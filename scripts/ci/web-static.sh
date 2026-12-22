#!/usr/bin/env bash
# Check the website source and its production build without a browser.
set -euo pipefail

python3 -B -m scripts.ci.web_contrast
bash scripts/ci/static-check.sh web-suppressions
npm --prefix web run format:check
npm --prefix web run lint
reporters="--test-reporter=spec --test-reporter-destination=stdout"
reporters+=" --test-reporter=../scripts/ci/node-test-proof.mjs --test-reporter-destination=stdout"
CI_TEST_SUITE=web-lint NODE_OPTIONS="${NODE_OPTIONS:-} $reporters" npm --prefix web run test:lint
python3 -B -m scripts.ci.export_web_schema |
  (cd web && node generate-contract.js /dev/stdin --check)
npm --prefix web run test:typecheck
bash scripts/ci/static-check.sh web-build
