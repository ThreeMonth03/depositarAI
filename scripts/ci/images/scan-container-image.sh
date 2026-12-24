#!/usr/bin/env bash
# Scan an image with Trivy, and write the findings that block it as SARIF.
set -euo pipefail
: "${RUNNER_TEMP:?}" "${IMAGE_NAME:?}" "${IMAGE_PLATFORM:?}"
: "${IMAGE_PIN?}" # An image that CI builds has no pin.
trivy="$RUNNER_TEMP/trivy"
report="$RUNNER_TEMP/scan/$IMAGE_NAME"
mkdir -p "$RUNNER_TEMP/scan"
source=remote
image="$IMAGE_PIN"
if [[ -n "$DOCKERFILE" ]]; then
  source=docker
  image=$(cat "$RUNNER_TEMP/image.id")
  [[ "$image" =~ ^sha256:[0-9a-f]{64}$ ]]
fi
# container_scan.py refuses a report without packages, so the report lists them.
"$trivy" image --cache-dir "$RUNNER_TEMP/trivy-cache" \
  --image-src "$source" --platform "$IMAGE_PLATFORM" --scanners vuln \
  --no-progress --timeout 18m --ignorefile '' --list-all-pkgs \
  --format json --output "$report.json" "$image"

if [[ "$IMAGE_NAME" == observability-python ]]; then
  python3 -B scripts/ci/images/registry.py pull "$IMAGE_PIN"
  python3 -B -m scripts.ci.images.image_python_lock
fi

# The published SARIF names only the findings that block the image gate.
actionable="$RUNNER_TEMP/actionable.json"
sarif="$RUNNER_TEMP/$IMAGE_NAME.sarif"
python3 -B -m scripts.ci.images.container_scan actionable \
  "$IMAGE_NAME" "$report.json" "$actionable"
"$trivy" convert --ignorefile '' --format sarif --output "$sarif" "$actionable"
python3 -B -m scripts.ci.images.container_scan sarif \
  "$IMAGE_NAME" "${SOURCE_PATH:?}" "${SOURCE_LINE:?}" "$sarif"
