#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ && "$EXPECTED_SHA" == "$GITHUB_SHA" ]]
[[ "$EXPECTED_TREE" =~ ^[0-9a-f]{40}$ ]]
[[ "$SOURCE_GATE_OUTCOME" == success && "$HOST_GATE_OUTCOME" == success && "$HOST_CONTRACTS_GATE_OUTCOME" == success && "$API_GATE_OUTCOME" == success ]]
[[ "$SOURCE_SOURCE_SHA" == "$GITHUB_SHA" && "$HOST_SOURCE_SHA" == "$GITHUB_SHA" && "$HOST_CONTRACTS_SOURCE_SHA" == "$GITHUB_SHA" && "$API_SOURCE_SHA" == "$GITHUB_SHA" ]]
[[ "$SOURCE_SOURCE_TREE" == "$EXPECTED_TREE" && "$HOST_SOURCE_TREE" == "$EXPECTED_TREE" && "$HOST_CONTRACTS_SOURCE_TREE" == "$EXPECTED_TREE" && "$API_SOURCE_TREE" == "$EXPECTED_TREE" ]]
echo 'All core checks passed on the exact workflow source.'
