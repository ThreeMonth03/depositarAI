#!/usr/bin/env bash
# Verify fixture inputs and run the observability tests.
set -euo pipefail
fixture_bin="$(mktemp -d "${RUNNER_TEMP}/alert-fixture.XXXXXX")"
cd "$fixture_bin"
gh release download v1.22.1 -R grafana/alloy \
  -p alloy-linux-amd64.zip
gh release download v3.7.11 -R grafana/loki \
  -p loki-linux-amd64.zip
gh release download v3.17.0 -R prometheus/prometheus \
  -p prometheus-3.17.0.linux-amd64.tar.gz
printf '%s  %s\n' 9a73a05033c76ccec9dba2285eabdd897d347186908fa79417356f915fdb9427 \
  prometheus-3.17.0.linux-amd64.tar.gz | sha256sum -c -
tar -xzf prometheus-3.17.0.linux-amd64.tar.gz --strip-components=1 \
  prometheus-3.17.0.linux-amd64/promtool
printf '%s  %s\n' e4217fa90d5030aa2a1d4ea2b4300b0a4b54f9a11f5e81f2c83e6f1c80376e57 \
  alloy-linux-amd64.zip | sha256sum -c -
printf '%s  %s\n' 85063c20203a7c1f24c2eaab3b057ae088a849118a1ee7828351785ce195af79 \
  loki-linux-amd64.zip | sha256sum -c -
unzip -q alloy-linux-amd64.zip
unzip -q loki-linux-amd64.zip
mv alloy-linux-amd64 alloy
mv loki-linux-amd64 loki
chmod 755 alloy loki
curl --proto '=https' -fsSL -o country.mmdb \
  https://raw.githubusercontent.com/maxmind/MaxMind-DB/1b0113ab55f0428c00fe30b9709742ac52f4e9cc/test-data/GeoIP2-Country-Test.mmdb
printf '%s  %s\n' fc12d6470b35b70bd3e4534dd433d3e262a6c73f7682f85c344e832d4190f02b \
  country.mmdb | sha256sum -c -
unset GH_TOKEN
cd "$GITHUB_WORKSPACE"
PATH="$fixture_bin:$RUNNER_TEMP:$PATH" \
  OBSERVABILITY_FIXTURE_MMDB="$fixture_bin/country.mmdb" \
  nice -n 19 python -B -m unittest -v \
    tests.integration.public_entry.test_abuse_alerts \
    tests.integration.public_entry.test_image_filesystem_alerts \
    tests.integration.public_entry.test_product_health_alerts \
    tests.integration.public_entry.test_observability_pipeline
