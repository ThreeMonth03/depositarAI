#!/usr/bin/env bash
# Check the website source and its production build without a browser.
set -euo pipefail

python3 -B -m scripts.ci.web.web_contrast
npm --prefix web run format:check
npm --prefix web run lint
reporters="--test-reporter=spec --test-reporter-destination=stdout"
reporters+=" --test-reporter=../scripts/ci/runner/node-test-proof.mjs --test-reporter-destination=stdout"
CI_TEST_SUITE=web-lint NODE_OPTIONS="${NODE_OPTIONS:-} $reporters" npm --prefix web run test:lint
bash scripts/ci/web/web-contract.sh --check
PYTHONPATH=src python3 -B -c '
import json
from tests.website_backend.shared_sessions.fixtures import previous_turn
print(json.dumps(previous_turn()))
' | (cd web && node contract.test.js)
npm --prefix web run test:typecheck
(cd web && node third-party.test.js)
scratch=$(mktemp -d)
scratch=$(realpath "$scratch")
trap 'rm -rf -- "$scratch"' EXIT
# Vite's default loader writes to node_modules, which is read-only in local runs.
npm --prefix web run build -- --configLoader native --outDir "$scratch/site"
(cd web && node startup.test.js "$scratch/site" zh-TW zh-TW)
(cd web && node startup.test.js "$scratch/site" en en)
(cd web && node startup.test.js "$scratch/site" ja en)
