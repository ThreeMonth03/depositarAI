#!/usr/bin/env bash
set -euo pipefail
options=()
if [[ -n "$BUILD_TARGET" ]]; then
  options+=(--target "$BUILD_TARGET")
fi
if [[ "$IMAGE_NAME" == resource-extractor ]]; then
  jar_cache="$RUNNER_TEMP/extractor-jar-cache"
  mkdir -p "$jar_cache"
  options+=(--build-context "extractor-jar-cache=$jar_cache")
fi
python3 -B scripts/ci/registry.py build --platform "$IMAGE_PLATFORM" \
  --iidfile "$RUNNER_TEMP/image.id" --build-arg "SOURCE_REVISION=$GITHUB_SHA" \
  "${options[@]}" -f "$DOCKERFILE" "$BUILD_CONTEXT"

exec python3 -B -m scripts.ci.image_python_lock scan
