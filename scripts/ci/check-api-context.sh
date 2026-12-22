#!/usr/bin/env bash
set -euo pipefail
output=${1:?Usage: check-api-context.sh OUTPUT_DIRECTORY}
builder=()
if [[ -n "${CI_API_BUILDER:-}" ]]; then
  builder=(--builder "$CI_API_BUILDER")
fi
# For a missing directory, Bake asks for access to its parent instead.
mkdir -p "$output"
docker buildx bake -f deploy/docker/bake.json "${builder[@]}" \
  --allow "fs.write=$output" --set "api-context.output=type=local,dest=$output" api-context
python3 -B -c '
import sys
from pathlib import Path

from scripts.ci.image_context import check_api_context

check_api_context(Path(sys.argv[1]))
' "$output/ctx"
echo 'CI_API_CHECK check=context-inventory target=context-inventory'
