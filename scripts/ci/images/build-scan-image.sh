#!/usr/bin/env bash
# Build an image for its scan, and compare its context and Python packages with their lists.
set -euo pipefail
: "${IMAGE_NAME:?}" "${RUNNER_TEMP:?}"
options=()
if [[ "$IMAGE_NAME" == resource-extractor ]]; then
  jar_cache="$RUNNER_TEMP/extractor-jar-cache"
  mkdir -p "$jar_cache"
  options+=(--allow "fs.read=$jar_cache" --set "$IMAGE_NAME.contexts.extractor-jar-cache=$jar_cache")
  # The extractor client checks these labels when its tests run this image.
  labels=$(python3 -B -c 'from depositarai.operations.documents import extractor as client
for label in client.image_labels(client.source_identity(".")).items(): print("=".join(label))')
  while read -r label; do
    options+=(--set "$IMAGE_NAME.labels.$label")
  done <<< "$labels"
fi
if [[ -n "${IMAGE_RECIPE:-}" ]]; then
  source_url="https://github.com/${GITHUB_REPOSITORY:?}"
  # The label for licences would have to name those of every package.
  about="A part of depositar AI. Our code is under AGPL-3.0-or-later, other software under its own licence."
  options+=(
    --set "$IMAGE_NAME.labels.io.depositar.ai.recipe=$IMAGE_RECIPE"
    --set "$IMAGE_NAME.labels.org.opencontainers.image.source=$source_url"
    --set "$IMAGE_NAME.labels.org.opencontainers.image.description=$about"
  )
fi
# On a shared Docker, the Bake tags can name images that are in use.
SOURCE_REVISION="${GITHUB_SHA:?}" python3 -B scripts/ci/images/registry.py bake "$IMAGE_NAME" --load \
  --set "$IMAGE_NAME.tags=depositarai-scan:$IMAGE_NAME" \
  --metadata-file "$RUNNER_TEMP/build.json" "${options[@]}"
python3 -B scripts/ci/images/registry.py image-id "$RUNNER_TEMP/build.json" "$IMAGE_NAME" > "$RUNNER_TEMP/image.id"

if jq -e --arg name "$IMAGE_NAME-context" '.target[$name]' deploy/docker/bake.json > /dev/null; then
  bash scripts/ci/images/check-image-context.sh "$IMAGE_NAME" "$RUNNER_TEMP/image-context"
fi
exec python3 -B -m scripts.ci.images.image_python_lock
