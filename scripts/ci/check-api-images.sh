#!/usr/bin/env bash
set -euo pipefail
image_ids=$(bash scripts/ci/verify-api-images.sh)
printf 'ids=%s\n' "$image_ids" >> "$GITHUB_OUTPUT"
