#!/bin/bash
set -euo pipefail
: "${CALLS:?}"

if [[ "$1" == version ]]; then
  printf 'version\n' >> "$CALLS"
  echo "${REPORTED_VERSION:-$EXPECTED_VERSION}"
  exit 0
fi
printf 'scan\n' >> "$CALLS"
[[ "$*" == *"--redact=100"* && "$*" == *"--ignore-gitleaks-allow"* ]] || exit 9
if [[ "${!#}" == */positive.txt ]]; then
  exit "${POSITIVE_STATUS:-1}"
fi
exit "${NEGATIVE_STATUS:-0}"
