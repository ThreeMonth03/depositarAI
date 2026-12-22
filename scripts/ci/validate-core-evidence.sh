#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ && "$EXPECTED_SHA" == "$GITHUB_SHA" ]]
[[ "$EXPECTED_TREE" =~ ^[0-9a-f]{40}$ ]]
for job in SOURCE HOST HOST_API HOST_CONTRACTS API; do
  outcome=${job}_GATE_OUTCOME sha=${job}_SOURCE_SHA tree=${job}_SOURCE_TREE
  [[ "${!outcome}" == success && "${!sha}" == "$GITHUB_SHA" && "${!tree}" == "$EXPECTED_TREE" ]]
done
echo 'All core checks passed on the exact workflow source.'
