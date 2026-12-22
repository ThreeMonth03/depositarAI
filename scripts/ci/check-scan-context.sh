#!/usr/bin/env bash
set -euo pipefail
target="${IMAGE_NAME:?}-context"
docker buildx bake --builder depositar-api-ci -f deploy/docker/bake.json \
  --allow "fs.write=${RUNNER_TEMP:?}/image-context" --set "$target.output=type=local,dest=${RUNNER_TEMP:?}/image-context" "$target"
python3 -B -c '
import sys
from pathlib import Path

from scripts.ci.image_context import check_product_context

check_product_context(sys.argv[1], Path(sys.argv[2]))
' "$IMAGE_NAME" "$RUNNER_TEMP/image-context/ctx"
