#!/usr/bin/env bash
set -euo pipefail
output=${1:?Usage: check-api-context.sh OUTPUT_DIRECTORY}
builder=()
if [[ -n "${CI_API_BUILDER:-}" ]]; then
  builder=(--builder "$CI_API_BUILDER")
fi
read -r platform dockerfile context < <(python3 -B -c '
from search.operations.image_recipes import BUILD_RECIPES, PLATFORM

recipe = BUILD_RECIPES["conversation-api"]
print(PLATFORM, recipe.dockerfile, recipe.context)
')
docker buildx build "${builder[@]}" --platform "$platform" \
  --target context-inventory --output "type=local,dest=$output" \
  -f "$dockerfile" "$context"
python3 -B -c '
import sys
from pathlib import Path

from tests.unit.deployment.test_runtime_dependencies import check_api_context

check_api_context(Path(sys.argv[1]))
' "$output/ctx"
echo 'CI_API_CHECK check=context-inventory target=context-inventory'
