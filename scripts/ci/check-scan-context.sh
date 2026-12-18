#!/usr/bin/env bash
set -euo pipefail
python3 -B scripts/ci/registry.py build --platform "$IMAGE_PLATFORM" \
  --target context-inventory \
  --output "type=local,dest=$RUNNER_TEMP/image-context" -f "$DOCKERFILE" "$BUILD_CONTEXT"
python3 -B -c '
import sys
from pathlib import Path

from tests.unit.deployment.test_runtime_dependencies import check_product_context

check_product_context(sys.argv[1], Path(sys.argv[2]))
' "$IMAGE_NAME" "$RUNNER_TEMP/image-context/ctx"
