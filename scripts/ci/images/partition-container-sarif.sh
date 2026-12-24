#!/usr/bin/env bash
# Split the scan results into two uploads, because GitHub takes at most 20 runs in one.
set -euo pipefail
shopt -s nullglob

reports=("${REPORT_DIR:?Set REPORT_DIR}"/*.sarif)
if ((${#reports[@]} == 0)); then
  echo 'No container SARIF reports to publish.' >&2
  exit 1
fi

runs="${RUNNER_TEMP:?Set RUNNER_TEMP}/container-sarif-runs.json"
jq -cs '[.[].runs[]]' "${reports[@]}" > "$runs"
count=$(jq -r 'length' "$runs")
if ((count > 40)); then
  printf 'Found %s container SARIF runs. Two uploads support at most 40 runs.\n' \
    "$count" >&2
  exit 1
elif ((count == 0)); then
  echo 'No container SARIF runs to publish.' >&2
  exit 1
fi

jq -c '{version: "2.1.0", runs: .[:20]}' "$runs" \
  > "$RUNNER_TEMP/container-primary.sarif"
jq -c '{version: "2.1.0", runs: .[20:]}' "$runs" \
  > "$RUNNER_TEMP/container-overflow.sarif"
overflow=$(jq -r 'length > 20' "$runs")
printf 'overflow=%s\n' "$overflow" >> "${GITHUB_OUTPUT:?Set GITHUB_OUTPUT}"
