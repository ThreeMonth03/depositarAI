#!/usr/bin/env bash
bash scripts/ci/scan-chart-config.sh "$RUNNER_TEMP/helm" \
  "$RUNNER_TEMP/trivy" "$RUNNER_TEMP/chart-scan"
