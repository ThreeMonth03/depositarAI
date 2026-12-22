#!/usr/bin/env bash
set -euo pipefail
target="${IMAGE_NAME:?}-context"
output="${RUNNER_TEMP:?}/image-context"
# For a missing directory, Bake asks for access to its parent instead.
mkdir -p "$output"
python3 -B scripts/ci/registry.py bake "$target" \
  --allow "fs.write=$output" --set "$target.output=type=local,dest=$output"
python3 -B -c '
import sys
from pathlib import Path

from scripts.ci.image_context import check_product_context

check_product_context(sys.argv[1], Path(sys.argv[2]))
' "$IMAGE_NAME" "$output/ctx"
