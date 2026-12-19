#!/usr/bin/env bash
set -euo pipefail
trivy="$RUNNER_TEMP/trivy"
report="$RUNNER_TEMP/scan/$IMAGE_NAME"
scan_date=$(date -u +%F)
printf 'scan_date=%s\n' "$scan_date" >> "$GITHUB_OUTPUT"
mkdir -p "$RUNNER_TEMP/scan"
source=remote
image="$IMAGE_PIN"
if [[ -n "$DOCKERFILE" ]]; then
  source=docker
  image=$(cat "$RUNNER_TEMP/image.id")
  [[ "$image" =~ ^sha256:[0-9a-f]{64}$ ]]
fi
"$trivy" image --cache-dir "$RUNNER_TEMP/trivy-cache" \
  --image-src "$source" --platform "$IMAGE_PLATFORM" --scanners vuln \
  --no-progress --timeout 18m --ignorefile '' --list-all-pkgs=false \
  --format json --output "$report.json" "$image"

if [[ "$IMAGE_NAME" == observability-python ]]; then
  python3 -B scripts/ci/registry.py pull "$IMAGE_PIN"
  python3 -B -m scripts.ci.image_python_lock scan
fi
