#!/bin/bash
set -euo pipefail
: "${CALLS:?}" "${PAYLOAD:?}"
printf "download\n" >> "$CALLS"
if [[ "${DOWNLOAD_FAIL:-0}" == 1 ]]; then exit 22; fi
while (($#)); do
  if [[ "$1" == --output ]]; then
    output="$2"; shift 2
  else shift; fi
done
cp "$PAYLOAD" "$output"
