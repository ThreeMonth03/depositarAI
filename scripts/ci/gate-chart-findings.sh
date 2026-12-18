#!/usr/bin/env bash
/usr/bin/python3 -B -m scripts.ci.chart_scan \
  "$RUNNER_TEMP/chart-scan/chart-config.json" >> "$GITHUB_STEP_SUMMARY"
