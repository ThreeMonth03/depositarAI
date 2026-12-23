#!/usr/bin/env bash
# Check the website source and its production build without a browser.
set -euo pipefail

python3 -B -m scripts.ci.web.web_contrast
base=${BASE_SHA:-$(git merge-base refs/remotes/origin/main HEAD)}
base=$(git rev-parse --verify --end-of-options "$base^{commit}")
python3 -B -m scripts.ci.source.exception_lifecycle --eslint-baseline --base "$base"
npm --prefix web run format:check
npm --prefix web run lint
reporters="--test-reporter=spec --test-reporter-destination=stdout"
reporters+=" --test-reporter=../scripts/ci/runner/node-test-proof.mjs --test-reporter-destination=stdout"
CI_TEST_SUITE=web-lint NODE_OPTIONS="${NODE_OPTIONS:-} $reporters" npm --prefix web run test:lint
python3 -B -m scripts.ci.web.export_web_schema |
  (cd web && node generate-contract.js /dev/stdin --check)
npm --prefix web run test:typecheck
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
npm --prefix web run build -- --outDir "$scratch/site"
