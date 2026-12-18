#!/usr/bin/env bash
# Verify fixture inputs and run the observability tests.
set -euo pipefail
fixture_bin="$(mktemp -d "${RUNNER_TEMP}/alert-fixture.XXXXXX")"
bash scripts/ci/fetch-observability-fixtures.sh "$fixture_bin"
PATH="$fixture_bin:$RUNNER_TEMP:$PATH" \
  OBSERVABILITY_FIXTURE_MMDB="$fixture_bin/country.mmdb" \
  nice -n 19 python -B -m unittest -v \
    tests.integration.public_entry.test_abuse_alerts \
    tests.integration.public_entry.test_image_filesystem_alerts \
    tests.integration.public_entry.test_observability_pipeline
