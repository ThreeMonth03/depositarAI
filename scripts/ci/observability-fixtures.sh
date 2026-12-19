#!/usr/bin/env bash
# Verify fixture inputs and run the observability tests.
set -euo pipefail
fixture_bin=${1:-}
if [[ -z "$fixture_bin" ]]; then
  fixture_bin="$(mktemp -d "${RUNNER_TEMP:?}/alert-fixture.XXXXXX")"
  trap 'rm -rf -- "$fixture_bin"' EXIT
  bash scripts/ci/fetch-observability-fixtures.sh "$fixture_bin"
fi
for tool in alloy loki promtool; do
  [[ -x "$fixture_bin/$tool" ]] || { echo "Missing fixture tool: $tool" >&2; exit 1; }
done
[[ -f "$fixture_bin/country.mmdb" ]] || { echo 'Missing fixture country database.' >&2; exit 1; }
PATH="$fixture_bin:$PATH" \
  OBSERVABILITY_FIXTURE_MMDB="$fixture_bin/country.mmdb" \
  nice -n 19 python -B -m scripts.ci.unittest_proof observability-pipeline -v \
    tests.integration.public_entry.test_abuse_alerts \
    tests.integration.public_entry.test_image_filesystem_alerts \
    tests.integration.public_entry.test_product_health_alerts \
    tests.integration.public_entry.test_observability_pipeline
