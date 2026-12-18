#!/usr/bin/env bash
set -euo pipefail
report="$RUNNER_TEMP/scan/$IMAGE_NAME"
actionable="$RUNNER_TEMP/actionable.json"
sarif="$RUNNER_TEMP/$IMAGE_NAME.sarif"
/usr/bin/python3 -B -m scripts.ci.container_scan actionable \
  "$IMAGE_NAME" "$report.json" "$actionable" --date "$SCAN_DATE"
"$RUNNER_TEMP/trivy" convert --ignorefile '' --format sarif \
  --output "$sarif" "$actionable"
/usr/bin/python3 -B -m scripts.ci.container_scan sarif \
  "$IMAGE_NAME" "$SOURCE_PATH" "$SOURCE_LINE" "$sarif"
