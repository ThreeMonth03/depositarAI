#!/usr/bin/env bash
# Export the build context of an image and compare it with its inventory.
set -euo pipefail
image=${1:?Usage: check-image-context.sh IMAGE OUTPUT_DIRECTORY}
output=${2:?Usage: check-image-context.sh IMAGE OUTPUT_DIRECTORY}
target=$image-context
if [[ "$image" == conversation-api ]]; then
  target=api-context
fi
# For a missing directory, Bake asks for access to its parent instead.
mkdir -p "$output"
python3 -B scripts/ci/images/registry.py bake "$target" \
  --allow "fs.write=$output" --set "$target.output=type=local,dest=$output"
python3 -B -m scripts.ci.images.image_context "$image" "$output/ctx"
