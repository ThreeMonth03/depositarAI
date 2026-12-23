#!/usr/bin/env bash
# Scan the Kubernetes manifests produced by the offline chart fixtures.
set -euo pipefail
helm=$1
trivy=$2
output=$3
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
mkdir -p "$output"
bash scripts/ci/images/render-chart-fixtures.sh "$helm" "$scratch/rendered"

# Use the Kubernetes checks embedded in the verified Trivy release.
"$trivy" config --cache-dir "$scratch/cache" --skip-check-update --skip-version-check \
  --misconfig-scanners kubernetes --ignorefile '' --format json \
  --output "$output/chart-config.json" "$scratch/rendered"
