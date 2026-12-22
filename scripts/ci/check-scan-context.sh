#!/usr/bin/env bash
set -euo pipefail
target="${IMAGE_NAME:?}-context"
destination="${RUNNER_TEMP:?}/image-context"
# Bake resolves write entitlements to the closest existing directory.
mkdir -p "$destination"
docker buildx bake --builder depositar-api-ci -f deploy/docker/bake.json \
  --allow "fs.write=$destination" --set "$target.output=type=local,dest=$destination" "$target"
python3 -B -c '
import sys
from pathlib import Path

from scripts.ci.image_context import check_product_context

check_product_context(sys.argv[1], Path(sys.argv[2]))
' "$IMAGE_NAME" "$destination/ctx"
