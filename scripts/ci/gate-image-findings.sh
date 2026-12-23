#!/usr/bin/env bash
set -euo pipefail
: "${IMAGE_NAME:?}" "${RUNNER_TEMP:?}" "${SCAN_DATE:?}" "${GITHUB_STEP_SUMMARY:?}"
/usr/bin/python3 -B -m scripts.ci.container_scan gate "$IMAGE_NAME" \
  "$RUNNER_TEMP/scan/$IMAGE_NAME.json" --date "$SCAN_DATE" \
  >> "$GITHUB_STEP_SUMMARY"
